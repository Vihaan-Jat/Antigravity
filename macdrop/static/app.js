/* MacDrop client — iPad, iPhone, and desktop file browser + login */
(() => {
  "use strict";

  const THEME_KEY = "macdrop_theme";
  const VIEW_KEY = "macdrop_view";

  function applyStoredTheme() {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === "light" || saved === "dark") {
      document.documentElement.setAttribute("data-theme", saved);
    }
  }

  function toggleTheme() {
    const root = document.documentElement;
    const current = root.getAttribute("data-theme");
    let next;
    if (current === "dark") {
      next = "light";
    } else if (current === "light") {
      next = "dark";
    } else {
      const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
      next = prefersDark ? "light" : "dark";
    }
    root.setAttribute("data-theme", next);
    localStorage.setItem(THEME_KEY, next);
  }

  function showToast(message, kind = "") {
    const stack = document.getElementById("toast-stack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = "toast" + (kind ? ` ${kind}` : "");
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 220ms ease";
      setTimeout(() => el.remove(), 240);
    }, 3200);
  }

  function formatDate(unixSec) {
    if (!unixSec) return "—";
    const d = new Date(unixSec * 1000);
    const now = new Date();
    const sameDay =
      d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    if (sameDay) {
      return "Today " + d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    }
    return d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  }

  function formatSpeed(bytesPerSec) {
    if (!bytesPerSec || !Number.isFinite(bytesPerSec)) return "";
    if (bytesPerSec < 1024 * 1024) return `${(bytesPerSec / 1024).toFixed(0)} KB/s`;
    return `${(bytesPerSec / (1024 * 1024)).toFixed(1)} MB/s`;
  }

  function svgEl(tag, attrs = {}) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) {
      el.setAttribute(k, String(v));
    }
    return el;
  }

  function makeIcon(kind) {
    const svg = svgEl("svg", {
      viewBox: "0 0 24 24",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": "1.9",
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
    });

    const addPath = (d) => svg.appendChild(svgEl("path", { d }));
    switch (kind) {
      case "folder":
        addPath("M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z");
        break;
      case "image":
        svg.appendChild(svgEl("rect", { x: 3, y: 3, width: 18, height: 18, rx: 2 }));
        svg.appendChild(svgEl("circle", { cx: 8.5, cy: 8.5, r: 1.5 }));
        addPath("M21 15l-5-5L5 21");
        break;
      case "video":
        svg.appendChild(svgEl("rect", { x: 2, y: 6, width: 14, height: 12, rx: 2 }));
        addPath("M22 8l-6 4 6 4V8z");
        break;
      case "audio":
        addPath("M9 18V5l12-2v13");
        svg.appendChild(svgEl("circle", { cx: 6, cy: 18, r: 3 }));
        svg.appendChild(svgEl("circle", { cx: 18, cy: 16, r: 3 }));
        break;
      case "pdf":
      case "document":
        addPath("M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z");
        addPath("M14 2v6h6");
        addPath("M8 13h8M8 17h6");
        break;
      case "archive":
        addPath("M21 8v13H3V8");
        addPath("M1 3h22v5H1z");
        addPath("M10 12h4");
        break;
      case "code":
        addPath("M16 18l6-6-6-6");
        addPath("M8 6l-6 6 6 6");
        break;
      default:
        addPath("M13 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z");
        addPath("M13 2v7h7");
    }
    return svg;
  }

  function makeActionSvg(name) {
    const svg = svgEl("svg", {
      viewBox: "0 0 24 24",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": "2",
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
    });
    if (name === "download") {
      svg.appendChild(svgEl("path", { d: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" }));
      svg.appendChild(svgEl("polyline", { points: "7 10 12 15 17 10" }));
      svg.appendChild(svgEl("line", { x1: 12, y1: 15, x2: 12, y2: 3 }));
    } else if (name === "eye") {
      svg.appendChild(svgEl("path", { d: "M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" }));
      svg.appendChild(svgEl("circle", { cx: 12, cy: 12, r: 3 }));
    } else if (name === "trash") {
      svg.appendChild(svgEl("polyline", { points: "3 6 5 6 21 6" }));
      svg.appendChild(svgEl("path", { d: "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6m5 0V4a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v2" }));
    }
    return svg;
  }

  // ---------------- Login Page ----------------

  function initLoginPage() {
    const form = document.getElementById("login-form");
    const input = document.getElementById("pin-field");
    const btn = document.getElementById("login-btn");
    const errBox = document.getElementById("auth-error");

    const params = new URLSearchParams(window.location.search);
    if (params.get("error") === "invalid_link") {
      errBox.textContent = "That pairing link has expired or changed. Enter the current passcode from your Mac mini.";
      errBox.classList.remove("hidden");
    }

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      errBox.classList.add("hidden");
      const pin = input.value.trim();
      if (!pin) return;
      btn.disabled = true;
      btn.textContent = "Unlocking…";
      try {
        const res = await fetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pin }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          errBox.textContent = data.error || "Incorrect passcode.";
          errBox.classList.remove("hidden");
          input.select();
          return;
        }
        window.location.replace("/");
      } catch {
        errBox.textContent = "Could not reach Mac mini. Check your connection.";
        errBox.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = "Unlock Files";
      }
    });
  }

  // ---------------- Browser App ----------------

  async function initBrowserPage() {
    const state = {
      meta: null,
      path: "",
      search: "",
      sort: "name",
      order: "asc",
      view: localStorage.getItem(VIEW_KEY) || "list",
      entries: [],
      selected: new Set(),
      previewIndex: -1,
      previewable: [],
      dragDepth: 0,
    };

    const dom = {
      brandHome: document.getElementById("brand-home"),
      connChip: document.getElementById("conn-chip"),
      connChipText: document.getElementById("conn-chip-text"),
      btnRefresh: document.getElementById("btn-refresh"),
      btnTheme: document.getElementById("btn-theme"),
      btnLogout: document.getElementById("btn-logout"),
      breadcrumbs: document.getElementById("breadcrumbs"),
      btnZipFolder: document.getElementById("btn-zip-folder"),
      btnNewFolder: document.getElementById("btn-new-folder"),
      btnUpload: document.getElementById("btn-upload"),
      filePicker: document.getElementById("file-picker"),
      searchInput: document.getElementById("search-input"),
      searchClear: document.getElementById("search-clear"),
      sortSelect: document.getElementById("sort-select"),
      viewList: document.getElementById("view-list"),
      viewGrid: document.getElementById("view-grid"),
      folderHeading: document.getElementById("folder-heading"),
      summaryStats: document.getElementById("summary-stats"),
      listContainer: document.getElementById("list-container"),
      selectAll: document.getElementById("select-all"),
      fileRows: document.getElementById("file-rows"),
      gridContainer: document.getElementById("grid-container"),
      emptyState: document.getElementById("empty-state"),
      emptyTitle: document.getElementById("empty-title"),
      emptyDesc: document.getElementById("empty-desc"),
      dropOverlay: document.getElementById("drop-overlay"),
      selectionBar: document.getElementById("selection-bar"),
      selectionCount: document.getElementById("selection-count"),
      btnDownloadSelected: document.getElementById("btn-download-selected"),
      btnClearSelection: document.getElementById("btn-clear-selection"),
      uploadTray: document.getElementById("upload-tray"),
      uploadTrayTitle: document.getElementById("upload-tray-title"),
      uploadItems: document.getElementById("upload-items"),
      btnCloseTray: document.getElementById("btn-close-tray"),
      previewModal: document.getElementById("preview-modal"),
      previewTitle: document.getElementById("preview-title"),
      previewBody: document.getElementById("preview-body"),
      previewDownload: document.getElementById("preview-download"),
      previewMeta: document.getElementById("preview-meta"),
      previewClose: document.getElementById("preview-close"),
      previewPrev: document.getElementById("preview-prev"),
      previewNext: document.getElementById("preview-next"),
      mkdirModal: document.getElementById("mkdir-modal"),
      mkdirForm: document.getElementById("mkdir-form"),
      mkdirInput: document.getElementById("mkdir-input"),
      mkdirClose: document.getElementById("mkdir-close"),
      mkdirCancel: document.getElementById("mkdir-cancel"),
    };

    function downloadUrl(path, inline = false) {
      const qs = new URLSearchParams({ path });
      if (inline) qs.set("inline", "1");
      return `/api/download?${qs.toString()}`;
    }

    function zipFolderUrl(path) {
      const qs = new URLSearchParams({ path });
      return `/api/zip?${qs.toString()}`;
    }

    async function apiFetch(url, options = {}) {
      const res = await fetch(url, options);
      if (res.status === 401) {
        window.location.replace("/login");
        throw new Error("Session expired");
      }
      return res;
    }

    function updateViewToggle() {
      dom.viewList.classList.toggle("active", state.view === "list");
      dom.viewGrid.classList.toggle("active", state.view === "grid");
      localStorage.setItem(VIEW_KEY, state.view);
    }

    function updateSelectionBar() {
      const count = state.selected.size;
      if (count > 0) {
        dom.selectionCount.textContent = `${count} selected`;
        dom.selectionBar.classList.remove("hidden");
      } else {
        dom.selectionBar.classList.add("hidden");
      }
      if (dom.selectAll) {
        dom.selectAll.checked = state.entries.length > 0 && count === state.entries.length;
        dom.selectAll.indeterminate = count > 0 && count < state.entries.length;
      }
    }

    function renderBreadcrumbs(crumbs) {
      dom.breadcrumbs.textContent = "";
      crumbs.forEach((crumb, idx) => {
        if (idx > 0) {
          const sep = document.createElement("span");
          sep.className = "crumb-sep";
          sep.textContent = "›";
          dom.breadcrumbs.appendChild(sep);
        }
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "crumb-btn" + (idx === crumbs.length - 1 ? " current" : "");
        btn.textContent = crumb.name;
        btn.addEventListener("click", () => {
          dom.searchInput.value = "";
          state.search = "";
          dom.searchClear.classList.add("hidden");
          loadFolder(crumb.path);
        });
        dom.breadcrumbs.appendChild(btn);
      });
    }

    function handleItemOpen(entry) {
      if (entry.is_dir) {
        dom.searchInput.value = "";
        state.search = "";
        dom.searchClear.classList.add("hidden");
        loadFolder(entry.path);
        return;
      }
      if (entry.can_preview) {
        const idx = state.previewable.findIndex((e) => e.path === entry.path);
        openPreview(idx >= 0 ? idx : 0);
      } else {
        triggerDownload(entry.path);
      }
    }

    function triggerDownload(path) {
      const a = document.createElement("a");
      a.href = downloadUrl(path, false);
      a.rel = "noopener";
      document.body.appendChild(a);
      a.click();
      a.remove();
    }

    async function deleteEntry(entry) {
      if (!confirm(`Delete "${entry.name}" from the Mac mini? This cannot be undone.`)) return;
      try {
        const res = await apiFetch("/api/delete", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": state.meta.csrf_token,
          },
          body: JSON.stringify({ path: entry.path }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(data.error || "Could not delete item.", "error");
          return;
        }
        showToast(`Deleted ${entry.name}`, "ok");
        state.selected.delete(entry.path);
        loadFolder(state.path);
      } catch (err) {
        showToast(err.message || "Delete failed.", "error");
      }
    }

    function renderEntries() {
      state.previewable = state.entries.filter((e) => !e.is_dir && e.can_preview);
      const hasItems = state.entries.length > 0;
      dom.emptyState.classList.toggle("hidden", hasItems);
      dom.listContainer.classList.toggle("hidden", !hasItems || state.view !== "list");
      dom.gridContainer.classList.toggle("hidden", !hasItems || state.view !== "grid");

      if (!hasItems) {
        if (state.search) {
          dom.emptyTitle.textContent = "No matching files";
          dom.emptyDesc.textContent = `Nothing matched "${state.search}". Try a shorter keyword.`;
        } else {
          dom.emptyTitle.textContent = "This folder is empty";
          dom.emptyDesc.textContent = state.meta && state.meta.read_only
            ? "Add files to the shared folder on your Mac mini to see them here."
            : "Add files on your Mac mini, or tap Send to Mac to upload from your iPad.";
        }
        updateSelectionBar();
        return;
      }

      if (state.view === "list") {
        dom.fileRows.textContent = "";
        for (const entry of state.entries) {
          const row = document.createElement("div");
          row.className = "file-row" + (state.selected.has(entry.path) ? " selected" : "");

          const checkCell = document.createElement("div");
          checkCell.className = "check-cell";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.className = "checkbox";
          cb.checked = state.selected.has(entry.path);
          cb.setAttribute("aria-label", `Select ${entry.name}`);
          cb.addEventListener("change", () => {
            if (cb.checked) state.selected.add(entry.path);
            else state.selected.delete(entry.path);
            row.classList.toggle("selected", cb.checked);
            updateSelectionBar();
          });
          checkCell.appendChild(cb);

          const mainBtn = document.createElement("button");
          mainBtn.type = "button";
          mainBtn.className = "file-main";
          mainBtn.addEventListener("click", () => handleItemOpen(entry));

          const iconBox = document.createElement("div");
          iconBox.className = `file-icon kind-${entry.kind}`;
          iconBox.appendChild(makeIcon(entry.kind));

          const textWrap = document.createElement("div");
          textWrap.className = "file-text";
          const nameEl = document.createElement("span");
          nameEl.className = "file-name";
          nameEl.textContent = entry.name;
          const subEl = document.createElement("span");
          subEl.className = "file-sub tabular";
          subEl.textContent = entry.is_dir
            ? `Folder · ${formatDate(entry.mtime)}`
            : `${entry.size_human} · ${formatDate(entry.mtime)}`;
          textWrap.append(nameEl, subEl);
          mainBtn.append(iconBox, textWrap);

          const sizeCell = document.createElement("div");
          sizeCell.className = "file-meta col-size tabular";
          sizeCell.textContent = entry.is_dir ? "Folder" : entry.size_human;

          const dateCell = document.createElement("div");
          dateCell.className = "file-meta col-date tabular";
          dateCell.textContent = formatDate(entry.mtime);

          const actionsCell = document.createElement("div");
          actionsCell.className = "file-actions";

          if (!entry.is_dir && entry.can_preview) {
            const pBtn = document.createElement("button");
            pBtn.type = "button";
            pBtn.className = "btn btn-ghost btn-sm btn-icon";
            pBtn.title = "Preview";
            pBtn.setAttribute("aria-label", `Preview ${entry.name}`);
            pBtn.appendChild(makeActionSvg("eye"));
            pBtn.addEventListener("click", () => handleItemOpen(entry));
            actionsCell.appendChild(pBtn);
          }

          const dlLink = document.createElement("a");
          dlLink.className = "btn btn-ghost btn-sm btn-icon";
          dlLink.href = entry.is_dir ? zipFolderUrl(entry.path) : downloadUrl(entry.path, false);
          dlLink.title = entry.is_dir ? "Download folder as ZIP" : "Download file";
          dlLink.setAttribute("aria-label", `Download ${entry.name}`);
          dlLink.appendChild(makeActionSvg("download"));
          actionsCell.appendChild(dlLink);

          if (state.meta && state.meta.allow_delete && !state.meta.read_only) {
            const delBtn = document.createElement("button");
            delBtn.type = "button";
            delBtn.className = "btn btn-ghost btn-sm btn-icon";
            delBtn.style.color = "var(--danger)";
            delBtn.title = "Delete";
            delBtn.setAttribute("aria-label", `Delete ${entry.name}`);
            delBtn.appendChild(makeActionSvg("trash"));
            delBtn.addEventListener("click", () => deleteEntry(entry));
            actionsCell.appendChild(delBtn);
          }

          row.append(checkCell, mainBtn, sizeCell, dateCell, actionsCell);
          dom.fileRows.appendChild(row);
        }
      } else {
        dom.gridContainer.textContent = "";
        for (const entry of state.entries) {
          const card = document.createElement("article");
          card.className = "grid-card" + (state.selected.has(entry.path) ? " selected" : "");

          const checkWrap = document.createElement("div");
          checkWrap.className = "grid-check";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.className = "checkbox";
          cb.checked = state.selected.has(entry.path);
          cb.setAttribute("aria-label", `Select ${entry.name}`);
          cb.addEventListener("change", () => {
            if (cb.checked) state.selected.add(entry.path);
            else state.selected.delete(entry.path);
            card.classList.toggle("selected", cb.checked);
            updateSelectionBar();
          });
          checkWrap.appendChild(cb);

          const thumb = document.createElement("div");
          thumb.className = "grid-thumb";
          thumb.addEventListener("click", () => handleItemOpen(entry));

          if (entry.kind === "image" && entry.preview_mode === "inline") {
            const img = document.createElement("img");
            img.src = downloadUrl(entry.path, true);
            img.alt = "";
            img.loading = "lazy";
            img.addEventListener("error", () => {
              img.remove();
              const iconBox = document.createElement("div");
              iconBox.className = `file-icon kind-${entry.kind}`;
              iconBox.appendChild(makeIcon(entry.kind));
              thumb.insertBefore(iconBox, checkWrap);
            }, { once: true });
            thumb.appendChild(img);
          } else {
            const iconBox = document.createElement("div");
            iconBox.className = `file-icon kind-${entry.kind}`;
            iconBox.appendChild(makeIcon(entry.kind));
            thumb.appendChild(iconBox);
          }
          thumb.appendChild(checkWrap);

          const body = document.createElement("div");
          body.className = "grid-body";
          const nameEl = document.createElement("div");
          nameEl.className = "grid-name";
          nameEl.textContent = entry.name;
          nameEl.title = entry.name;
          nameEl.addEventListener("click", () => handleItemOpen(entry));

          const foot = document.createElement("div");
          foot.className = "grid-foot tabular";
          const sizeSpan = document.createElement("span");
          sizeSpan.textContent = entry.is_dir ? "Folder" : entry.size_human;

          const dlLink = document.createElement("a");
          dlLink.className = "btn btn-ghost btn-sm btn-icon";
          dlLink.href = entry.is_dir ? zipFolderUrl(entry.path) : downloadUrl(entry.path, false);
          dlLink.title = entry.is_dir ? "Download ZIP" : "Download";
          dlLink.setAttribute("aria-label", `Download ${entry.name}`);
          dlLink.appendChild(makeActionSvg("download"));

          foot.append(sizeSpan, dlLink);
          body.append(nameEl, foot);
          card.append(thumb, body);
          dom.gridContainer.appendChild(card);
        }
      }

      updateSelectionBar();
    }

    async function loadFolder(path = state.path) {
      state.path = path;
      const qs = new URLSearchParams({
        path,
        sort: state.sort,
        order: state.order,
      });
      if (state.search) qs.set("q", state.search);

      try {
        const res = await apiFetch(`/api/files?${qs.toString()}`);
        const data = await res.json();
        if (!res.ok) {
          showToast(data.error || "Could not load folder.", "error");
          return;
        }
        state.entries = data.entries || [];
        // Drop selections outside current view when navigating
        const validPaths = new Set(state.entries.map((e) => e.path));
        for (const p of Array.from(state.selected)) {
          if (!validPaths.has(p)) state.selected.delete(p);
        }
        renderBreadcrumbs(data.breadcrumbs || []);
        const currentName =
          data.searching
            ? `Search results for "${state.search}"`
            : (data.breadcrumbs && data.breadcrumbs.length ? data.breadcrumbs[data.breadcrumbs.length - 1].name : "Shared Files");
        dom.folderHeading.textContent = currentName;
        const st = data.stats || { count: 0, total_human: "0 B" };
        dom.summaryStats.textContent = `${st.count} ${st.count === 1 ? "item" : "items"} · ${st.total_human}`;
        dom.btnZipFolder.disabled = st.files === 0 && st.folders === 0;
        renderEntries();
      } catch (err) {
        if (err.message !== "Session expired") {
          showToast("Connection interrupted. Tap refresh to retry.", "error");
        }
      }
    }

    async function openPreview(idx) {
      if (idx < 0 || idx >= state.previewable.length) return;
      state.previewIndex = idx;
      const entry = state.previewable[idx];
      dom.previewTitle.textContent = entry.name;
      dom.previewMeta.textContent = `${entry.size_human} · ${formatDate(entry.mtime)} (${idx + 1}/${state.previewable.length})`;
      dom.previewDownload.href = downloadUrl(entry.path, false);
      dom.previewPrev.disabled = idx <= 0;
      dom.previewNext.disabled = idx >= state.previewable.length - 1;
      dom.previewBody.textContent = "";
      dom.previewBody.classList.toggle("text-align-left", entry.preview_mode === "text");
      dom.previewModal.classList.remove("hidden");

      if (entry.preview_mode === "text") {
        const loading = document.createElement("p");
        loading.className = "muted";
        loading.textContent = "Loading preview…";
        dom.previewBody.appendChild(loading);
        try {
          const res = await apiFetch(`/api/text?path=${encodeURIComponent(entry.path)}`);
          const data = await res.json();
          dom.previewBody.textContent = "";
          if (!res.ok) {
            loading.textContent = data.error || "Preview unavailable.";
            dom.previewBody.appendChild(loading);
            return;
          }
          const pre = document.createElement("pre");
          pre.className = "preview-code";
          pre.textContent = data.text;
          dom.previewBody.appendChild(pre);
          if (data.truncated) {
            const note = document.createElement("p");
            note.className = "muted";
            note.style.fontSize = "12.5px";
            note.style.margin = "8px 0 0";
            note.textContent = "Showing the first 512 KB. Tap Save to iPad for the full file.";
            dom.previewBody.appendChild(note);
          }
        } catch {
          dom.previewBody.textContent = "Could not load preview.";
        }
        return;
      }

      const inlineUrl = downloadUrl(entry.path, true);
      if (entry.kind === "image") {
        const img = document.createElement("img");
        img.className = "preview-image";
        img.src = inlineUrl;
        img.alt = entry.name;
        dom.previewBody.appendChild(img);
      } else if (entry.kind === "video") {
        const video = document.createElement("video");
        video.className = "preview-media";
        video.src = inlineUrl;
        video.controls = true;
        video.playsInline = true;
        video.preload = "metadata";
        dom.previewBody.appendChild(video);
      } else if (entry.kind === "audio") {
        const audio = document.createElement("audio");
        audio.src = inlineUrl;
        audio.controls = true;
        audio.style.width = "min(520px, 100%)";
        dom.previewBody.appendChild(audio);
      } else if (entry.kind === "pdf") {
        const iframe = document.createElement("iframe");
        iframe.className = "preview-pdf";
        iframe.src = inlineUrl;
        iframe.title = entry.name;
        dom.previewBody.appendChild(iframe);
      }
    }

    function closePreview() {
      dom.previewModal.classList.add("hidden");
      dom.previewBody.textContent = "";
      state.previewIndex = -1;
    }

    async function downloadSelectedZip() {
      const paths = Array.from(state.selected);
      if (!paths.length) return;
      dom.btnDownloadSelected.disabled = true;
      dom.btnDownloadSelected.textContent = "Preparing ZIP…";
      try {
        const res = await apiFetch("/api/zip", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": state.meta.csrf_token,
          },
          body: JSON.stringify({ paths }),
        });
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          showToast(data.error || "Could not create ZIP.", "error");
          return;
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = paths.length === 1 ? `${paths[0].split("/").pop()}.zip` : "MacDrop-Files.zip";
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
        showToast(`Downloaded ${paths.length} items as ZIP`, "ok");
      } catch (err) {
        if (err.message !== "Session expired") showToast("ZIP download failed.", "error");
      } finally {
        dom.btnDownloadSelected.disabled = false;
        dom.btnDownloadSelected.textContent = "Download ZIP";
      }
    }

    function uploadFiles(fileList) {
      if (!state.meta || state.meta.read_only) {
        showToast("Uploads are disabled in read-only mode.", "error");
        return;
      }
      const files = Array.from(fileList || []);
      if (!files.length) return;

      dom.uploadTray.classList.remove("hidden");
      let completed = 0;
      let failed = 0;
      dom.uploadTrayTitle.textContent = `Sending ${files.length} ${files.length === 1 ? "file" : "files"} to Mac…`;

      const runOne = (file) =>
        new Promise((resolve) => {
          const item = document.createElement("div");
          item.className = "upload-item";
          const top = document.createElement("div");
          top.className = "upload-row";
          const nameEl = document.createElement("span");
          nameEl.className = "upload-name";
          nameEl.textContent = file.name;
          const pctEl = document.createElement("span");
          pctEl.className = "muted tabular";
          pctEl.textContent = "0%";
          top.append(nameEl, pctEl);

          const track = document.createElement("div");
          track.className = "progress-track";
          const fill = document.createElement("div");
          fill.className = "progress-fill";
          track.appendChild(fill);
          item.append(top, track);
          dom.uploadItems.prepend(item);

          const started = performance.now();
          const xhr = new XMLHttpRequest();
          const qs = new URLSearchParams({
            path: state.path,
            filename: file.name,
          });
          xhr.open("POST", `/api/upload?${qs.toString()}`);
          xhr.setRequestHeader("X-CSRF-Token", state.meta.csrf_token);
          xhr.setRequestHeader("X-Filename", encodeURIComponent(file.name));

          xhr.upload.onprogress = (ev) => {
            if (!ev.lengthComputable) return;
            const pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
            fill.style.width = `${pct}%`;
            const elapsed = (performance.now() - started) / 1000;
            const speed = elapsed > 0.2 ? formatSpeed(ev.loaded / elapsed) : "";
            pctEl.textContent = speed ? `${pct}% · ${speed}` : `${pct}%`;
          };

          xhr.onload = () => {
            if (xhr.status === 201) {
              completed += 1;
              fill.style.width = "100%";
              fill.classList.add("done");
              pctEl.textContent = "Saved";
            } else {
              failed += 1;
              fill.classList.add("error");
              let msg = "Failed";
              try {
                msg = JSON.parse(xhr.responseText).error || msg;
              } catch {}
              pctEl.textContent = msg;
            }
            resolve();
          };

          xhr.onerror = () => {
            failed += 1;
            fill.classList.add("error");
            pctEl.textContent = "Network error";
            resolve();
          };

          xhr.send(file);
        });

      (async () => {
        for (const f of files) {
          await runOne(f);
        }
        dom.uploadTrayTitle.textContent =
          failed > 0
            ? `Finished (${completed} saved, ${failed} failed)`
            : `Sent ${completed} ${completed === 1 ? "file" : "files"} to Mac`;
        if (completed > 0) {
          showToast(`Saved ${completed} ${completed === 1 ? "file" : "files"} on Mac mini`, "ok");
          loadFolder(state.path);
        }
      })();
    }

    // Event bindings
    dom.brandHome.addEventListener("click", () => {
      dom.searchInput.value = "";
      state.search = "";
      dom.searchClear.classList.add("hidden");
      loadFolder("");
    });
    dom.btnRefresh.addEventListener("click", () => loadFolder(state.path));
    dom.btnTheme.addEventListener("click", toggleTheme);

    dom.btnLogout.addEventListener("click", async () => {
      await fetch("/api/auth/logout", { method: "POST" });
      window.location.replace("/login");
    });

    dom.btnZipFolder.addEventListener("click", () => {
      window.location.href = zipFolderUrl(state.path);
    });

    dom.btnUpload.addEventListener("click", () => dom.filePicker.click());
    dom.filePicker.addEventListener("change", () => {
      uploadFiles(dom.filePicker.files);
      dom.filePicker.value = "";
    });

    dom.btnNewFolder.addEventListener("click", () => {
      dom.mkdirInput.value = "";
      dom.mkdirModal.classList.remove("hidden");
      setTimeout(() => dom.mkdirInput.focus(), 40);
    });
    const closeMkdir = () => dom.mkdirModal.classList.add("hidden");
    dom.mkdirClose.addEventListener("click", closeMkdir);
    dom.mkdirCancel.addEventListener("click", closeMkdir);
    dom.mkdirForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = dom.mkdirInput.value.trim();
      if (!name) return;
      try {
        const res = await apiFetch("/api/mkdir", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": state.meta.csrf_token,
          },
          body: JSON.stringify({ path: state.path, name }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(data.error || "Could not create folder.", "error");
          return;
        }
        closeMkdir();
        showToast(`Created folder "${data.name}"`, "ok");
        loadFolder(state.path);
      } catch {
        showToast("Could not create folder.", "error");
      }
    });

    let searchTimer = null;
    dom.searchInput.addEventListener("input", () => {
      const val = dom.searchInput.value.trim();
      dom.searchClear.classList.toggle("hidden", !val);
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.search = val;
        loadFolder(state.path);
      }, 220);
    });
    dom.searchClear.addEventListener("click", () => {
      dom.searchInput.value = "";
      dom.searchClear.classList.add("hidden");
      state.search = "";
      loadFolder(state.path);
    });

    dom.sortSelect.addEventListener("change", () => {
      const [s, o] = dom.sortSelect.value.split(":");
      state.sort = s;
      state.order = o;
      loadFolder(state.path);
    });

    dom.viewList.addEventListener("click", () => {
      state.view = "list";
      updateViewToggle();
      renderEntries();
    });
    dom.viewGrid.addEventListener("click", () => {
      state.view = "grid";
      updateViewToggle();
      renderEntries();
    });

    dom.selectAll.addEventListener("change", () => {
      if (dom.selectAll.checked) {
        state.entries.forEach((e) => state.selected.add(e.path));
      } else {
        state.selected.clear();
      }
      renderEntries();
    });

    dom.btnDownloadSelected.addEventListener("click", downloadSelectedZip);
    dom.btnClearSelection.addEventListener("click", () => {
      state.selected.clear();
      renderEntries();
    });

    dom.btnCloseTray.addEventListener("click", () => {
      dom.uploadTray.classList.add("hidden");
      dom.uploadItems.textContent = "";
    });

    dom.previewClose.addEventListener("click", closePreview);
    dom.previewModal.addEventListener("click", (e) => {
      if (e.target === dom.previewModal) closePreview();
    });
    dom.previewPrev.addEventListener("click", () => openPreview(state.previewIndex - 1));
    dom.previewNext.addEventListener("click", () => openPreview(state.previewIndex + 1));

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!dom.previewModal.classList.contains("hidden")) closePreview();
        if (!dom.mkdirModal.classList.contains("hidden")) closeMkdir();
      } else if (!dom.previewModal.classList.contains("hidden")) {
        if (e.key === "ArrowLeft" && state.previewIndex > 0) openPreview(state.previewIndex - 1);
        if (e.key === "ArrowRight" && state.previewIndex < state.previewable.length - 1) openPreview(state.previewIndex + 1);
      } else if (e.key === "/" && document.activeElement.tagName !== "INPUT") {
        e.preventDefault();
        dom.searchInput.focus();
      }
    });

    // Global drag & drop upload
    window.addEventListener("dragenter", (e) => {
      if (!state.meta || state.meta.read_only) return;
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types).includes("Files")) return;
      state.dragDepth += 1;
      dom.dropOverlay.classList.remove("hidden");
    });
    window.addEventListener("dragover", (e) => {
      if (!state.meta || state.meta.read_only) return;
      e.preventDefault();
    });
    window.addEventListener("dragleave", () => {
      state.dragDepth = Math.max(0, state.dragDepth - 1);
      if (state.dragDepth === 0) dom.dropOverlay.classList.add("hidden");
    });
    window.addEventListener("drop", (e) => {
      e.preventDefault();
      state.dragDepth = 0;
      dom.dropOverlay.classList.add("hidden");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        uploadFiles(e.dataTransfer.files);
      }
    });

    // Bootstrap metadata
    updateViewToggle();
    try {
      const res = await apiFetch("/api/meta");
      state.meta = await res.json();
      if (state.meta.require_auth) {
        dom.btnLogout.classList.remove("hidden");
      }
      if (state.meta.read_only) {
        dom.btnUpload.classList.add("hidden");
        dom.btnNewFolder.classList.add("hidden");
      }
      const modeLabels = {
        cloudflare: "Remote HTTPS",
        pinggy: "Remote HTTPS (SSH)",
        tailscale: "Private Tailscale",
        "tailscale-funnel": "Tailscale HTTPS",
        lan: "Local Wi-Fi",
      };
      dom.connChipText.textContent = modeLabels[state.meta.tunnel_mode] || "Connected";
      if (!state.meta.network_allowed) {
        dom.connChip.classList.add("danger");
        dom.connChipText.textContent = "Network paused";
      }
    } catch {
      showToast("Could not connect to MacDrop server.", "error");
      return;
    }

    await loadFolder("");
  }

  applyStoredTheme();
  document.addEventListener("DOMContentLoaded", () => {
    if (document.getElementById("login-form")) {
      initLoginPage();
    } else if (document.body.dataset.page === "browser") {
      initBrowserPage();
    }
  });
})();
