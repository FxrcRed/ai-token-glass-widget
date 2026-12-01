(() => {
  // Prevent accidental file/link drag-and-drop from navigating the desktop WebView2 shell
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());

  const shell = document.getElementById("glass-shell");
  const wpLayer = document.getElementById("glass-wallpaper");
  const ctxMenu = document.getElementById("ctx-menu");

  let loadedWpVer = -1;
  let isModeMorphing = false;
  let pendingHostState = null;
  let pendingTokenData = null;

  let hostState = {
    mode: "compact",
    always_on_top: false,
    include_history: false,
    glass_theme: "dark",
    effective_theme: "dark",
    autostart: false,
    refreshing: false,
  };
  let tokenData = null;
  let expRange = "14";
  let expSrc = "all";
  let selExpDay = null;

  const TOOL_META = {
    cx: { name: "Codex", color: "var(--cx)" },
    ag: { name: "Antigravity", color: "var(--ag)" },
    dsh: { name: "DeepSeek", color: "var(--dsh)" },
    cc: { name: "Claude", color: "var(--cc)" },
  };

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtTok(n) {
    if (!n) return "0";
    if (n >= 1e8) return (n / 1e8).toFixed(2) + " 亿";
    if (n >= 1e4) return (n / 1e4).toFixed(n >= 1e6 ? 0 : 1).replace(/\.0$/, "") + " 万";
    return n.toLocaleString("zh-CN");
  }

  function fmtAxis(n) {
    if (!n) return "0";
    if (n >= 1e8) return (n / 1e8).toFixed(1).replace(/\.0$/, "") + "亿";
    if (n >= 1e4) return (n / 1e4).toFixed(n >= 1e5 ? 0 : 1).replace(/\.0$/, "") + "万";
    if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k";
    return String(Math.round(n));
  }

  function niceAxisMax(maxRaw) {
    if (!maxRaw || maxRaw <= 0) return 1;
    const exp = Math.pow(10, Math.floor(Math.log10(maxRaw)));
    const frac = maxRaw / exp;
    const nice = frac <= 1 ? 1 : frac <= 1.5 ? 1.5 : frac <= 2 ? 2 : frac <= 3 ? 3 : frac <= 5 ? 5 : 10;
    return nice * exp;
  }

  function pct(part, whole) {
    return whole ? ((part / whole) * 100).toFixed(1) + "%" : "0.0%";
  }

  function shortTime(ts) {
    if (!ts) return "--:--";
    const m = ts.match(/\d{2}:\d{2}/);
    return m ? m[0] : ts;
  }

  function applyWallpaperSync(wp) {
    if (!wp) return;
    if (wp.screen_lw && wp.screen_lh) {
      shell.style.setProperty("--wp-w", `${wp.screen_lw}px`);
      shell.style.setProperty("--wp-h", `${wp.screen_lh}px`);
    }
    if (typeof wp.win_lx === "number" && typeof wp.win_ly === "number") {
      shell.style.setProperty("--wp-x", `${-wp.win_lx}px`);
      shell.style.setProperty("--wp-y", `${-wp.win_ly}px`);
    }
    if (!wp.ok) {
      loadedWpVer = -1;
      wpLayer.style.backgroundImage = "none";
    } else if (wp.version !== loadedWpVer) {
      loadedWpVer = wp.version;
      wpLayer.style.backgroundImage = `url("wallpaper_blur.jpg?v=${wp.version}")`;
    }
  }

  // ---- Dynamic Specular Sheen following pointer ----
  shell.addEventListener("pointermove", (e) => {
    const rect = shell.getBoundingClientRect();
    const x = ((e.clientX - rect.left) / Math.max(rect.width, 1)) * 100;
    const y = ((e.clientY - rect.top) / Math.max(rect.height, 1)) * 100;
    shell.style.setProperty("--mx", `${x.toFixed(1)}%`);
    shell.style.setProperty("--my", `${y.toFixed(1)}%`);
    shell.style.setProperty("--sheen-opacity", "1");
  });
  shell.addEventListener("pointerleave", () => {
    shell.style.setProperty("--sheen-opacity", "0");
  });

  // ---- Smooth Pointer-Capture Move (with 4px deadzone) & 8-Direction Resize ----
  let pointerOpSeq = 0;
  let activePointer = null; // { seq, el, edge, pointerId, started, startX, startY }
  let stepInFlight = false;
  let stepQueued = false;

  async function pumpPointerStep() {
    if (stepInFlight || !activePointer || !activePointer.started) return;
    const mySeq = activePointer.seq;
    stepInFlight = true;
    try {
      const a = api();
      if (a) {
        const wp = await a.step_pointer_op();
        if (wp && typeof wp === "object" && activePointer && activePointer.seq === mySeq) {
          applyWallpaperSync(wp);
        }
      }
    } catch (_) {
    } finally {
      stepInFlight = false;
      if (stepQueued && activePointer && activePointer.seq === mySeq && activePointer.started) {
        stepQueued = false;
        requestAnimationFrame(pumpPointerStep);
      }
    }
  }

  async function engagePointerOp(op) {
    const a = api();
    if (!a || !activePointer || activePointer.seq !== op.seq || op.started) return;
    op.started = true;
    try {
      const ok = await a.begin_pointer_op(op.edge, op.seq);
      if (!activePointer || activePointer.seq !== op.seq) {
        // User already released pointer before begin_pointer_op resolved — clean up only this op's ctx
        if (ok) await a.end_pointer_op(op.seq);
        return;
      }
      if (!ok) {
        activePointer = null;
        return;
      }
      if (stepQueued) {
        stepQueued = false;
        requestAnimationFrame(pumpPointerStep);
      }
    } catch (_) {
      if (activePointer && activePointer.seq === op.seq) activePointer = null;
    }
  }

  async function finishPointerOp() {
    if (!activePointer) return;
    const op = activePointer;
    activePointer = null;
    stepQueued = false;
    try {
      if (op.el.hasPointerCapture(op.pointerId)) op.el.releasePointerCapture(op.pointerId);
    } catch (_) {}
    if (op.started) {
      const a = api();
      if (a) {
        try {
          await a.end_pointer_op(op.seq);
        } catch (_) {}
      }
    }
  }

  function onPointerDownOp(el, edge, e, requireThreshold) {
    if (e.button !== 0 || isModeMorphing) return;
    e.preventDefault();
    e.stopPropagation();
    closeContextMenu();
    if (!api()) return;
    try {
      el.setPointerCapture(e.pointerId);
    } catch (_) {}
    const op = {
      seq: ++pointerOpSeq,
      el,
      edge,
      pointerId: e.pointerId,
      started: false,
      requireThreshold: !!requireThreshold,
      startX: e.clientX,
      startY: e.clientY,
    };
    activePointer = op;
    if (!op.requireThreshold) {
      engagePointerOp(op);
    }
  }

  function onPointerMoveOp(el, e) {
    if (!activePointer || activePointer.el !== el) return;
    if (!activePointer.started) {
      const dx = e.clientX - activePointer.startX;
      const dy = e.clientY - activePointer.startY;
      if (dx * dx + dy * dy < 16) return; // 4px deadzone avoids accidental drag on dblclick
      stepQueued = true;
      engagePointerOp(activePointer);
      return;
    }
    if (stepInFlight) stepQueued = true;
    else requestAnimationFrame(pumpPointerStep);
  }

  document.querySelectorAll("[data-resize]").forEach((el) => {
    el.addEventListener("pointerdown", (e) => onPointerDownOp(el, el.dataset.resize, e, false));
    el.addEventListener("pointermove", (e) => onPointerMoveOp(el, e));
    el.addEventListener("pointerup", () => {
      if (activePointer && activePointer.el === el) finishPointerOp();
    });
    el.addEventListener("pointercancel", () => {
      if (activePointer && activePointer.el === el) finishPointerOp();
    });
  });

  const dragBar = document.getElementById("drag-bar");
  dragBar.addEventListener("pointerdown", (e) => {
    if (e.target.closest("button")) return;
    onPointerDownOp(dragBar, "move", e, true);
  });
  dragBar.addEventListener("pointermove", (e) => onPointerMoveOp(dragBar, e));
  dragBar.addEventListener("pointerup", () => {
    if (activePointer && activePointer.el === dragBar) finishPointerOp();
  });
  dragBar.addEventListener("pointercancel", () => {
    if (activePointer && activePointer.el === dragBar) finishPointerOp();
  });

  // ---- Pure GPU Composited Mode Transition (synchronized viewport wait + zero flicker) ----
  function waitMs(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }
  function nextFrame() {
    return new Promise((r) => requestAnimationFrame(() => r()));
  }

  function waitForTransition(el, propName, fallbackMs) {
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(tid);
        el.removeEventListener("transitionend", onEnd);
        resolve();
      };
      const onEnd = (ev) => {
        if (ev.target === el && (!propName || ev.propertyName === propName)) finish();
      };
      const tid = setTimeout(finish, fallbackMs);
      el.addEventListener("transitionend", onEnd);
    });
  }

  function waitForViewportSize(targetW, targetH, timeoutMs = 180) {
    if (!targetW || !targetH) return nextFrame();
    const matches = () =>
      Math.abs(window.innerWidth - targetW) <= 3 && Math.abs(window.innerHeight - targetH) <= 3;
    if (matches()) return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(tid);
        window.removeEventListener("resize", check);
        resolve();
      };
      const check = () => {
        if (matches()) finish();
      };
      const tick = () => {
        if (done) return;
        if (matches()) finish();
        else requestAnimationFrame(tick);
      };
      const tid = setTimeout(finish, timeoutMs);
      window.addEventListener("resize", check);
      requestAnimationFrame(tick);
    });
  }

  function clearGpuClasses() {
    shell.classList.remove("gpu-out", "gpu-in-prep", "gpu-in");
    shell.style.transformOrigin = "";
  }

  async function smoothSwitchMode(targetMode) {
    if (isModeMorphing) return;
    const a = api();
    if (!a) return;
    if (!targetMode) {
      targetMode = hostState.mode === "expanded" ? "compact" : "expanded";
    }
    if (targetMode === hostState.mode) return;

    await finishPointerOp();
    isModeMorphing = true;
    closeContextMenu();
    try {
      // 1. Predict exact anchor corner so exit & enter directions always match
      let origin = "right top";
      try {
        const predicted = await a.preview_mode_origin(targetMode);
        if (predicted) origin = predicted;
      } catch (_) {}

      shell.style.transformOrigin = origin;
      shell.classList.remove("gpu-in-prep", "gpu-in");
      shell.classList.add("gpu-out");
      await waitForTransition(shell, "opacity", 130);

      // 2. While fully transparent, atomically resize Win32 window once
      const info = await a.switch_mode_window(targetMode);
      if (!info) {
        clearGpuClasses();
        return;
      }

      shell.classList.remove("gpu-out");
      shell.classList.add("gpu-in-prep");
      shell.style.transformOrigin = info.origin || origin;

      // Wait until Edge WebView2 process actually commits the new viewport size (zero mid-anim jump!)
      await waitForViewportSize(info.target_lw, info.target_lh, 180);

      if (info.wallpaper) applyWallpaperSync(info.wallpaper);
      if (info.state) hostState = Object.assign({}, hostState, info.state);
      applyState();

      // Let Chromium rasterize the final 1:1 DOM/SVG once while still opacity: 0
      await nextFrame();
      void shell.offsetWidth;

      // 3. Pure GPU compositor spring pop-in (only transform + opacity!)
      shell.classList.remove("gpu-in-prep");
      shell.classList.add("gpu-in");
      await waitForTransition(shell, "transform", 270);
    } finally {
      clearGpuClasses();
      isModeMorphing = false;
      // Flush any state/data updates queued during the 350ms transition
      if (pendingHostState) {
        const s = pendingHostState;
        pendingHostState = null;
        hostState = Object.assign({}, hostState, s);
        applyState();
      }
      if (pendingTokenData) {
        const d = pendingTokenData;
        pendingTokenData = null;
        tokenData = d;
        renderData();
      }
    }
  }

  window.triggerSmoothMode = (mode) => {
    smoothSwitchMode(mode);
  };

  dragBar.addEventListener("dblclick", (e) => {
    if (e.target.closest("button")) return;
    smoothSwitchMode();
  });

  document.querySelectorAll(".top-actions button").forEach((btn) => {
    btn.addEventListener("pointerdown", (e) => e.stopPropagation());
  });

  // ---- Top Bar Buttons ----
  async function callStateAction(fn) {
    const a = api();
    if (!a) return;
    try {
      const st = await fn(a);
      if (st && typeof st === "object" && "mode" in st) {
        window.onHostState(st);
      }
    } catch (err) {
      console.error("Action failed:", err);
    }
  }

  document.getElementById("btn-refresh").addEventListener("click", () => {
    const a = api();
    if (a) a.refresh();
  });
  document.getElementById("btn-mode").addEventListener("click", () => smoothSwitchMode());
  document.getElementById("btn-close").addEventListener("click", () => {
    const a = api();
    if (a) a.quit_app();
  });
  document.getElementById("btn-history").addEventListener("click", () =>
    callStateAction((a) => a.toggle_include_history())
  );
  document.getElementById("btn-theme").addEventListener("click", () =>
    callStateAction((a) => a.cycle_glass_theme())
  );
  document.getElementById("btn-open-html").addEventListener("click", () => {
    const a = api();
    if (a) a.open_desktop_dashboard();
  });

  document.querySelectorAll("#exp-range-group .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      expRange = btn.dataset.range;
      document.querySelectorAll("#exp-range-group .seg-btn").forEach((b) =>
        b.classList.toggle("active", b === btn)
      );
      selExpDay = null;
      renderExpandedTrend();
    });
  });

  // ---- Custom Liquid Glass Context Menu ----
  function closeContextMenu() {
    ctxMenu.hidden = true;
  }

  shell.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    syncContextMenuLabels();
    ctxMenu.hidden = false;
    const mw = ctxMenu.offsetWidth || 184;
    const mh = ctxMenu.offsetHeight || 240;
    const x = Math.min(e.clientX, window.innerWidth - mw - 8);
    const y = Math.min(e.clientY, window.innerHeight - mh - 8);
    ctxMenu.style.left = `${Math.max(8, x)}px`;
    ctxMenu.style.top = `${Math.max(8, y)}px`;
  });

  document.addEventListener("mousedown", (e) => {
    if (!ctxMenu.hidden && !ctxMenu.contains(e.target)) {
      closeContextMenu();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeContextMenu();
    if (e.key === "F5") {
      e.preventDefault();
      const a = api();
      if (a) a.refresh();
    }
  });

  ctxMenu.addEventListener("click", (e) => {
    const btn = e.target.closest(".ctx-item");
    if (!btn) return;
    const act = btn.dataset.action;
    closeContextMenu();
    const a = api();
    if (!a) return;
    if (act === "refresh") a.refresh();
    else if (act === "toggle-mode") smoothSwitchMode();
    else if (act === "toggle-history") callStateAction((x) => x.toggle_include_history());
    else if (act === "cycle-theme") callStateAction((x) => x.cycle_glass_theme());
    else if (act === "open-dashboard") a.open_desktop_dashboard();
    else if (act === "reset-geo") callStateAction((x) => x.reset_geometry());
    else if (act === "toggle-autostart") callStateAction((x) => x.toggle_autostart());
    else if (act === "quit") a.quit_app();
  });

  function syncContextMenuLabels() {
    document.getElementById("ctx-mode-text").textContent =
      hostState.mode === "expanded" ? "收起为紧凑模式" : "展开详细视图";
    document.getElementById("ctx-chk-hist").textContent = hostState.include_history ? "✓" : "";
    document.getElementById("ctx-chk-auto").textContent = hostState.autostart ? "✓" : "";
    const themeNames = { dark: "深色", light: "浅色", auto: "跟随系统" };
    document.getElementById("ctx-theme-val").textContent = themeNames[hostState.glass_theme] || "深色";
  }

  // ---- Apply Host State ----
  function applyState() {
    document.documentElement.dataset.theme = hostState.effective_theme || "dark";
    document.documentElement.dataset.mode = hostState.mode || "compact";
    if (hostState.wallpaper) applyWallpaperSync(hostState.wallpaper);

    const scopePill = document.getElementById("scope-pill");
    scopePill.hidden = !hostState.include_history;
    scopePill.textContent = "含 Claude";
    scopePill.classList.toggle("with-hist", !!hostState.include_history);

    const histBtn = document.getElementById("btn-history");
    histBtn.classList.toggle("active", !!hostState.include_history);

    const dot = document.getElementById("status-dot");
    const refIcon = document.getElementById("icon-refresh");
    dot.classList.toggle("syncing", !!hostState.refreshing);
    refIcon.classList.toggle("spin", !!hostState.refreshing);

    const modeIcon = document.getElementById("icon-expand");
    if (hostState.mode === "expanded") {
      modeIcon.innerHTML =
        `<path d="M11 9H14.5V5.5M9 11H5.5V14.5M14.8 5.2L11 9M5.2 14.8L9 11" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>`;
    } else {
      modeIcon.innerHTML =
        `<path d="M12 4.5H15.5V8M8 15.5H4.5V12M15.3 4.7L11 9M4.7 15.3L9 11" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>`;
    }

    if (!hostState.include_history && expSrc === "cc") {
      expSrc = "all";
    }
    syncContextMenuLabels();
    if (tokenData) renderData();
  }

  // ---- Render All Data ----
  function renderData() {
    if (!tokenData) return;
    if (hostState.mode === "expanded") {
      renderExpanded();
    } else {
      renderCompact();
    }
  }

  function renderCompactBars() {
    if (!tokenData) return;
    const incHist = !!hostState.include_history;
    const barsWrap = document.getElementById("compact-bars");
    const last7 = (tokenData.days || []).slice(-7).map((d) => {
      const cc = incHist ? (d.cc || 0) : 0;
      const cx = d.cx || 0;
      const ag = d.ag || 0;
      const dsh = d.dsh || 0;
      return { day: d.day, cx, ag, dsh, cc, total: cx + ag + dsh + cc };
    });
    const maxV = Math.max(...last7.map((d) => d.total), 1);
    const W = Math.max(180, Math.round(barsWrap.clientWidth || 256));
    const H = Math.max(46, Math.round(barsWrap.clientHeight || 72));
    const padX = 6, padT = 6, padB = 18;
    const cw = W - padX * 2, ch = Math.max(20, H - padT - padB);
    const colW = cw / Math.max(last7.length, 1);
    const barW = Math.max(10, Math.min(26, colW * 0.54));
    const barRx = Math.min(6, barW * 0.28);

    let svg = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">`;
    svg += `<line x1="${padX}" y1="${padT + ch}" x2="${W - padX}" y2="${padT + ch}" stroke="var(--grid-line)" stroke-width="1" />`;

    last7.forEach((d, idx) => {
      const center = padX + colW * idx + colW / 2;
      const x = center - barW / 2;
      let curY = padT + ch;
      const isToday = idx === last7.length - 1;

      const safeDay = escapeHtml(d.day);
      svg += `<g class="bar-hit" data-day="${safeDay}">`;
      svg += `<rect class="bar-hl" x="${(padX + colW * idx + 2).toFixed(1)}" y="${padT}" width="${Math.max(4, colW - 4).toFixed(1)}" height="${ch}" rx="6" fill="var(--fg)" />`;

      for (const [val, col] of [
        [d.cc, "var(--cc)"],
        [d.cx, "var(--cx)"],
        [d.ag, "var(--ag)"],
        [d.dsh, "var(--dsh)"],
      ]) {
        const hRaw = (val / maxV) * ch;
        if (hRaw > 0.5) {
          const h = Math.max(3, hRaw);
          curY -= h;
          const rx = Math.min(barRx, h / 2);
          svg += `<rect x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="${rx.toFixed(1)}" fill="${col}" />`;
        }
      }
      if (d.total === 0) {
        svg += `<rect x="${x.toFixed(1)}" y="${(padT + ch - 2.5).toFixed(1)}" width="${barW.toFixed(1)}" height="2.5" rx="1.2" fill="var(--track-bg)" />`;
      }
      svg += `<text x="${center.toFixed(1)}" y="${H - 3}" text-anchor="middle" font-size="11" fill="${isToday ? "var(--fg)" : "var(--muted)"}" font-weight="${isToday ? "700" : "500"}">${isToday ? "今日" : escapeHtml(d.day.slice(8)) + "日"}</text>`;
      svg += `</g>`;
    });
    svg += `</svg>`;

    barsWrap.innerHTML = svg;
    const byDay = Object.fromEntries(last7.map((d) => [d.day, d]));
    const readout = document.getElementById("compact-hover-readout");
    const sum7 = last7.reduce((s, x) => s + x.total, 0);
    readout.textContent = last7.length ? `7日合计 ${fmtTok(sum7)}` : "";

    barsWrap.querySelectorAll(".bar-hit").forEach((el) => {
      el.addEventListener("mouseenter", () => {
        const d = byDay[el.dataset.day];
        if (!d) return;
        readout.textContent = `${d.day.slice(5)} · ${fmtTok(d.total)}`;
      });
      el.addEventListener("mouseleave", () => {
        readout.textContent = `7日合计 ${fmtTok(sum7)}`;
      });
    });
  }

  function renderCompact() {
    const incHist = !!hostState.include_history;
    const today = tokenData.today || {};
    const yest = tokenData.yesterday || {};
    const todayVal = incHist ? (today.total || 0) : (today.active_total || 0);
    const todayNet = incHist ? (today.total_net || 0) : (today.active_net || 0);
    const yestVal = incHist ? (yest.total || 0) : (yest.active_total || 0);

    const heroLbl = document.getElementById("compact-hero-label");
    heroLbl.title = `更新于 ${shortTime(tokenData.generated_at)} · 昨日 ${fmtTok(yestVal)}`;
    document.getElementById("compact-today-val").textContent = fmtTok(todayVal);
    document.getElementById("compact-today-net").textContent = fmtTok(todayNet);
    document.getElementById("compact-net-chip").title = `不含缓存读取的新输入 + 输出 · 昨日合计 ${fmtTok(yestVal)}`;

    renderCompactBars();

    const sources = incHist ? ["cx", "ag", "dsh", "cc"] : ["cx", "ag", "dsh"];
    const baseTotal = incHist ? (tokenData.grand_total || 1) : (tokenData.active_grand_total || 1);
    const totals = tokenData.totals || {};

    document.getElementById("compact-tools").innerHTML = sources
      .map((src) => {
        const t = totals[src] || { total: 0, net: 0 };
        const ratio = (t.total / baseTotal) * 100;
        const barWidth = t.total > 0 ? Math.max(2, ratio) : 0;
        const m = TOOL_META[src];
        return `
          <div class="tool-row" title="${m.name}：累计 ${fmtTok(t.total)} · 净消耗 ${fmtTok(t.net)}">
            <div class="tool-name">
              <span class="dot" style="background:${m.color}"></span>
              <span>${m.name}</span>
            </div>
            <div class="tool-track">
              <div class="tool-fill" style="width:${barWidth.toFixed(1)}%;background:${m.color}"></div>
            </div>
            <div class="tool-pct">${pct(t.total, baseTotal)}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderExpanded() {
    const incHist = !!hostState.include_history;
    const totals = tokenData.totals || {};
    const tCx = totals.cx || { total: 0, net: 0 };
    const tAg = totals.ag || { total: 0, net: 0 };
    const tDsh = totals.dsh || { total: 0, net: 0 };
    const tCc = totals.cc || { total: 0, net: 0 };
    const today = tokenData.today || {};

    const sumTotal = incHist ? (tokenData.grand_total || 0) : (tokenData.active_grand_total || 0);
    const sumNet = (tokenData.active_net_total || 0) + (incHist ? tCc.net : 0);
    const todayVal = incHist ? (today.total || 0) : (today.active_total || 0);
    const todayNet = incHist ? (today.total_net || 0) : (today.active_net || 0);
    const base = sumTotal || 1;

    const kpis = [
      {
        label: incHist ? "四家累计" : "活跃三家累计",
        color: null,
        val: fmtTok(sumTotal),
        sub: incHist
          ? `净 ${fmtTok(sumNet)} · 今日 ${fmtTok(todayVal)}`
          : `净 ${fmtTok(sumNet)} · 今日 ${fmtTok(todayVal)} (净 ${fmtTok(todayNet)})`,
      },
      {
        label: "Codex",
        color: "var(--cx)",
        val: fmtTok(tCx.total),
        sub: `${pct(tCx.total, base)} · 净 ${fmtTok(tCx.net)}`,
      },
      {
        label: "Antigravity",
        color: "var(--ag)",
        val: fmtTok(tAg.total),
        sub: `${pct(tAg.total, base)} · 净 ${fmtTok(tAg.net)}`,
      },
      {
        label: "DeepSeek",
        color: "var(--dsh)",
        val: fmtTok(tDsh.total),
        sub: `${pct(tDsh.total, base)} · 净 ${fmtTok(tDsh.net)}`,
      },
    ];
    if (incHist) {
      kpis.push({
        label: "Claude",
        color: "var(--cc)",
        val: fmtTok(tCc.total),
        sub: `${pct(tCc.total, base)} · 净 ${fmtTok(tCc.net)}`,
      });
    }

    const kpiGrid = document.getElementById("expanded-kpis");
    kpiGrid.style.setProperty("--kpi-cols", String(kpis.length));
    kpiGrid.innerHTML = kpis
      .map(
        (k) => `
        <div class="glass-inset exp-kpi">
          <div class="exp-kpi-lbl">
            ${k.color ? `<span class="dot" style="background:${k.color}"></span>` : ""}
            <span>${k.label}</span>
          </div>
          <div class="exp-kpi-val">${k.val}</div>
          <div class="exp-kpi-sub" title="${escapeHtml(k.sub)}">${escapeHtml(k.sub)}</div>
        </div>
      `
      )
      .join("");

    const srcs = [
      ["all", "全部"],
      ["cx", "Codex"],
      ["ag", "AG"],
      ["dsh", "DS"],
    ];
    if (incHist) srcs.push(["cc", "Claude"]);
    const srcWrap = document.getElementById("exp-src-group");
    srcWrap.innerHTML = srcs
      .map(
        ([k, lbl]) =>
          `<button class="seg-btn ${expSrc === k ? "active" : ""}" data-src="${k}">${lbl}</button>`
      )
      .join("");
    srcWrap.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        expSrc = btn.dataset.src;
        selExpDay = null;
        srcWrap.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderExpandedTrend();
      });
    });

    renderExpandedTrend();
    renderExpandedModels();
    renderExpandedCache();
  }

  function renderExpandedTrend() {
    if (!tokenData) return;
    const incHist = !!hostState.include_history;
    const allDays = tokenData.days || [];
    const rawList =
      expRange === "7"
        ? allDays.slice(-7)
        : expRange === "14"
        ? allDays.slice(-14)
        : expRange === "30"
        ? allDays.slice(-30)
        : allDays;

    const vals = rawList.map((d) => {
      const cx = expSrc === "all" || expSrc === "cx" ? (d.cx || 0) : 0;
      const ag = expSrc === "all" || expSrc === "ag" ? (d.ag || 0) : 0;
      const dsh = expSrc === "all" || expSrc === "dsh" ? (d.dsh || 0) : 0;
      const cc = incHist && (expSrc === "all" || expSrc === "cc") ? (d.cc || 0) : 0;
      return { day: d.day, raw: d, cx, ag, dsh, cc, total: cx + ag + dsh + cc };
    });

    const maxRaw = Math.max(...vals.map((v) => v.total), 1);
    const yMax = niceAxisMax(maxRaw);

    let peakDay = vals[vals.length - 1]?.day;
    let peakVal = -1;
    vals.forEach((v) => {
      if (v.total > peakVal) {
        peakVal = v.total;
        peakDay = v.day;
      }
    });
    if (!selExpDay || !vals.some((v) => v.day === selExpDay)) selExpDay = peakDay;

    const wrap = document.getElementById("exp-trend-svg");
    const W = Math.max(300, Math.round(wrap.clientWidth || 640));
    const H = Math.max(104, Math.round(wrap.clientHeight || 148));
    const padL = 44, padR = 10, padT = 10, padB = 22;
    const cw = W - padL - padR, ch = Math.max(40, H - padT - padB);
    const colW = cw / Math.max(vals.length, 1);
    const barW = Math.max(4, Math.min(24, colW * 0.62));
    const barRx = Math.min(5, barW * 0.28);
    const ticks = [0, 0.5, 1].map((r) => r * yMax);
    const maxLabels = Math.max(4, Math.floor(cw / 54));
    const labelStep = Math.max(1, Math.ceil(vals.length / maxLabels));

    let svg = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">`;
    ticks.forEach((t) => {
      const y = padT + ch - (t / yMax) * ch;
      svg += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="var(--grid-line)" stroke-dasharray="${t === 0 ? "" : "3 3"}" />`;
      svg += `<text x="${padL - 6}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" font-size="11" fill="var(--muted)">${fmtAxis(t)}</text>`;
    });

    vals.forEach((v, i) => {
      const center = padL + colW * i + colW / 2;
      const x = center - barW / 2;
      let curY = padT + ch;
      const isSel = v.day === selExpDay;

      const safeDay = escapeHtml(v.day);
      svg += `<g class="bar-hit" data-day="${safeDay}" data-sel="${isSel}">`;
      svg += `<rect class="bar-hl" x="${(padL + colW * i + 1).toFixed(1)}" y="${padT}" width="${Math.max(2, colW - 2).toFixed(1)}" height="${ch}" rx="4" fill="var(--fg)" />`;
      for (const [val, col] of [
        [v.cc, "var(--cc)"],
        [v.cx, "var(--cx)"],
        [v.ag, "var(--ag)"],
        [v.dsh, "var(--dsh)"],
      ]) {
        const hRaw = (val / yMax) * ch;
        if (hRaw > 0.4) {
          const h = Math.max(2.4, hRaw);
          curY -= h;
          const rx = Math.min(barRx, h / 2);
          svg += `<rect x="${x.toFixed(1)}" y="${curY.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="${rx.toFixed(1)}" fill="${col}" />`;
        }
      }
      if (i % labelStep === 0 || i === vals.length - 1) {
        svg += `<text x="${center.toFixed(1)}" y="${H - 5}" text-anchor="middle" font-size="11" fill="${isSel ? "var(--fg)" : "var(--muted)"}" font-weight="${isSel ? "700" : "400"}">${escapeHtml(v.day.slice(5))}</text>`;
      }
      svg += `</g>`;
    });
    svg += `</svg>`;

    wrap.innerHTML = svg;
    const byDay = Object.fromEntries(vals.map((v) => [v.day, v]));

    const showDay = (d) => {
      const readoutEl = document.getElementById("exp-day-readout");
      if (!d) {
        readoutEl.textContent = "";
        return;
      }
      const bits = [`<strong>${escapeHtml(d.day)}</strong>`, `合计 <strong>${fmtTok(d.total)}</strong>`];
      if (d.cx) bits.push(`CX ${fmtTok(d.cx)}`);
      if (d.ag) bits.push(`AG ${fmtTok(d.ag)}`);
      if (d.dsh) bits.push(`DS ${fmtTok(d.dsh)}`);
      if (incHist && d.cc) bits.push(`CC ${fmtTok(d.cc)}`);
      readoutEl.innerHTML = bits.join(" · ");
    };

    wrap.querySelectorAll(".bar-hit").forEach((el) => {
      const pick = () => {
        selExpDay = el.dataset.day;
        wrap.querySelectorAll(".bar-hit").forEach((n) => {
          n.dataset.sel = n.dataset.day === selExpDay ? "true" : "false";
        });
        showDay(byDay[selExpDay]);
      };
      el.addEventListener("mouseenter", pick);
      el.addEventListener("click", pick);
    });
    showDay(byDay[selExpDay]);
  }

  function renderExpandedModels() {
    const incHist = !!hostState.include_history;
    const list = (tokenData.models || []).filter((m) => incHist || m.src !== "cc").slice(0, 6);
    const maxV = list[0]?.total || 1;
    document.getElementById("exp-models-sub").textContent = "Top 6";
    document.getElementById("exp-models-list").innerHTML = list
      .map((m) => {
        const meta = TOOL_META[m.src] || TOOL_META.cx;
        const safeName = escapeHtml(m.model);
        return `
          <div class="exp-model-row" title="${safeName} (${fmtTok(m.total)})">
            <div class="exp-model-name">
              <span class="dot" style="background:${meta.color}"></span>
              <span style="overflow:hidden;text-overflow:ellipsis;">${safeName}</span>
            </div>
            <div class="tool-track">
              <div class="tool-fill" style="width:${Math.max(3, (m.total / maxV) * 100).toFixed(1)}%;background:${meta.color}"></div>
            </div>
            <div class="exp-model-val">${fmtTok(m.total)}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderExpandedCache() {
    const incHist = !!hostState.include_history;
    const totals = tokenData.totals || {};
    const items = [
      { key: "cx", name: "Codex" },
      { key: "ag", name: "Antigravity" },
      { key: "dsh", name: "DeepSeek" },
    ];
    if (incHist) items.push({ key: "cc", name: "Claude" });

    document.getElementById("exp-cache-list").innerHTML = items
      .map(({ key, name }) => {
        const t = totals[key] || { detailed_total: 0, cache_read: 0, cache_write: 0, new_in: 0, out: 0, net: 0 };
        const base = t.detailed_total || 1;
        const pCR = (t.cache_read / base) * 100;
        const pCW = (t.cache_write / base) * 100;
        const pNI = (t.new_in / base) * 100;
        const pOU = (t.out / base) * 100;
        return `
          <div class="cache-item">
            <div class="cache-head">
              <span>${name}</span>
              <span class="cache-hit">命中 ${pCR.toFixed(1)}% · 净 ${fmtTok(t.net)}</span>
            </div>
            <div class="cache-bar">
              ${t.cache_read > 0 ? `<div style="width:${pCR.toFixed(2)}%;background:var(--c-cache)" title="缓存读 ${fmtTok(t.cache_read)}"></div>` : ""}
              ${t.cache_write > 0 ? `<div style="width:${Math.max(1, pCW).toFixed(2)}%;background:var(--c-write)" title="缓存写 ${fmtTok(t.cache_write)}"></div>` : ""}
              ${t.new_in > 0 ? `<div style="width:${Math.max(1, pNI).toFixed(2)}%;background:var(--c-newin)" title="新输入 ${fmtTok(t.new_in)}"></div>` : ""}
              ${t.out > 0 ? `<div style="width:${Math.max(1, pOU).toFixed(2)}%;background:var(--c-out)" title="输出 ${fmtTok(t.out)}"></div>` : ""}
            </div>
          </div>
        `;
      })
      .join("");
  }

  // ---- Host Callbacks (queue updates during mode transitions so animation never glitches) ----
  window.onHostState = (state) => {
    if (!state) return;
    if (isModeMorphing) {
      pendingHostState = Object.assign({}, pendingHostState || {}, state);
      return;
    }
    hostState = Object.assign({}, hostState, state);
    applyState();
  };

  window.onTokenData = (data) => {
    if (!data) return;
    if (isModeMorphing) {
      pendingTokenData = data;
      return;
    }
    tokenData = data;
    renderData();
  };

  window.onWidgetBlur = () => {
    closeContextMenu();
    finishPointerOp();
  };

  window.onWallpaperSync = (wp) => {
    applyWallpaperSync(wp);
  };

  async function bootstrap() {
    const a = api();
    if (!a) return;
    try {
      const payload = await a.get_initial_payload();
      if (payload && payload.state) {
        hostState = Object.assign({}, hostState, payload.state);
      }
      if (payload && payload.data) {
        tokenData = payload.data;
      }
      applyState();
    } catch (err) {
      console.error("Bootstrap error:", err);
    }
  }

  // ---- Re-render ONLY 1:1 SVGs when user resizes widget (zero unnecessary DOM rebuild) ----
  let resizeRaf = 0;
  const ro = new ResizeObserver(() => {
    if (!tokenData || isModeMorphing) return;
    if (resizeRaf) cancelAnimationFrame(resizeRaf);
    resizeRaf = requestAnimationFrame(() => {
      if (hostState.mode === "expanded") renderExpandedTrend();
      else renderCompactBars();
    });
  });
  ro.observe(document.getElementById("compact-bars"));
  ro.observe(document.getElementById("exp-trend-svg"));

  if (window.pywebview && window.pywebview.api) {
    bootstrap();
  } else {
    window.addEventListener("pywebviewready", bootstrap);
  }
})();
