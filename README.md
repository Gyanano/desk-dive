# DeskDive

Windows 原生多模态 AI 语音与视觉桌面助手（Go + TypeScript/WebView2 + C++20 Direct2D/DXGI/UIA）。常驻屏幕顶部的一条极简黑白灵动岛，听懂你的自然语言意图、实时看懂屏幕、自主操作桌面与浏览器，并给出像素级精准屏幕标注。

## 核心特性

- **轻量原生架构**：主程序不含语音模型仅约 **31 MB**（`DeskDive.exe` 约 **8 MB**），零 Python 运行时依赖，复用系统自带 WebView2 与 WinRT `Windows.Media.Ocr`。
- **首次引导与极简配置**：未配置 API Key 时启动自动弹出黑白配置引导窗（支持 DeepSeek / OpenAI / 自定义端点一键预设）；填入并保存后立即启动灵动岛。
- **极简黑白灵动岛 & 中文输入**：顶部悬浮不抢焦点的持续语音灵动岛 + 实时穿透字幕栏；静音或说「退出」后自动停用麦克风并切换为可激活输入框，完整支持中文输入法。
- **持续语音监听与停顿合并**：本地 CPU `SenseVoiceSmall INT8` + `Silero VAD`（约 230 MB，无显卡要求），支持旁人闲聊过滤、中途纠正与停顿话语自动合并。
- **精准屏幕标注与多步闭环**：Direct2D + DirectWrite 分层穿透标注层（框选、圆圈、箭头、标签、聚光灯）与 `Alt+D` 交互画笔；Windows UIA + WinRT OCR 混合定位吸附；`Observe → Act → Observe → Verify` 闭环执行，遇到登录拦截/验证码主动提示用户接管。
- **安全与隐私**：`Esc` / 甩动鼠标 `<5 ms` 毫秒级中断接管；默认放行常规操作，高危操作需 `F7` 确认（支持白名单放行）。日志仅存本地并自动脱敏打码（上限 8 MB）。

## 快速开始

### 1. 使用绿色免安装版

解压 `DeskDive-win64-portable.zip` 后直接双击 **`DeskDive.exe`**：

1. 首次启动在引导弹窗中填入 **API Key**（支持 DeepSeek / OpenAI / 任意 OpenAI 兼容多模态视觉接口）。
2. 点击 **「保存并启动灵动岛」** 即可开始使用。
3. 右键系统托盘图标可勾选 **「开机自启动」**（免管理员权限，写入 `HKCU\...\Run`）。

### 2. 从源码构建

环境要求：Windows 10/11 x64、Go 1.23+、Node.js 18+、Visual Studio Build Tools（Desktop development with C++）。

```powershell
# 一键编译 C++20 native DLL、TypeScript UI、Go 主程序并生成便携 ZIP
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\build-release.ps1 -Zip

# 若本机已安装 Inno Setup 6，同时生成免 UAC 安装包 DeskDive-Setup.exe
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\build-release.ps1 -Zip -Installer
```

产物位于 `dist\DeskDive\DeskDive.exe` 与 `dist\DeskDive-win64-portable.zip`（加 `-NoRuntime` 可跳过打包本地语音模型）。

## 常用快捷键

| 操作 | 作用 |
| --- | --- |
| 语音说 **「退出」** / **「关闭麦克风」** | 停用麦克风并切回静默输入框 |
| `F8` | 切回静音输入框并聚焦（支持中文输入） |
| `Alt+D` | 开启 / 退出屏幕标注画笔 |
| `F7` | 确认放行高危操作 |
| `Esc` / 甩动鼠标 (`>35px`) | 立即中断当前任务并接管 / 清除屏幕标注 |
| `F9` | 退出 DeskDive |

## 运行测试

```powershell
# 确保已通过 native\build.ps1 编译 bin\desk_native.dll
$env:CGO_ENABLED = '0'
go test -v ./...

# 硬件与模型自检
.\dist\DeskDive\DeskDive.exe --self-check
```

## 隐私说明

- **本地语音与 OCR**：`SenseVoiceSmall INT8`、`Silero VAD` 与 `Windows.Media.Ocr` 均在本地运行，原始音频不落盘、不上传。
- **云端模型请求**：执行任务或听觉路由分流时，截图、窗口标题与转写文本会直接发送至你自行配置的 API 端点。
- **本地脱敏日志**：`logs/usage.jsonl` 自动剥离隐私字段并对路径、密钥、URL、邮箱及非回环 IP 打码，上限 8 MB 滚动，绝不静默上传。

## License

[MIT](LICENSE)
