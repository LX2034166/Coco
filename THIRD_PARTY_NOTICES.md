# 第三方依赖和可选功能

源码包不含 Python 解释器、第三方模型权重、音色、Android 安装包、第三方摄像头运行时或授权文件。安装的依赖遵循各自发行版的许可。服务商和第三方工具名称用于描述兼容性。

## 桌面基础环境

Python 的 Tkinter、SQLite 与 Windows 系统接口承担窗口、本地存储和快捷键功能。通过 [基础依赖清单](requirements.txt) 安装 aiohttp、HTTPX、NumPy、Pillow、Pydantic、pypdf、qrcode 和时区数据。开发测试另需 pytest。

## 可选功能

根据平台和 Python 版本从 [扩展清单](requirements-optional.txt) 选择所需的依赖。扩展可能含本机库，安装前请核对对应版本和许可。

| 功能 | 相关项目与条件 |
| --- | --- |
| 语音与录屏 | PyAV、sounddevice、edge-tts、sherpa-onnx、faster-whisper、pywebrtc-audio、SciPy。网络合成会发送要朗读的文本。语音识别或本地合成模型需自行取得。 |
| 本机模型 | 可选用 Ollama 的兼容接口。服务和模型需先在本机就绪。默认个人记忆向量模型名称为 `qwen3-embedding:0.6b`。 |
| 摄像头手势 | 原生扩展需要兼容的 OpenCV 和 MediaPipe 环境及获授权的 Hand Landmarker 模型。模型路径为 `pet/vendor/mediapipe/hand_landmarker.task`。网页端手势的第三方运行时未分发。普通桌宠不需要相机。 |
| 网关与调度 | FastAPI、Uvicorn、LangGraph、MCP、OpenTelemetry。独立网关与外部工具需要单独配置。 |
| 手机 PWA | 使用浏览器安装。远程连接可自备 Tailscale。 |
| 其他本地扩展 | 第三方语音后端、权重与外部画像插件未打包，默认运行无需这些组件。 |

本项目包含 Coco 应用图标和提醒音。桌宠立绘与动作帧需要另行取得，其使用受权利人许可约束。
