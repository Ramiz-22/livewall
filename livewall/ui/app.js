(() => {
  "use strict";

  const state = {
    app: null,
    items: [],
    filter: "all",
    folderFilter: null,
    search: "",
    sortBy: "name",
    view: "gallery",
    settingsTab: "playback",
    pendingTrashPath: null,
    telemetryTimer: null,
    brightness: null,
    brightDragUntil: 0,
  };

  let reqSeq = 1;
  const pending = new Map();

  function rpc(cmd, args = {}) {
    return new Promise((resolve, reject) => {
      const id = reqSeq++;
      pending.set(id, { resolve, reject });
      try {
        window.webkit.messageHandlers.livewall.postMessage(
          JSON.stringify({ id, cmd, args })
        );
      } catch (err) {
        pending.delete(id);
        reject(err);
      }
    });
  }

  function applyAppState(data) {
    if (!data || typeof data !== "object") return;
    state.app = data;
    if (data.brightness && Date.now() > state.brightDragUntil) {
      state.brightness = data.brightness;
    }
    renderDock();
    renderBrightness();
    renderEngineChip();
    renderSettingsValues();
    updateActiveCardBadges();
  }

  window.__livewallDispatch = (msg) => {
    if (!msg || typeof msg !== "object") return;
    if (msg.kind === "reply") {
      const p = pending.get(msg.payload.id);
      if (!p) return;
      pending.delete(msg.payload.id);
      if (msg.payload.ok) p.resolve(msg.payload.result);
      else p.reject(new Error(msg.payload.error || "Unknown error"));
    } else if (msg.kind === "event") {
      const { event, data } = msg.payload;
      if (event === "state") {
        applyAppState(data);
      } else if (event === "brightness") {
        if (Date.now() > state.brightDragUntil) {
          state.brightness = data;
          renderBrightness();
        }
      } else if (event === "navigate") {
        if (data && data.view === "settings") {
          setView("settings");
          if (data.tab) selectSettingsTab(data.tab);
        } else if (data && data.view === "gallery") {
          setView("gallery");
        }
      } else if (event === "library") {
        state.items = data.items || [];
        renderAllLibrary();
      } else if (event === "library_item") {
        const idx = state.items.findIndex((x) => x.path === data.path);
        if (idx >= 0) state.items[idx] = data;
        else state.items.push(data);
        renderCounts();
        // Patch only the updated card to avoid rebuilding all <img> nodes
        const existingCard = Array.from(document.querySelectorAll(".card")).find(
          (c) => c.dataset.path === data.path
        );
        if (existingCard && data.thumb) {
          const media = existingCard.querySelector(".card-media");
          const ph = media && media.querySelector(".card-placeholder");
          if (ph) {
            const img = document.createElement("img");
            img.src = thumbUrl(data.thumb);
            img.alt = data.title;
            img.loading = "lazy";
            ph.replaceWith(img);
          }
          const spec = media && media.querySelector(".badge-spec");
          const rt = resTag(data);
          const specParts = [];
          if (rt) specParts.push(rt);
          if (data.fps) specParts.push(`${Math.round(data.fps)}fps`);
          if (spec && specParts.length) spec.textContent = specParts.join(" · ");
        } else if (!existingCard) {
          renderGrid();
        }
        renderDock();
      }
    } else if (msg.kind === "drag") {
      el("drop-overlay").classList.toggle("hidden", !msg.payload.active);
    } else if (msg.kind === "toast") {
      showToast(msg.payload.message, msg.payload.type || "ok");
    }
  };

  const el = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "ok") {
    const wrap = el("toasts");
    const div = document.createElement("div");
    div.className = `toast ${type === "warn" ? "is-warn" : type === "error" ? "is-error" : ""}`;
    div.textContent = message;
    wrap.appendChild(div);
    setTimeout(() => {
      div.remove();
    }, 2600);
  }

  function thumbUrl(thumbName) {
    if (!thumbName) return "";
    return `livewall-media://thumb/${thumbName}`;
  }

  function resTag(item) {
    if (!item || !item.height) return "";
    if (item.width >= 3800 || item.height >= 2100) return "4K";
    if (item.width >= 2500 || item.height >= 1400) return "1440p";
    if (item.height >= 1000) return "1080p";
    return `${item.height}p`;
  }

  function formatDuration(sec) {
    if (!sec || sec <= 0) return "";
    const s = Math.round(sec);
    const m = Math.floor(s / 60);
    const r = s % 60;
    return `${m}:${String(r).padStart(2, "0")}`;
  }

  function formatBytes(b) {
    if (!b) return "";
    if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
    return `${Math.round(b / 1024)} KB`;
  }

  function filteredItems() {
    let list = state.items.slice();
    if (state.folderFilter) {
      list = list.filter((x) => x.folder === state.folderFilter);
    } else if (state.filter === "favorites") {
      list = list.filter((x) => x.favorite);
    } else if (state.filter === "4k") {
      list = list.filter((x) => x.width >= 3800 || x.height >= 2100);
    } else if (state.filter === "audio") {
      list = list.filter((x) => x.has_audio);
    }

    const q = state.search.trim().toLowerCase();
    if (q) {
      list = list.filter(
        (x) =>
          (x.title || "").toLowerCase().includes(q) ||
          (x.filename || "").toLowerCase().includes(q) ||
          (x.codec || "").toLowerCase().includes(q)
      );
    }

    const sortBy = state.sortBy;
    list.sort((a, b) => {
      if (sortBy === "recent") return (b.mtime || 0) - (a.mtime || 0);
      if (sortBy === "size") return (b.size_bytes || 0) - (a.size_bytes || 0);
      if (sortBy === "resolution") {
        const ra = (a.width || 0) * (a.height || 0);
        const rb = (b.width || 0) * (b.height || 0);
        return rb - ra || (a.title || "").localeCompare(b.title || "");
      }
      return (a.title || "").localeCompare(b.title || "");
    });
    return list;
  }

  function renderCounts() {
    const items = state.items;
    el("library-count").textContent = String(items.length);
    document.querySelector('[data-count="all"]').textContent = String(items.length);
    document.querySelector('[data-count="favorites"]').textContent = String(
      items.filter((x) => x.favorite).length
    );
    document.querySelector('[data-count="4k"]').textContent = String(
      items.filter((x) => x.width >= 3800 || x.height >= 2100).length
    );
    document.querySelector('[data-count="audio"]').textContent = String(
      items.filter((x) => x.has_audio).length
    );
  }

  function renderFolders() {
    const folders = (state.app && state.app.folders) || [];
    const sideList = el("folders-list");
    sideList.innerHTML = "";
    folders.forEach((folder) => {
      const name = folder.split("/").filter(Boolean).pop() || folder;
      const btn = document.createElement("button");
      btn.className = `folder-item ${state.folderFilter === folder ? "is-active" : ""}`;
      btn.style.background = state.folderFilter === folder ? "var(--elevated)" : "transparent";
      btn.style.border = "none";
      btn.style.width = "100%";
      btn.style.textAlign = "left";
      btn.title = folder;
      btn.innerHTML = `
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>
        <span class="folder-name"></span>`;
      btn.querySelector(".folder-name").textContent = name;
      btn.onclick = () => {
        state.folderFilter = folder;
        state.filter = "all";
        setView("gallery");
        updateNavActive();
        renderGrid();
      };
      sideList.appendChild(btn);
    });

    const sfList = el("settings-folders-list");
    sfList.innerHTML = "";
    folders.forEach((folder) => {
      const row = document.createElement("div");
      row.className = "sf-row";
      const pathSpan = document.createElement("span");
      pathSpan.className = "sf-path";
      pathSpan.textContent = folder;
      pathSpan.title = folder;

      const actions = document.createElement("div");
      actions.className = "sf-actions";

      const openBtn = document.createElement("button");
      openBtn.className = "btn-ghost";
      openBtn.style.height = "26px";
      openBtn.style.fontSize = "11.5px";
      openBtn.textContent = "Open";
      openBtn.onclick = () => rpc("reveal_file", { path: folder });
      actions.appendChild(openBtn);

      if (folders.length > 1) {
        const rmBtn = document.createElement("button");
        rmBtn.className = "btn-danger-ghost";
        rmBtn.style.height = "26px";
        rmBtn.style.fontSize = "11.5px";
        rmBtn.textContent = "Remove";
        rmBtn.onclick = async () => {
          try {
            const res = await rpc("remove_folder", { folder });
            state.app.folders = res.folders;
            if (state.folderFilter === folder) state.folderFilter = null;
            renderFolders();
            renderAllLibrary();
            showToast("Folder removed from watch list");
          } catch (err) {
            showToast(err.message, "error");
          }
        };
        actions.appendChild(rmBtn);
      }

      row.appendChild(pathSpan);
      row.appendChild(actions);
      sfList.appendChild(row);
    });
  }

  function updateNavActive() {
    document.querySelectorAll(".nav-item[data-filter]").forEach((btn) => {
      const active =
        state.view === "gallery" && !state.folderFilter && btn.dataset.filter === state.filter;
      btn.classList.toggle("is-active", active);
    });
    el("btn-open-settings").classList.toggle("is-active", state.view === "settings");

    const titleMap = {
      all: "All Wallpapers",
      favorites: "Favorites",
      "4k": "4K Ultra HD",
      audio: "With Audio",
    };
    if (state.folderFilter) {
      el("view-title").textContent = state.folderFilter.split("/").filter(Boolean).pop();
      el("view-subtitle").textContent = state.folderFilter;
    } else {
      el("view-title").textContent = titleMap[state.filter] || "All Wallpapers";
      el("view-subtitle").textContent = "Click any card to switch instantly";
    }
  }

  function liveBadgeHtml(isActive) {
    if (!isActive || !state.app) return "";
    const paused = !!state.app.effective_paused;
    const label = state.app.smart_paused ? "AUTO PAUSED" : paused ? "PAUSED" : "PLAYING";
    return `<span class="badge-live ${paused ? "is-paused" : ""}"><span class="dot"></span>${label}</span>`;
  }

  function updateActiveCardBadges() {
    const curPath = state.app ? state.app.current_wallpaper : null;
    document.querySelectorAll(".card").forEach((card) => {
      const active = card.dataset.path === curPath;
      card.classList.toggle("is-active", active);
      const top = card.querySelector(".card-top-badges");
      if (!top) return;
      const old = top.querySelector(".badge-live");
      if (old) old.remove();
      if (active) {
        top.insertAdjacentHTML("afterbegin", liveBadgeHtml(true));
      }
    });
  }

  function renderGrid() {
    const grid = el("grid");
    const empty = el("empty-state");
    const list = filteredItems();
    const curPath = state.app ? state.app.current_wallpaper : null;

    if (list.length === 0) {
      grid.innerHTML = "";
      empty.classList.remove("hidden");
      el("empty-title").textContent = state.search
        ? "No matching wallpapers"
        : state.filter === "favorites"
        ? "No favorites yet"
        : "No wallpapers found";
      return;
    }
    empty.classList.add("hidden");

    const frag = document.createDocumentFragment();
    list.forEach((item) => {
      const active = item.path === curPath;
      const card = document.createElement("article");
      card.className = `card ${active ? "is-active" : ""} ${item.favorite ? "is-fav-visible" : ""}`;
      card.dataset.path = item.path;
      card.title = `${item.filename}\n${formatBytes(item.size_bytes)}${item.codec ? " · " + item.codec : ""}`;

      const specParts = [];
      const rt = resTag(item);
      if (rt) specParts.push(rt);
      if (item.fps) specParts.push(`${Math.round(item.fps)}fps`);
      const specText = specParts.join(" · ");

      const media = document.createElement("div");
      media.className = "card-media";
      if (item.thumb) {
        const img = document.createElement("img");
        img.src = thumbUrl(item.thumb);
        img.alt = item.title;
        img.loading = "lazy";
        media.appendChild(img);
      } else {
        const ph = document.createElement("div");
        ph.className = "card-placeholder mono";
        ph.textContent = "Generating preview…";
        media.appendChild(ph);
      }

      const topBadges = document.createElement("div");
      topBadges.className = "card-top-badges";
      topBadges.innerHTML = `${liveBadgeHtml(active)}${specText ? `<span class="badge-spec">${escapeHtml(specText)}</span>` : ""}`;
      media.appendChild(topBadges);

      const actions = document.createElement("div");
      actions.className = "card-actions";

      const favBtn = document.createElement("button");
      favBtn.className = `card-act-btn ${item.favorite ? "is-fav" : ""}`;
      favBtn.title = item.favorite ? "Remove from Favorites" : "Add to Favorites";
      favBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 20.4l-1.35-1.23C5.4 14.4 2 11.32 2 7.5 2 4.42 4.42 2 7.5 2c1.74 0 3.41.81 4.5 2.09C13.09 2.81 14.76 2 16.5 2 19.58 2 22 4.42 22 7.5c0 3.82-3.4 6.9-8.65 11.67L12 20.4z"/></svg>`;
      favBtn.onclick = (e) => {
        e.stopPropagation();
        rpc("toggle_favorite", { path: item.path });
      };

      const revBtn = document.createElement("button");
      revBtn.className = "card-act-btn";
      revBtn.title = "Reveal in Files";
      revBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>`;
      revBtn.onclick = (e) => {
        e.stopPropagation();
        rpc("reveal_file", { path: item.path });
      };

      const delBtn = document.createElement("button");
      delBtn.className = "card-act-btn is-danger";
      delBtn.title = "Move to Trash";
      delBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>`;
      delBtn.onclick = (e) => {
        e.stopPropagation();
        openTrashConfirm(item);
      };

      actions.appendChild(favBtn);
      actions.appendChild(revBtn);
      actions.appendChild(delBtn);
      media.appendChild(actions);

      const body = document.createElement("div");
      body.className = "card-body";
      const title = document.createElement("span");
      title.className = "card-title";
      title.textContent = item.title;

      const subIcons = document.createElement("span");
      subIcons.className = "card-sub-icons";
      const dur = formatDuration(item.duration);
      subIcons.innerHTML = `
        ${item.has_audio ? `<svg title="Has audio" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M11 5L6 9H2v6h4l5 4V5z"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg>` : ""}
        ${item.codec === "HEVC" ? `<span>HEVC</span>` : ""}
        ${dur ? `<span>${escapeHtml(dur)}</span>` : ""}
      `;

      body.appendChild(title);
      body.appendChild(subIcons);
      card.appendChild(media);
      card.appendChild(body);

      card.onclick = async () => {
        try {
          await rpc("set_wallpaper", { path: item.path });
        } catch (err) {
          showToast(err.message, "error");
        }
      };

      frag.appendChild(card);
    });

    grid.innerHTML = "";
    grid.appendChild(frag);
  }

  function renderDock() {
    const app = state.app;
    if (!app) return;
    const item =
      app.current_item ||
      state.items.find((x) => x.path === app.current_wallpaper) ||
      null;

    el("dock-title").textContent = app.current_title || "No wallpaper selected";
    if (item) {
      const specs = [];
      if (item.width && item.height) specs.push(`${item.width}×${item.height}`);
      if (item.fps) specs.push(`${Math.round(item.fps)} fps`);
      if (item.codec) specs.push(item.codec);
      el("dock-specs").textContent = specs.join(" · ") || item.filename;
      el("dock-thumb").style.backgroundImage = item.thumb
        ? `url("${thumbUrl(item.thumb)}")`
        : "none";
      el("dock-fav").classList.toggle("is-fav", !!item.favorite);
    } else {
      el("dock-specs").textContent = "—";
      el("dock-thumb").style.backgroundImage = "none";
      el("dock-fav").classList.remove("is-fav");
    }

    // Reflect effective playback state using static SVG toggle (avoids WebKit innerHTML SVG bug)
    const paused = !!(app.effective_paused ?? app.is_paused);
    el("dock-icon-pause").classList.toggle("hidden", paused);
    el("dock-icon-play").classList.toggle("hidden", !paused);
    el("dock-play").title = app.smart_paused
      ? "Smart Paused — click to play anyway (Space)"
      : paused
      ? "Resume playback (Space)"
      : "Pause playback (Space)";

    const muted = !!(app.effective_muted ?? app.is_mute);
    el("dock-icon-vol-on").classList.toggle("hidden", muted);
    el("dock-icon-vol-off").classList.toggle("hidden", !muted);

    el("dock-volume").value = String(app.is_mute ? 0 : app.volume);
    el("dock-vol-val").textContent = `${app.is_mute ? 0 : app.volume}%`;
    el("dock-fit").value = app.fit_mode || "cover";
  }

  function renderEngineChip() {
    const app = state.app;
    if (!app) return;
    const dot = el("engine-dot");
    const label = el("engine-label");
    dot.className = "status-dot";
    const hwRaw = app.hwdec_active;
    const hw = hwRaw && hwRaw !== "none" && hwRaw !== "no" ? hwRaw.toUpperCase() : "SW";
    if (app.smart_paused) {
      dot.classList.add("is-warn");
      label.textContent = `Smart Paused · ${hw}`;
    } else if (app.effective_paused) {
      dot.classList.add("is-warn");
      label.textContent = `Paused · ${hw}`;
    } else {
      dot.classList.add("is-live");
      label.textContent = `Active · ${hw}`;
    }
  }

  function setSegmented(id, value) {
    document.querySelectorAll(`#${id} button`).forEach((b) => {
      b.classList.toggle("is-active", b.dataset.value === value);
    });
  }

  function renderPerfDescriptions(profile, fpsCap) {
    const descEl = el("perf-profile-desc");
    const fpsDescEl = el("fps-cap-desc");
    const cap = Number(fpsCap || 0);
    if (descEl) {
      if (profile === "eco") {
        const effCap = cap > 0 ? Math.min(cap, 30) : 30;
        descEl.textContent = `Power-saving · Bilinear scaling · Capped at ${effCap} FPS · No dither/deband`;
      } else if (profile === "ultra") {
        descEl.textContent = "Maximum quality · Spline36 / EWA-Lanczos scaling · Fruit dither & deband";
      } else {
        descEl.textContent = "Crisp & light · Bicubic / Mitchell scaling · Respects FPS Cap";
      }
    }
    if (fpsDescEl) {
      if (profile === "eco") {
        fpsDescEl.textContent =
          cap > 30
            ? `Active limit: 30 FPS (Eco overrides ${cap} FPS to save GPU)`
            : "Cap high-FPS videos to reduce GPU load (Eco caps to 30 FPS)";
      } else {
        fpsDescEl.textContent = "Cap 4K 60fps videos to reduce GPU load (Eco caps to 30 FPS)";
      }
    }
  }

  function renderSettingsValues() {
    const app = state.app;
    if (!app) return;
    setSegmented("seg-fit", app.fit_mode);
    setSegmented("seg-pause-mode", app.smart_pause_mode);
    setSegmented("seg-perf", app.perf_profile);
    renderPerfDescriptions(app.perf_profile, app.fps_cap);

    el("set-speed").value = String(app.speed);
    el("set-loop").checked = !!app.loop;
    el("set-fade").value = String(app.fade_duration_sec);
    el("set-fade-val").textContent = `${Number(app.fade_duration_sec).toFixed(1)}s`;
    el("set-afade").value = String(app.audio_fade_ms);
    el("set-afade-val").textContent = `${app.audio_fade_ms}ms`;

    el("set-smart-pause").checked = !!app.smart_pause_maximized;
    el("set-smart-mute-max").checked = !!app.smart_mute_maximized;
    el("set-smart-mute-audio").checked = !!app.smart_mute_other_audio;
    el("set-sync-static").checked = !!app.sync_static_wallpaper;
    el("set-blur").value = String(app.static_blur_radius);
    el("set-blur-val").textContent = `${app.static_blur_radius}px`;

    el("set-hwdec").value = app.hwdec || "auto";
    el("set-fps-cap").value = String(app.fps_cap || 0);
    el("set-autostart").checked = !!app.autostart;
    el("set-tray").checked = !!app.show_tray;

    if (app.monitor && app.monitor.width && app.monitor.height && el("fit-mode-desc")) {
      el("fit-mode-desc").textContent = `How videos adapt to your ${app.monitor.width}×${app.monitor.height} display`;
    }
    if (app.version && el("about-version")) {
      el("about-version").textContent = `v${app.version} · Native libmpv2 + GTK 3 / WebKit2GTK · X11`;
    }
  }

  async function pollTelemetry() {
    if (state.view !== "settings" || state.settingsTab !== "performance") return;
    try {
      const t = await rpc("get_telemetry");
      el("tel-hwdec").textContent = (t.hwdec || "none").toUpperCase();
      el("tel-res").textContent = t.width && t.height ? `${t.width}×${t.height}` : "—";
      const effCap = Number(t.effective_fps_cap || 0);
      const fpsEl = el("tel-fps");
      if (t.paused) {
        fpsEl.textContent = effCap > 0 ? `Paused (≤${effCap})` : "Paused";
      } else if (t.fps) {
        fpsEl.textContent = effCap > 0 ? `${t.fps} (≤${effCap})` : `${t.fps}`;
      } else {
        fpsEl.textContent = "—";
      }
      if (t.scale) {
        fpsEl.title = `Profile: ${t.profile || "balanced"} · Scale: ${t.scale} · Dither: ${t.dither || "no"} · Deband: ${t.deband || "no"}`;
      }
      el("tel-drop").textContent = String(t.dropped_frames || 0);
      el("tel-ram").textContent = `${t.daemon_rss_mb || 0} MB`;
      el("tel-cpu").textContent = `${t.daemon_cpu_pct || 0}%`;
    } catch (_) {}
  }

  function backendLabel(backend) {
    if (backend === "ddcutil") return "DDC/CI";
    if (backend === "sysfs") return "Backlight";
    if (backend === "sbc") return "SBC";
    if (backend === "mixed") return "Mixed";
    return "Unavailable";
  }

  function clampBrightness(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return null;
    return Math.max(0, Math.min(100, Math.round(n)));
  }

  function setBrightnessOptimistic(value, displayId = null) {
    const pct = clampBrightness(value);
    if (pct === null) return;
    state.brightDragUntil = Date.now() + 350;
    if (state.brightness && Array.isArray(state.brightness.displays)) {
      state.brightness.displays.forEach((d) => {
        if (!displayId || displayId === "all" || d.id === displayId) {
          d.brightness = pct;
        }
      });
      if (state.brightness.displays.length > 0) {
        state.brightness.primary = state.brightness.displays[0].brightness;
      }
      state.brightness.error = null;
    }
    renderBrightness();
    const args = displayId ? { value: pct, display_id: displayId } : { value: pct };
    rpc("set_brightness", args).catch((err) => showToast(err.message, "error"));
  }

  function stepBrightnessOptimistic(delta, displayId = null) {
    const br = state.brightness;
    if (!br || !br.available) return;
    state.brightDragUntil = Date.now() + 350;
    const step = Number(delta) || 5;
    if (displayId) {
      const target = br.displays.find((d) => d.id === displayId);
      if (target) {
        target.brightness = Math.max(0, Math.min(100, Math.round(target.brightness + step)));
      }
    } else {
      br.displays.forEach((d) => {
        d.brightness = Math.max(0, Math.min(100, Math.round(d.brightness + step)));
      });
    }
    if (br.displays.length > 0) {
      br.primary = br.displays[0].brightness;
    }
    renderBrightness();
    const args = displayId ? { delta: step, display_id: displayId } : { delta: step };
    rpc("step_brightness", args).catch((err) => showToast(err.message, "error"));
  }

  function renderBrightness() {
    const br = state.brightness || (state.app && state.app.brightness) || null;
    const dockSlider = el("dock-brightness");
    const dockVal = el("dock-bright-val");
    const dockBtn = el("dock-bright-btn");
    const masterSlider = el("bright-master-slider");
    const masterInput = el("bright-master-input");
    const decBtn = el("bright-dec");
    const incBtn = el("bright-inc");
    const summaryEl = el("bright-summary");
    const presetsEl = el("bright-presets");
    const errEl = el("bright-error");
    const monitorsCard = el("bright-monitors-card");
    const monitorsList = el("bright-monitors-list");

    const available = !!(br && br.available && br.displays && br.displays.length > 0);
    const primary = available ? Number(br.primary ?? br.displays[0].brightness) : 50;
    const displays = (br && br.displays) || [];
    const presets = (br && br.presets) || [
      { label: "Night", value: 15 },
      { label: "Reading", value: 40 },
      { label: "Balanced", value: 65 },
      { label: "Day", value: 85 },
      { label: "Max", value: 100 },
    ];

    // Dock controls
    dockSlider.disabled = !available;
    if (available) {
      dockSlider.value = String(primary);
      dockVal.textContent = `${primary}%`;
      dockBtn.title = `${displays[0].name} · Brightness ${primary}% (click for Display Settings)`;
    } else {
      dockVal.textContent = "—";
      dockBtn.title = br && !br.initialized ? "Detecting displays…" : "No controllable display found";
    }

    // Settings -> Display controls
    masterSlider.disabled = !available;
    masterInput.disabled = !available;
    decBtn.disabled = !available;
    incBtn.disabled = !available;
    if (available) {
      masterSlider.value = String(primary);
      if (document.activeElement !== masterInput) {
        masterInput.value = String(primary);
      }
      if (displays.length === 1) {
        const d = displays[0];
        const parts = [d.name];
        if (d.connector) parts.push(d.connector);
        parts.push(backendLabel(d.backend));
        summaryEl.textContent = parts.join(" · ");
      } else {
        summaryEl.textContent = `${displays.length} connected displays · slider applies to all`;
      }
    } else {
      summaryEl.textContent =
        br && !br.initialized ? "Detecting displays…" : "No controllable display detected";
    }

    // Presets
    presetsEl.innerHTML = "";
    presets.forEach((p) => {
      const btn = document.createElement("button");
      btn.className = `preset-pill ${available && primary === p.value ? "is-active" : ""}`;
      btn.disabled = !available;
      btn.textContent = `${p.label} · ${p.value}%`;
      btn.onclick = () => setBrightnessOptimistic(p.value, null);
      presetsEl.appendChild(btn);
    });

    // Notice / error
    const errText = br && br.error ? String(br.error) : "";
    if (errText) {
      errEl.textContent = errText;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
      errEl.textContent = "";
    }

    // Per-monitor cards (shown when multiple displays are present)
    if (displays.length > 1) {
      monitorsCard.classList.remove("hidden");
      monitorsList.innerHTML = "";
      displays.forEach((d) => {
        const row = document.createElement("div");
        row.className = "monitor-row";

        const meta = document.createElement("div");
        meta.className = "monitor-meta";
        const name = document.createElement("span");
        name.className = "monitor-name";
        name.textContent = d.name;

        const badges = document.createElement("div");
        badges.className = "monitor-badges";
        if (d.connector) {
          const c = document.createElement("span");
          c.className = "meta-pill";
          c.textContent = d.connector;
          badges.appendChild(c);
        }
        const b = document.createElement("span");
        b.className = "meta-pill";
        b.textContent = backendLabel(d.backend);
        badges.appendChild(b);

        meta.appendChild(name);
        meta.appendChild(badges);

        const ctrl = document.createElement("div");
        ctrl.className = "bright-slider-row";

        const dDec = document.createElement("button");
        dDec.className = "step-btn";
        dDec.textContent = "−5";
        dDec.onclick = () => stepBrightnessOptimistic(-5, d.id);

        const dSlider = document.createElement("input");
        dSlider.type = "range";
        dSlider.className = "bright-master-slider";
        dSlider.min = "0";
        dSlider.max = "100";
        dSlider.value = String(d.brightness);
        dSlider.setAttribute("aria-label", `${d.name} brightness`);

        const dInc = document.createElement("button");
        dInc.className = "step-btn";
        dInc.textContent = "+5";
        dInc.onclick = () => stepBrightnessOptimistic(5, d.id);

        const wrap = document.createElement("div");
        wrap.className = "num-input-wrap";
        const dInput = document.createElement("input");
        dInput.type = "number";
        dInput.className = "num-input mono";
        dInput.min = "0";
        dInput.max = "100";
        dInput.step = "1";
        dInput.value = String(d.brightness);
        const suf = document.createElement("span");
        suf.className = "num-suffix mono";
        suf.textContent = "%";
        wrap.appendChild(dInput);
        wrap.appendChild(suf);

        let dTimer = null;
        dSlider.addEventListener("input", (e) => {
          const v = Number(e.target.value);
          dInput.value = String(v);
          state.brightDragUntil = Date.now() + 350;
          clearTimeout(dTimer);
          dTimer = setTimeout(() => setBrightnessOptimistic(v, d.id), 40);
        });
        dInput.addEventListener("keydown", (e) => {
          if (e.key === "ArrowUp") {
            e.preventDefault();
            stepBrightnessOptimistic(5, d.id);
          } else if (e.key === "ArrowDown") {
            e.preventDefault();
            stepBrightnessOptimistic(-5, d.id);
          } else if (e.key === "Enter") {
            e.preventDefault();
            setBrightnessOptimistic(dInput.value, d.id);
            dInput.blur();
          }
        });
        dInput.addEventListener("change", () => setBrightnessOptimistic(dInput.value, d.id));

        ctrl.appendChild(dDec);
        ctrl.appendChild(dSlider);
        ctrl.appendChild(dInc);
        ctrl.appendChild(wrap);
        row.appendChild(meta);
        row.appendChild(ctrl);
        monitorsList.appendChild(row);
      });
    } else {
      monitorsCard.classList.add("hidden");
      monitorsList.innerHTML = "";
    }
  }

  function selectSettingsTab(tab) {
    state.settingsTab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("is-active", b.dataset.tab === tab);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("is-active", p.dataset.panel === tab);
    });
    if (tab === "display") renderBrightness();
    pollTelemetry();
  }

  function setView(view) {
    state.view = view;
    el("gallery-view").classList.toggle("hidden", view !== "gallery");
    el("settings-view").classList.toggle("hidden", view !== "settings");
    updateNavActive();
    if (view === "settings") {
      renderSettingsValues();
      renderBrightness();
      renderFolders();
      pollTelemetry();
      if (!state.telemetryTimer) {
        state.telemetryTimer = setInterval(pollTelemetry, 1200);
      }
    } else if (state.telemetryTimer) {
      clearInterval(state.telemetryTimer);
      state.telemetryTimer = null;
    }
  }

  function openTrashConfirm(item) {
    state.pendingTrashPath = item.path;
    el("confirm-text").textContent = `"${item.title}" will be moved to your system Trash.`;
    el("confirm-modal").classList.remove("hidden");
  }

  function closeTrashConfirm() {
    state.pendingTrashPath = null;
    el("confirm-modal").classList.add("hidden");
  }

  function renderAllLibrary() {
    renderCounts();
    renderFolders();
    renderGrid();
    renderDock();
  }

  function patchSetting(patch) {
    return rpc("update_settings", { patch })
      .then((updated) => {
        if (updated && typeof updated === "object" && "perf_profile" in updated) {
          applyAppState(updated);
        }
        return updated;
      })
      .catch((err) => {
        renderSettingsValues();
        showToast(err.message, "error");
      });
  }

  function bindEvents() {
    // Sidebar filters
    document.querySelectorAll(".nav-item[data-filter]").forEach((btn) => {
      btn.onclick = () => {
        state.folderFilter = null;
        state.filter = btn.dataset.filter;
        setView("gallery");
        updateNavActive();
        renderFolders();
        renderGrid();
      };
    });

    el("btn-open-settings").onclick = () => setView(state.view === "settings" ? "gallery" : "settings");
    el("btn-close-settings").onclick = () => setView("gallery");

    // Search & Sort
    el("search-input").addEventListener("input", (e) => {
      state.search = e.target.value;
      if (state.view !== "gallery") setView("gallery");
      renderGrid();
    });
    el("sort-select").addEventListener("change", (e) => {
      state.sortBy = e.target.value;
      patchSetting({ sort_by: state.sortBy });
      renderGrid();
    });

    // Topbar actions
    el("btn-import").onclick = async () => {
      try {
        const res = await rpc("pick_import_files");
        const count = (res.imported || []).length;
        if (count > 0) {
          state.items = res.items || state.items;
          renderAllLibrary();
          showToast(`Imported ${count} video(s)`);
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    };
    el("btn-add-folder").onclick = async () => {
      try {
        const res = await rpc("pick_folder");
        if (!res.cancelled && res.folders) {
          state.app.folders = res.folders;
          state.items = res.items || state.items;
          renderAllLibrary();
          showToast("Folder added");
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    };
    el("btn-add-folder-settings").onclick = () => el("btn-add-folder").click();
    el("btn-rescan").onclick = async () => {
      await rpc("rescan");
      showToast("Library rescanned");
    };
    el("btn-random-top").onclick = () => rpc("random");

    // Dock controls
    el("dock-prev").onclick = () => rpc("prev");
    el("dock-next").onclick = () => rpc("next");
    el("dock-random").onclick = () => rpc("random");
    el("dock-play").onclick = () => {
      // Optimistic icon swap for instant feedback
      if (state.app) {
        const nextPaused = !state.app.effective_paused;
        state.app.effective_paused = nextPaused;
        state.app.is_paused = nextPaused;
        if (!nextPaused) state.app.smart_paused = false;
        renderDock();
        renderEngineChip();
        updateActiveCardBadges();
      }
      rpc("toggle_pause");
    };
    el("dock-mute").onclick = () => {
      if (state.app) {
        const nextMute = !state.app.is_mute;
        state.app.is_mute = nextMute;
        state.app.effective_muted = nextMute;
        renderDock();
      }
      rpc("toggle_mute");
    };
    el("dock-fav").onclick = () => {
      if (state.app && state.app.current_wallpaper) {
        rpc("toggle_favorite", { path: state.app.current_wallpaper });
      }
    };
    let volTimer = null;
    el("dock-volume").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      el("dock-vol-val").textContent = `${val}%`;
      clearTimeout(volTimer);
      volTimer = setTimeout(() => rpc("set_volume", { volume: val }), 30);
    });
    el("dock-fit").addEventListener("change", (e) => rpc("set_fit_mode", { fit_mode: e.target.value }));

    // Dock & Settings brightness controls
    el("dock-bright-btn").onclick = () => {
      setView("settings");
      selectSettingsTab("display");
    };
    let dockBrightTimer = null;
    el("dock-brightness").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      el("dock-bright-val").textContent = `${val}%`;
      state.brightDragUntil = Date.now() + 350;
      clearTimeout(dockBrightTimer);
      dockBrightTimer = setTimeout(() => setBrightnessOptimistic(val, null), 40);
    });

    let masterBrightTimer = null;
    el("bright-master-slider").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      el("bright-master-input").value = String(val);
      el("dock-brightness").value = String(val);
      el("dock-bright-val").textContent = `${val}%`;
      state.brightDragUntil = Date.now() + 350;
      clearTimeout(masterBrightTimer);
      masterBrightTimer = setTimeout(() => setBrightnessOptimistic(val, null), 40);
    });
    el("bright-dec").onclick = () => stepBrightnessOptimistic(-5, null);
    el("bright-inc").onclick = () => stepBrightnessOptimistic(5, null);
    el("bright-master-input").addEventListener("keydown", (e) => {
      if (e.key === "ArrowUp") {
        e.preventDefault();
        stepBrightnessOptimistic(5, null);
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        stepBrightnessOptimistic(-5, null);
      } else if (e.key === "Enter") {
        e.preventDefault();
        setBrightnessOptimistic(e.target.value, null);
        e.target.blur();
      }
    });
    el("bright-master-input").addEventListener("change", (e) => {
      setBrightnessOptimistic(e.target.value, null);
    });
    el("btn-refresh-brightness").onclick = async () => {
      try {
        await rpc("refresh_brightness");
        showToast("Refreshing displays…");
      } catch (err) {
        showToast(err.message, "error");
      }
    };

    // Settings tabs
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.onclick = () => selectSettingsTab(btn.dataset.tab);
    });

    // Segmented controls
    document.querySelectorAll("#seg-fit button").forEach((b) => {
      b.onclick = () => {
        setSegmented("seg-fit", b.dataset.value);
        patchSetting({ fit_mode: b.dataset.value });
      };
    });
    document.querySelectorAll("#seg-pause-mode button").forEach((b) => {
      b.onclick = () => {
        setSegmented("seg-pause-mode", b.dataset.value);
        patchSetting({ smart_pause_mode: b.dataset.value });
      };
    });
    document.querySelectorAll("#seg-perf button").forEach((b) => {
      b.onclick = async () => {
        const val = b.dataset.value;
        setSegmented("seg-perf", val);
        renderPerfDescriptions(val, state.app ? state.app.fps_cap : 0);
        await patchSetting({ perf_profile: val });
        pollTelemetry();
        setTimeout(pollTelemetry, 300);
        showToast(`Performance profile: ${b.textContent}`);
      };
    });

    // Checkboxes & selects
    el("set-speed").onchange = (e) => patchSetting({ speed: Number(e.target.value) });
    el("set-loop").onchange = (e) => patchSetting({ loop: e.target.checked });
    el("set-fade").oninput = (e) => {
      el("set-fade-val").textContent = `${Number(e.target.value).toFixed(1)}s`;
    };
    el("set-fade").onchange = (e) => patchSetting({ fade_duration_sec: Number(e.target.value) });
    el("set-afade").oninput = (e) => {
      el("set-afade-val").textContent = `${e.target.value}ms`;
    };
    el("set-afade").onchange = (e) => patchSetting({ audio_fade_ms: Number(e.target.value) });

    el("set-smart-pause").onchange = (e) => patchSetting({ smart_pause_maximized: e.target.checked });
    el("set-smart-mute-max").onchange = (e) => patchSetting({ smart_mute_maximized: e.target.checked });
    el("set-smart-mute-audio").onchange = (e) => patchSetting({ smart_mute_other_audio: e.target.checked });
    el("set-sync-static").onchange = (e) => patchSetting({ sync_static_wallpaper: e.target.checked });
    el("set-blur").oninput = (e) => {
      el("set-blur-val").textContent = `${e.target.value}px`;
    };
    el("set-blur").onchange = (e) => patchSetting({ static_blur_radius: Number(e.target.value) });
    el("btn-sync-now").onclick = async () => {
      await rpc("sync_static_now");
      showToast("Syncing static blurred wallpaper…");
    };

    el("set-hwdec").onchange = async (e) => {
      await patchSetting({ hwdec: e.target.value });
      pollTelemetry();
    };
    el("set-fps-cap").onchange = async (e) => {
      await patchSetting({ fps_cap: Number(e.target.value) });
      pollTelemetry();
    };
    el("set-autostart").onchange = (e) => patchSetting({ autostart: e.target.checked });
    el("set-tray").onchange = (e) => patchSetting({ show_tray: e.target.checked });
    el("btn-quit-engine").onclick = () => rpc("quit").then(() => window.close());

    // Confirm Trash Modal
    el("confirm-cancel").onclick = closeTrashConfirm;
    el("confirm-ok").onclick = async () => {
      const target = state.pendingTrashPath;
      closeTrashConfirm();
      if (!target) return;
      try {
        await rpc("trash_wallpaper", { path: target });
        showToast("Moved to Trash");
      } catch (err) {
        showToast(err.message, "error");
      }
    };

    // In-window keyboard shortcuts
    window.addEventListener("keydown", (e) => {
      const typing = document.activeElement && document.activeElement.tagName === "INPUT";
      if (e.key === "/" && !typing) {
        e.preventDefault();
        el("search-input").focus();
      } else if (e.key === "Escape") {
        if (!el("confirm-modal").classList.contains("hidden")) {
          closeTrashConfirm();
        } else if (state.search) {
          state.search = "";
          el("search-input").value = "";
          renderGrid();
        } else if (state.view === "settings") {
          setView("gallery");
        }
      } else if (e.key === " " && !typing && state.view === "gallery") {
        e.preventDefault();
        rpc("toggle_pause");
      }
    });
  }

  async function init() {
    bindEvents();
    try {
      const [appState, lib] = await Promise.all([rpc("get_state"), rpc("get_library")]);
      state.app = appState;
      state.brightness = appState.brightness || null;
      state.items = (lib && lib.items) || [];
      state.sortBy = appState.sort_by || "name";
      el("sort-select").value = state.sortBy;
      renderAllLibrary();
      renderBrightness();
      renderEngineChip();
      renderSettingsValues();
      updateNavActive();
    } catch (err) {
      el("engine-label").textContent = "Daemon offline";
      showToast(`Could not connect to LiveWall engine: ${err.message}`, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
