# LiveTranslate（神椿特化版 / Kamitsubaki Edition）

[English](README.md) | **中文**

> 本仓库 Fork 自开源项目 [TheDeathDragon/LiveTranslate](https://github.com/TheDeathDragon/LiveTranslate)（MIT License），在保留全部上游功能的基础上，针对 **神椿系（KAMITSUBAKI / V.W.P）日语直播同传** 与日常观播体验进行了深度特化与稳定性增强。

## 神椿特化与增强特性

- **神椿同传术语库与 Kotoba-Whisper 同音纠错**：内置 [glossaries/kamitsubaki.md](glossaries/kamitsubaki.md) 与一键同步脚本 [sync_glossary.py](sync_glossary.py)，覆盖 V.W.P 五魔女、神椿/深脊界/少女革命计划/同位体、Live/专辑专名与常见 ASR 同音错字（含 `p/f/h` 音变还原与防脑补护栏）。
- **实时日文草稿条（Live Draft）**：说话期间在悬浮窗底部实时预览浅灰色日文识别草稿（默认 `0.9s` 刷新，支持在设置中开关与调速），定稿后立即清空，兼顾低延迟与完整上下文质量。
- **主翻译单线程保序 + 线程安全上下文**：主翻译队列严格按发言顺序执行，`Translator` 历史记录读写加锁保护，避免并发乱序污染上下文。
- **耳机 / USB 声卡热插拔自动恢复**：基于 Windows Core Audio（`IMMDeviceEnumerator` + `IMMNotificationClient`）实时监听默认设备切换与端点插拔（含换口重插、同口重插与死流检测），自动重建 WASAPI Loopback 采集流，打开设置面板时同步刷新实时设备列表。
- **Kotoba-Whisper 与 RTX 50 系列适配**：`asr_engine.py` 自动注册 venv 内 CUDA 12 DLL 目录并关闭 `condition_on_previous_text` 防止歌回/BGM 复读；提供 [user_settings.kamitsubaki.example.json](user_settings.kamitsubaki.example.json) 脱敏预设（VAD `1.4s / 10.0s / fixed 0.9s` + DeepSeek / Ollama 模板）。
- **无黑框启动与 UI 细节优化**：新增 [launch_silent.pyw](launch_silent.pyw) 无控制台启动器（兼容 `pythonw.exe` 子进程）、[start_with_ollama.bat](start_with_ollama.bat)、`compact` 紧凑模式记忆持久化及字幕窗口左键拖动支持。

### 神椿特化版快速配置

1. 克隆本仓库并按下方「从源码安装」完成环境安装：
   ```bash
   git clone https://github.com/rimesekai/LiveTranslate.git
   cd LiveTranslate
   ```
2. 将 [user_settings.kamitsubaki.example.json](user_settings.kamitsubaki.example.json) 复制为 `user_settings.json`（或直接运行 `.venv\Scripts\python.exe sync_glossary.py` 自动生成并同步最新术语库），然后在设置面板填入你的翻译 API Key（如 DeepSeek）。
3. 推荐配合日语专精模型 `kotoba-whisper-v2.0-faster`（放置到 `models/kotoba-whisper-v2.0-faster`，或在设置中选择其他 Whisper / SenseVoice 模型）。

---

Windows 实时音频翻译工具。捕获系统音频（WASAPI loopback）和可选的麦克风输入，语音识别后调用 LLM API 翻译，结果显示在透明悬浮字幕窗口上。

适用于看外语视频、直播、语音对话等场景——无需修改播放器，全局音频捕获即开即用。

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue)
![Windows](https://img.shields.io/badge/Platform-Windows-0078d4)
![License](https://img.shields.io/badge/License-MIT-green)

## 截图

![LiveTranslate](screenshot/zh.png)

## 安装视频

[![安装演示](https://img.shields.io/badge/Bilibili-安装演示-00A1D6?logo=bilibili)](https://www.bilibili.com/video/BV1K2Awz6Euw) 适用于看外语视频、直播、ASMR等场景，也可以语音输入实时并行翻译多种语音

## 功能特性

- **实时翻译管线**：系统音频 → VAD → ASR → LLM 翻译 → 字幕显示
- **多 ASR 引擎**：faster-whisper、SenseVoice、FunASR Nano、Anime-Whisper
- **远程 ASR**：通过 HTTP 把语音识别放到 GPU 机器上跑 —— 见 [REMOTE_ASR.md](REMOTE_ASR.md)
- **兼容任意 OpenAI 格式 API**：DeepSeek、Grok、Qwen、GPT、Ollama、vLLM 等
- **流式翻译显示**：翻译结果逐字实时显示
- **模型独立配置**：流式传输、结构化输出(JSON)、上下文历史、禁用思考
- **麦克风混音**：可选将麦克风输入混合到系统音频一起识别
- **低延迟 VAD**：32ms 音频块 + Silero VAD，自适应静音检测
- **透明悬浮窗**：始终置顶、鼠标穿透、可拖拽，14 种配色主题
- **CUDA 加速**：ASR 模型 GPU 推理
- **模型自动管理**：首次启动向导，支持 ModelScope / HuggingFace 双源
- **内置基准测试**：对比翻译模型速度和质量

## 更新日志

查看 [中文更新日志](i18n/CHANGELOG_zh.md) | [English Changelog](i18n/CHANGELOG_en.md)

## 系统要求

- **操作系统**：Windows 10/11
- **Python**：3.10–3.12（绿色版免装）
- **GPU**（推荐）：NVIDIA 显卡 + CUDA 12.6（RTX 50 系列等 Blackwell 架构需要 CUDA 12.8）
- **网络**：需要访问翻译 API

## 快速开始

### 绿色版（免装 Python，推荐新手）

从 [Releases](https://github.com/TheDeathDragon/LiveTranslate/releases) 下载 `LiveTranslate-portable-*.zip`，解压后双击 **`start.bat`** 即可。首次运行会自动下载便携版 Python 3.12 并按显卡安装依赖，无需预装任何 Python。

### 从源码安装

```bash
git clone https://github.com/TheDeathDragon/LiveTranslate.git
cd LiveTranslate
```

双击 **`install.bat`** 一键安装——脚本会自动：
1. 检测 Python 3.10–3.12（未安装则通过 winget 自动安装）
2. 创建虚拟环境
3. 检测 NVIDIA 显卡，选择 CUDA / CPU 版 PyTorch
4. 安装全部依赖

安装完成后双击 **`start.bat`** 启动。

更新时双击 **`update.bat`**——自动拉取最新代码并更新依赖（未安装 Git 会通过 winget 自动安装）。

<details>
<summary>手动安装</summary>

```bash
python -m venv .venv
.venv\Scripts\activate

# PyTorch（三选一）
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu126  # CUDA
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128  # CUDA（RTX 50 系列）
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu    # 仅 CPU

# 依赖
pip install -r requirements.txt

# 启动
.venv\Scripts\python.exe main.py
```

</details>

## 首次使用

1. 弹出设置向导——选择下载源（ModelScope 适合国内，HuggingFace 适合海外）和缓存路径
2. 自动下载 Silero VAD + SenseVoice 模型（约 1GB）
3. 下载完成后进入主界面

## 配置翻译 API

设置 → 翻译标签页：

| 参数 | 示例 |
|------|------|
| API Base | `https://api.deepseek.com/v1` |
| API Key | 你的密钥 |
| Model | `deepseek-chat` |
| 代理 | `none` / `system` / 自定义地址 |

## 架构

```
Audio (WASAPI 32ms) → VAD (Silero) → ASR → LLM Translation → Overlay
         ↑ 可选麦克风混音
```

```
main.py                 主入口，管线编排
├── audio_capture.py    WASAPI loopback + 麦克风混音
├── vad_processor.py    Silero VAD
├── asr_engine.py       faster-whisper 后端
├── asr_funasr.py       统一 FunASR 模型选择后端
├── asr_sensevoice.py   SenseVoice 后端
├── asr_funasr_nano.py  FunASR Nano 后端
├── asr_anime_whisper.py Anime-Whisper 后端 (日语动画/Galgame)
├── asr_remote.py        远程 Whisper 客户端 (→ asr_server.py, 见 REMOTE_ASR.md)
├── translator.py       OpenAI 兼容翻译客户端 (流式/JSON/上下文)
├── model_manager.py    模型下载与缓存管理
├── subtitle_overlay.py PyQt6 透明悬浮窗
├── control_panel.py    设置面板 UI (7 个标签页)
├── dialogs.py          设置向导、下载、模型配置对话框
└── benchmark.py        翻译基准测试
```

## 致谢

- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) — 基于 CTranslate2 的 Whisper 推理
- [FunASR](https://github.com/modelscope/FunASR) — SenseVoice / Fun-ASR-Nano
- [Anime-Whisper](https://huggingface.co/litagin/anime-whisper) — 日语动画/Galgame 专用 ASR
- [Silero VAD](https://github.com/snakers4/silero-vad) — 语音活动检测

## Star History

<a href="https://www.star-history.com/?repos=TheDeathDragon%2FLiveTranslate&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/image?repos=TheDeathDragon/LiveTranslate&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/image?repos=TheDeathDragon/LiveTranslate&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/image?repos=TheDeathDragon/LiveTranslate&type=date&legend=top-left" />
 </picture>
</a>

## 许可证

[MIT License](LICENSE)
