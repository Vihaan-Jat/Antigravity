"""Comprehensive unit and integration tests for MacDrop."""

from __future__ import annotations

import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
import zipfile
from pathlib import Path

from macdrop import qr
from macdrop.auth import AuthManager, extract_client_ip
from macdrop.config import Config
from macdrop.network import NetworkGuard, NetworkSnapshot, _parse_macos_ifconfig
from macdrop.server import MacDropHandler, MacDropHTTPServer, MacDropState
from macdrop.tunnels import PINGGY_URL_RE, TAILSCALE_URL_RE, TRYCLOUDFLARE_RE, strip_ansi


def _decode_qr_verify(matrix: list[list[bool]], expected_version: int, expected_level: str) -> bytes:
    """Independent QR decoder (format, version, unmask, zigzag, RS syndrome, byte payload)."""
    size = len(matrix)
    assert size == 17 + 4 * expected_version

    # Read format info copy 1 (top-left)
    fbits1 = 0
    for i in range(6):
        fbits1 |= int(matrix[i][8]) << i
    fbits1 |= int(matrix[7][8]) << 6
    fbits1 |= int(matrix[8][8]) << 7
    fbits1 |= int(matrix[8][7]) << 8
    for i in range(9, 15):
        fbits1 |= int(matrix[8][14 - i]) << i

    # Read format info copy 2 (top-right + bottom-left)
    fbits2 = 0
    for i in range(8):
        fbits2 |= int(matrix[8][size - 1 - i]) << i
    for i in range(8, 15):
        fbits2 |= int(matrix[size - 15 + i][8]) << i

    assert fbits1 == fbits2, f"Format info mismatch: {fbits1:#x} vs {fbits2:#x}"
    unmasked_fmt = fbits1 ^ 0x5412
    # Check BCH(15,5) remainder == 0
    rem = unmasked_fmt
    for shift in range(4, -1, -1):
        if (rem >> (shift + 10)) & 1:
            rem ^= 0x537 << shift
    assert rem == 0, f"Invalid format BCH remainder: {rem}"

    fmt_ec = (unmasked_fmt >> 13) & 0b11
    mask_id = (unmasked_fmt >> 10) & 0b111
    assert fmt_ec == qr._EC_FORMAT_BITS[expected_level]

    # Check version info if V7+
    if expected_version >= 7:
        v1 = 0
        v2 = 0
        for i in range(18):
            a = size - 11 + (i % 3)
            b = i // 3
            v1 |= int(matrix[b][a]) << i
            v2 |= int(matrix[a][b]) << i
        assert v1 == v2
        assert (v1 >> 12) == expected_version

    # Build function mask from template
    _, is_func = qr._init_template(expected_version)

    # Extract unmasked bitstream in zigzag order
    bits: list[int] = []
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    bit = matrix[r][c]
                    if qr._mask_predicate(mask_id, r, c):
                        bit = not bit
                    bits.append(1 if bit else 0)
        upward = not upward
        col -= 2

    raw_cw_count = len(bits) // 8
    raw_cw = []
    for i in range(raw_cw_count):
        v = 0
        for b in bits[i * 8 : (i + 1) * 8]:
            v = (v << 1) | b
        raw_cw.append(v)

    ec_per_block, num_blocks = qr._EC_SPECS[expected_level][expected_version]
    data_cap = qr._data_codeword_capacity(expected_version, expected_level)
    assert raw_cw_count == data_cap + ec_per_block * num_blocks

    # De-interleave blocks
    short_len = data_cap // num_blocks
    num_short = num_blocks - (data_cap % num_blocks)
    data_blocks: list[list[int]] = [[] for _ in range(num_blocks)]
    ecc_blocks: list[list[int]] = [[] for _ in range(num_blocks)]

    idx = 0
    for i in range(short_len):
        for b in range(num_blocks):
            data_blocks[b].append(raw_cw[idx])
            idx += 1
    for b in range(num_short, num_blocks):
        data_blocks[b].append(raw_cw[idx])
        idx += 1
    for i in range(ec_per_block):
        for b in range(num_blocks):
            ecc_blocks[b].append(raw_cw[idx])
            idx += 1
    assert idx == raw_cw_count

    # Verify RS syndromes == 0 for every block
    for b in range(num_blocks):
        full_block = data_blocks[b] + ecc_blocks[b]
        for root_pow in range(ec_per_block):
            root = qr._EXP[root_pow]
            syn = 0
            for coef in full_block:
                syn = qr._gf_mul(syn, root) ^ coef
            assert syn == 0, f"RS syndrome failed for v{expected_version}-{expected_level} block {b} root {root_pow}"

    # Rebuild payload bits
    data_bytes = [byte for blk in data_blocks for byte in blk]
    dbits: list[int] = []
    for byte in data_bytes:
        for shift in range(7, -1, -1):
            dbits.append((byte >> shift) & 1)

    def read_int(pos: int, width: int) -> int:
        val = 0
        for p in range(pos, pos + width):
            val = (val << 1) | dbits[p]
        return val

    mode = read_int(0, 4)
    assert mode == 0b0100, f"Expected byte mode, got {mode:#b}"
    count_bits = 8 if expected_version <= 9 else 16
    length = read_int(4, count_bits)
    pos = 4 + count_bits
    out = bytearray()
    for _ in range(length):
        out.append(read_int(pos, 8))
        pos += 8
    return bytes(out)


class TestQRCode(unittest.TestCase):
    def test_capacity_tables_match_template_modules(self):
        for level in ("M", "L"):
            for ver in range(1, 11):
                _, is_func = qr._init_template(ver)
                free_modules = sum(
                    1 for r in range(len(is_func)) for c in range(len(is_func)) if not is_func[r][c]
                )
                formula_modules = qr._num_raw_data_modules(ver)
                self.assertEqual(
                    free_modules,
                    formula_modules,
                    f"Module count mismatch for v{ver}: template={free_modules}, formula={formula_modules}",
                )
                ec_per_block, num_blocks = qr._EC_SPECS[level][ver]
                data_cap = qr._data_codeword_capacity(ver, level)
                self.assertGreater(data_cap, 0)
                self.assertEqual(data_cap + ec_per_block * num_blocks, free_modules // 8)

    def test_roundtrip_all_versions_and_unicode(self):
        # Sample lengths hitting V1..V10 at Level M, plus Level L fallback
        samples = [
            "hi",
            "https://macdrop.example",
            "https://sample-word-cloud.trycloudflare.com/?k=abc123XYZ7890",
            "https://a-very-long-tunnel-name.trycloudflare.com/?k=" + "x" * 24,
            "https://pad.example.org/file?" + "a" * 70,
            "https://pad.example.org/file?" + "b" * 100,
            "https://pad.example.org/file?" + "c" * 130,
            "https://pad.example.org/file?" + "d" * 160,
            "https://pad.example.org/file?" + "e" * 185,
            "https://pad.example.org/file?" + "f" * 220,  # forces L fallback V10
            "MacDrop Café 日本語 ✓",
        ]
        for text in samples:
            matrix, ver, lvl = qr.encode_qr(text, error_level="M")
            decoded = _decode_qr_verify(matrix, ver, lvl).decode("utf-8")
            self.assertEqual(decoded, text)

        svg = qr.qr_to_svg("https://demo.trycloudflare.com/?k=test123")
        self.assertIn("<svg", svg)
        self.assertIn("<path", svg)
        term = qr.qr_to_terminal("https://demo.trycloudflare.com/?k=test123")
        self.assertTrue(len(term.splitlines()) > 10)


class TestAuthAndNetwork(unittest.TestCase):
    def test_pin_lockout_and_rotation(self):
        auth = AuthManager(pin="246810", require_auth=True)
        for _ in range(5):
            sess, retry = auth.authenticate_pin("000000", "203.0.113.10")
            self.assertIsNone(sess)
            self.assertEqual(retry, 0)
        # 6th failure triggers lockout
        sess, retry = auth.authenticate_pin("000000", "203.0.113.10")
        self.assertIsNone(sess)
        self.assertGreater(retry, 0)
        # Even correct PIN blocked while locked
        sess, retry = auth.authenticate_pin("246810", "203.0.113.10")
        self.assertIsNone(sess)
        self.assertGreater(retry, 0)
        # Different IP succeeds
        sess, retry = auth.authenticate_pin("246810", "203.0.113.11")
        self.assertIsNotNone(sess)
        self.assertEqual(retry, 0)
        # Rotation revokes existing sessions
        old_cookie = f"macdrop_session={sess.session_id}"
        new_pin, new_tok = auth.regenerate_credentials()
        self.assertIsNone(auth.validate_session(old_cookie))
        self.assertEqual(len(new_pin), 6)
        self.assertTrue(len(new_tok) >= 20)

    def test_proxy_header_trust_boundary(self):
        headers = {"CF-Connecting-IP": "198.51.100.5", "X-Forwarded-For": "198.51.100.6"}
        self.assertEqual(extract_client_ip(headers, "127.0.0.1", trust_proxy=True), "198.51.100.5")
        self.assertEqual(extract_client_ip(headers, "192.168.1.50", trust_proxy=True), "192.168.1.50")
        self.assertEqual(extract_client_ip(headers, "127.0.0.1", trust_proxy=False), "127.0.0.1")

    def test_macos_ifconfig_and_network_guard(self):
        sample = """
lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.1.42 netmask 0xffffff00 broadcast 192.168.1.255
"""
        ifaces = _parse_macos_ifconfig(sample)
        self.assertEqual(len(ifaces), 1)
        self.assertEqual(ifaces[0]["name"], "en0")
        self.assertEqual(ifaces[0]["cidr"], "192.168.1.42/24")

        snap = NetworkSnapshot(
            timestamp=0.0,
            os_name="darwin",
            interface="en0",
            ip_address="192.168.1.42",
            interfaces=ifaces,
            ssid="StudioNet",
            gateway="192.168.1.1",
        )
        self.assertTrue(NetworkGuard(allowed_subnets=["192.168.1.0/24"]).evaluate(snap).allowed)
        self.assertFalse(NetworkGuard(allowed_subnets=["10.0.0.0/24"]).evaluate(snap).allowed)
        self.assertTrue(NetworkGuard(allowed_ssids=["StudioNet"]).evaluate(snap).allowed)
        self.assertFalse(NetworkGuard(allowed_ssids=["CafeWiFi"]).evaluate(snap).allowed)
        self.assertTrue(NetworkGuard(allowed_gateways=["192.168.1.1"]).evaluate(snap).allowed)

        redacted = NetworkSnapshot(
            timestamp=0.0,
            os_name="darwin",
            interface="en0",
            ip_address="192.168.1.42",
            interfaces=ifaces,
            ssid=None,
            ssid_redacted=True,
        )
        res = NetworkGuard(allowed_ssids=["StudioNet"]).evaluate(redacted)
        self.assertFalse(res.allowed)
        self.assertIn("redacted", res.reason.lower())

    def test_tunnel_url_regexes(self):
        cf_line = "2026-12-25T10:00:00Z INF |  https://quiet-river-4821.trycloudflare.com  |"
        self.assertEqual(TRYCLOUDFLARE_RE.search(cf_line).group(0), "https://quiet-river-4821.trycloudflare.com")
        pinggy_line = "\x1b[32mhttps://abc12-34-56-78.a.free.pinggy.link\x1b[0m"
        self.assertEqual(PINGGY_URL_RE.search(strip_ansi(pinggy_line)).group(0), "https://abc12-34-56-78.a.free.pinggy.link")
        ts_line = "https://macmini.tail1234.ts.net"
        self.assertEqual(TAILSCALE_URL_RE.search(ts_line).group(0), "https://macmini.tail1234.ts.net")


class TestHTTPServerIntegration(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.outside_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.outside_file = Path(self.outside_dir.name) / "secret.txt"
        self.outside_file.write_text("TOP SECRET OUTSIDE", encoding="utf-8")

        (self.root / "notes.txt").write_text("Hello from Mac mini! 0123456789", encoding="utf-8")
        (self.root / "report café.txt").write_text("Unicode file content", encoding="utf-8")
        (self.root / "evil.html").write_text("<script>alert(1)</script>", encoding="utf-8")
        (self.root / ".hidden").write_text("do not leak", encoding="utf-8")
        sub = self.root / "Photos"
        sub.mkdir()
        (sub / "a.bin").write_bytes(b"A" * 1024)
        (sub / "b.bin").write_bytes(b"B" * 512)
        try:
            os.symlink(self.outside_file, self.root / "escape.txt")
        except OSError:
            pass

        cfg = Config(
            shared_dir=self.root,
            host="127.0.0.1",
            port=0,
            tunnel_mode="cloudflare",
            pin="135790",
            require_auth=True,
            read_only=False,
            allow_delete=False,
        ).normalized()
        self.auth = AuthManager(pin=cfg.pin, require_auth=True)
        self.guard = NetworkGuard()
        self.state = MacDropState(cfg, self.auth, self.guard)
        self.httpd = MacDropHTTPServer(("127.0.0.1", 0), MacDropHandler, self.state)
        self.port = self.httpd.server_address[1]
        self.state.bound_port = self.port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmpdir.cleanup()
        self.outside_dir.cleanup()

    def _req(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        hdrs = dict(resp.getheaders())
        conn.close()
        return resp.status, hdrs, data

    def _login(self) -> tuple[str, str]:
        status, hdrs, data = self._req(
            "POST",
            "/api/auth/login",
            body=json.dumps({"pin": "135790"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        cookie = hdrs["Set-Cookie"].split(";")[0]
        csrf = json.loads(data)["csrf_token"]
        return cookie, csrf

    def test_auth_host_isolation_and_qr_exchange(self):
        # Unauthenticated redirects to /login and API returns 401
        st, hdrs, _ = self._req("GET", "/")
        self.assertEqual(st, 302)
        self.assertEqual(hdrs["Location"], "/login")
        st, _, _ = self._req("GET", "/api/files")
        self.assertEqual(st, 401)

        # /host works on loopback
        st, _, body = self._req("GET", "/api/host/status")
        self.assertEqual(st, 200)
        info = json.loads(body)
        self.assertEqual(info["pin"], "135790")
        self.assertIn("<svg", info["qr_svg"])

        # /host blocked when proxy header present (tunnel simulation)
        st, _, _ = self._req("GET", "/host", headers={"CF-Connecting-IP": "1.2.3.4"})
        self.assertEqual(st, 403)
        st, _, _ = self._req("GET", "/api/host/status", headers={"X-Forwarded-For": "1.2.3.4"})
        self.assertEqual(st, 403)
        # Regenerate requires X-MacDrop-Local header
        st, _, _ = self._req("POST", "/api/host/regenerate")
        self.assertEqual(st, 403)

        # QR pair token exchanges cleanly for cookie
        token = self.auth.pair_token
        st, hdrs, _ = self._req("GET", f"/?k={urllib.parse.quote(token)}")
        self.assertEqual(st, 302)
        self.assertEqual(hdrs["Location"], "/")
        self.assertIn("HttpOnly", hdrs["Set-Cookie"])
        cookie = hdrs["Set-Cookie"].split(";")[0]
        st, _, _ = self._req("GET", "/api/files", headers={"Cookie": cookie})
        self.assertEqual(st, 200)

    def test_security_range_zip_and_uploads(self):
        cookie, csrf = self._login()
        auth_hdr = {"Cookie": cookie}

        # Hidden files excluded from listing
        st, _, data = self._req("GET", "/api/files", headers=auth_hdr)
        self.assertEqual(st, 200)
        names = [e["name"] for e in json.loads(data)["entries"]]
        self.assertIn("notes.txt", names)
        self.assertNotIn(".hidden", names)

        # Traversal, hidden, and symlink escape blocked
        for bad in ("../etc/passwd", "%2e%2e/etc/passwd", ".hidden", "escape.txt"):
            st, _, _ = self._req("GET", f"/api/download?path={bad}", headers=auth_hdr)
            self.assertEqual(st, 403, f"Expected 403 for {bad}, got {st}")

        # HTML inline preview forced to attachment (XSS safety)
        st, hdrs, _ = self._req("GET", "/api/download?path=evil.html&inline=1", headers=auth_hdr)
        self.assertEqual(st, 200)
        self.assertTrue(hdrs["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(hdrs["Content-Type"], "application/octet-stream")

        # Range request returns 206 exact slice
        st, hdrs, body = self._req(
            "GET",
            "/api/download?path=notes.txt",
            headers={**auth_hdr, "Range": "bytes=21-30"},
        )
        self.assertEqual(st, 206)
        self.assertEqual(body, b"0123456789")
        self.assertTrue(hdrs["Content-Range"].startswith("bytes 21-30/"))

        # Suffix range
        st, _, body = self._req(
            "GET",
            "/api/download?path=notes.txt",
            headers={**auth_hdr, "Range": "bytes=-4"},
        )
        self.assertEqual(st, 206)
        self.assertEqual(body, b"6789")

        # Out-of-range returns 416
        st, _, _ = self._req(
            "GET",
            "/api/download?path=notes.txt",
            headers={**auth_hdr, "Range": "bytes=999-1000"},
        )
        self.assertEqual(st, 416)

        # Unicode filename download
        st, hdrs, body = self._req(
            "GET",
            f"/api/download?path={urllib.parse.quote('report café.txt')}",
            headers=auth_hdr,
        )
        self.assertEqual(st, 200)
        self.assertEqual(body, b"Unicode file content")
        self.assertIn("filename*=UTF-8''", hdrs["Content-Disposition"])

        # Folder ZIP download
        st, hdrs, zbytes = self._req("GET", "/api/zip?path=Photos", headers=auth_hdr)
        self.assertEqual(st, 200)
        self.assertEqual(hdrs["Content-Type"], "application/zip")
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["Photos/a.bin", "Photos/b.bin"])
            self.assertEqual(zf.read("Photos/a.bin"), b"A" * 1024)

        # Upload blocked without CSRF
        st, _, _ = self._req(
            "POST",
            "/api/upload?filename=test.txt",
            body=b"payload",
            headers={**auth_hdr, "Content-Length": "7"},
        )
        self.assertEqual(st, 403)

        # Streaming upload + collision auto-rename
        up_hdr = {**auth_hdr, "X-CSRF-Token": csrf, "Content-Length": "11"}
        st, _, d1 = self._req("POST", "/api/upload?filename=notes.txt", body=b"new content", headers=up_hdr)
        self.assertEqual(st, 201)
        saved = json.loads(d1)["name"]
        self.assertEqual(saved, "notes (1).txt")
        self.assertEqual((self.root / "notes (1).txt").read_bytes(), b"new content")

        # Delete blocked when allow_delete=False
        st, _, _ = self._req(
            "POST",
            "/api/delete",
            body=json.dumps({"path": "notes.txt"}).encode(),
            headers={**auth_hdr, "X-CSRF-Token": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(st, 403)

        # Mkdir works
        st, _, d2 = self._req(
            "POST",
            "/api/mkdir",
            body=json.dumps({"path": "", "name": "From iPad"}).encode(),
            headers={**auth_hdr, "X-CSRF-Token": csrf, "Content-Type": "application/json"},
        )
        self.assertEqual(st, 201)
        self.assertTrue((self.root / "From iPad").is_dir())

        # Network guard pause blocks API with 503
        self.state.network_guard = NetworkGuard(allowed_subnets=["10.255.255.0/30"])
        self.state.refresh_network_status()
        st, _, _ = self._req("GET", "/api/files", headers=auth_hdr)
        self.assertEqual(st, 503)


if __name__ == "__main__":
    unittest.main()
