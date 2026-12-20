# Windows memory-desktop-widget

这是远程 Linux `memory-desktop-widget` 的 Windows 复刻版。它提供：

- 桌面左侧约三分之二高度的内存使用率浮窗；
- 左键点击百分比浮窗，打开或关闭“近期目标列表”；
- 右键点击浮窗，直接打开/关闭小时迭代；Ctrl+右键或中键打开菜单：近期目标、小时迭代、最近 7 天记录、退出；
- 每小时按配置间隔自动弹出“小时迭代”记事本，默认 15 秒后自动收回；
- 目标逐行编辑，每行 `+` 插入、`−` 完成/删除，滚动和 20 分钟提醒倒计时；
- 小时窗口固定开关、开机自启开关、到下一个整点的倒计时、笔记搜索、保存与最近 7 天日志窗口；
- 目标完成和小时保存分别追加到 `memory_widget_minute_event.txt`、`memory_widget_hourly_event.txt`；
- 内存达到配置阈值时按配置进程名调用 Windows `taskkill`，默认先弹确认窗口，20 秒不选择则自动跳过；
- 浮窗可拖动；编辑窗口会跟随浮窗移动，并根据浮窗靠左或靠右自动选择显示在右侧或左侧；
- 单实例运行：重复启动只会提示“已经在运行”，不会出现两个浮窗同时写文件；
- 笔记使用原子写入（临时文件 + 替换），按键保存有 400ms 防抖，不会因为崩溃留下半截文件；
- 系统托盘图标：左键显示/隐藏浮窗，双击复位浮窗位置，右键菜单管理全部窗口与开机自启，悬停显示内存百分比；
- 使用与远程版本相同的 `memory_widget_*.txt` 数据文件格式。

## 安装与启动

### 桌面快捷方式（推荐）

桌面上的 `内存浮窗.lnk` 指向 Python 3.12 的 `pythonw.exe`，双击启动时不会出现黑色控制台窗口。

- 快捷方式保存的是绝对路径；移动项目文件夹或卸载 Python 3.12 后需要重新创建。
- 退出：Ctrl+右键或中键点击浮窗，选择“退出”；也可以在任务管理器中结束 `pythonw.exe`。
- 同一时间只允许一个实例。重复双击会弹出“内存浮窗已经在运行”，不会产生第二个浮窗。

### 命令行

```powershell
# 日常使用：无控制台窗口
pythonw memory_desktop_widget.py

# 排查问题时：保留控制台，可以看到 Python 异常
python memory_desktop_widget.py
```

也可以双击 `run_memory_widget.bat`。这个批处理会依次寻找 `py -3`、PATH 中的 `python`、当前用户目录下的 Python 3.14/3.13/3.12/3.11/3.10；它使用带控制台的 `python.exe`，主要用于没有快捷方式或需要看报错时。

### 没有安装 Python

建议安装 Python 3.12 或更新的稳定版。到 [python.org 的 Windows 下载页](https://www.python.org/downloads/windows/) 下载 64 位安装程序，安装时勾选：

```text
Add python.exe to PATH
```

官方 Windows 安装程序通常已经包含 Tcl/Tk，本工具不需要另外安装 Tkinter，也不需要执行 `pip install`。安装完成后重新双击快捷方式或 `run_memory_widget.bat`。

### 复制到另一台电脑

复制整个 `memory-desktop-widget-windows` 文件夹。不要只复制 `.py` 文件，因为以下文件保存配置和历史数据：

- `config.json`：窗口、阈值和清理配置；
- `memory_widget_goals.txt`：近期目标；
- `memory_widget_hourly.txt`：小时迭代文本；
- `memory_widget_minute_event.txt`、`memory_widget_hourly_event.txt`：完成记录。

到新电脑后，重新创建桌面快捷方式（或者直接运行 `pythonw memory_desktop_widget.py`）。

## 使用说明

- **左键浮窗**：打开/关闭近期目标列表。拖动浮窗不会触发打开。
- **右键浮窗**：直接打开/关闭小时迭代，和旧版一致。
- **Ctrl+右键或中键**：打开菜单，可进入近期目标、小时迭代、最近 7 天记录，或退出程序。
- **浮窗位置**：默认贴屏幕左侧约三分之二高度；任务栏在左侧或底部时会自动避让，不会压在任务栏或通知区域图标上。`window.avoid_taskbar` 设为 `false` 可恢复“紧贴屏幕边缘”的旧行为。
- **近期目标列表**：
  - 行首目标为当前焦点；开启“提醒”后，20 分钟到点会把第一行记为完成并删除。
  - 倒计时只在第一行有内容时运行；第一行内容变化会重新计时，编辑其他行不会重置，清空第一行会停止。
  - 关闭“提醒”时，窗口在 15 秒无操作后自动隐藏；开启提醒时保持显示。
- **小时迭代**：
  - 倒计时显示距离下一个配置间隔整点（默认每小时）还有多久，和自动弹窗使用同一个时间基准。
  - 无论整点自动弹出还是右键手动打开，未勾选“固定”时，`auto_hide_seconds`（默认 15 秒）后自动收回；勾选“固定”则保持显示。该状态会写入配置并在重启后保留，默认不勾选。
  - 标题旁的 `开机自启` 复选框控制登录 Windows 后是否自动启动浮窗，旁边提示为“登录 Windows 后自动启动”。勾选后会在当前用户的 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 写入名为 `MemoryDesktopWidget` 的启动项（使用 `pythonw.exe` 运行脚本，不需要管理员权限）；取消勾选会删除该项。状态直接以注册表为准，不写入 `config.json`。移动项目文件夹或更换 Python 路径后，重新取消并勾选一次即可更新启动命令。
  - 点击底部 `搜索` 按钮或按 `Ctrl+F` 打开搜索栏，输入关键词会实时高亮全部匹配（不区分大小写），当前匹配用橙色标出。在搜索框按 `Enter`、点“下一个”或按 `F3` 跳到下一处，按 `Shift+Enter`、点“上一个”或按 `Shift+F3` 跳到上一处，首尾循环；按 `Esc` 或点 `×` 关闭并清除高亮。搜索只影响显示，不会修改笔记内容；搜索栏打开期间窗口不会自动隐藏。
  - 点击绿色 `✓` 保存并追加一条完成记录；记录只保留一行摘要，最多 300 字符，避免多行笔记破坏日志格式。
- **事件日志**：保留最近 7 天；老版本留下的多行记录会合并到上一条时间记录中显示。
- **系统托盘图标**：运行后会出现在任务栏通知区域（WiFi、音量旁边）。
  - 左键单击：显示/隐藏内存浮窗；左键双击：把浮窗复位到默认位置并显示，同时打开“近期目标列表”（找不到浮窗时用它）。
  - 右键单击：打开菜单，可显示/隐藏浮窗、重置浮窗位置、打开近期目标或小时迭代、查看最近 7 天记录、勾选“开机自启”，或退出程序。
  - 鼠标悬停提示会实时显示当前内存百分比，例如“内存浮窗 — 内存 52%”。
  - 图标文件为项目目录下的 `memory_widget.ico`，首次运行时若缺失会自动生成；想换图标直接替换该文件并重启即可。
  - 若资源管理器重启，程序会自动把图标放回托盘。

退出方式：托盘图标右键 →“退出”，或 Ctrl+右键/中键 →“退出”。如果窗口异常消失，也可以在任务管理器中结束对应的 `pythonw.exe`。

## 配置说明

编辑 `config.json` 后重启程序生效。配置解析失败时，程序会把原文件备份为 `config.json.invalid-时间戳`，使用默认配置启动，并弹出提示。

```json
{
  "memory_thresholds": {"warning": 86, "critical": 94, "cleanup": 100},
  "update_interval_ms": 1000,
  "notepad": {
    "interval_minutes": 20,
    "auto_hide_seconds": 15,
    "row_count": 9,
    "max_rows": 30,
    "reminder": false,
    "window_size": {"width": 441, "height": 258}
  },
  "hourly_notepad": {
    "interval_hours": 1,
    "auto_hide_seconds": 15,
    "pinned": false,
    "window_size": {"width": 517, "height": 328}
  },
  "cleanup": {
    "enabled": true,
    "dry_run": false,
    "confirm": true,
    "confirm_timeout_seconds": 20,
    "graceful": true,
    "processes": ["java", "chrome", "msedge", "idea", "cursor", "navicat", "icenter"],
    "cooldown_seconds": 300
  },
  "tray": {"enabled": true},
  "window": {
    "avoid_taskbar": true,
    "initial_position": {"left_margin": 10, "vertical_ratio": 0.6667}
  }
}
```

### 阈值

`memory_thresholds` 就是实际生效值，不再有隐藏的 `+6` 偏移：

- `warning`：浮窗变成警告配色；
- `critical`：浮窗变成严重配色；
- `cleanup`：触发清理流程，默认 100%。

程序会自动保证 `warning ≤ critical ≤ cleanup`，并把超出 1–100 的值收回到有效范围。

### 清理

- `enabled`：设为 `false` 可完全关闭清理。
- `dry_run`：设为 `true` 时只写 `run.out.txt`，不调用 `taskkill`；适合先观察。
- `confirm`：`true` 时先弹出确认窗口，列出进程和清理方式；`false` 时直接执行。
- `confirm_timeout_seconds`：确认窗口自动跳过的时间，默认 20 秒。
- `graceful`：`true` 时先温和关闭（`taskkill` 不带 `/F`），应用可以自行提示保存；`false` 时强制结束（带 `/F`），可能丢失未保存内容。
- `processes`：要处理的进程名，不带 `.exe` 也可以。
- `cooldown_seconds`：两次清理流程之间的最短间隔，默认 300 秒。

清理在后台线程执行，不会卡住浮窗；`taskkill` 使用 `CREATE_NO_WINDOW`，不会闪控制台窗口。每次清理的进程和返回码写入 `run.out.txt`。

## 数据与安全

- 所有笔记都是**明文**保存在项目文件夹里，并会显示在窗口中。不要在这两个文件里保存密码、API key、访问令牌等敏感信息。
- 如果曾经写入过密钥，请立即到对应服务轮换（作废旧值），再删除笔记中的内容；`.gitignore` 只能阻止误提交，不能保护磁盘上的明文。
- 事件文件被 `.gitignore` 忽略；`config.json` 会被 git 跟踪，切换“提醒/固定”会修改它。若不想把个人状态提交，请在提交前检查 `git diff`。
- 写入使用同目录临时文件 + `os.replace`，并执行 `fsync`；按键保存有 400ms 防抖，隐藏窗口或退出时会先落盘。
- 目标文件超过 `max_rows` 时仍会完整加载，不会像旧版一样静默截断；`max_rows` 现在只限制点击 `+` 继续增加行数。

## 日志与排错

- `run.out.txt`：启动/退出、清理流程、跳过确认等运行记录；
- `run.err.txt`：未捕获异常、写入失败、配置备份失败等错误；
- 两个日志文件都被 `.gitignore` 忽略。

如果双击快捷方式后没有反应：

1. 打开项目文件夹，查看 `run.err.txt`；
2. 用 `python memory_desktop_widget.py` 启动，控制台会显示完整异常；
3. 确认 Python 3.12 仍在原路径，或重新创建快捷方式。

## 当前实现说明

本地版本使用 Tkinter、ctypes 和 Windows API，保持零第三方依赖。编辑 `config.json` 可调整窗口尺寸、自动隐藏时间、浮窗位置、阈值、清理策略和提醒间隔。

界面字体优先使用 Microsoft YaHei UI（缺失时依次回退到 Microsoft YaHei、Noto Sans SC、Segoe UI）：正文 12pt，标题 13pt 粗体，菜单 10pt；这样中文不会再回退到观感较差的默认宋体字形。

原版 Linux 使用 PyQt5，适合 Linux 桌面和系统托盘；Windows 复刻采用 Tkinter 是为了直接使用原生 Python，安装简单、部署轻量。若继续产品化，建议改用 PySide6：它比 Tkinter 更适合无边框悬浮窗、托盘图标、跨平台通知、动画和复杂滚动布局，同时保留 Qt 的桌面行为一致性。

已知限制：

- 窗口尺寸和字体仍按 100% DPI 的像素值设计；Windows 在 125%/150% 缩放下会做位图放大，文字可能略糊。后续若要做 DPI 适配，需要同时调整窗口尺寸、字体和拖动坐标。
- 多显示器时仍以主屏宽度判断编辑窗口放左还是放右；把浮窗拖到副屏边缘时可能需要手动调整。
- 托盘图标用 Win32 `Shell_NotifyIcon` 实现（零依赖），不是 Tk 原生控件；极少数精简版 Windows 若禁止通知区域图标，浮窗本身仍可正常使用，把 `config.json` 的 `tray.enabled` 设为 `false` 即可关闭。
- 电脑休眠跨过整点时，恢复后只补弹一次小时窗口，不会补齐所有错过的整点。

## 复刻工作记录

后续复刻远程工具时采用以下顺序：

1. 先列出远程目录的全部文件、子目录、大小和修改时间；
2. 将源码、README、配置、启动脚本、数据文件和测试文件完整复制到本地镜像；
3. 对本地镜像做文件清单和哈希记录，确认没有漏文件；
4. 逐个完整读取文件后，再绘制功能清单和状态流程；
5. 实现后逐项对照原始功能，并验证持久化、窗口交互和异常路径。

这套流程用于避免只阅读 README 或源码片段后过早开始实现，减少功能遗漏和数据持久化差异。

## 许可证

本项目采用 MIT License，详见 [LICENSE](LICENSE)。
