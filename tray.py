import threading
from PIL import Image, ImageDraw
import pystray


def create_glass_tray_icon(size=64):
    """Draw a crisp liquid-glass inspired multi-glow token widget icon."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer translucent dark-glass rounded square
    pad = 4
    r = 16
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=r,
        fill=(18, 24, 38, 238),
        outline=(255, 255, 255, 130),
        width=2,
    )
    # Inner top highlight arc illusion
    draw.rounded_rectangle(
        [pad + 3, pad + 3, size - pad - 3, size // 2],
        radius=12,
        fill=(255, 255, 255, 26),
    )

    # Three clean bars matching Apple HIG iOS system colors
    bars = [
        (16, 30, 24, 50, (10, 132, 255, 255)),   # Codex: iOS System Blue
        (28, 18, 36, 50, (48, 209, 88, 255)),    # Antigravity: iOS System Green
        (40, 25, 48, 50, (94, 92, 230, 255)),    # DeepSeek: iOS System Indigo
    ]
    for x1, y1, x2, y2, col in bars:
        draw.rounded_rectangle([x1, y1, x2, y2], radius=4, fill=col)

    return img


class WidgetTray:
    def __init__(self, controller):
        self.controller = controller
        self.icon = None
        self._thread = None

    def _build_menu(self):
        c = self.controller
        return pystray.Menu(
            pystray.MenuItem(
                "刷新统计与壁纸",
                lambda icon, item: c.refresh_async(write_html=True),
                default=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda item: "收起为紧凑模式" if c.config.get("mode") == "expanded" else "展开详细视图",
                lambda icon, item: c.toggle_mode(),
            ),
            pystray.MenuItem(
                "含历史数据（Claude Code）",
                lambda icon, item: c.toggle_include_history(),
                checked=lambda item: bool(c.config.get("include_history")),
            ),
            pystray.MenuItem(
                "液态玻璃风格",
                pystray.Menu(
                    pystray.MenuItem(
                        "深色玻璃",
                        lambda icon, item: c.set_glass_theme("dark"),
                        checked=lambda item: c.config.get("glass_theme") == "dark",
                        radio=True,
                    ),
                    pystray.MenuItem(
                        "浅色玻璃",
                        lambda icon, item: c.set_glass_theme("light"),
                        checked=lambda item: c.config.get("glass_theme") == "light",
                        radio=True,
                    ),
                    pystray.MenuItem(
                        "跟随系统",
                        lambda icon, item: c.set_glass_theme("auto"),
                        checked=lambda item: c.config.get("glass_theme") == "auto",
                        radio=True,
                    ),
                ),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "打开桌面完整看板",
                lambda icon, item: threading.Thread(
                    target=c.open_desktop_dashboard, daemon=True, name="OpenDashboardThread"
                ).start(),
            ),
            pystray.MenuItem(
                "重置位置与尺寸",
                lambda icon, item: c.reset_geometry(),
            ),
            pystray.MenuItem(
                "开机自动启动",
                lambda icon, item: c.toggle_autostart(),
                checked=lambda item: c.is_autostart_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "退出小组件",
                lambda icon, item: threading.Thread(
                    target=c.quit_app, daemon=True, name="QuitAppThread"
                ).start(),
            ),
        )

    def start(self):
        self.icon = pystray.Icon(
            "token_glass_widget",
            create_glass_tray_icon(64),
            "AI Token 液态玻璃小组件",
            menu=self._build_menu(),
        )
        self._thread = threading.Thread(target=self.icon.run, daemon=True, name="TrayThread")
        self._thread.start()

    def update_menu(self):
        if self.icon:
            try:
                self.icon.update_menu()
            except Exception:
                pass

    def stop(self):
        if self.icon:
            try:
                self.icon.stop()
            except Exception:
                pass
            self.icon = None
