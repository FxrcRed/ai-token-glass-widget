import ctypes
import importlib.util
import json
import os
from pathlib import Path
import queue
import threading
import time
import webbrowser

import webview

from config_store import APP_DIR, ConfigStore, MAX_SIZES, MIN_SIZES
from tray import WidgetTray
from wallpaper_blur import WallpaperBlurCache
import win32_glass as wg

COLLECTOR_SCRIPT_ENV = "TOKEN_GLASS_COLLECTOR_SCRIPT"
UI_DIR = os.path.join(APP_DIR, "ui")
UI_INDEX_PATH = os.path.join(UI_DIR, "index.html")
UI_INDEX_URI = Path(UI_INDEX_PATH).resolve().as_uri()
WALLPAPER_BLUR_PATH = os.path.join(UI_DIR, "wallpaper_blur.jpg")
WINDOW_TITLE = "AI Token 液态玻璃小组件"
LOG_PATH = os.path.join(APP_DIR, "widget.log")
LOG_MAX_BYTES = 512 * 1024
_LOG_LOCK = threading.Lock()


def _log_error(msg: str):
    try:
        with _LOG_LOCK:
            if os.path.isfile(LOG_PATH) and os.path.getsize(LOG_PATH) > LOG_MAX_BYTES:
                try:
                    with open(LOG_PATH, "rb") as rf:
                        rf.seek(-LOG_MAX_BYTES // 2, os.SEEK_END)
                        tail = rf.read()
                    with open(LOG_PATH, "wb") as wf:
                        wf.write(tail)
                except Exception:
                    pass
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _load_collector_module():
    override = os.environ.get(COLLECTOR_SCRIPT_ENV, "").strip()
    if override:
        target = os.path.abspath(os.path.expanduser(override))
        spec = importlib.util.spec_from_file_location("daily_token_collector", target)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load collector script: {target}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    import collect_token_usage

    return collect_token_usage


def _attach_desktop_bottom_hook(form):
    """Subclass WinForms HWND to intercept WM_WINDOWPOSCHANGING and lock Z-order permanently to HWND_BOTTOM."""
    import System.Windows.Forms as WinForms

    class DesktopBottomHook(WinForms.NativeWindow):
        def WndProc(self, m):
            if m.Msg == wg.WM_WINDOWPOSCHANGING:
                try:
                    ptr = int(m.LParam.ToInt64())
                    if ptr:
                        wp = ctypes.cast(ptr, ctypes.POINTER(wg.WINDOWPOS)).contents
                        wp.hwndInsertAfter = wg.HWND_BOTTOM
                        wp.flags = wp.flags & (~wg.SWP_NOZORDER)
                except Exception:
                    pass
            super().WndProc(m)

    hook = DesktopBottomHook()
    hook.AssignHandle(form.Handle)
    return hook


class WidgetController:
    def __init__(self, config: ConfigStore):
        self.config = config
        if self.config.get("always_on_top"):
            self.config.update(always_on_top=False)

        self.collector_mod = _load_collector_module()
        self.collector = self.collector_mod.IncrementalTokenCollector()
        self.wp_cache = WallpaperBlurCache(WALLPAPER_BLUR_PATH)
        self.wp_meta = self.wp_cache.ensure_blurred()

        self.window = None
        self.tray = None
        self.latest_data = None

        self._stop_event = threading.Event()
        self._loaded_event = threading.Event()
        self._refresh_lock = threading.Lock()
        self._refresh_flag_lock = threading.Lock()
        self._is_refreshing = False
        self._suppress_geo_save = False
        self._geo_lock = threading.Lock()
        self._geo_timer = None
        self._mode_gen = 0
        self._hwnd = 0
        self._form = None
        self._bottom_hook = None
        self._nav_guard_attached = False
        self._nav_handler = None
        self._new_win_handler = None
        self._cleanup_lock = threading.Lock()
        self._cleaned_up = False
        self._expand_anchor = None

        self._drag_lock = threading.Lock()
        self._drag_ctx = None

        # Dedicated JS push worker thread: never call window.evaluate_js() on the WinForms UI thread!
        self._js_queue = queue.Queue()
        self._js_thread = threading.Thread(target=self._js_push_worker, daemon=True, name="JsPushWorker")
        self._js_thread.start()

    def _js_push_worker(self):
        while not self._stop_event.is_set():
            try:
                script = self._js_queue.get(timeout=0.4)
            except queue.Empty:
                continue
            if script is None:
                break
            if self.window is not None and not self._stop_event.is_set():
                try:
                    self.window.evaluate_js(script)
                except Exception:
                    pass

    def _push_js(self, script: str):
        if self._stop_event.is_set():
            return
        self._js_queue.put(script)

    def _cancel_geo_timer(self):
        with self._geo_lock:
            if self._geo_timer is not None:
                self._geo_timer.cancel()
                self._geo_timer = None

    # ---- WinForms UI thread dispatch ----
    def _invoke_ui(self, fn, async_call=True):
        form = self._form
        if form is None:
            return
        try:
            import System.Windows.Forms as WinForms

            if form.IsDisposed:
                return
            invoker = WinForms.MethodInvoker(fn)
            if form.InvokeRequired:
                if async_call:
                    form.BeginInvoke(invoker)
                else:
                    form.Invoke(invoker)
            else:
                fn()
        except Exception as exc:
            _log_error(f"_invoke_ui error: {exc}")

    def _get_scale(self) -> float:
        if self._hwnd:
            return wg.get_dpi_scale(self._hwnd)
        return 1.0

    def _effective_dark(self) -> bool:
        pref = self.config.get("glass_theme", "dark")
        if pref == "dark":
            return True
        if pref == "light":
            return False
        return wg.is_windows_dark_mode()

    def _get_wallpaper_alignment(self, override_px=None, override_py=None):
        scale = self._get_scale()
        sw = self.wp_meta.get("screen_w", 1920)
        sh = self.wp_meta.get("screen_h", 1080)
        if override_px is not None and override_py is not None:
            lx = round(override_px / scale, 2)
            ly = round(override_py / scale, 2)
        elif self._hwnd:
            px, py, _, _ = wg.get_window_rect(self._hwnd)
            lx = round(px / scale, 2)
            ly = round(py / scale, 2)
        else:
            lx = float(self.config.get("x") or 0)
            ly = float(self.config.get("y") or 0)
        return {
            "ok": bool(self.wp_meta.get("ok")),
            "version": self.wp_meta.get("version", 0),
            "screen_lw": round(sw / scale, 2),
            "screen_lh": round(sh / scale, 2),
            "win_lx": lx,
            "win_ly": ly,
        }

    def _push_wallpaper_alignment(self, override_px=None, override_py=None):
        wp = self._get_wallpaper_alignment(override_px, override_py)
        payload = json.dumps(wp, ensure_ascii=False)
        self._push_js(f"window.onWallpaperSync && window.onWallpaperSync({payload})")

    def _apply_initial_glass(self):
        if not self._hwnd or self._form is None:
            return
        from System.Drawing import Color

        try:
            self._form.BackColor = Color.FromArgb(0, 0, 0)
            if hasattr(self._form, "webview") and self._form.webview is not None:
                self._form.webview.DefaultBackgroundColor = Color.Transparent
        except Exception:
            pass
        wg.apply_per_pixel_glass(self._hwnd)
        wg.hide_from_taskbar_and_alttab(self._hwnd)

    def _clear_size_bounds(self):
        if self._form is None or self._form.IsDisposed:
            return
        from System.Drawing import Size

        self._form.MinimumSize = Size(0, 0)
        self._form.MaximumSize = Size(0, 0)

    def _apply_size_bounds(self, mode: str):
        if self._form is None or self._form.IsDisposed:
            return
        from System.Drawing import Size

        scale = self._get_scale()
        min_w, min_h = MIN_SIZES[mode]
        max_w, max_h = MAX_SIZES[mode]
        self._form.MinimumSize = Size(0, 0)
        self._form.MaximumSize = Size(int(round(max_w * scale)), int(round(max_h * scale)))
        self._form.MinimumSize = Size(int(round(min_w * scale)), int(round(min_h * scale)))

    def _attach_navigation_guard(self):
        """Harden WebView2: lock navigation to index.html, disable external drop, popups, and accidental zoom."""
        if self._nav_guard_attached or self._form is None:
            return
        try:
            wv = getattr(self._form, "webview", None)
            if wv is None:
                return
            try:
                wv.AllowExternalDrop = False
            except Exception:
                pass
            core = getattr(wv, "CoreWebView2", None)
            if core is None:
                return
            allowed_uri = UI_INDEX_URI.lower()

            def _on_nav_starting(sender, args):
                try:
                    uri = str(getattr(args, "Uri", "") or "")
                    base_uri = uri.split("#", 1)[0].split("?", 1)[0].lower()
                    if base_uri != allowed_uri:
                        args.Cancel = True
                except Exception:
                    pass

            def _on_new_window(sender, args):
                try:
                    args.Handled = True
                except Exception:
                    pass

            # Retain strong references to delegates so Pythonnet GC never collects them
            self._nav_handler = _on_nav_starting
            self._new_win_handler = _on_new_window
            core.NavigationStarting += self._nav_handler
            core.NewWindowRequested += self._new_win_handler

            settings = getattr(core, "Settings", None)
            if settings is not None:
                for attr, val in (
                    ("IsZoomControlEnabled", False),
                    ("IsPinchZoomEnabled", False),
                    ("IsStatusBarEnabled", False),
                    ("AreDefaultContextMenusEnabled", False),
                ):
                    try:
                        setattr(settings, attr, val)
                    except Exception:
                        pass

            self._nav_guard_attached = True
        except Exception as exc:
            _log_error(f"Navigation guard attach skipped: {exc}")

    def _setup_native_window_early(self):
        """Attach desktop-bottom lock, hide taskbar icon, and place window as early as HWND exists."""
        if self.window is None:
            return
        form = None
        for _ in range(600):
            if self._stop_event.is_set():
                return
            cand = getattr(self.window, "native", None)
            if cand is not None:
                try:
                    if cand.IsHandleCreated:
                        form = cand
                        break
                except Exception:
                    form = cand
                    break
            time.sleep(0.03)
        if form is None:
            _log_error("Timed out waiting for pywebview native form handle.")
            return
        self._form = form
        self._hwnd = int(form.Handle.ToInt64())

        def init_on_ui():
            import System.Windows.Forms as WinForms

            # Subclass WM_WINDOWPOSCHANGING so clicks/focus NEVER raise widget over other apps
            try:
                self._bottom_hook = _attach_desktop_bottom_hook(form)
            except Exception as exc:
                _log_error(f"Bottom hook attach failed: {exc}")

            def on_sys_theme_change():
                self._apply_initial_glass()
                self._push_state()

            form.update_title_bar_theme = on_sys_theme_change
            self._apply_size_bounds(self.config.get("mode", "compact"))
            self._place_initial_window()
            self._apply_initial_glass()
            wg.pin_to_desktop_bottom(self._hwnd)

            def on_size_changed(sender, e):
                if form.WindowState == WinForms.FormWindowState.Minimized:
                    def _recover():
                        time.sleep(0.14)

                        def _do_restore():
                            try:
                                if not form.IsDisposed and form.WindowState == WinForms.FormWindowState.Minimized:
                                    form.WindowState = WinForms.FormWindowState.Normal
                                    wg.pin_to_desktop_bottom(self._hwnd)
                                    self._push_wallpaper_alignment()
                            except Exception:
                                pass

                        self._invoke_ui(_do_restore)

                    threading.Thread(target=_recover, daemon=True).start()
                    return
                if not self._suppress_geo_save and self._drag_ctx is None:
                    self._schedule_geometry_save()

            def on_location_changed(sender, e):
                if self._suppress_geo_save or self._drag_ctx is not None:
                    return
                if form.WindowState == WinForms.FormWindowState.Minimized:
                    return
                self._push_wallpaper_alignment()
                self._schedule_geometry_save()

            def on_deactivate(sender, e):
                wg.pin_to_desktop_bottom(self._hwnd)
                self._push_js("window.onWidgetBlur && window.onWidgetBlur()")

            form.LocationChanged += on_location_changed
            form.SizeChanged += on_size_changed
            form.Deactivate += on_deactivate

        self._invoke_ui(init_on_ui, async_call=False)

    def _place_initial_window(self):
        if not self._hwnd:
            return
        scale = self._get_scale()
        mode = self.config.get("mode", "compact")
        w, h = self.config.get_mode_size(mode)
        pw, ph = int(round(w * scale)), int(round(h * scale))

        saved_x = self.config.get("x")
        saved_y = self.config.get("y")
        if saved_x is None or saved_y is None:
            wa = wg.get_monitor_work_area_for_window(self._hwnd)
            wa_l, wa_t, wa_r, wa_b = wa
            margin = int(round(24 * scale))
            px = wa_r - pw - margin
            py = wa_t + margin
        else:
            px = int(round(saved_x * scale))
            py = int(round(saved_y * scale))
            wa = wg.get_monitor_work_area_for_point(px + pw // 2, py + ph // 2)
        px, py = wg.clamp_position_to_work_area(px, py, pw, ph, wa)

        self._suppress_geo_save = True
        try:
            wg.set_window_bounds(self._hwnd, px, py, pw, ph)
        finally:
            self._suppress_geo_save = False
        self._push_wallpaper_alignment(px, py)

    def _schedule_geometry_save(self):
        with self._geo_lock:
            if self._geo_timer is not None:
                self._geo_timer.cancel()
            gen = self._mode_gen
            timer = threading.Timer(0.35, self._persist_current_geometry, kwargs={"expected_gen": gen})
            timer.daemon = True
            self._geo_timer = timer
            timer.start()

    def _persist_current_geometry(self, override_rect=None, override_mode=None, expected_gen=None):
        if expected_gen is not None:
            with self._geo_lock:
                if expected_gen != self._mode_gen:
                    return
        if override_rect is not None:
            px, py, pw, ph = override_rect
        elif self._hwnd:
            px, py, pw, ph = wg.get_window_rect(self._hwnd)
        else:
            return
        if pw <= 0 or ph <= 0:
            return
        scale = self._get_scale()
        lx = int(round(px / scale))
        ly = int(round(py / scale))
        lw = int(round(pw / scale))
        lh = int(round(ph / scale))
        mode = override_mode or self.config.get("mode", "compact")
        self.config.update(
            x=lx,
            y=ly,
            **{f"{mode}_width": lw, f"{mode}_height": lh},
        )

    def _infer_anchor_from_rect(self, x: int, y: int, w: int, h: int, wa):
        ml, mt, mr, mb = wa
        dist_left = abs(x - ml)
        dist_right = abs(mr - (x + w))
        dist_top = abs(y - mt)
        dist_bottom = abs(mb - (y + h))
        return {
            "right": dist_right <= dist_left,
            "bottom": dist_bottom < dist_top,
        }

    # ---- Smooth Pointer-Capture Move & 8-Direction Resize (Synchronized, Zero Wallpaper Phase Lag) ----
    def begin_pointer_op(self, edge: str, seq=None):
        if not self._hwnd or edge not in wg.VALID_POINTER_EDGES:
            return False
        self._cancel_geo_timer()
        mx, my = wg.get_cursor_pos()
        wx, wy, ww, wh = wg.get_window_rect(self._hwnd)
        if ww <= 0 or wh <= 0:
            return False
        scale = self._get_scale()
        mode = self.config.get("mode", "compact")
        min_w, min_h = MIN_SIZES[mode]
        max_w, max_h = MAX_SIZES[mode]
        wa = wg.get_monitor_work_area_for_window(self._hwnd)
        with self._drag_lock:
            self._drag_ctx = {
                "seq": seq,
                "edge": edge,
                "mode": mode,
                "start_mx": mx,
                "start_my": my,
                "start_x": wx,
                "start_y": wy,
                "start_w": ww,
                "start_h": wh,
                "min_w": int(round(min_w * scale)),
                "min_h": int(round(min_h * scale)),
                "max_w": int(round(max_w * scale)),
                "max_h": int(round(max_h * scale)),
                "wa": wa,
            }
        return True

    def step_pointer_op(self):
        with self._drag_lock:
            ctx = self._drag_ctx
        if not ctx or not self._hwnd:
            return None

        mx, my = wg.get_cursor_pos()
        dx = mx - ctx["start_mx"]
        dy = my - ctx["start_my"]
        edge = ctx["edge"]
        ml, mt, mr, mb = ctx["wa"]

        x = ctx["start_x"]
        y = ctx["start_y"]
        w = ctx["start_w"]
        h = ctx["start_h"]
        min_w, max_w = ctx["min_w"], ctx["max_w"]
        min_h, max_h = ctx["min_h"], ctx["max_h"]

        if edge == "move":
            # Allow multi-monitor drag across virtual screen while keeping top drag bar always reachable
            vx1, vy1, vx2, vy2 = wg.get_virtual_screen_bounds()
            x = max(vx1, min(x + dx, vx2 - w))
            y = max(vy1, min(y + dy, vy2 - h))
        else:
            right_edge = x + w
            bottom_edge = y + h
            if "e" in edge:
                w = max(min_w, min(max_w, w + dx, mr - x))
            if "s" in edge:
                h = max(min_h, min(max_h, h + dy, mb - y))
            if "w" in edge:
                new_x = max(ml, min(right_edge - min_w, x + dx))
                new_w = min(max_w, right_edge - new_x)
                x = right_edge - new_w
                w = new_w
            if "n" in edge:
                new_y = max(mt, min(bottom_edge - min_h, y + dy))
                new_h = min(max_h, bottom_edge - new_y)
                y = bottom_edge - new_h
                h = new_h

        # Synchronous UI-thread SetWindowPos so wallpaper offset returned below matches exact moved frame
        self._invoke_ui(lambda: wg.set_window_bounds(self._hwnd, x, y, w, h), async_call=False)
        return self._get_wallpaper_alignment(x, y)

    def end_pointer_op(self, seq=None):
        with self._drag_lock:
            ctx = self._drag_ctx
            if ctx is None:
                return False
            if seq is not None and ctx.get("seq") is not None and ctx.get("seq") != seq:
                return False
            self._drag_ctx = None
        if ctx and self._hwnd:
            rect = wg.get_window_rect(self._hwnd)
            if ctx.get("mode") == "expanded":
                wa = wg.get_monitor_work_area_for_window(self._hwnd)
                self._expand_anchor = self._infer_anchor_from_rect(*rect, wa)
            self._persist_current_geometry(override_rect=rect)
            self._push_wallpaper_alignment(rect[0], rect[1])
            return True
        return False

    # ---- State & Data Push ----
    def get_ui_state(self):
        snap = self.config.snapshot()
        snap["always_on_top"] = False
        snap["effective_theme"] = "dark" if self._effective_dark() else "light"
        snap["autostart"] = self.is_autostart_enabled()
        snap["refreshing"] = self._is_refreshing
        snap["wallpaper"] = self._get_wallpaper_alignment()
        return snap

    def _push_state(self):
        payload = json.dumps(self.get_ui_state(), ensure_ascii=False)
        self._push_js(f"window.onHostState && window.onHostState({payload})")

    def _push_data(self):
        if self.latest_data is None:
            return
        payload = json.dumps(self.latest_data, ensure_ascii=False)
        self._push_js(f"window.onTokenData && window.onTokenData({payload})")

    # ---- Mode Origin Prediction & Atomic Window Resize ----
    def _compute_target_geometry(self, target_mode: str):
        x0, y0, w0, h0 = wg.get_window_rect(self._hwnd)
        scale = self._get_scale()
        target_w, target_h = self.config.get_mode_size(target_mode)
        w1, h1 = int(round(target_w * scale)), int(round(target_h * scale))
        wa = wg.get_monitor_work_area_for_window(self._hwnd)
        ml, mt, mr, mb = wa
        pad = int(round(12 * scale))

        w1 = min(w1, max(200, (mr - ml) - pad * 2))
        h1 = min(h1, max(200, (mb - mt) - pad * 2))

        if target_mode == "expanded":
            anchor_right = (x0 + w1) > (mr - pad)
            anchor_bottom = (y0 + h1) > (mb - pad)
        else:
            anc = self._expand_anchor or self._infer_anchor_from_rect(x0, y0, w0, h0, wa)
            anchor_right = bool(anc.get("right"))
            anchor_bottom = bool(anc.get("bottom"))

        x1 = ((x0 + w0) - w1) if anchor_right else x0
        y1 = ((y0 + h0) - h1) if anchor_bottom else y0
        x1 = max(ml + pad, min(x1, mr - pad - w1))
        y1 = max(mt + pad, min(y1, mb - pad - h1))

        ox = "right" if anchor_right else "left"
        oy = "bottom" if anchor_bottom else "top"
        return {
            "x1": int(x1),
            "y1": int(y1),
            "w1": int(w1),
            "h1": int(h1),
            "target_lw": int(round(w1 / scale)),
            "target_lh": int(round(h1 / scale)),
            "anchor_right": anchor_right,
            "anchor_bottom": anchor_bottom,
            "origin": f"{ox} {oy}",
        }

    def preview_mode_origin(self, target_mode: str):
        if target_mode not in ("compact", "expanded") or not self._hwnd:
            return "right top"
        return self._compute_target_geometry(target_mode)["origin"]

    def switch_mode_window(self, target_mode: str):
        """Atomic Win32 window resize while frontend shell is faded out (zero redundant DWM redraws)."""
        if target_mode not in ("compact", "expanded") or not self._hwnd:
            return None
        with self._geo_lock:
            self._mode_gen += 1
            if self._geo_timer is not None:
                self._geo_timer.cancel()
                self._geo_timer = None

        cur_mode = self.config.get("mode", "compact")
        if target_mode == cur_mode:
            x, y, w, h = wg.get_window_rect(self._hwnd)
            scale = self._get_scale()
            return {
                "origin": self.preview_mode_origin(target_mode),
                "target_lw": int(round(w / scale)),
                "target_lh": int(round(h / scale)),
                "state": self.get_ui_state(),
                "wallpaper": self._get_wallpaper_alignment(x, y),
            }

        # Persist current mode's latest size before switching
        self._persist_current_geometry(override_mode=cur_mode)
        geo = self._compute_target_geometry(target_mode)
        x1, y1, w1, h1 = geo["x1"], geo["y1"], geo["w1"], geo["h1"]

        if target_mode == "expanded":
            self._expand_anchor = {
                "right": geo["anchor_right"],
                "bottom": geo["anchor_bottom"],
            }
        else:
            self._expand_anchor = None

        # Persist new mode AND new coordinates immediately so restarting never clips off-screen
        self.config.update(mode=target_mode)
        self._persist_current_geometry(override_rect=(x1, y1, w1, h1), override_mode=target_mode)

        def _apply_once():
            if self._form is None or self._form.IsDisposed:
                return
            self._suppress_geo_save = True
            try:
                self._clear_size_bounds()
                wg.set_window_bounds(self._hwnd, x1, y1, w1, h1)
                self._apply_size_bounds(target_mode)
            finally:
                self._suppress_geo_save = False

        self._invoke_ui(_apply_once, async_call=False)
        if self.tray:
            self.tray.update_menu()

        return {
            "origin": geo["origin"],
            "target_lw": geo["target_lw"],
            "target_lh": geo["target_lh"],
            "state": self.get_ui_state(),
            "wallpaper": self._get_wallpaper_alignment(x1, y1),
        }

    def toggle_mode(self):
        nxt = "compact" if self.config.get("mode") == "expanded" else "expanded"
        self._push_js(f"window.triggerSmoothMode && window.triggerSmoothMode('{nxt}')")
        return self.get_ui_state()

    def toggle_include_history(self, value=None):
        nxt = (not self.config.get("include_history")) if value is None else bool(value)
        self.config.update(include_history=nxt)
        self._push_state()
        if self.tray:
            self.tray.update_menu()
        return self.get_ui_state()

    def set_glass_theme(self, theme: str):
        if theme not in ("dark", "light", "auto"):
            return self.get_ui_state()
        self.config.update(glass_theme=theme)
        self._push_state()
        if self.tray:
            self.tray.update_menu()
        return self.get_ui_state()

    def cycle_glass_theme(self):
        # Toggle directly between visible dark and light glass (one click switches, next click switches back)
        nxt = "light" if self._effective_dark() else "dark"
        return self.set_glass_theme(nxt)

    def is_autostart_enabled(self) -> bool:
        return wg.get_autostart_enabled()

    def toggle_autostart(self):
        target = not wg.get_autostart_enabled()
        wg.set_autostart_enabled(target, os.path.abspath(__file__))
        self._push_state()
        if self.tray:
            self.tray.update_menu()
        return self.get_ui_state()

    def open_desktop_dashboard(self):
        html_path = self.collector_mod.DESKTOP_HTML_PATH
        if not os.path.isfile(html_path):
            self.refresh_sync(write_html=True)
        if os.path.isfile(html_path):
            webbrowser.open(Path(html_path).resolve().as_uri())
        return True

    def reset_geometry(self):
        with self._geo_lock:
            self._mode_gen += 1
            if self._geo_timer is not None:
                self._geo_timer.cancel()
                self._geo_timer = None
        self._expand_anchor = None
        self.config.reset_geometry()

        def _reset_ui():
            self._clear_size_bounds()
            self._place_initial_window()
            self._apply_size_bounds(self.config.get("mode", "compact"))

        self._invoke_ui(_reset_ui, async_call=False)
        self._push_state()
        return self.get_ui_state()

    def refresh_sync(self, write_html=True):
        with self._refresh_lock:
            with self._refresh_flag_lock:
                self._is_refreshing = True
            self._push_state()
            try:
                self.wp_meta = self.wp_cache.ensure_blurred()
                data = self.collector.collect(write_html=write_html)
                self.latest_data = data
            except Exception as exc:
                _log_error(f"refresh_sync error: {exc}")
            finally:
                with self._refresh_flag_lock:
                    self._is_refreshing = False
            self._push_data()
            self._push_state()
            return self.latest_data

    def refresh_async(self, write_html=True):
        with self._refresh_flag_lock:
            if self._is_refreshing:
                return False
            self._is_refreshing = True

        def _run():
            try:
                self.refresh_sync(write_html=write_html)
            except Exception as exc:
                _log_error(f"refresh_async error: {exc}")
                with self._refresh_flag_lock:
                    self._is_refreshing = False

        threading.Thread(target=_run, daemon=True, name="RefreshThread").start()
        return True

    def _background_loop(self):
        try:
            self.refresh_sync(write_html=True)
        except Exception as exc:
            _log_error(f"Initial background refresh error: {exc}")
        while not self._stop_event.is_set():
            interval = int(self.config.get("refresh_seconds", 300))
            if self._stop_event.wait(interval):
                break
            try:
                self.refresh_sync(write_html=True)
            except Exception as exc:
                _log_error(f"Periodic refresh error: {exc}")

    def start_background_services(self):
        # Configure hidden window first (bottom lock + hide taskbar + exact placement + glass)
        self._setup_native_window_early()
        self.tray = WidgetTray(self)
        self.tray.start()
        self._loaded_event.wait(timeout=8.0)
        self._invoke_ui(self._attach_navigation_guard, async_call=False)
        self._push_wallpaper_alignment()
        # Reveal directly at HWND_BOTTOM without activating or flashing above other apps
        self._invoke_ui(lambda: wg.show_window_at_bottom(self._hwnd), async_call=False)
        threading.Thread(target=self._background_loop, daemon=True, name="AutoRefreshLoop").start()

    def cleanup_hooks(self):
        with self._cleanup_lock:
            if self._cleaned_up:
                return
            self._cleaned_up = True
        self._stop_event.set()
        self._js_queue.put(None)
        self._cancel_geo_timer()
        if self._bottom_hook is not None:
            hook = self._bottom_hook
            self._bottom_hook = None
            try:
                self._invoke_ui(lambda: hook.ReleaseHandle(), async_call=False)
            except Exception:
                pass
        if self.tray:
            self.tray.stop()

    def quit_app(self):
        self.cleanup_hooks()
        if self.window:
            try:
                self.window.destroy()
            except Exception:
                pass


class JsBridgeApi:
    """Exposed to frontend via window.pywebview.api.*"""

    def __init__(self, controller: WidgetController):
        self._c = controller

    def get_initial_payload(self):
        data = self._c.latest_data
        if data is None and os.path.isfile(self._c.collector_mod.ARCHIVE_PATH):
            try:
                with open(self._c.collector_mod.ARCHIVE_PATH, "r", encoding="utf-8") as f:
                    arc = json.load(f)
                data = self._c.collector_mod.build_dashboard_data(arc)
            except Exception:
                data = None
        return {
            "state": self._c.get_ui_state(),
            "data": data,
        }

    def begin_pointer_op(self, edge="move", seq=None):
        return self._c.begin_pointer_op(edge, seq=seq)

    def step_pointer_op(self):
        return self._c.step_pointer_op()

    def end_pointer_op(self, seq=None):
        return self._c.end_pointer_op(seq=seq)

    def preview_mode_origin(self, target_mode):
        return self._c.preview_mode_origin(target_mode)

    def switch_mode_window(self, target_mode):
        return self._c.switch_mode_window(target_mode)

    def refresh(self):
        return self._c.refresh_async(write_html=True)

    def toggle_include_history(self):
        return self._c.toggle_include_history()

    def set_glass_theme(self, theme):
        return self._c.set_glass_theme(theme)

    def cycle_glass_theme(self):
        return self._c.cycle_glass_theme()

    def toggle_autostart(self):
        return self._c.toggle_autostart()

    def open_desktop_dashboard(self):
        return self._c.open_desktop_dashboard()

    def reset_geometry(self):
        return self._c.reset_geometry()

    def quit_app(self):
        threading.Thread(target=self._c.quit_app, daemon=True).start()
        return True


def main():
    instance_lock = wg.SingleInstanceLock()
    if not instance_lock.acquire():
        return

    try:
        config = ConfigStore()
        controller = WidgetController(config)
        api = JsBridgeApi(controller)

        mode = config.get("mode", "compact")
        init_w, init_h = config.get_mode_size(mode)
        min_w, min_h = MIN_SIZES[mode]

        window = webview.create_window(
            title=WINDOW_TITLE,
            url=UI_INDEX_URI,
            js_api=api,
            width=init_w,
            height=init_h,
            min_size=(min_w, min_h),
            resizable=True,
            frameless=True,
            transparent=True,
            shadow=False,
            hidden=True,
            on_top=False,
            focus=False,
            background_color="#000000",
        )
        controller.window = window

        window.events.loaded += lambda: controller._loaded_event.set()
        window.events.closed += controller.cleanup_hooks
        cache_dir = os.path.join(APP_DIR, ".webview2_cache")
        os.makedirs(cache_dir, exist_ok=True)
        webview.start(
            func=controller.start_background_services,
            gui="edgechromium",
            debug=False,
            private_mode=False,
            storage_path=cache_dir,
        )
    except Exception as exc:
        import traceback

        _log_error(f"Fatal error: {exc}\n{traceback.format_exc()}")
        raise
    finally:
        instance_lock.release()


if __name__ == "__main__":
    main()
