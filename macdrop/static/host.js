/* MacDrop local-only Mac mini Host Pairing Console */
(() => {
  "use strict";

  const THEME_KEY = "macdrop_theme";
  let lastData = null;
  let lastQrMarkup = "";
  let stopped = false;

  function applyTheme() {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === "light" || saved === "dark") {
      document.documentElement.setAttribute("data-theme", saved);
    }
  }

  function toggleTheme() {
    const root = document.documentElement;
    const cur = root.getAttribute("data-theme");
    const next = cur === "dark" ? "light" : (cur === "light" ? "dark" : (window.matchMedia("(prefers-color-scheme: dark)").matches ? "light" : "dark"));
    root.setAttribute("data-theme", next);
    localStorage.setItem(THEME_KEY, next);
  }

  function toast(msg, kind = "") {
    const stack = document.getElementById("toast-stack");
    const el = document.createElement("div");
    el.className = "toast" + (kind ? ` ${kind}` : "");
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 220ms ease";
      setTimeout(() => el.remove(), 240);
    }, 2600);
  }

  async function copyText(val, label) {
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      toast(`${label} copied`, "ok");
    } catch {
      toast(`Could not copy ${label.toLowerCase()}`, "error");
    }
  }

  function formatTime(unixSec) {
    const d = new Date(unixSec * 1000);
    return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
  }

  function renderSvgSafely(container, svgMarkup) {
    if (!svgMarkup || svgMarkup === lastQrMarkup) return;
    lastQrMarkup = svgMarkup;
    container.textContent = "";
    const parser = new DOMParser();
    const doc = parser.parseFromString(svgMarkup, "image/svg+xml");
    const svg = doc.documentElement;
    if (svg && svg.nodeName.toLowerCase() === "svg") {
      container.appendChild(document.importNode(svg, true));
    }
  }

  function renderStatus(data) {
    lastData = data;
    const chip = document.getElementById("host-status-chip");
    const chipText = document.getElementById("host-status-text");
    const tunnel = data.tunnel || {};
    const net = data.network || {};
    const snap = net.snapshot || {};

    const subtitle = document.getElementById("host-subtitle");
    chip.classList.remove("warn", "danger");
    if (!net.allowed && net.guard_enabled) {
      chip.classList.add("danger");
      chipText.textContent = "Network paused";
      if (subtitle) subtitle.textContent = "Transfers are paused until this Mac mini reconnects to your allowed network.";
    } else if (tunnel.status === "online") {
      chipText.textContent = "Online across networks";
      if (subtitle) subtitle.textContent = "Point your iPad camera at this code to open the Mac mini folder from any Wi-Fi or cellular network.";
    } else if (tunnel.status === "local-only") {
      chip.classList.add("warn");
      chipText.textContent = "Local Wi-Fi only";
      if (subtitle) subtitle.textContent = "Local Wi-Fi mode active — connect your iPad to the same Wi-Fi, or restart without --mode lan for remote access.";
    } else if (tunnel.status === "error") {
      chip.classList.add("danger");
      chipText.textContent = "Tunnel error";
      if (subtitle) subtitle.textContent = "Could not open the remote tunnel yet. See details below or use the local link.";
    } else {
      chip.classList.add("warn");
      chipText.textContent = "Connecting…";
      if (subtitle) subtitle.textContent = "Setting up your encrypted cross-network link…";
    }

    document.getElementById("host-url").textContent = data.base_url || "Waiting for tunnel…";

    const pinBox = document.getElementById("pin-box");
    if (data.require_auth && data.pin) {
      pinBox.classList.remove("hidden");
      document.getElementById("host-pin").textContent = data.pin;
    } else {
      pinBox.classList.add("hidden");
    }

    if (data.qr_svg) {
      renderSvgSafely(document.getElementById("qr-stage"), data.qr_svg);
    }

    const warnBox = document.getElementById("host-warning");
    const warnings = [];
    if (tunnel.warning) warnings.push(tunnel.warning);
    if (tunnel.status === "error" && tunnel.detail) warnings.push(tunnel.detail);
    if (net.guard_enabled && !net.allowed) warnings.push(`Network guard paused transfers: ${net.reason}`);
    if (warnings.length) {
      warnBox.textContent = warnings.join(" ");
      warnBox.classList.remove("hidden");
    } else {
      warnBox.classList.add("hidden");
    }

    document.getElementById("info-dir").textContent = data.shared_dir || "—";
    const sum = data.summary || { files: 0, total_human: "0 B" };
    document.getElementById("info-summary").textContent = `${sum.files} files (${sum.total_human})`;
    document.getElementById("info-tunnel").textContent = `${(tunnel.active_mode || "lan").toUpperCase()} · ${tunnel.detail || tunnel.status}`;

    if (net.guard_enabled) {
      const rules = [];
      if (data.allowed_ssids && data.allowed_ssids.length) rules.push(`Wi-Fi: ${data.allowed_ssids.join(", ")}`);
      if (data.allowed_subnets && data.allowed_subnets.length) rules.push(`Subnet: ${data.allowed_subnets.join(", ")}`);
      if (data.allowed_gateways && data.allowed_gateways.length) rules.push(`Router: ${data.allowed_gateways.join(", ")}`);
      document.getElementById("info-guard").textContent = `${net.allowed ? "Matched" : "Blocked"} (${rules.join(" | ")})`;
    } else {
      document.getElementById("info-guard").textContent = "Any network allowed";
    }

    const netParts = [];
    if (snap.ssid) netParts.push(snap.ssid);
    if (snap.ip_address) netParts.push(snap.ip_address);
    if (snap.interface) netParts.push(`(${snap.interface})`);
    document.getElementById("info-net").textContent = netParts.join(" · ") || "Unknown";

    document.getElementById("info-sessions").textContent = String(data.active_sessions || 0);
    document.getElementById("info-mode").textContent = data.read_only
      ? "Read-only (Mac → iPad)"
      : data.allow_delete
        ? "Two-way + delete enabled"
        : "Two-way (Download & Upload)";

    const list = document.getElementById("activity-list");
    const items = data.activity || [];
    list.textContent = "";
    if (!items.length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.style.fontSize = "13.5px";
      p.style.margin = "4px 0";
      p.textContent = "No transfers yet. Downloads and uploads will appear here live.";
      list.appendChild(p);
      return;
    }

    for (const ev of items.slice(0, 20)) {
      const row = document.createElement("div");
      row.className = "activity-item";
      const left = document.createElement("div");
      left.style.minWidth = "0";
      left.style.overflow = "hidden";
      left.style.textOverflow = "ellipsis";
      left.style.whiteSpace = "nowrap";

      const badge = document.createElement("span");
      badge.className = `activity-badge ${ev.action}`;
      badge.textContent = ev.action;

      const label = document.createElement("span");
      label.textContent = ev.target;
      left.append(badge, label);

      const right = document.createElement("span");
      right.className = "muted tabular";
      right.style.whiteSpace = "nowrap";
      right.textContent = ev.size_human ? `${ev.size_human} · ${formatTime(ev.timestamp)}` : formatTime(ev.timestamp);

      row.append(left, right);
      list.appendChild(row);
    }
  }

  async function refresh() {
    if (stopped) return;
    try {
      const res = await fetch("/api/host/status", { cache: "no-store" });
      if (!res.ok) return;
      renderStatus(await res.json());
    } catch {
      const chip = document.getElementById("host-status-chip");
      chip.classList.add("danger");
      document.getElementById("host-status-text").textContent = "Server offline";
    }
  }

  applyTheme();
  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("btn-host-theme").addEventListener("click", toggleTheme);
    document.getElementById("btn-copy-url").addEventListener("click", () => copyText(lastData?.base_url, "Remote link"));
    document.getElementById("btn-copy-pin").addEventListener("click", () => copyText(lastData?.pin, "Passcode"));
    document.getElementById("btn-copy-pair").addEventListener("click", () => copyText(lastData?.pair_url, "Instant login link"));

    document.getElementById("btn-regen").addEventListener("click", async () => {
      if (!confirm("Generate a new passcode and QR code? Connected iPads will need to reconnect.")) return;
      try {
        const res = await fetch("/api/host/regenerate", {
          method: "POST",
          headers: { "X-MacDrop-Local": "1" },
        });
        if (res.ok) {
          lastQrMarkup = "";
          renderStatus(await res.json());
          toast("Passcode and QR rotated", "ok");
        }
      } catch {
        toast("Could not rotate passcode", "error");
      }
    });

    document.getElementById("btn-stop").addEventListener("click", async () => {
      if (!confirm("Stop the MacDrop server now?")) return;
      stopped = true;
      try {
        await fetch("/api/host/stop", {
          method: "POST",
          headers: { "X-MacDrop-Local": "1" },
        });
        document.getElementById("host-status-chip").classList.add("danger");
        document.getElementById("host-status-text").textContent = "Stopped";
        toast("MacDrop stopped cleanly");
      } catch {
        toast("Server stopped");
      }
    });

    refresh();
    setInterval(refresh, 3000);
  });
})();
