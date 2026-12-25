"""Pure-Python ISO/IEC 18004 QR Code generator (zero external dependencies).

Supports Byte mode (UTF-8), ECC levels M (15%) and L (7%), Versions 1-10
(up to 213 bytes at Level M, 271 bytes at Level L) — plenty for tunnel URLs
with pairing tokens. Renders crisp SVG markup and Unicode terminal blocks.
"""

from __future__ import annotations

from typing import Optional

# Galois Field GF(256) with QR primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    """Compute Reed-Solomon generator polynomial coefficients (highest power first)."""
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        root = _EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, root)
        poly = next_poly
    return poly


def _rs_remainder(data: list[int], ec_count: int) -> list[int]:
    gen = _rs_generator(ec_count)
    buf = list(data) + [0] * ec_count
    for i in range(len(data)):
        factor = buf[i]
        if factor != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data) :]


# ISO/IEC 18004 Table 9 entries: (ec_codewords_per_block, num_blocks) for Versions 1..10
_EC_SPECS: dict[str, dict[int, tuple[int, int]]] = {
    "M": {
        1: (10, 1),
        2: (16, 1),
        3: (26, 1),
        4: (18, 2),
        5: (24, 2),
        6: (16, 4),
        7: (18, 4),
        8: (22, 4),
        9: (22, 5),
        10: (26, 5),
    },
    "L": {
        1: (7, 1),
        2: (10, 1),
        3: (15, 1),
        4: (20, 1),
        5: (26, 1),
        6: (18, 2),
        7: (20, 2),
        8: (24, 2),
        9: (30, 2),
        10: (18, 4),
    },
}

_EC_FORMAT_BITS = {"M": 0b00, "L": 0b01}

_ALIGNMENT_CENTERS: dict[int, list[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

# Precompute function module masks & raw capacity per version.
def _num_raw_data_modules(version: int) -> int:
    size = 17 + 4 * version
    total = size * size
    # Three 7x7 finders + 1-module separators = 3 * 64
    total -= 3 * 64
    # Timing patterns (excluding overlap with separators/finders)
    total -= 2 * (size - 16)
    # Format info (15 + 15 + 1 dark module; timing overlaps already subtracted)
    total -= 31
    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    if centers:
        n = len(centers)
        # Exclude the 3 corners overlapping finders
        align_count = n * n - 3
        total -= align_count * 25
        # Subtract overlaps between timing row/col (6) and non-corner alignment patterns
        if n >= 3:
            total += 2 * (n - 2) * 5
    # Version info for V7+
    if version >= 7:
        total -= 36
    return total


def _data_codeword_capacity(version: int, level: str) -> int:
    ec_per_block, num_blocks = _EC_SPECS[level][version]
    raw_codewords = _num_raw_data_modules(version) // 8
    return raw_codewords - ec_per_block * num_blocks


def _choose_version(payload_len: int, level: str) -> tuple[int, str]:
    candidates = [level]
    if level == "M":
        candidates.append("L")
    for lvl in candidates:
        for ver in range(1, 11):
            count_bits = 8 if ver <= 9 else 16
            header_bits = 4 + count_bits
            cap_bytes = (_data_codeword_capacity(ver, lvl) * 8 - header_bits) // 8
            if payload_len <= cap_bytes:
                return ver, lvl
    raise ValueError(
        f"Data too long for QR code (got {payload_len} bytes; max is 271 bytes at Level L)."
    )


def _format_bits(level: str, mask_id: int) -> int:
    data = (_EC_FORMAT_BITS[level] << 3) | mask_id
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


def _mask_predicate(mask_id: int, row: int, col: int) -> bool:
    if mask_id == 0:
        return (row + col) % 2 == 0
    if mask_id == 1:
        return row % 2 == 0
    if mask_id == 2:
        return col % 3 == 0
    if mask_id == 3:
        return (row + col) % 3 == 0
    if mask_id == 4:
        return (row // 2 + col // 3) % 2 == 0
    if mask_id == 5:
        return ((row * col) % 2) + ((row * col) % 3) == 0
    if mask_id == 6:
        return (((row * col) % 2) + ((row * col) % 3)) % 2 == 0
    if mask_id == 7:
        return (((row + col) % 2) + ((row * col) % 3)) % 2 == 0
    raise ValueError(f"Invalid mask id: {mask_id}")


def _build_data_codewords(payload: bytes, version: int, level: str) -> list[int]:
    data_cap = _data_codeword_capacity(version, level)
    bits: list[int] = []

    def append_bits(value: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((value >> shift) & 1)

    # Byte mode indicator = 0100
    append_bits(0b0100, 4)
    count_bits = 8 if version <= 9 else 16
    append_bits(len(payload), count_bits)
    for byte in payload:
        append_bits(byte, 8)

    total_bits = data_cap * 8
    # Terminator (up to 4 zero bits)
    terminator = min(4, total_bits - len(bits))
    bits.extend([0] * terminator)
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: list[int] = []
    for i in range(0, len(bits), 8):
        val = 0
        for b in bits[i : i + 8]:
            val = (val << 1) | b
        codewords.append(val)

    # Alternating pad bytes 0xEC, 0x11
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < data_cap:
        codewords.append(pad_bytes[pad_idx % 2])
        pad_idx += 1

    return codewords


def _interleave_with_ecc(data_cw: list[int], version: int, level: str) -> list[int]:
    ec_per_block, num_blocks = _EC_SPECS[level][version]
    short_len = len(data_cw) // num_blocks
    num_short = num_blocks - (len(data_cw) % num_blocks)

    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    offset = 0
    for b in range(num_blocks):
        blk_len = short_len if b < num_short else short_len + 1
        block = data_cw[offset : offset + blk_len]
        offset += blk_len
        data_blocks.append(block)
        ecc_blocks.append(_rs_remainder(block, ec_per_block))

    result: list[int] = []
    max_data = max(len(b) for b in data_blocks)
    for i in range(max_data):
        for block in data_blocks:
            if i < len(block):
                result.append(block[i])
    for i in range(ec_per_block):
        for ecc in ecc_blocks:
            result.append(ecc[i])
    return result


def _init_template(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, dark: bool) -> None:
        modules[r][c] = dark
        is_func[r][c] = True

    def draw_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    dark = in_outer and (
                        dr in (0, 6)
                        or dc in (0, 6)
                        or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                    set_func(r, c, dark)

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    for cy in centers:
        for cx in centers:
            if (cy == 6 and cx == 6) or (cy == 6 and cx == centers[-1]) or (cy == centers[-1] and cx == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) in (0, 2)
                    set_func(cy + dr, cx + dc, dark)

    # Reserve format info strips (filled later per mask)
    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
    for i in range(7):
        set_func(size - 1 - i, 8, False)

    # Mandatory dark module
    set_func(4 * version + 9, 8, True)

    # Version info for V7+
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            dark = ((vbits >> i) & 1) == 1
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(b, a, dark)
            set_func(a, b, dark)

    return modules, is_func


def _draw_format_info(modules: list[list[bool]], level: str, mask_id: int) -> None:
    size = len(modules)
    fbits = _format_bits(level, mask_id)

    # Top-left strip
    for i in range(6):
        modules[i][8] = ((fbits >> i) & 1) == 1
    modules[7][8] = ((fbits >> 6) & 1) == 1
    modules[8][8] = ((fbits >> 7) & 1) == 1
    modules[8][7] = ((fbits >> 8) & 1) == 1
    for i in range(9, 15):
        modules[8][14 - i] = ((fbits >> i) & 1) == 1

    # Top-right & bottom-left strips
    for i in range(8):
        modules[8][size - 1 - i] = ((fbits >> i) & 1) == 1
    for i in range(8, 15):
        modules[size - 15 + i][8] = ((fbits >> i) & 1) == 1


def _place_codewords(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    all_cw: list[int],
) -> None:
    size = len(modules)
    bit_stream: list[bool] = []
    for byte in all_cw:
        for shift in range(7, -1, -1):
            bit_stream.append(((byte >> shift) & 1) == 1)

    bit_idx = 0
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
                    if bit_idx < len(bit_stream):
                        modules[r][c] = bit_stream[bit_idx]
                        bit_idx += 1
                    else:
                        modules[r][c] = False
        upward = not upward
        col -= 2


def _penalty_score(modules: list[list[bool]]) -> int:
    size = len(modules)
    score = 0

    def run_penalty(seq: list[bool]) -> int:
        pts = 0
        run = 1
        for i in range(1, len(seq)):
            if seq[i] == seq[i - 1]:
                run += 1
            else:
                if run >= 5:
                    pts += 3 + (run - 5)
                run = 1
        if run >= 5:
            pts += 3 + (run - 5)
        return pts

    # Rule 1: runs of 5+
    for r in range(size):
        score += run_penalty(modules[r])
    for c in range(size):
        score += run_penalty([modules[r][c] for r in range(size)])

    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = modules[r][c]
            if v == modules[r][c + 1] == modules[r + 1][c] == modules[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like 1:1:3:1:1 patterns preceded/followed by 4 light modules
    pat1 = [True, False, True, True, True, False, True, False, False, False, False]
    pat2 = [False, False, False, False, True, False, True, True, True, False, True]
    for r in range(size):
        row = modules[r]
        for c in range(size - 10):
            seg = row[c : c + 11]
            if seg == pat1 or seg == pat2:
                score += 40
    for c in range(size):
        col = [modules[r][c] for r in range(size)]
        for r in range(size - 10):
            seg = col[r : r + 11]
            if seg == pat1 or seg == pat2:
                score += 40

    # Rule 4: dark ratio balance
    dark = sum(1 for r in range(size) for c in range(size) if modules[r][c])
    pct = (dark * 100) / (size * size)
    k = abs(int(pct) - 50) // 5
    score += k * 10
    return score


def encode_qr(text: str, error_level: str = "M") -> tuple[list[list[bool]], int, str]:
    """Encode UTF-8 text into a QR module matrix. Returns (matrix, version, used_level)."""
    payload = text.encode("utf-8")
    level = error_level.upper()
    if level not in ("M", "L"):
        raise ValueError("error_level must be 'M' or 'L'")
    version, used_level = _choose_version(len(payload), level)
    data_cw = _build_data_codewords(payload, version, used_level)
    all_cw = _interleave_with_ecc(data_cw, version, used_level)

    base_modules, is_func = _init_template(version)
    _place_codewords(base_modules, is_func, all_cw)

    size = len(base_modules)
    best_score: Optional[int] = None
    best_matrix: Optional[list[list[bool]]] = None

    for mask_id in range(8):
        cand = [list(row) for row in base_modules]
        for r in range(size):
            for c in range(size):
                if not is_func[r][c] and _mask_predicate(mask_id, r, c):
                    cand[r][c] = not cand[r][c]
        _draw_format_info(cand, used_level, mask_id)
        sc = _penalty_score(cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_matrix = cand

    assert best_matrix is not None
    return best_matrix, version, used_level


def qr_to_svg(
    text: str,
    border: int = 4,
    dark_color: str = "#111827",
    light_color: str = "#FFFFFF",
    error_level: str = "M",
) -> str:
    """Render a scannable standalone SVG QR code with quiet zone."""
    matrix, _ver, _lvl = encode_qr(text, error_level=error_level)
    size = len(matrix)
    full = size + border * 2
    rects: list[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < size:
            if row[c]:
                start = c
                while c < size and row[c]:
                    c += 1
                width = c - start
                rects.append(f"M{start + border},{r + border}h{width}v1h-{width}z")
            else:
                c += 1
    path_d = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {full} {full}" '
        f'width="100%" height="100%" shape-rendering="crispEdges" role="img" '
        f'aria-label="QR code to open MacDrop on iPad">'
        f'<rect width="{full}" height="{full}" fill="{light_color}" rx="0"/>'
        f'<path d="{path_d}" fill="{dark_color}"/>'
        f"</svg>"
    )


def qr_to_terminal(text: str, border: int = 2, error_level: str = "M") -> str:
    """Render a compact scannable QR code using Unicode half-blocks."""
    matrix, _ver, _lvl = encode_qr(text, error_level=error_level)
    size = len(matrix)
    padded: list[list[bool]] = []
    blank_row = [False] * (size + border * 2)
    for _ in range(border):
        padded.append(blank_row)
    for row in matrix:
        padded.append([False] * border + row + [False] * border)
    for _ in range(border):
        padded.append(blank_row)
    if len(padded) % 2 == 1:
        padded.append(blank_row)

    lines: list[str] = []
    for r in range(0, len(padded), 2):
        top = padded[r]
        bot = padded[r + 1]
        chars: list[str] = []
        for t, b in zip(top, bot):
            # In dark terminals, white (quiet zone / light module) should be bright blocks.
            if not t and not b:
                chars.append("█")
            elif not t and b:
                chars.append("▀")
            elif t and not b:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)
