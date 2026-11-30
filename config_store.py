import json
import math
import os
import threading

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "widget_config.json")

DEFAULT_CONFIG = {
    "mode": "compact",          # "compact" | "expanded"
    "x": None,                  # logical saved pos; None => top-right corner
    "y": None,
    "compact_width": 300,
    "compact_height": 300,
    "expanded_width": 700,
    "expanded_height": 560,
    "always_on_top": False,     # Desktop-only mode
    "include_history": False,   # False => active 3 tools only, True => include Claude archive
    "glass_theme": "dark",      # "dark" | "light" | "auto"
    "refresh_seconds": 300,     # 5 minutes background incremental refresh
}

MIN_SIZES = {
    "compact": (292, 292),
    "expanded": (640, 500),
}
MAX_SIZES = {
    "compact": (620, 560),
    "expanded": (1180, 920),
}


class ConfigStore:
    def __init__(self, path=CONFIG_PATH):
        self.path = path
        self._lock = threading.Lock()
        self.data = dict(DEFAULT_CONFIG)
        self.load()

    def load(self):
        with self._lock:
            if os.path.isfile(self.path):
                try:
                    with open(self.path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        for k, v in loaded.items():
                            if k in DEFAULT_CONFIG:
                                self.data[k] = v
                except Exception:
                    pass
            self._sanitize_locked()

    def _sanitize_locked(self):
        if self.data.get("mode") not in ("compact", "expanded"):
            self.data["mode"] = "compact"
        if self.data.get("glass_theme") not in ("dark", "light", "auto"):
            self.data["glass_theme"] = "dark"
        self.data["always_on_top"] = False
        for coord_k in ("x", "y"):
            val = self.data.get(coord_k)
            if val is None:
                continue
            if isinstance(val, bool):
                self.data[coord_k] = None
                continue
            try:
                fval = float(val)
                if math.isfinite(fval):
                    self.data[coord_k] = int(round(fval))
                else:
                    self.data[coord_k] = None
            except Exception:
                self.data[coord_k] = None
        for mode in ("compact", "expanded"):
            wk, hk = f"{mode}_width", f"{mode}_height"
            min_w, min_h = MIN_SIZES[mode]
            max_w, max_h = MAX_SIZES[mode]
            w = self.data.get(wk, DEFAULT_CONFIG[wk])
            h = self.data.get(hk, DEFAULT_CONFIG[hk])
            if isinstance(w, bool) or isinstance(h, bool):
                w, h = DEFAULT_CONFIG[wk], DEFAULT_CONFIG[hk]
            else:
                try:
                    w = int(w)
                    h = int(h)
                except Exception:
                    w, h = DEFAULT_CONFIG[wk], DEFAULT_CONFIG[hk]
            self.data[wk] = max(min_w, min(max_w, w))
            self.data[hk] = max(min_h, min(max_h, h))
        try:
            raw_rs = self.data.get("refresh_seconds", 300)
            rs = 300 if isinstance(raw_rs, bool) else int(raw_rs)
            self.data["refresh_seconds"] = max(30, min(3600, rs))
        except Exception:
            self.data["refresh_seconds"] = 300

    def save(self):
        with self._lock:
            self._sanitize_locked()
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
            except Exception:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass
                raise

    def get(self, key, default=None):
        with self._lock:
            return self.data.get(key, default)

    def snapshot(self):
        with self._lock:
            return dict(self.data)

    def update(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                if k in DEFAULT_CONFIG:
                    self.data[k] = v
            self._sanitize_locked()
        self.save()

    def get_mode_size(self, mode=None):
        with self._lock:
            m = mode or self.data["mode"]
            return self.data[f"{m}_width"], self.data[f"{m}_height"]

    def reset_geometry(self):
        self.update(
            x=None,
            y=None,
            compact_width=DEFAULT_CONFIG["compact_width"],
            compact_height=DEFAULT_CONFIG["compact_height"],
            expanded_width=DEFAULT_CONFIG["expanded_width"],
            expanded_height=DEFAULT_CONFIG["expanded_height"],
        )
