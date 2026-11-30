<div align="center">

# AI Token Liquid Glass Widget

**面向 Windows 11 的纯本地 AI Token 液态玻璃桌面小组件**

纯本地只读 · 零网络请求 · Win11 Per-Pixel 液态玻璃 · 桌面底层常驻不压窗 · 四合一净消耗与缓存分析

[![Platform](https://img.shields.io/badge/Platform-Windows%2011-0A84FF?style=flat-square&logo=windows11&logoColor=white)](https://www.microsoft.com/windows)
[![Python](https://img.shields.io/badge/Python-3.10%2B-30D158?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Privacy](https://img.shields.io/badge/Network-Zero%20Requests-5E5CE6?style=flat-square)](#隐私与安全)
[![License](https://img.shields.io/badge/License-MIT-FF9F0A?style=flat-square)](./LICENSE)

<br />

<img src="assets/preview-dark.png" alt="AI Token Liquid Glass Widget — 深色液态玻璃模式（紧凑与展开双视图）" width="100%" />

<sub>以上为使用纯合成抽象壁纸与脱敏模拟数据渲染的真实组件界面预览（深色液态玻璃 · 紧凑 / 展开双态）</sub>

</div>

---

## 核心亮点

- **100% 纯本地只读，零联网外发**
  直接解析本机 AI 工具落盘日志（JSONL / Zstd / 只读 SQLite），不调用任何厂商账单 API、不注入客户端进程、无遥测上报。前端 WebView2 内置严格 CSP（`connect-src 'none'`）与外部导航/拖放拦截，从根源阻断联网与跳转。
- **Win11 Per-Pixel 液态玻璃质感**
  通过 `DwmExtendFrameIntoClientArea(-1)` 开启像素级 Alpha 透明，并读取当前静态壁纸按窗口物理坐标 1:1 像素对齐高斯模糊——实现真正抗锯齿的 `22px` 大圆角、零外阴影、窗口失焦永不变黑、鼠标跟随镜面高光，支持**深色玻璃 / 浅色玻璃 / 跟随系统**三种风格。
- **真正贴合桌面底层，绝不抢占工作窗口**
  通过 `WinForms.NativeWindow` 子类化拦截 `WM_WINDOWPOSCHANGING` 将 Z-Order 永久锁定在 `HWND_BOTTOM`，同时原地修改扩展样式隐藏任务栏与 `Alt+Tab` 图标。无论是启动、点击刷新还是切换展开视图，小组件都静默停留在桌面底层，不会压在其他软件之上。
- **四合一 AI Token 净消耗与 Prompt Cache 分析**
  统一汇总 **Codex**、**Antigravity**、**DeepSeek Harness** 与 **Claude Code**（可一键开关）的本地用量；除总 Token 外，拆解**缓存命中读取 / 缓存写入 / 新增输入 / 模型输出**四维结构，直观呈现排除 Prompt Cache 读取后的真实净消耗。
- **亚秒级增量刷新与防丢失历史存档**
  内置 `mtime + size` 文件级增量缓存引擎，仅解析发生变化的会话文件；每日汇总自动合并写入本地永久存档 `history_archive.json`，即使客户端后续自动清理旧日志，历史统计依然完整保留，并支持一键打开浏览器离线完整看板。

---

## 浅色玻璃与四合一视图

<div align="center">
  <img src="assets/preview-light.png" alt="AI Token Liquid Glass Widget — 浅色液态玻璃与含 Claude Code 四合一视图" width="100%" />
  <sub>浅色液态玻璃主题 · 开启「含 Claude」后的四合一累计视图与缓存命中结构</sub>
</div>

---

## 支持的数据源与统计口径

所有数据源均以**只读方式**扫描本地用户目录，未安装对应工具时自动跳过，零配置报错：

| AI 工具 | 默认本地日志路径 | 读取格式与解析方式 |
| :--- | :--- | :--- |
| **Codex** | `~/.codex/` | SQLite 只读模式（`state_5.sqlite?mode=ro`）+ `sessions/`、`archived_sessions/` JSONL 增量差分 |
| **Antigravity** | `~/.gemini/antigravity/brain/` | 各会话 `.system_generated/logs/transcript.jsonl` 逐行统计 |
| **DeepSeek Harness** | `~/.dsh/` | 优先流式解压 `sessions/**/session*.jsonl.zstd`（兼容 `.jsonl`），兜底读取 `storages/session_projcache/sessions/*.json` |
| **Claude Code** | `~/.claude/projects/` | 递归扫描 `.jsonl` 会话日志，按 `(requestId, message.id)` 去重合并最终响应记录 |

### 指标定义

- **净消耗（Net Usage）**：`净消耗 = 缓存写入 (cache_write) + 普通新输入 (new_in) + 模型输出 (out)`
  在高上下文编码场景下，Prompt Cache 读取往往占总 Token 的 90% 以上，净消耗可更真实地反映新增输入与实际生成规模。
- **本地永久存档**：每次刷新通过 Windows 跨进程互斥锁原子更新 `history_archive.json`，同一天始终保留更完整的数据记录，避免客户端日志轮转导致历史数据回退。

---

## 快速开始

### 环境要求

- **操作系统**：Windows 11（依赖系统预装的 Microsoft Edge WebView2 Runtime）
- **Python**：Python 3.10 及以上（推荐 Python 3.14+，标准库原生内置 `compression.zstd`；Python 3.10–3.13 会通过 `requirements.txt` 自动安装 `zstandard`）

### 安装步骤

```powershell
# 1. 克隆仓库
git clone https://github.com/FxrcRed/ai-token-glass-widget.git
cd ai-token-glass-widget

# 2. 创建并激活虚拟环境（推荐）
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. 安装依赖
pip install -r requirements.txt
```

### 启动方式

- **无黑窗静默启动（推荐）**：双击 `launch_widget.vbs` 或运行 `start_widget.bat`（自动优先查找 `.venv\Scripts\pythonw.exe`）
- **命令行调试启动**：
  ```powershell
  python widget_app.py
  ```
- **仅运行命令行统计并生成离线 HTML 看板**：
  ```powershell
  python collect_token_usage.py
  ```

### 可选环境变量

| 环境变量 | 说明 | 默认行为 |
| :--- | :--- | :--- |
| `TOKEN_GLASS_ARCHIVE_PATH` | 自定义历史存档 `history_archive.json` 路径 | 优先读写仓库目录本地存档（若本机已存在 `~/.gemini/config/sidecars/daily-token-report/history_archive.json` 则自动兼容共享） |
| `TOKEN_GLASS_DASHBOARD_HTML` | 自定义离线完整看板 HTML 输出路径 | 自动写入系统桌面 `token-dashboard.html`（兼容 OneDrive 桌面重定向） |
| `TOKEN_GLASS_COLLECTOR_SCRIPT` | 指定外部自定义统计脚本路径 | 默认直接使用仓库内置 `collect_token_usage.py` |

---

## 交互与快捷键

| 操作 | 效果 |
| :--- | :--- |
| **拖拽顶部标题栏** | 自由移动小组件位置（支持跨多显示器拖拽，带 4px 防误触死区并自动记忆坐标） |
| **双击顶部标题栏 / 点击展开按钮** | 在紧凑模式（默认 `300×300`）与展开模式（默认 `700×560`）间平滑弹性切换，并按屏幕四角自动锚定防越界 |
| **拖拽四边 / 四角** | 8 方向无边框平滑缩放，与壁纸模糊偏移同帧同步，独立记忆两种模式的尺寸 |
| **右键点击组件区域** | 打开液态玻璃上下文菜单（刷新、展开/收起、含 Claude 开关、切换主题、打开完整看板、重置位置、开机自启、退出） |
| **`F5` 快捷键** | 立即执行增量日志刷新与壁纸重采样 |
| **系统托盘图标** | 常驻托盘菜单，支持主题切换、刷新、重置窗口与设置注册表开机自启动 |

---

## 项目架构

```mermaid
flowchart LR
    Logs["本地只读日志<br/>~/.codex · ~/.gemini · ~/.dsh · ~/.claude"]
    Collector["collect_token_usage.py<br/>mtime+size 增量扫描引擎"]
    Archive["history_archive.json<br/>跨进程锁永久存档"]
    Dash["token-dashboard.html<br/>浏览器离线完整看板"]
    Host["widget_app.py + win32_glass.py<br/>HWND_BOTTOM 底层锁 · 8向缩放 · 托盘"]
    Blur["wallpaper_blur.py<br/>物理分辨率读取 · 壁纸高斯模糊缓存"]
    UI["Edge WebView2 (ui/)<br/>Per-Pixel Alpha 液态玻璃界面"]

    Logs --> Collector
    Collector --> Archive
    Collector --> Dash
    Collector --> Host
    Blur --> Host
    Host <--> UI
```

### 目录结构

```text
ai-token-glass-widget/
├── widget_app.py          # 主程序入口、WinForms/WebView2 桥接、单实例锁与定时增量刷新
├── collect_token_usage.py # 四合一本地日志增量采集器、历史存档合并与离线看板生成器
├── win32_glass.py         # 64位安全 Win32/DWM API 封装（Per-Pixel Alpha、桌面底层锁定、多屏工作区钳制）
├── wallpaper_blur.py      # 读取系统真实物理分辨率与静态壁纸，生成像素级对齐模糊底图
├── config_store.py        # 原子写入配置持久化（位置、双模式尺寸、主题、历史开关）
├── tray.py                # 液态玻璃风格系统托盘图标与菜单
├── start_widget.bat       # Windows 静默启动批处理（自动探测 .venv 与系统 pythonw）
├── launch_widget.vbs      # 无命令行闪烁静默启动脚本
├── requirements.txt       # Python 依赖声明
├── ui/
│   ├── index.html         # 严格 CSP 液态玻璃界面结构
│   ├── styles.css         # 深/浅色液态玻璃光学层与 Apple HIG 配色字阶体系
│   └── app.js             # Pointer Capture 缩放拖拽、GPU 双态过渡动画与 1:1 响应式 SVG 图表
└── assets/                # 脱敏模拟数据的静态预览图
```

### 关键工程实践

- **防 UI 线程死锁**：`pywebview` 的 `evaluate_js()` 在 WinForms UI 线程回调中直接调用会触发信号量死锁，所有后端主动推送均通过独立后台串行队列 `JsPushWorker` 调度。
- **不重建句柄隐藏任务栏图标**：避免使用 `form.ShowInTaskbar = False`（会触发 `RecreateHandle()` 中止 WebView2 初始化），改为原地调整 `GWL_EXSTYLE`（`+WS_EX_TOOLWINDOW -WS_EX_APPWINDOW`）。
- **物理分辨率免疫 DPI 虚拟化**：使用 `EnumDisplaySettingsW` 直接获取硬件物理分辨率，避免高 DPI 缩放下壁纸对齐偏移。
- **64 位安全 Win32 调用**：所有 `ctypes` Win32/DWM 函数均显式声明 `argtypes` / `restype`，避免 64 位句柄与负数窗口常量（如 `HWND_NOTOPMOST`）被截断。

---

## 隐私与安全

- **零网络外连**：项目源码不包含任何 HTTP 请求库或外网接口调用；WebView2 启用 `connect-src 'none'` CSP 并拦截一切非本地 `index.html` 的导航与新窗口请求。
- **只读与安全边界**：SQLite 数据库严格以 `?mode=ro` 只读打开；Zstd 会话文件解压设有单文件 `128 MiB` 上限以防止异常日志耗尽内存。
- **运行态文件隔离**：`.gitignore` 已默认排除个人壁纸缓存（`ui/wallpaper_blur.jpg`）、WebView2 缓存（`.webview2_cache/`）、个人配置（`widget_config.json`）、本地日志（`widget.log`）、用量存档（`history_archive.json`）及离线看板（`token-dashboard.html`），避免二次开发或备份时误提交个人数据。

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
