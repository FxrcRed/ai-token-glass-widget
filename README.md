<div align="center">

# AI Token Liquid Glass Widget

**A pure-local Windows 11 Liquid Glass desktop widget for AI Token & Prompt Cache analytics.**

[![Platform](https://img.shields.io/badge/Platform-Windows%2011-0A84FF?style=flat-square&logo=windows11&logoColor=white)](https://www.microsoft.com/windows)
[![Python](https://img.shields.io/badge/Python-3.10%2B-30D158?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Privacy](https://img.shields.io/badge/Network-Zero%20Requests-5E5CE6?style=flat-square)](#privacy)
[![License](https://img.shields.io/badge/License-MIT-FF9F0A?style=flat-square)](./LICENSE)

<br />

<img src="assets/preview-light.png" alt="AI Token Liquid Glass Widget — Compact & Expanded Preview" width="100%" />

<sub>Compact & Expanded 4-in-1 views rendered with simulated demo data on a synthetic background.</sub>

</div>

---

## Features

- **100% Local & Zero Network** — Reads local logs directly with no API keys, no telemetry, and a strict `connect-src 'none'` WebView2 CSP.
- **Win11 Per-Pixel Liquid Glass** — Pixel-aligned desktop wallpaper blur, `22px` anti-aliased corners, zero drop shadow, and Dark / Light / Auto themes.
- **Locked to Desktop Bottom** — Permanently pinned to `HWND_BOTTOM` and hidden from Taskbar & `Alt+Tab` so it never covers your work.
- **4-in-1 Net Usage & Cache Breakdown** — Aggregates **Codex**, **Antigravity**, **DeepSeek Harness**, and **Claude Code** (toggleable), separating Prompt Cache reads from true Net Usage (`cache_write + new_in + out`).
- **Fast & Durable** — Sub-second incremental refreshes, persistent local history (`history_archive.json`), and a one-click offline HTML dashboard.

## Supported Local Sources

Missing tools are skipped automatically—zero configuration needed:

| Tool | Local Path |
| :--- | :--- |
| **Codex** | `~/.codex/` |
| **Antigravity** | `~/.gemini/antigravity/brain/` |
| **DeepSeek Harness** | `~/.dsh/` |
| **Claude Code** | `~/.claude/projects/` |

## Quick Start

Requires **Windows 11** (pre-installed Edge WebView2) and **Python 3.10+** (3.14+ recommended).

```powershell
git clone https://github.com/FxrcRed/ai-token-glass-widget.git
cd ai-token-glass-widget
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

- **Silent launch (recommended)**: Double-click `launch_widget.vbs` or `start_widget.bat`
- **Debug launch**: `python widget_app.py`
- **CLI dashboard only**: `python collect_token_usage.py`

> Optional env overrides: `TOKEN_GLASS_ARCHIVE_PATH` (archive JSON) and `TOKEN_GLASS_DASHBOARD_HTML` (offline HTML path).

## Controls

- **Drag top bar** to move · **Double-click top bar** to expand / collapse
- **Drag edges or corners** to resize smoothly in 8 directions
- **Right-click** or use the **system tray** for theme, Claude toggle, full dashboard, reset, and auto-start · **`F5`** to refresh

## Privacy

Zero outbound HTTP requests, read-only SQLite access (`?mode=ro`), `128 MiB` per-file decompression cap, and all local state/caches ignored via `.gitignore`.

## License

MIT License — see [LICENSE](./LICENSE).

---

<div align="center">
  If you find this project helpful, please consider giving it a ⭐ on GitHub!
</div>
