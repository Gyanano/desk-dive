# DeskDive

Windows 桌面多模态 AI 语音与视觉助手。常驻屏幕顶部的一条极简黑白灵动岛，能听懂你的自然语言目标、实时看懂屏幕、自主操作桌面与浏览器，并看图核验结果。

## 核心特性

- **极简黑白灵动岛**：固定宽度悬浮于屏幕顶部（不抢焦点），实时语音识别文本显示在下方鼠标穿透字幕栏；静音后自动切换为一体化无边框输入胶囊。
- **持续语音监听**：内置本地 CPU `SenseVoiceSmall INT8` 语音识别与 `Silero VAD`（无需独立显卡，约 230 MB），支持打断纠正与旁人闲聊过滤；说「退出」即可停止监听并暂停画面监控。
- **多模态闭环执行**：支持任意 OpenAI 兼容视觉模型（默认推荐 `deepseek-flash`）。通过 **Observe → Act → Observe → Verify** 闭环自主拆解多步任务（如打开网站、等待加载、点击操作、看图核验结果），而非僵化规则匹配。
- **屏幕标注与手绘画笔**：AI 可在屏幕上绘制框选、圆圈、箭头、步骤标签和聚光灯（并自动复查对齐）；按 `Alt+D` 可直接用画笔在屏幕上圈点示意。
- **安全与隐私**：支持 `Esc` 或甩动鼠标毫秒级接管中断；常规操作直行，删除/修改配置/支付/发送等高危操作需 `F7` 确认（支持白名单放行）。日志仅存本地并自动脱敏，绝不静默上传。

## 快速开始

### 1. 一键安装

双击项目根目录的 **`setup.bat`**（自动创建 `.venv`、下载 ~230 MB 本地 CPU 语音模型并生成桌面快捷方式）。

> 需要 Windows 10/11 x64；若本地缺少预编译驱动，脚本会自动调用 Visual Studio Build Tools 编译 `native/driver.dll`。

### 2. 启动

双击桌面 **`DeskDive`** 图标或项目根目录的 **`DeskDive.bat`**（无黑框后台常驻）。

### 3. 配置模型 API Key

右键系统托盘图标或顶部灵动岛 → **偏好设置...**，填写：

- **API Key**（也可将 `.env.example` 复制为 `.env` 填入 `DEEPSEEK_API_KEY=`）
- **API Base URL**（默认 `https://api.deepseek.com/v1/chat/completions`，可换为任意 OpenAI 兼容多模态接口）
- **视觉模型名称**（默认 `deepseek-flash`）
- **思考强度**（推荐 `关闭 (极速)`）

保存后立即生效，无需重启。

### 调试与 CLI 启动

```powershell
# 前台终端运行（实时查看 JSON 日志）
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1

# 无黑框后台启动
powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -Windowless

# 单次文本任务执行
.\.venv\Scripts\python.exe main.py --task "帮我打开浏览器并搜索今日科技新闻"
```

## 常用交互与快捷键

| 操作 | 作用 |
| --- | --- |
| 语音说 **「退出」** / **「关闭麦克风」** | 退出语音监听并暂停画面监控（0 FPS），切回静默输入框 |
| `F8` | 打开文本指令面板 |
| `Alt+D` | 开启 / 退出屏幕标注画笔 |
| `F7` | 确认放行高危操作 |
| `Esc` / 甩动鼠标 (`>35px`) | 立即中断当前任务并接管（或清除屏幕标注） |
| `F9` | 退出 DeskDive |

## 最小配置 (`config.yaml`)

```yaml
input_mode: live          # live 持续语音 / ptt 按键说话 / text 纯文本
brain:
  url: https://api.deepseek.com/v1/chat/completions
  model: deepseek-flash
  thinking: disabled      # disabled / low / enabled
safety:
  whitelist:
    auto_approve_safe_open_app: true
    hotkeys: []
    keywords: []
    apps: []
    windows: []
```

## 打包独立 `.exe`（可选）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\build-app.ps1
```

产物位于 `dist\DeskDive\DeskDive.exe`（加 `-IncludeRuntime` 可一并打包本地 `.runtime` 语音模型）。

## 隐私说明

- **本地语音识别**：`SenseVoiceSmall INT8` 与 `Silero VAD` 在本地 CPU 运行，原始音频不落盘、不上传。
- **云端模型请求**：执行任务或持续监听分流时，当前屏幕截图、可见窗口标题以及语音转写文本（持续监听模式下可能包含环境或旁人语音）会直接发送至你配置的 OpenAI 兼容模型 API 端点。
- **本地脱敏日志**：`logs/usage.jsonl` 仅记录事件类型、状态与耗时（上限 8 MB 滚动），自动剥离隐私字段并对路径、密钥、URL、邮箱、非回环 IP 打码，绝不静默上传。
- **诊断导出**：右键托盘 → **导出脱敏日志...** 可生成用于反馈 Issue 的诊断压缩包。

## License

[MIT](LICENSE)
