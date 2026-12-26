# BIM效率助手 (BIMDeskTools)

将建筑 / CAD / BIM 日常高频使用的三个独立桌面小工具整合为**单个绿色便携 `.exe`**，统一基于 Python 3.12 + PySide6 + Win32 原生 API 重构，并全面修复原版已知 Bug。

## 整合的三大模块

| 模块 | 核心功能 | 默认热键 |
|---|---|---|
| **护眼对比度调节** | 修改显示器硬件 Gamma 查找表（黑场抬升 / 白场压制 / 暖色强度 / 中间调），缓解长期盯黑底白字（CAD/终端）的视觉疲劳，实时 CAD 预览图 | `Ctrl+Alt+G` |
| **截图标注** | 冻结多屏截图（含硬件加速黑块窗口 `PrintWindow` 补漏）→ 悬浮置顶标注（画笔选中拖动/改色、文字原地编辑、语音转文字、异步中译英、**CAD 彩色/纯黑白双模式反色**、90° 旋转、水平镜像、滚轮撤销/重做、复制剪贴板/保存） | `Alt+A` |
| **文件对话框目录跟随** | 监听「最近打开的文件 (`Windows\Recent`)」与「资源管理器当前激活标签页」，在任意软件弹出「打开 / 另存为 / 导入 / 导出 / 附着参照」等对话框时自动跳转到目标目录 | `Ctrl+Alt+D`（手动同步） |

## 相比原版三个独立工具的核心修复与升级

### 1. 热键与稳定性（根治崩溃）
- 彻底移除 `pynput` 低级键盘钩子，改为 Win32 原生 **`RegisterHotKey` + `MOD_NOREPEAT`**，根治原版 `简洁截图.exe` 的 `0x8001010d` 致命崩溃与热键掉线。
- 修复设置快捷键按功能键（`Esc / Enter / F1~F12`）触发 `chr(k)` 崩溃的 Bug。
- 增加安全校验，禁止误设裸键或单独 `Shift+字母`（避免影响正常打字输入）。
- 全局单实例互斥锁 + 本地 IPC 唤醒：重复双击会自动唤起已运行的主面板，不会多开冲突。

### 2. 截图标注增强
- **双模式向量化 CAD 反色（numpy 毫秒级）**：
  - `彩色反色`：HSL 亮度翻转，黑底变白底并保留红/绿/青/蓝/黄等图层颜色，自动压暗高饱和亮线提高白底对比度；
  - `纯黑白二值`：改用 `max(R,G,B)` + 感知亮度判断，修复原版平均值阈值吞掉纯蓝 CAD 线条的 Bug。
- **语音识别（通用大模型 API + 百度语音兼容）**：
  - 默认支持任意 OpenAI 兼容语音接口或中转站（`/audio/transcriptions` 音频转写协议与 `/chat/completions` 多模态对话协议），内置「硅基流动 / 小米 MiMo / OpenAI / Groq / 阿里云百炼」一键快捷预设与「测试连通」按钮；
  - 保留传统百度短语音兼容模式；
  - 移除 `baidu-aip` 改用 `requests`，录音优先 16kHz，失败自动回退设备默认采样率并由 `numpy.interp` 重采样至 16kHz，兼容所有蓝牙/USB 声卡；支持右键/Esc/再点按钮取消。
- **异步百度翻译**：移至后台 `QThread`，不再卡死主界面；修复只取 `trans_result[0]` 导致多行译文截断的问题。
- **高 DPI 多屏修正**：统一按逻辑坐标布局与裁剪，修复 `PrintWindow` 黑块补漏错位与标注窗异常放大问题。
- **撤销/镜像/密钥热更新**：水平镜像入撤销栈并修正换行锚点；修改 API 密钥保存即生效，无需重启。

### 3. 文件对话框目录跟随增强
- **Win11 多标签精准识别**：通过 COM `IServiceProvider` → `SID_STopLevelBrowser` → `IShellBrowser.GetWindow()` 匹配当前激活标签页。
- **严格防误触**：类名 `#32770` + 标题正则 + 必须同时包含 `DUIViewWndClassName / SHELLDLL_DefView / ComboBoxEx32` 和文件名框 `1148` 子控件。
- **非阻塞延迟与安全恢复文件名**：去除主循环 `time.sleep(0.7)`；仅在跳转完成后才恢复原文件名，避免冲掉网盘/NAS 慢速跳转。
- **修复托盘抢焦点**：点击托盘/主面板「立即同步」会自动切回最近活跃的文件对话框再同步。

### 4. 护眼对比度调节增强
- 如实检查 `SetDeviceGammaRamp` 返回值，在 Win11 HDR / 自动颜色管理拦截时给出明确提示，不再静默谎报成功。
- 读取 `GetDeviceGammaRamp` 失败或返回全零时自动回退标准线性恒等曲线，绝不写坏还原基准。
- 监听显示器热插拔、`WM_DISPLAYCHANGE`、休眠唤醒及锁屏解锁事件，自动恢复舒适档。
- 滑块参数写入增加 400ms 防抖。

### 5. 绿色便携与安全分享
- 取消原 `DialogFolderSync` 强制自我复制到 `%LOCALAPPDATA%` 并静默加自启的做法；统一为便携模式，配置存同目录（无写权限时自动回退 `%LOCALAPPDATA%\BIMDeskTools`）。
- 主面板提供「**导出同事分享包（脱敏）**」，自动清空所有个人 API Key 生成可直接发给同事的 ZIP 包。

## 本地开发与构建

```powershell
# 1. 创建虚拟环境并安装依赖
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe PySide6 pywin32 numpy sounddevice requests pyinstaller pytest

# 2. 运行测试与冒烟自检
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\python.exe main.py --self-test

# 3. 本地启动
.\.venv\Scripts\python.exe main.py

# 4. 打包单文件 exe 及脱敏分享包
.\build.ps1
```

## 自动发布（GitHub Actions）

推送 `v*` 标签（如 `git tag v1.0.0 && git push origin v1.0.0`）将自动在 `windows-latest` 上运行测试、打包单文件 `.exe` 并发布到 GitHub Release。

## 配置文件说明

首次运行会自动创建 `config.json`（模板见 [config.example.json](config.example.json)）。`config.json` 与日志已加入 `.gitignore`，请勿提交包含个人 API Key 的配置文件。
