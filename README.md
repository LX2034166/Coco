<p align="center">
  <img src="assets/coco-256.png" width="76" alt="Coco 图标">
</p>

<h1 align="center">Coco</h1>

<p align="center"><strong>一个可以对话、记事、查资料和陪你工作的 Windows 桌面助手。</strong></p>
<p align="center">Python 3.14 · Tkinter · SQLite · 自选模型</p>

按 **Alt + F11** 唤出 Coco。你可以让它整理材料、记录待办、查找以前确认过的偏好。首次启动只需要配置模型，无需注册 Coco 账号。

[快速启动](#快速启动) · [模型连接](#模型连接) · [功能与权限](#功能与权限) · [开发与测试](#开发与测试) · [隐私说明](SECURITY.md)

## 快速启动

使用 Windows 11 x64 和含 Tcl/Tk 的 Python 3.14。将源码放在当前用户可写的独立目录，在仓库根目录运行。以下命令适用于 Git Bash。

```sh
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe run.py
```

1. 选择服务商，核对基础地址。预设模型 ID 可以下拉选择，也可以直接输入。
2. 云服务填写自己的 API Key。本机 Ollama 可留空，请先启动服务并安装所选模型。
3. 需要检查连接时，点击「测试连接」。测试会发送一条短消息，服务商可能收费。
4. 点击「保存并进入」。取消会退出，下一次仍显示向导。已配置后会直接进入桌面界面。

后续可通过 **Ctrl + , → 能力与管理 → 模型** 添加或切换连接。要重新使用向导，请先从托盘退出 Coco，再运行下面的命令。它会新增并启用连接，保留已有配置。

```sh
.venv/Scripts/python.exe run.py --setup
```

## 模型连接

| 选择 | 调用方式 | 需要提供 |
| --- | --- | --- |
| DeepSeek、通义千问、OpenAI | Chat Completions | 账号已开通的模型 ID 与密钥 |
| Anthropic · Claude | Messages | Claude 模型 ID 与密钥 |
| Ollama · 本机 | 本机兼容服务 | 已安装的模型名称 |
| 自定义 | 任选上述协议 | 可信的基础地址、模型 ID 和相应凭据 |

基础地址通常以 `/v1` 结尾，程序会自动添加协议路径。远程接口只接受 HTTPS。本机回环地址允许 HTTP。模型需要支持流式输出，工具调用和图像理解能力取决于模型本身。云服务版本、可用地域及收费以服务商为准。测试成功只代表当前连接收到了文本回复。

## 功能与权限

| 功能 | 使用方式和边界 |
| --- | --- |
| 对话与工具 | 支持流式输出、附件、任务拆分与上下文摘要。文件工具默认限制在 `workspace/`，Shell 默认关闭。 |
| 日历与记忆 | 提醒、长期记忆、纠正与检索保存在本机。个人记忆的默认向量端点使用本机 Ollama，向量模型另行准备。 |
| 个性化 | 可在设置中调整表达习惯、学习和情绪。默认人设在 `core/persona.md`，个人修改另存到本机。 |
| 桌宠 | 源码保留桌宠模块。立绘和动作帧需自行提供并放入本地 `pet/assets/`。 |
| 屏幕与电脑 | 默认关闭，在设置中主动授权后才可使用。操作有真实影响，请逐项核对确认框。 |
| 手机连接 | 默认关闭。开启后使用本机服务与配对码，通过手机浏览器安装 PWA。跨设备 HTTPS 连接需自行配置 Tailscale。 |
| 语音、录屏和集成 | 属于可选能力。云端语音需要独立授权，安装基础依赖即可使用文字对话。 |

**请保护 `settings.json`。** 该文件在项目根目录以明文保存密钥。不要分享运行过的整个目录。对话、附件、工具结果和记忆上下文在使用云端模型时可能发送给所选服务。详情见 [数据与安全](SECURITY.md)。

## 开发与测试

```sh
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe tools/check_release.py
```

测试使用模拟模型响应，覆盖向导、协议路由、记忆授权、日历、对话、任务调度和桌宠逻辑。有画面素材时会额外执行渲染测试。Tk 测试需可用的 Windows 图形会话。发布检查需要 Git 工作副本。

- `run.py` 和 `run.pyw` 是控制台与无控制台入口。
- `butler/` 包含桌面应用、模型管理、工具、记忆和设备服务。
- `core/` 包含 Agent 调度、会话、工具执行与公共人设。
- `mobile/` 是手机网页端，`pet/` 包含桌宠前端。
- `requirements-optional.txt` 列出按需安装的扩展依赖。语音模型、音色、手势模型以及第三方运行时文件不随仓库发布。具体说明见 [可选依赖](THIRD_PARTY_NOTICES.md)。

## 权利声明

© 2026 Coco Contributors。项目保留版权，当前未授予开源许可。见 [版权声明](COPYRIGHT.md)。
