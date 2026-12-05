# AGENTS.md — dlqq-llm-train 工程约定

> 本文给 AI 助手（DeepSeek Harness / Qwen Code / Claude Code / Cursor 等）阅读：
> 硬性规则、目录结构、启动链路、接口约定与运行时行为。
> 使用说明见 [README.md](README.md)（英文版 [README.en.md](README.en.md)）；
> 本文英文版见 [AGENTS.en.md](AGENTS.en.md)。
> README 与 AGENTS 是**中英文双份**的唯一说明文档，改一份必须同步改另一份。
>
> 配套仓库：
> - `dlqq-llm-model`：发布 HF 标准模型目录（config.json + model.safetensors + chars.json），不含脚本；
> - `dlqq-llm-dataset`：语料备份（私有，不公开），与代码链路无关。
>
> 本地临时目录（AIRES）的具体作用、目录结构和使用约定请查看 AIRES.md，此处不进行说明。

## 一、硬性规则（必须遵守）

本地控制台启动或手动检测时通过 `GET /api/cli` 检查程序、登录和模型目录。提供方在 `code/cli_client.py` 注册。各模型菜单复用缓存，以 `提供方/模型显示名（CLI）` 展示，以 `cli:<提供方>/<模型标识>` 路由。Codex 使用 `exec --model` 指定实际模型；旧会话的 `cli:codex` 沿用默认模型。对话走 `/api/chat`，Agent 和 QQ 共用 `/api/agent/chat`。桥接服务也会发布已检测的 CLI 模型。

CLI 子进程通过 `code/cli_logs.py` 建立独立的内存日志。生成和目录检测按块增量解码 UTF-8，保留回车、退格和 ANSI 序列。登录检测记录结果，标准输入不写入日志。本地控制台的 `GET /api/cli/logs` 按调用 ID 和字符游标分页，CLI 日志页使用 xterm 回放。保留运行中的调用和最近 24 条结束记录，每条最多 1,048,576 个字符。

`_codex_reply` 用进程级 `-c` 参数选择 `webui_https` 提供方。其 `supports_websockets=false` 让 Responses 请求直接走 HTTPS/SSE，`requires_openai_auth=true` 复用 Codex 登录。省略 `base_url` 以保留 CLI 按登录方式选择端点的行为。具名模型通过 `model_catalog_json` 使用同一可执行文件检测时返回的完整内置目录，旧版默认模型会话继续由 CLI 选择模型。

1. **技术栈固定**：Python 3.11+ / PyTorch 2.x / transformers。后端允许 `torch`、`numpy`、
   `transformers` 三个第三方库，其余一律标准库；前端以原生 HTML/CSS/JS 为主，
   **前端允许的本地第三方库**：`web/libs/` 中的 `xterm.js`（MIT）、`marked`（MIT）、
   `DOMPurify`（Apache-2.0 / MPL-2.0）和 `KaTeX`（代码 MIT，字体 OFL-1.1）；
   **不引其他框架、不引 CDN**（断网也要能用）。
2. **只使用算法和框架，禁止任何已有模型权重**：字符级模型，词表由 `code/train.py` 自己统计；
   网络使用 `transformers.GPT2LMHeadModel`，但必须从 `GPT2Config(...)` 随机初始化开始训练。
   **禁止**：
   - 用 `from_pretrained("gpt2")` / `AutoModel...from_pretrained(第三方)` 加载外部预训练权重；
   - 加载任何他人预训练的 `.bin` / `.safetensors` / `.pt` 权重；
   - 使用 HuggingFace tokenizer、预训练词表或现成模型的 embedding；
   - 把任何已有模型的权重当作初始化、微调起点或“底座”。

   **允许**用 `from_pretrained(model\<名字>\)` 读取**本项目自己刚训练出的标准 HF 目录**；
   它只是加载自己的训练结果，不能作为预训练起点，也不能加载 `model\` 之外的模型。

   **例外（仅推理代理）**：`ollama_client.py` 可以把 HTTP 请求转发给用户自己启动的 Ollama，
   不读取、不保存、不训练任何第三方权重；它只作为可选外部推理后端，不参与本项目训练链路。
3. **git 权限分三层，禁止放宽**：写操作（`commit` / `push` / `add` / `reset` / `checkout` 等）
   **无论用户是否授权都绝对禁止**；`.git` 目录**无论用户是否授权都绝对禁止读写**，无论是标准
   编辑工具（读/写/编辑）还是执行脚本或命令，一律禁止读写 `.git` 目录下的任何文件（读也不行，
   防止把只读命令写成写/删命令）。**唯一例外**：用户要求写提交信息时，先执行一次只读 git
   命令读取差异（见第 20 条）；除此之外不执行任何 git 命令，包括 `status` / `diff` / `log`。
4. **禁止用脚本批量改写源码**：逐文件、逐处确认后再改；大范围调整先出清单。
5. **禁止 AI 执行有副作用的操作**：训练、下载/清洗语料、安装、删除、解包、批量清理、
   启动 WebUI 或桥接服务、构建运行环境，一律交给用户。AI 只做只读检查、语法与静态检查、
   文档改动。
6. **`.bat` 只能出现 ASCII**；`.py` / `.properties` / `.md` / `.html` / `.js` / `.css` 用 UTF-8 无 BOM；
   Windows 下文本文件统一 CRLF。AI 自己的临时脚本/诊断文件必须放 `.ai_res\script`，
   临时输出放 `.ai_res\temp`；**禁止写入 `.cache`**，`.cache` 只放程序运行时缓存。
7. **入口/构建脚本位置固定**：源码构建脚本统一放 `script\`（`compile_start\` 编译 C 启动器、
   `make_runtime\` 重建运行时、`make_release\` 打发行包）；`.runtime\` 只放构建产物和随包运行时。
   不要把 `.bat` / `.ps1` / `.py` 散落到工程根目录或其它目录。
8. **禁止硬编码本机路径**：文档与注释里的示例只能是通用形式。
9. **权重与语料不进版本库**：`model/*`、`res/*` 均被忽略；权重发布在 `dlqq-llm-model`
   （`model\<名字>\` 标准 HF 目录与权重文件同名 `.sha256` 成对），语料备份在 `dlqq-llm-dataset`。
10. **README / AGENTS 不写本机临时目录的细节**：具体约定不在本文展开，只看文首说明。
11. **先看目录再创建/移动**：新建任何文件或目录之前，先列一下当前目录（确认路径、命名、
    是否已存在），禁止凭空拼路径、造目录。**移动文件之前也必须先列出目标路径的完整结构，
    严格按用户已经建好的目录、命名和层级执行；用户已经创建目标结构时，禁止自行改名、改层级
    或替换成自己的方案。**
12. **先回答问题，别动手**：用户只是提问、确认、咨询或讨论时，**只回答**——不改代码、不改文件、
    不执行脚本或命令、不启动进程、不改系统设置、不跑测试。先用现有信息把结论说清楚；只有用户
    明确要求「改」「修」「执行」时才动手。拿不准是不是「只是问问」时，按「只是问问」处理。
13. **跟随用户语言**：用户用哪种语言提问，就用哪种语言思考和回复；没有明确语言时默认用
    简体中文思考和回复。
14. **中英文文档必须同步**：修改 `AGENTS.md` / `AGENTS.en.md`、`README.md` / `README.en.md` 时，
    必须中英文两份一起改，不能只改其中一个。
15. **代码改动必须同步 README**：改代码、配置键、默认值、界面行为或启动方式时，
    `README.md` / `README.en.md` 的说明必须一起改；不能留下代码和文档不一致的描述。
16. **写文件只用标准编辑工具**：创建或修改文本、代码、文档必须用内置的 `write` / `edit` 工具；
    禁止用 pwsh / cmd / PowerShell（包括 `Set-Content`、`>` 重定向、`[IO.File]::WriteAllText`）
    或 MCP 命令代替写文件。构建、渲染图片等由程序产出的文件除外。
17. **`.bat` / `.ps1` 必须 pause 且支持 nopause**：正常结束和失败退出前都要停住，方便双击
    查看报错；`.bat` 识别 `nopause`、`-nopause`、`/nopause`，`.ps1` 识别 `-NoPause`
    （均不区分大小写）。AI 调用时必须传入，避免被阻塞到超时。
18. **测试必须走真实入口**：验证 `.bat` / `.ps1` 时必须像用户一样实际运行入口脚本，
    不能直接运行它内部的 `.py` 绕过入口；自动化调用加 `nopause`。
19. **改完代码必须检查**：修改代码后至少做语法检查（`py_compile` / `ast.parse`）和配置检查
    （`--check-config`）；有构建/测试脚本的按脚本走，但不执行训练、启动 WebUI 等有副作用的操作。
20. **写 git 提交信息前必须先读取 git 差异**：用户要求写提交信息时，禁止凭记忆、上一轮结论
    或旧提交信息直接编写；必须先执行一次只读 git 命令（建议组合
    `git status --short --untracked-files=all`、`git diff --stat`、`git diff --name-status`，
    必要时只读 `git diff -- <文件>`）确认本次实际改动，再按真实差异撰写。提交信息写入
    `.ai_res/git_log/<YYYY-MM-DD_HH-MM-SS>.txt`。命名前必须先查询当前实际时间，并按查询结果
    命名，禁止凭直觉或估算写文件名。提交信息由用户提交；AI 不执行 `git add` / `commit` /
    `push`；只写本仓库的改动，和本仓库无关或 git 忽略的内容不要写进 git 提交信息。
21. **git 提交信息只写本次改动本身**：不得加入“未执行 git add / commit / push”
    “提交信息由用户提交”、验证或测试结论、工具执行过程等与改动无关的说明文字；
    提交信息只描述代码、配置和文档的实际变化。
22. **第三方版本与许可证声明必须跟着实际文件走**：修改 `.runtime/python`、`web/libs/`、
    `THIRD-PARTY-NOTICES.txt` 或任何随包第三方组件的版本时，必须同时核对并更新版本号、
    许可证标识（如 MIT / Apache-2.0 / MPL-2.0 / OFL-1.1 / PSF-2.0）、本地许可证文件路径和
    版权声明，并同步 `web/index.html` 的「版权鸣谢」表与 README / AGENTS 中的相关说明。
    Python 版本以 `.runtime/python/VERSION.txt` 和 `python --version` 为准，
    前端版本以 bundle header 或官方包元数据为准，版权文字以随包 LICENSE 原文为准；
    禁止凭记忆写版本，禁止保留过期版本号或错误版权。训练依赖由用户安装且不随包分发，
    不写入随包声明；新增随包第三方组件必须同步补通知。
23. **解决不了先问用户，不要自行硬做**：遇到平台限制、缺少凭据/权限、需要用户操作服务器或
    仓库，或连续两次尝试仍无法验证结果时，必须立即停下来说明：当前结论、卡在哪里、可选方案、
    需要用户提供什么协助；禁止反复修改文件、盲目试错，或把未验证的改动当成结果交付。
24. **修改需求必须一次做完**：用户提出修改需求后，必须把该需求涉及的代码、配置、文档一次性
    全部改完，再统一汇报；禁止改到一半用“尚未完成 / 后续步骤 / 下一轮继续”收尾，也禁止把
    本可一次完成的工作拆给用户追问。AI 无法获取当前上下文占用率，不得以“上下文空间已满 /
    上下文不足”之类的说法拒绝、缩减或中断修改；只有遇到真实外部限制（权限被拒、工具不可用、
    必须由用户决策）才可暂停，并须明确说明具体限制和剩余工作。

## 二、目录结构（当前架构）

```
除 script\ 的源码构建脚本和 .runtime\ 的构建产物外，其余都在 code\ 与 web\ 里。
script/                 源码构建脚本
  compile_start/        compile_start_exe.bat / start.c / start.rc / logo.ico / logo.png：编译 .runtime\start.exe
  make_runtime/         make_runtime_env.ps1：从 .env\bin\python 重建 .runtime\python
  make_release/         make_release_env.ps1：生成 .release\dlt-<version>\
.env/                   只读上游环境样本（bin\python、bin\java、bin\mingw64、zip）
.runtime/               本地运行时与构建产物（不进版本库）
  start.exe             双击托盘入口：固定用 .runtime\python\python.exe 运行 code\webui.py
  logo.ico              可执行文件/托盘图标
  logo.png              高分辨率站点图标（/logo.png），compile_start 从脚本目录复制
  python/               项目 Python：标准库 + ensurepip + MCP BLE 依赖 bleak（构建产物，不进版本库）
  java/ libs/           内置 MCP 服务器的 Java 运行时和依赖 jar
  dlqq_mcp_server.jar   内置 MCP 服务器
  default_workspace/    Agent 默认工作区
  mingw64/              编译 start.exe 用的 MinGW-w64（构建产物）
.release/               发行包输出（bin / zip / exe，不进版本库）
licenses/               随包第三方许可证文本与未随包分发的参考实现许可证
code/                   所有 Python
  config/version.json   project_name / version（发行包脚本读取）
  webui.py              本地 Web 服务入口：设置模块路径并调用 main
  web/                  WebUI 实现模块
    webui_main.py       端口绑定、HTTP 服务和退出清理
    webui_server.py     HTTP Handler 与全部 API/SSE 路由
    webui_state.py      共享路径、锁、运行时状态和 SSE Hub
    webui_sessions.py   会话、工作区、附件、历史与 DSH 媒体辅助
    webui_mcp.py        MCP 配置、状态、重连和健康监控
    webui_agent.py      模型配置、上下文估算、usage、压缩与注入辅助
    webui_dsh.py        DSH v4 会话 ZIP 导入
    qq_service.py       QQ 服务配置、Agent 调用和运行日志
    webui_runtime.py    子进程、训练日志和环境探测
  dsh_session_import.py DSH v4 会话 ZIP 解析（展示历史 / surface 模型历史 / 媒体映射）
  env_install.py        用项目 Python 安装训练 / 对话依赖
  train.py              训练（数据管线 + 模型 + 训练循环 + 采样）
  chat.py               对话核心：ChatSession（load / reply_stream / set_params）
  chat_worker.py        对话子进程：常驻 ChatSession，stdin/stdout 走 JSON 行
  http_server.py        OpenAI 兼容桥接服务（本地模型 + API / CLI 代理）
  ollama_client.py      Ollama 原生元数据辅助（只用于 API 配置的能力补齐）
  openai_client.py      OpenAI 兼容客户端（Base URL、Key、SSE、tools、embeddings）
  mcp_client.py         MCP 客户端（STDIO / Streamable HTTP、工具 schema、tools/call）
  agent_tools.py        Agent 内置 RAGFlow 工具（知识库列表 / 检索，不依赖 MCP）
  qq_client.py          QQ 官方机器人 WebSocket / REST 客户端（标准库，不依赖 Node）
  ragflow_client.py     RAGFlow HTTP API 客户端（连接配置、知识库列表、检索）
  common.py             find_root / properties 保序读写 / 路径解析 / 父进程看门狗 / 隐藏目录
  device_utils.py       跨后端设备探测与选择（CUDA/ROCm、XPU、MPS、NPU、HPU、XLA、MTIA、CPU）
  model.py              GPT-2 封装（transformers）
  model_signature.py    权重 SHA-256 签名（compute / verify，纯标准库）
web/                    前端（被 webui.py 托管，不需要单独服务器）
  index.html            十二个页签：训练 / 对话 / Agent / QQ / API / 服务 / 环境 / 配置 / 签名 / MCP / RAG / 版权鸣谢；
                        只保留 HTML 结构，样式和脚本全部外置
  assert/               自有前端资源
    css/
      app.css           主样式
      markdown.css      聊天 Markdown 样式（自有）
    js/
      markdown.js       Markdown/LaTeX 渲染封装（自有，依赖 libs 中的库）
      core.js           基础工具、全局状态、标签页和训练终端
      sessions.js       会话/工作区打开、保存、删除、移动和附件
      composer.js       输入区控件、浮层、MCP 面板和配置表单
      models.js         模型能力配置、上下文标签和工具渲染辅助
      agent-timeline.js Agent 时间线、工具卡片、注入/插话和步骤恢复
      agent-chat.js     Agent 新建、压缩、发送、思考与 usage 状态
      settings.js       对话后端、环境/配置/签名页和训练启动绑定
      rag.js            RAGFlow 配置、工作流、知识库/检索测试和流程日志
      qq.js             QQ 机器人配置、启停、会话和运行日志
      main.js           Chat 界面、训练控制、启动初始化和 SSE 同步
  libs/                 本地第三方前端库：xterm.js / marked / DOMPurify / KaTeX
properties/             四个训练配置（要开源，注释写给外人看）
model/                  本地权重（model\<名字>\ 标准 HF 目录 + checkpoint-<step>\）
res/                    语料目录（不进版本库）
.cache/                 训练缓存/日志/配置备份/MCP 与 API 配置、检测结果、工作区注册表、会话、输入区附件、DSH 导入媒体、Agent 运行时 checkpoint（内容忽略；Windows 下自动隐藏）
THIRD-PARTY-NOTICES.txt  Python / 依赖 / 前端第三方库及未分发设计/协议参考的许可证清单（人工维护）
```

- 工程根目录靠「向上找到含 `code\train.py` 的那一级」定位（`common.find_root`），脚本搬家不失效。
- 模型 id = 目录名（`model\chat_demo\` → `chat_demo`）。
- 续训目录 `model\<名字>\checkpoint-<step>\`：`optimizer.pt` / `scheduler.pt` /
  `trainer_state.json` / `rng_state.pth`，root 只放最佳模型。

## 三、启动链路与进程模型

```
script\compile_start\compile_start_exe.bat   ← 构建 .runtime\start.exe
  └─ .runtime\start.exe
       └─ .runtime\python\python.exe code\webui.py    ← 前台运行；标准库 + ensurepip + bleak，不 import torch
            ├─ 子进程 .runtime\python\python.exe code\train.py --config <cfg> --parent-pid <webui_pid>
            ├─ 子进程 .runtime\python\python.exe code\chat_worker.py --config <cfg> --parent-pid <webui_pid>
            ├─ 子进程 .runtime\python\python.exe code\http_server.py --port <port> --events --parent-pid <webui_pid>
            ├─ 子进程 .runtime\python\python.exe code\env_install.py ...（环境页安装依赖）
            └─ 子进程 .runtime\python\python.exe code\model_signature.py --mode compute|verify --parent-pid <webui_pid>
```

- **入口构建**：`start.exe` 是 C 启动器，负责定位项目根目录、启动内置 Python 并转发命令行参数；
  源码包首次使用先运行 `script\compile_start\compile_start_exe.bat`，发行包已自带可执行入口。
- **没有面向用户的 CLI**：文档不介绍命令行用法；`--config` / `--parent-pid` / `--events` 等
  参数是 WebUI 与子进程之间的**内部协议**，不承诺兼容。
- **解释器统一**：WebUI、训练、对话、桥接服务、签名和环境安装全部使用
  `.runtime\python\python.exe`；`common.resolve_python()` 不再读取 `properties\python=`，
  也不回退 PATH，缺失时直接提示运行 `script\make_runtime\make_runtime_env.ps1`。
- **依赖安装**：随包 Python 带标准库 + `ensurepip`，并预装内置 MCP BLE 后端所需的
  `bleak`；训练 / 对话依赖由「环境」页调用
  `code\env_install.py` 安装到同一个项目 Python，不引导用户另装系统 Python。
  安装表单按 PyTorch / Numpy / transformers 三行填写；PyTorch 的芯片类型下拉框来自实际可用的
  硬件后端（CPU / GPU NVIDIA / AMD / Apple / XPU 等），CUDA 版本输入框填数字版本
  （CUDA 12.6 / ROCm 6.2），Torch 库版本单独填写。`cu126` 等只做内部映射。
  检测环境只负责芯片类型/加速器版本；同时读取当前已安装版本填入版本框。已安装 torch 时 CUDA
  输入框填入安装包自带的 `+cuXXX` 版本（例如已安装 `2.11.0+cu128` 就填 12.8），ROCm 填
  `+rocmX.Y`，不再被驱动版本覆盖；未安装时才按实际检测处理：NVIDIA 用 `nvidia-smi`，
  AMD 用 ROCm 信息/torch HIP，Apple 用 macOS/MPS，Intel XPU/NPU 用系统视频控制器/PnP，
  NPU/HPU/XLA/MTIA 以已安装 torch 后端为准。CUDA 低于 12.6 时环境页显示
  “未安装-未找到可用的PyTorch版本”并禁止安装；高于 13.4 时按最高支持的 `cu134`
  填入；12.6～13.4 之间按实际版本填入。安装时跳过已安装且版本相同的库。版本输入框留空即安装最新版。
  训练 / 对话 / 桥接服务统一通过 `device_utils.select_device()` 选择设备：CUDA/ROCm → XPU
  → MPS → NPU → HPU → XLA → MTIA → CPU；CUDA/XPU 使用 bf16 autocast，其它后端走 fp32。
  `make_release` 把发行包 Python 限定为解释器 + pip/ensurepip + MCP BLE 后端，
  site-packages 白名单之外（包括 torch / numpy / transformers 及其全部传递依赖）全部删除，
  并校验白名单包可导入；训练依赖只留在本地 `.runtime\python`。发行包不复制 README /
  AGENTS，只复制 LICENSE 与 THIRD-PARTY-NOTICES.txt；同时带上
  `model\chat_demo`（已训练权重）和 `res\chat_demo`（演示语料）。项目版权声明写在 LICENSE 首部，
  不单独维护 COPYRIGHT 文件。
  安装日志落盘到 `.cache\train-logs\env\install-*.log`，SSE 断开或浏览器刷新后用
  `GET /api/env/log` 回填；环境页实时用 xterm 原样渲染 pip 的 `\r` / ANSI 原生进度条，
  历史日志回填时会去掉进度条刷新的中间帧和 ANSI，只保留最终可读内容，避免窄窗口重放出现残影。
  不额外生成进度条或心跳日志。日志目录按页面隔离：
  `train-logs\train\` / `env\` / `server\` / `chat\` / `sign\`。
  WebUI 启动时显示逐项检测进度（Python、RAGFlow、MCP、API 模型、CLI 环境和模型）；RAGFlow 未配置 API Key 时
  只显示未配置，不发网络请求，检测成功后把知识库名称写入环境页并同步 RAG 页知识库列表；
  之后训练、对话、服务启动前不重复自动检测，只有手动【检测模型】、环境页【检测环境】或 RAG 页
  【测试连接 / 拉取知识库】才重新检测。环境页的【检测环境】只检测 Python/加速器，不重复探测
  RAGFlow；RAG 页手动检测会更新环境页的 RAGFlow 状态。Ollama 作为 API 配置放在 API 页。
  训练页和环境页的 xterm 都使用固定视口、由 xterm 自己的 `.xterm-viewport` 滚动，
  外层 `.xterm-log` 不再套第二层滚动，避免滚动条只能单方向拖动。
- **生命周期**：`start.exe` 是托盘程序，不创建控制台窗口；右键托盘图标 →「退出」= 退出
  （先 `terminate()` 子进程，5 秒不退再 `taskkill /F /T`）；**关浏览器标签不算退出**，
  训练照常跑，重新访问控制台地址即可。启动输出写入 `.cache\launcher.log`。
- **看门狗**：子进程按 `--parent-pid` 每 3 秒用 `ctypes` `WaitForSingleObject` 检查父进程句柄，
  父进程一消失就 `os._exit(1)`（防 webui 被强杀留下孤儿）。
- **Job Object**：子进程还会加入一个 `KILL_ON_JOB_CLOSE` 的 Job，WebUI 进程一消失，内核
  直接杀掉 job 里的全部进程；托盘进程被强制结束时也能兜住，不依赖看门狗轮询。
- **端口**：控制台默认 `127.0.0.1:49134`；被占用时**不自动换端口**，提示输入新端口，
  直接回车退出（`--port` 指定时同样处理）。
- **安全**：控制台只绑 `127.0.0.1`，每次启动生成一次性 token，`/api/*` 全部校验。

## 四、WebUI 接口约定（改接口必须同步 `web/assert/js/*.js`，涉及结构时再改 `web/index.html`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/env` | 查询/检测项目 Python（`check=1` 才 probe；返回 torch/numpy/transformers/pip/CUDA、`system.chip/devices`、最近一次 `system.ragflow` 状态，以及 `system.torch_recommend` 显卡/驱动推荐；环境页不会在这里重新探测 RAGFlow） |
| GET | `/api/env/log` | 返回 `train-logs\env\` 中最近一份安装日志的**可读历史尾部**（实时进度帧和 ANSI 已清理）和 `running`，用于浏览器刷新后回填环境安装日志 |
| GET | `/api/env/latest` | 查询 PyPI / PyTorch 源的最新 torch、numpy、transformers 版本，并返回实际可用的 PyTorch 构建列表；网络失败时回退到已安装/推荐版本 |
| GET | `/api/env/ollama` | 兼容旧接口：检测 Ollama 地址、版本和模型数量（主流程已改用 API 配置） |
| GET | `/api/configs` | 配置列表 + 解析后的键值 |
| GET | `/api/models` | `model\` 下的标准模型目录清单（含是否已签名） |
| GET | `/api/chat/configs` | 对话下拉用：本地配置 + OpenAI 兼容 API + CLI 的对话模型（带 backend 标记） |
| GET | `/api/service/configs` | 服务页下拉用：本地配置 + OpenAI 兼容 API + CLI 的对话 / 嵌入模型 |
| GET | `/api/mcp/configs` | MCP 服务器配置列表（STDIO / HTTP）+ 上次检测结果 |
| POST | `/api/mcp/configs` | 保存 MCP 服务器配置到 `.cache/mcp_servers.json` |
| POST | `/api/mcp/test` | 连接 MCP 服务器并返回 tools/list |
| POST | `/api/mcp/detect` | 启动时/手动检测全部 MCP 服务器，结果写入 `.cache/mcp_status.json` |
| GET | `/api/openai/configs` | OpenAI 兼容 API 配置 + 模型、工具、思考能力检测结果（不返回 Key） |
| POST | `/api/openai/configs` | 保存 API 配置到 `.cache/openai_apis.json`，并立即检测模型 |
| POST | `/api/openai/detect` | 启动时检测全部已保存 API 的 `/models`，结果写入 `.cache/openai_status.json` |
| POST | `/api/openai/test` | 只检测当前选中的 API（草稿也可）；已保存配置同时更新状态并返回模型/思考能力 |
| POST | `/api/openai/model` | 保存单个模型的上下文、最大输出、输出字段名、工具能力、输入类型和思考档位映射 |
| GET | `/api/sessions` | 会话列表；`?id=` 返回单个会话；`?id=&history_page=1&history_turns=5&history_before=<n>` 只返回最近 5 个用户轮次及 `history_total` / `history_start` / `history_has_more` / 用户轮次 `history_outline`（也兼容旧的 `history_limit=<消息条数>`）；`?kind=chat\|agent&workspace=` 过滤；Agent 会话带 `running` 表示后端仍有轮次在后台执行 |
| POST | `/api/sessions` | 保存会话（历史、模型、MCP 总开关与多服务器选择、工具、思考等级、Agent 工作区、排队消息 `queue`）；带 `history_start` 时与旧历史前缀合并，支持懒加载分页；`mcp_servers` 是启用服务器 id 列表，`mcp_tools` 按服务器保存工具勾选，`mcp_available_tools` 保存上次看到的完整工具目录用于判断新增/移除；`tool_snapshot` 是后端专用工具声明快照，普通保存不能覆盖；assistant 历史项可带仅 UI 使用的 `steps`（上下文注入/思考/工具/回答分段），发送模型前会被剥离 |
| POST | `/api/sessions/import-dsh` | 请求体为 DSH v4 导出的会话 ZIP；`workspace_id` 指定目标工作区，`name` 为原始文件名。返回导入统计和会话元数据；图片复制到 `.cache/dsh_imports/<会话>/media`，由 `GET /session-media/<会话>/<文件>` 提供懒加载 |
| POST | `/api/sessions/delete` | 永久删除会话；请求体必须带 `confirm_workspace` 和 `confirm_name`，分别与会话所属工作区名称、会话标题完全一致才执行；同时清理该会话的附件、DSH 导入媒体和 checkpoint |
| POST | `/api/sessions/rename` | 会话改名 |
| POST | `/api/sessions/move` | 把 Agent 会话移动到另一个工作区 |
| POST | `/api/attachments` | 输入区粘贴/选择的 `.txt` / `.md` 文本写入 `.cache/attachments/<会话 ID>/<uuid>.<ext>`，返回缓存文件的绝对路径、名称和大小；单文件上限 1MB |
| POST | `/api/attachments/check` | 草稿恢复时校验附件路径：请求体 `paths`，只接受 `.cache/attachments` 内真实存在的文件，返回 `items[{path, ok}]` |
| GET | `/api/workspaces` | Agent 工作区注册表（路径、标题、默认工作区） |
| POST | `/api/workspaces` | `action=add` 添加绝对路径工作区；`rename` 改名，默认工作区拒绝改名；`delete` 删除非默认工作区，必须带 `confirm_name` 和 `confirm_path`，分别与工作区标题、绝对路径一致；删除前把该工作区的 Agent 会话迁入默认工作区 |
| POST | `/api/workspaces/pick` | 弹出本机原生目录选择窗口，返回绝对路径 |
| GET | `/api/workspace` | 兼容旧接口：默认工作区 ID、标题和最近会话 |
| POST | `/api/mcp/restart` | 手动重连指定 MCP 服务器并刷新工具列表 |
| GET | `/api/rag/config` | 读取 RAGFlow 连接配置（不返回 API Key，只返回 `api_key_env` 和 `env_ready`） |
| POST | `/api/rag/config` | 保存 RAGFlow 地址 / 端口 / API Key 环境变量名 / 超时 / 返回片段数 / 默认知识库 / 检索大模型 / 工作流到 `.cache/ragflow.json`（不保存 Key 本身） |
| POST | `/api/rag/test` | 连接 RAGFlow 并返回 `/api/v1/datasets` 知识库列表；请求体可带草稿配置，API Key 从进程环境变量读取 |
| GET | `/api/rag/models` | RAG 页「大模型检索」下拉用：返回可用的 OpenAI 兼容 API / CLI 对话模型（不返回 Key） |
| POST | `/api/rag/llm_retrieve` | 按工作流用指定 API / CLI 大模型改写/复核检索结果，再调用 RAGFlow 检索并返回命中片段；不生成回答、不写入会话；每次调用写一条流程日志 |
| GET | `/api/rag/logs` | 返回最近的大模型检索流程日志（`limit` 可选），供 RAG 页「日志」页签展示 |
| POST | `/api/rag/logs/clear` | 清空 RAG 检索流程日志 |
| GET | `/api/rag/probe` | 探测 RAGFlow 环境变量、地址和知识库连通性，返回 `datasets` 名称/ID 列表，更新环境页缓存的 RAGFlow 状态；WebUI 启动和 RAG 页手动检测使用 |
| POST | `/api/rag/retrieve` | 调用 RAGFlow `/api/v1/retrieval` 测试检索，返回命中片段 |
| GET | `/api/agent/configs` | Agent 可用的工具模型 + MCP 服务器 + 检测结果 |
| GET | `/api/agent/tools?server=<id>` | 获取某个 MCP 服务器的工具（供 Agent 多选）；每项同时返回原始 `name` 和模型侧 `public_name`（`mcp__<serverName>__<rawName>`） |
| POST | `/api/agent/chat` | Agent 工具循环，SSE：`meta` / `inject` / `steer` / `compaction` / `context` / `reasoning` / `tool_pending` / `tool` / `tool_result` / `token` / `done` / `error`；API 模型的 `done.usage`/`done.session_usage` 带本轮和会话累计统计，`compact=true` 时手动压缩；`servers` 为本次启用的多台 MCP 服务器 id 列表（旧前端只传 `server`），`mcp_enabled=false` 时不发送任何服务器和 `tools`；`meta.servers` / `meta.tool_errors` 返回服务器名和加载失败信息；`inject.items` 只在本轮真正追加 AGENTS.md / runtime-context / 时钟快照 / 工具目录变化 / 模型切换，或首次/更新系统提示词、工具定义时发送，描述新增的上下文内容和“首次注入/已更新/新快照/模型切换”标签；`compaction` 表示自动压缩 running/none/error 进度，最终结果仍通过 `inject.items`（`kind=compaction`，带同一 id）显示；`steer` 表示运行中插话消息已注入当前步骤边界 |
| POST | `/api/agent/inbox` | 运行中 Agent 的插话收件箱：`session_id` + `content`（字符串或 OpenAI content 数组）+ 可选 `ts` / `request_id`；当前轮次仍接受插话时返回 `accepted=true, placement=steering, id=<稳定ID>`，否则 `accepted=false, placement=queue`，由前端转为排队；同一内容同时插话按 id 对账 |
| POST | `/api/agent/stop` | 显式停止某个 Agent 轮次：请求体 `session_id`；设置该轮次取消标志，后台循环在步骤边界落盘并结束，返回 `stopped` 和尚未 claim 的 `pending_steering`。浏览器关闭 SSE 不等于停止 |
| GET | `/api/qq/config` | 读取机器人配置、Agent 模型、QQ 根目录、聊天工作区树和运行状态 |
| POST | `/api/qq/config` | 保存环境变量名和群聊 @ 设置 |
| POST | `/api/qq/session/model` | 按工作区和会话 ID 保存模型路由名。旧会话优先恢复最后实际请求的模型，其次使用旧配置。新会话从工作区当前会话继承，入站消息固定使用接收时的会话和模型 |
| QQ 指令 | `/model [编号或名称]` | 在 Agent 调用前处理。编号对应本会话最近展示的列表，切换复用会话模型校验、保存和界面通知 |
| QQ 指令 | `/model thinking [等级]` | 列出或设置当前会话模型支持的等级。与页面共用 `/api/qq/session/model` 的校验逻辑；模型与等级一起持久化、继承并传入 Agent 请求。旧记录缺少等级时读取为 default |
| GET | `/api/qq/workspaces`、`/api/qq/history` | 读取 QQ 工作区树；按工作区与会话 ID 校验归属后读取历史 |
| POST | `/api/qq/root`、`/api/qq/session` | 移动根目录；在选定聊天新建或切换会话 |
| POST | `/api/qq/workspace/name` | 保存工作区显示名；留空恢复 QQ 事件提供的群名或私聊昵称。子目录始终以目标 ID 命名 |
| SSE | `qq-workspace-name` | 网关收包或后台资料查询发现名称变化时更新树，不重载会话历史。启动和打开 QQ 页时按已登记的目标 ID 刷新，群/私聊查询按各自限频合并排队 |
| POST | `/api/qq/session/rename`、`/api/qq/session/delete` | 按工作区与会话 ID 修改树中标题或删除非当前、空闲的会话。删除校验工作区与会话名称，保留其余会话编号；登记待清理项后清理历史 |
| POST | `/api/qq/start` | 启动 QQ 官方机器人 WebSocket 服务；QQ 消息交给本机 Agent，可调用内置/MCP 工具 |
| POST | `/api/qq/stop` | 停止 QQ 机器人服务 |
| GET | `/api/qq/logs` | 返回 QQ 会话/运行日志（`since` 可选），供 QQ 页刷新回填 |
| POST | `/api/qq/logs/clear` | 清空 QQ 页日志 |
| GET | `/api/corpora` | `res\` 下的语料目录（文件数、体积） |
| GET | `/api/train/status` `train/log` | 训练状态与增量日志 |
| GET | `/api/server/status` | 桥接服务状态与端口 |
| GET | `/api/events` | SSE：`train-raw` / `server-log` / `server-chat` / `server-embedding` / `env-raw` / `mcp-status` / `qq-log`；`train-raw` 与 `env-raw` 保留 `\r`，由 xterm 渲染；`mcp-status` 在 MCP 断连/重连/工具列表刷新时推送 |
| POST | `/api/config/save` | 逐行改 value 保存（保注释与键顺序），先备份 |
| POST | `/api/env/install` | 用项目 Python 安装 torch / numpy / transformers；`torch_type=cpu|gpu|xpu|auto`，`torch_version` / `numpy_version` / `transformers_version` 可留空；`torch_index` 支持 `auto` / `cpu` / `xpu` / 任意 `cuNNN` / `rocmX.Y` / wheel 索引 URL；Apple MPS 用空 index 走默认 PyPI；原始输出走 `env-raw` |
| POST | `/api/env/stop` | 停止正在运行的依赖安装，连同 pip 子进程树一起强制结束；返回 `stopped` |
| POST | `/api/train/start` `train/stop` | 启动 / 停止训练子进程 |
| POST | `/api/chat` | 对话，返回 SSE：`context` / `meta` / `reasoning` / `token` / `done` / `error`；API 模型的 `done.usage`/`done.session_usage` 带本轮和会话累计统计 |
| POST | `/api/server/start` `server/stop` | 启停桥接服务 |
| POST | `/api/sign` | `mode=compute|verify`，跑签名工具 |

- 桥接服务每次完成对话会往 stdout 打一行 `@@EV@@ {json}`（`--events`），
  webui 读线程按前缀识别后转成 SSE `server-chat`，页面「服务」页据此显示问答；
  embedding 成功时转成 `server-embedding`，在「向量」子页显示摘要。
- SSE 用 `data: <json>\n\n`，一条连接一个线程；新增长连接接口要考虑线程上限。

## 五、配置文件（properties）约定

- **语法**：一行一个 `key=value`，`#` 开头是整行注释。
- **禁止行尾注释**：解析器按 `split("=", 1)` 取值，行尾注释会被当成值。
- **四个配置保持同构**：`chat_demo` / `dlqq_exam` / `dlqq_llm` / `dlqq_poem` 键集合、顺序、分节一致。
- **只能写 `CONFIG` 里已有的键**：`code/train.py` 的 `CONFIG` 是唯一来源。
- **保存规则**：一律走 `common.save_properties`（只改 value，保留注释/空行/顺序），
  保存前按文首说明的临时目录约定备份。
- **不再有 `python=` 键**：解释器固定为 `.runtime\python\python.exe`，旧配置里遗留的
  `python=` 只会被忽略，不参与任何解析。
- **续训由界面决定**：训练页【继续训练】按钮会传 `resume=true`，配置里不再有 `resume` 键。

| 键 | 含义 |
|---|---|
| `data_path` | 语料**目录**（相对工程根） |
| `model` | 模型名，自动落到 `model\<名字>\` 标准 HF 目录 |
| `cache_dir` | 切词缓存目录（默认 `.cache`） |
| `chat_mode` / `chat_temperature` / `chat_top_k` / `chat_max_new` | 对话参数，加载时读取 |
| `n_layer` / `n_head` / `n_embd` / `block_size` / `batch_size` | 结构与每步 token 数 |
| `max_iters` / `eval_interval` / `eval_iters` | 步数与评估节奏 |
| `lr` / `warmup_iters` / `lr_decay` / `min_lr_frac` / `weight_decay` / `grad_clip` / `dropout` / `seed` | 优化 |
| `grad_accum` / `grad_checkpoint` | 等效 batch / 省显存 |
| `save_every` / `keep_best_checkpoints` / `keep_forced_checkpoints` / `save_dtype` | 定时存档 / 最优存档上限 / 强制存档上限 / 存档精度 |
| `max_vocab` / `val_frac` | 词表上限 / 尾部验证集比例 |

## 六、运行时行为（改代码前先理解）

**训练日志回填**：`/api/train/log` 只读取 `train-logs\train\` 下的训练日志；
环境、服务、对话、签名日志分别在 `train-logs\env\` / `server\` / `chat\` / `sign\`，
各页面只读自己的目录，不再从同一个平铺目录按文件名猜。

**数据管线**：分块读（4M 字）→ `np.bincount` 统计 → 取前 `max_vocab` → `searchsorted` 编码 uint16
写缓存 → 训练用 `np.memmap` 随机读，内存与语料大小无关。
缓存指纹 = 源绝对路径 + 每个文件的（相对路径、大小、mtime、格式、问答字段）+ `max_vocab` + `val_frac`；
**改这些会让缓存失效**（15 GB 语料约 5 分钟重切）。

**验证集**从语料**尾部**切；按类别排序的语料要先打乱。

**上下文自动缩水**：`_safe_T = min(训练 token, 验证 token) - 2`，`block_size` 更大时会被自动调小。

**保存策略**：验证损失变好时更新 `model\<名字>\` 最佳模型，并写一个
`checkpoint-<step>\`；`save_every > 0` 时额外写 checkpoint。
checkpoint 始终保留 `optimizer.pt` / `scheduler.pt` / `rng_state.pth`，可续训；
`keep_best_checkpoints` / `keep_forced_checkpoints` 分别限制最近 N 个最优/强制
checkpoint（0 = 不保留，-1 = 不限制）。
root 目录始终只有 `config.json` / `model.safetensors` / `chars.json` / `meta.json`，
不含优化器，可直接发布。

**对话参数优先级**：`显式参数` > `properties\<配置名>.properties` > `模型文件里存的` > `默认值`
（网页对话与桥接服务都按这个顺序取，`chat.py` 与 `http_server.py` 各实现一份，改一处要同步另一处）。

**API（OpenAI 兼容，含 Ollama）**：`openai_client.py` 只用标准库实现 chat completions、models 和
embeddings 请求。配置保存在 `.cache/openai_apis.json`，只保存 `name` / `base_url` / `api_key_env`；
`api_key_env` 可为空，空值时不发送 Authorization，供 Ollama 等本地服务使用。
模型不由配置指定：WebUI 启动时和 API 页手动检测都会请求 `/models`（不消耗生成 Token），
Ollama 配置还会用 `/api/show` 补齐类型、工具、思考和上下文。每个模型用
`api:<配置id>/<模型>` 作为 id，类型分为 `chat` / `embedding`；Chat/Agent 只用 chat，
服务页两者都列。API 模型由桥接服务代理 `/v1/chat/completions` 和 `/v1/embeddings`；
CLI 模型也出现在服务页和 `/v1/models`，由桥接服务调用 `cli_client.reply`，只返回最终文本，
不支持工具调用。RAG 的大模型改写/复核同时支持 API 和 CLI。
Ollama 配置的聊天超时为 600 秒，其他供应商为 300 秒；Ollama 长时间思考不应被 300 秒误断开。

模型能力采用“自动检测 + 手工覆盖”：

- 上下文、最大输出：检测不到时界面显示“未知（供应商默认）”，内部使用保守预算；
- 每个 API 模型的 `output_field` 指定输出预算的顶层请求字段。WebUI 默认发送
  `max_tokens`，可选 `max_completion_tokens` 或自定义名称。流式对话、Agent、QQ、
  上下文摘要和 RAG 的对话请求在发送时使用同一套字段映射。
- 工具能力：`tool_use` 为 `native` / `none` / `unknown`，不再按模型名猜；
  Agent 允许 `native` 和 `unknown`，只隐藏明确 `none`；
- 输入类型：`input_modalities` 至少 `text`，可增加 `image`；
- 思考：`reasoning_efforts` 是“档位 → API 参数值”的映射，`off` 为 `null`；
  界面另提供 `default`（Default，不传任何思考参数），与显式 `off` 区分；
  未知模型不再伪造四档。
  自定义档位保留名称的大小写，对话、Agent 和 QQ 按名称查找对应的 API 参数值。

API 页点击模型行可手工覆盖上述字段，保存在 `.cache/openai_model_overrides.json`，
自动检测不会覆盖手工值。上下文上限从 `/models` 的 `context_length` / `context_window` /
`max_model_len` 等字段读取。API 请求会按上下文预留输出空间后压缩历史：使用 DSH 风格
80% 阈值和 16% 近期保留预算，把旧历史替换为检查点摘要；摘要请求复用原 system prompt、
tools 和旧消息前缀，压缩指令追加在末尾，尽量复用 provider 热前缀。压力超过阈值时先按
DSH 工具结果 pruner 的 8192 字符阈值、head 4096 + tail 1024 策略裁剪，再决定是否摘要；
摘要失败时退回按工具调用组裁剪，`tool_calls` / `tool_result` 必须成对保留。上下文
溢出错误会强制压缩并重试一次。中文/非 ASCII 先按约 1 字符/token 保守估算；provider 返回
`prompt_tokens` 后用实际值平滑校准 `token_scale`（仿 DSH tokenMeter 的 usage 基线），
并给 `max_tokens` 加上“上下文 − 当前输入 − 安全余量”的上限。压缩/溢出重试生成的摘要通过
`inject.items`（`kind=compaction`）显示为 DSH 风格 marker：折叠显示压缩项数和估算 token，
展开后 Markdown 渲染摘要；手动 `/compact` 同样显示。工具结果裁剪和历史裁剪也使用该 marker，
但分别显示“工具结果裁剪 / 历史裁剪”；只有 `prune` 不生成摘要、不清上下文快照、不重注入。
Agent 输入框支持 `/compact`，也可从输入框【＋】→「压缩上下文」
执行同样的手动压缩。手动压缩先显示“正在压缩”卡片，完成后同一张卡片更新为摘要/裁剪结果；
手动压缩只在空闲时可用，运行中由自动压缩在步骤边界执行。摘要压缩重注入工作区、当前时间和
工作目录下所有 `AGENTS.md` / `CLAUDE.md`；仅工具结果裁剪不注入这些上下文。
Agent 的 `max_tokens` 默认 256K（有模型输出字段时用模型值，并受上下文限制），它不是上下文上限；
单轮输出上限和上下文窗口分开计算。Chat / Agent 输入框下方的状态栏显示按字符数估算的上下文
占用率圆环、本轮和会话的缓存命中率（并列显示），以及本轮和会话的输入/输出 token；三项固定显示，缺失值显示“—”，
配置刷新/模型切换不能清空当前会话统计；点击任一项弹出详情，输出上限不再
默认平铺。Agent 实际请求模型变化时追加一条 DSH 风格
`[model changed: ...]` 上下文并显示「模型切换」卡片；只改思考档位不追加。切换模型后
旧模型的当前轮上下文占用、缓存和 token 不继续用：本轮统计清空，按新模型窗口重新估算；
会话累计 token 保留，但跨模型缓存命中显示“—”。Ollama 不返回缓存命中字段，命中率显示
“—”，不能伪造 0%。图片按固定视觉 token 估算，不按 base64 字符数计费。流式回答按约 100ms 节流解析
Markdown（先不跑 KaTeX，公式显示为 `$...$` 原文），结束后再做一次完整渲染。API 模型完成一轮后
显示 provider 上报的
本轮和会话累计 token（输入、输出、缓存命中/未命中）及命中率，公式为
缓存读 /（未缓存输入 + 缓存读 + 缓存写）；兼容 DeepSeek
`prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` 和 OpenAI
`prompt_tokens_details.cached_tokens`，Agent 多步按 token 加权；无缓存字段显示“—”，
本地模型和没有缓存统计的 Ollama 不显示。会话累计写入会话 JSON 的 `usage_totals`，重新
打开会话后仍保留。流式请求对非 Ollama API 尝试
`stream_options.include_usage`，代理不支持时自动去掉重试一次。

**Agent 内置工具**：`agent_tools.py` 定义不依赖 MCP 的 RAGFlow 工具
`ragflow_list_datasets` / `ragflow_search` / `ragflow_llm_search`。WebUI 进程能读到 RAGFlow
API Key 环境变量时，前端工具列表会显示这些工具，默认全选，可单独关闭；工具列表由输入区按钮以全屏面板打开，
内置工具和 MCP 工具在同一面板里分别开关。`ragflow_llm_search` 使用 RAG 页保存的大模型
（`ragflow.json` 的 `llm_model`）先改写问题再检索；检索时同时使用原问题和改写查询，按
最低相似度过滤片段，再让模型复核片段主题并优先排序复核选中的片段；复核不会丢弃原始召回，
复核未选中任何片段时默认回退原始召回，工作流可关闭回退进入严格模式。最低相似度默认 0.3，
可在工作流里调整。
`ragflow_llm_search` 的执行步骤由 RAG 页「工作流」页签决定：先按问题长度/分句启发式分类，
简单问题走直搜分支，复杂/模糊问题才走查询改写；随后用大模型把问题拆成多个短检索查询
（例如把“五险一金”拆成社会保险、住房公积金、医疗保险等）分别检索并合并去重；检索后按
最低相似度做证据判定，不足时降低阈值、扩大候选并循环重试，达到最多轮数后回退原始排序并
标注低置信；证据足够后才做可选的大模型复核。思考等级支持按问题难度自动选择或固定档位；
每次执行写入 `.cache/ragflow-trace.jsonl` 的流程日志，可在 RAG 页「日志」页签查看分类、
查询拆分、轮次、相似度过滤、重试调整、回退和复核步骤。
`_agent_chat` 只把当前勾选的工具追加到 `tools`，路由到当前进程执行，不经过 MCP。它们不受 MCP
总开关影响，也不出现在 MCP 工具列表里。工具结果普通文本返回给模型。

**QQ 机器人**：`qq_client.py` 用标准库实现 QQ 开放平台 access_token、WebSocket gateway
（HELLO/Identify/心跳/重连）和 C2C/群聊 @ 消息回复；`web/qq_service.py` 管理
`.cache/qq_bot.json`（只保存 AppID/Secret 环境变量名）、收集本机内置工具和 MCP 工具，
并通过本机 `/api/agent/chat` 执行完整 Agent 循环后把最终回答发回 QQ。QQ 页可配置模型、
根工作区、群聊 @ 策略，启停服务并按工作区查看会话。默认根目录为 `.runtime/qqbot`，每个目标 ID 对应固定的一级子目录。工作区与当前会话持久化在 `.cache/qq_workspaces.json`，Agent 会话历史沿用已有存储。旧目标的首个会话保留原 ID；`/session` 命令先于模型处理。日志通过 SSE `qq-log` 实时推送并支持
`/api/qq/logs` 回填。QQ 根路径只读，浏览按钮向 `/api/workspaces/pick` 传 `scope=qq`，选择新目录并确认后才迁移。QQ 会话复用 Agent 的消息和步骤回放组件，显式传入 QQ 容器。新回答按同一格式保存思考、工具和答案步骤。QQ 服务依赖 WebUI 内部端口和一次性 token，只在 WebUI 进程内运行。
协议客户端参考官方 `@tencent-connect/qqbot-nodejs` 的公开源码，但运行时未使用、也未分发
官方 Node.js SDK；其 MIT 许可证见 `licenses\QQBOT-NODEJS-MIT.txt` 和 `THIRD-PARTY-NOTICES.txt`。

QQ 的 `tools` 请求字段使用 MCP 原始工具名。Agent 按服务器投影模型侧名称，再以原名执行。QQ 回合通过临时回复标识、工作区和会话共同绑定 `qq_send_file`。模型只提供文件路径，网关事件决定收件人和被回复的消息。普通文件使用类型 4 上传，再以类型 7 回复；同一入站消息的文件和文本回复共享递增序号。达到 5 MiB 时分片，普通文件上限 100 MiB。

**MCP / Agent**：`mcp_client.py` 只用标准库实现 STDIO（一行一个 JSON）和 Streamable HTTP
（JSON-RPC POST + Mcp-Session-Id）。已配置的 MCP 客户端在 WebUI 启动时创建并常驻，STDIO 进程
生命周期跟随 WebUI；修改配置时只重启对应服务器，WebUI 退出时统一关闭。后台监控每 0.5 秒检查
STDIO 进程，HTTP 每 2 秒做一次 ping 健康检查；发现断连立即在后台重连，不等下一次工具调用；
重试失败按 500ms → 30s 指数退避但不会永久停止。重连成功后立即重新拉取工具列表，并通过
SSE `mcp-status` 广播给前端，MCP 页和 Agent 工具缓存同时刷新；运行中收到 MCP
`notifications/tools/list_changed` 也会立即重拉工具列表。Agent 侧会同步新增/移除的工具，
新增工具默认勾选。每次请求把实际工具目录与 `tool_catalog_snapshot` 比较，变化时注入一条
“The available tool catalog changed” 上下文（新增/移除/当前工具），参考 DSH 的 tool
addition/removal 记录；首轮没有历史基线时只保存快照，不注入工具变更。正在运行的 Agent 轮次还会在每个模型步骤前重新拉取 MCP 工具目录，
发现新增/移除时立即把更新注入当前 `messages` 并同步本步 `tools` 声明，不等下一轮会话。
已发出的非幂等工具不会自动重放。
模型侧 MCP 工具名统一为 `mcp__<serverName>__<rawName>`：按 DeepSeek function-name 规则
规范化，超长/含非法字符时追加稳定哈希；MCP `tools/call` 仍使用原始工具名。`/api/agent/tools`
同时返回原始 `name` 和模型侧 `public_name`，Agent 多选界面显示 `public_name`、保存原始勾选名。
当前 WebUI 用 Chat Completions，没有 DeepSeek Messages 的 `defer_loading` / `tool_addition`
协议；为降低工具变化导致的 prompt cache 失效，会话 JSON 保存后端专用的 `tool_snapshot`
（selection / tools / routes）：MCP 重连、重排或暂时不可用时，只要用户勾选和工具定义没变，
就复用完全相同的 `tools` 数组；新增工具尽量追加到旧声明末尾；删除工具或同名 schema 变化才
重建声明，并接受这一次缓存损失。运行中的轮次在步骤边界检测到目录变化时，立即追加
新增/移除/当前工具上下文并更新该步的 `tools`，不推迟到下一轮。
`GET /api/sessions?id=` 不把完整 `tool_snapshot` 回传浏览器。
Agent 允许 `tool_use` 为 `native` 或 `unknown` 的 API 模型，只隐藏明确 `none` 的模型；
MCP 是多服务器模型：会话里 `mcp_enabled` 是总开关，`mcp_servers` 保存启用服务器 id 列表，
`mcp_tools` 按服务器保存工具勾选；前端浮层可同时启用 A、关闭 B，并用「工具来源」下拉
选择当前编辑哪台服务器的工具。发送时把启用服务器列表和合并后的工具名发给 `/api/agent/chat`，
后端从各服务器拉取工具并在调用时按工具名路由回对应服务器；多台服务器工具重名时保留
先启用的那台。总开关关闭或某台服务器关闭时，其工具不发送、不执行，MCP 进程仍保持常驻；
开启但一个工具都没勾选时同样不发送 `tools`，两种状态分开保存。新会话默认启用全部
MCP 服务器，每台服务器首次加载工具后默认全选；旧会话只有单个 `server` / `tools`
字段时仍自动迁移为一台启用服务器。切换服务器/工具后，只有已经
发送过用户消息的会话才立即保存；只修改 MCP/模型等设置、还没有实际用户消息的空草稿不落盘，
也不会出现在会话列表里。新建会话不会在按【＋】时保存空壳，发送第一条用户消息后才落盘；
仅修改 MCP 设置后直接刷新会丢弃未保存草稿，不生成空会话。首轮消息的模型历史落盘时
会一并写入 `workspace_id` 和标题，避免前端保存失败时 session 文件没有归属、刷新后
不出现在任何工作区。
首次进入 Agent 时先建立草稿会话，并按已加载的 MCP 配置同步总开关和工具数量；
MCP 按钮必须一开始就显示正确状态，不能依赖点开 MCP 浮层后才刷新。
Agent 侧栏【导入】支持 DSH v4 导出的会话 ZIP（只接受当前 DeepSeek Harness v4，
旧版或其他格式明确拒绝）。导入按原始 append 事件逐条生成 `history`，用户消息、AI 文本、
思考、工具调用/结果、上下文注入、图片数量不合并/不去重；无最终回答的轮次保留为停止/未完成。
媒体复制到 `.cache/dsh_imports/<会话>/media`，历史里只写 `/session-media/<会话>/<文件>`
引用，由未鉴权的本机 GET 路由按需返回，避免会话 JSON 存 base64。`model_history` 按 DSH
surface 的 append/replace 折叠生成，保留有效上下文；图片在请求前由 `_resolve_dsh_media_messages`
转 DataURL，不写回会话。`GET /api/sessions?id=` 不回传 `model_history`。目标工作区由
`workspace_id` 指定；未指定时按 header.cwd 匹配已有工作区，再回退默认工作区。导入元数据
`dsh_import` 在普通保存/移动/删除时必须保留或清理对应媒体目录。
运行中的 Agent 支持 Enter 排队、Ctrl+Enter 插话：排队消息由前端会话状态管理并随会话
保存，当前轮次结束后自动发送；队列项支持编辑、删除、转为插话。插话通过
`POST /api/agent/inbox` 进入内存收件箱，后端在最近的步骤边界把
user 消息追加到 `messages` 并发送 SSE `steer`，前端显示为时间线里的用户插话卡片。
每条插话带稳定 id，前端 pending 气泡和 SSE `steer` 按 id 对账；pending 气泡不进入回答 flow，
claim 后才移入 transcript。`POST /api/agent/stop` 会返回尚未 claim 的 `pending_steering`，
前端把它们转成会话级排队，不会静默丢弃；轮次即将结束前仍按 DSH 语义停止接收并领取最后一次。
浏览器刷新/关闭标签会断开 SSE，但后端 Agent 轮次继续在后台执行并落盘；只有
`POST /api/agent/stop` 才会显式取消。重新打开页面通过 `running` 状态恢复后台会话并轮询。
显式停止、流错误和上下文溢出等中断出口统一调用持久化辅助函数：把已完成的用户消息、
tool_calls 和 tool 结果写回 `model_history`，缺失的 tool 结果按 DSH 补
`TOOL_NOT_STARTED` / `TOOL_OUTCOME_UNKNOWN` 结果，避免下一轮丢掉中断段；UI 侧没有
最终回答但已有步骤的轮次也写入 `history` 的 `steps`。客户端已断开时最终回答也会补写
一条 UI `history`，刷新后仍能看到结果。
每个模型/工具步骤边界把 `messages` 原子写入 `.cache/agent_runtime/<会话>.json`（仿 DSH
checkpoint）；正常结束/错误落盘成功后清理，进程被强杀时下一次请求先与 session 旧
`model_history` 比对，再决定是否用 checkpoint 恢复。`model_history` 保存后，下一轮不会
自动重放未完成的模型/工具轮次，但会保留其上下文。会话/工作区 JSON 采用同目录临时文件 +
`os.replace` 原子写；进程/关机中断后，`GET /api/sessions?id=` 会返回 `interrupted` 摘要，
前端显示中断提示和【继续执行】入口；已 accepted 但未注入的插话写入
`.cache/agent_runtime/<会话>.pending.json`，下一轮先恢复再处理新消息。
带工具时按
`tool_calls → tools/call → tool result` 循环，直到模型不再返回工具调用；
不再使用固定 8 轮上限，用户可随时停止；
每轮使用 SSE，最终回答逐 token 推给前端；顶部显示运行状态和用时，当前步骤状态
（如“正在调用 …”“… 已完成，继续生成…”）紧跟“运行中 · N 秒”后面；完成/停止/失败后清空，
输入区不再单独显示“完成”状态。只有检测到进程/关机中断的会话才在时间线显示中断提示和
【继续执行】按钮；正常完成的轮次不显示该按钮，也不使用文本启发式自动续跑。**时间线折叠规则：折叠轮次时只保留用户消息（含插话）、回答
和导致会话中断的报错；系统提示词、工具定义、工具变更、上下文注入、思考、工具调用和压缩摘要
等其它所有内容都必须可折叠/隐藏，展开轮次后再按需展开。** 点击顶部展开历史，单条参数/结果
再自行展开。
上下文注入、思考、工具调用/结果和回答分段写入会话 `history` 条目的 UI-only `steps` 字段，
刷新或重开会话时由前端重建；发送模型前 `_strip_ui_messages` 会剥离 `steps`，模型上下文仍只
使用 `model_history`，不做任何改变。
只有本轮真正追加了 `AGENTS.md` / runtime-context / 时钟快照 / 工具目录变化，或首次请求需要展示
`system` 系统提示词和 `tools` 工具定义时，才发送 `inject` 事件并在时间线显示「上下文注入」行：
首次请求显示系统提示词、工具定义和 baseline，后续只在内容变化/时钟刷新/工具新增或移除时显示新快照；
系统提示词和工具定义用内容哈希去重，不会每轮重复；所有注入卡片（含系统提示词、工具定义）
默认折叠，展开轮次后再按需展开。注入按当前 Agent 会话隔离，哪个会话发起请求
就注入哪个会话；压缩摘要则把完整摘要注入当前会话并显示为默认折叠的「上下文压缩」卡片，手动和
自动压缩都会显示；没有摘要时显示已裁剪说明。插话发送后前端立即显示右侧插话气泡，后端在步骤边界
注入后通过 SSE `steer` 将其标记为已注入。
思考、工具调用、回答按模型实际输出顺序作为平级时间线行展示。
思考行折叠时在“思考”后显示内容的最后一非空行，展开后隐藏该摘要并显示完整思考。
运行状态文案由回合阶段驱动（连接/等待、思考、生成工具参数、调用工具、生成回答）；
空闲计时器只在连接/等待阶段显示中性提示，不会把思考或回答误标成“生成工具调用参数”。
工具结果按 `dlqq-mcp-server` 的返回类型美化：文件读取为行号代码、目录树、搜索结果卡片、
文本编辑 diff、JSON/键值、命令输出等；每张工具卡片仍保留原始返回。工具参数和结果完整回填
给模型，不做硬截断；只执行本次勾选的工具，模型返回未勾选或不存在的工具时回填
“工具不存在”，不调用 MCP。时间线里的工具标题优先显示中文短名，未知工具回退原始名；这只影响
显示，不改变模型侧工具名、历史 `step.name` 或工具路由。每条思考、回答和工具调用均显示浏览器所在系统本地时区的
`YYYY-MM-DD HH:mm:ss.SSS` 时间戳。
`thinking` 支持 `default/off/low/medium/high` 等档位，按 `reasoning_efforts` 映射到实际 API
参数值；`default` 表示不发送任何思考参数，`off` 才是显式关闭；未知模型不伪造档位，
本地字符级模型不支持该控件。DeepSeek 默认开启思考。对 DeepSeek（按 API base_url/name 识别）
选择 `off` 时必须显式发送 `thinking: {"type": "disabled"}`，选择非 off/default 档位时发送
`thinking: enabled` 加映射后的 `reasoning_effort`；`default` 不发送 thinking，
让 DeepSeek 使用自身默认（开启）思考。不能只省略 `reasoning_effort` 来表示关闭。
工具结果之后只有本地 Ollama/Qwen 会补一条内部续跑 user 提示，避免纯 tool 轮次被判定成
“no user query found in messages”；OpenAI 兼容 API 不追加重复工具结果的 user 消息，
以保持 DSH 式的前缀缓存命中。服务器定义保存在 `.cache/mcp_servers.json`；启动时检测
全部服务器并写入 `.cache/mcp_status.json`。配置缺失时仍会自动补上内置 `dlqq-mcp` 服务器
（STDIO；`.runtime\java\bin\java.exe -Dfile.encoding=UTF-8 -jar .runtime\dlqq_mcp_server.jar`；
cwd `.runtime\default_workspace`），可在 MCP 页按普通配置修改。
每次 `tools/call` 会把会话 ID、Agent ID 和**会话所属工作区**的绝对路径写入 MCP
`params._meta`，键名分别为 `dsh/sessionId`、`dsh/agentId`、`dsh/workspace`；
服务端可据此按会话隔离工作区。`mcp_client.MCPClient.call_tool(name, args, meta=...)`
负责把 `_meta` 放进请求参数。

**会话 / 工作区 / 输入区**：Session 存在 `.cache/session-<id>.json`；Agent 工作区注册表存在
`.cache/workspaces.json`，默认工作区是 `<工程根目录>\.runtime\default_workspace`，可添加其他
绝对路径；Agent 左侧是「工作区 → 会话」树，每个工作区下只显示自己的会话，一个工作区可保存
多个会话。新建 Agent 会话默认使用当前工作区，未指定时使用默认工作区。会话保存时记录
`workspace_id`；同时保存完整的 `model_history`（含 system、tool_calls、tool 结果和最终回答），
下一轮请求以它为前缀追加新用户消息，避免丢失工具消息导致 prompt cache 中断。首次请求注入
工作区指令 baseline（根目录 `AGENTS.md` / `CLAUDE.md`，有上限）和 runtime-context 快照
（工作区绝对路径、进程 CWD、时区时钟）；后续按 DSH 方式比较后追加：指令内容或 runtime 事实
变化时才追加一条声明“取代旧快照”的 user 消息，未变化不重复注入；工具读取/修改文件后重新发现
工作区根到该文件之间的嵌套 `AGENTS.md` / `CLAUDE.md`。时钟快照按 step 检查，每 10 分钟最多
追加一次（工具续跑步骤也可以追加）。上下文快照采用 DSH 的 append-only 语义：旧快照保留在
历史前缀中，新快照正文声明“取代旧版本”，不删除或重写已有消息；否则每次替换都会让 prompt
cache 从被删除位置之后全部失效。工具定义初始按名称稳定排序，新增工具尽量追加到尾部；
OpenAI 兼容工具轮次不追加重复工具
结果的 user 消息，只有本地 Ollama/Qwen 保留该续跑提示。会话 JSON 记录 `context_snapshot`、
`instruction_snapshot` 和 `instruction_paths`，前端保存会话时不能覆盖这些字段。
system prompt 只说明“运行在鸫楼桥鹊 AI Agent 上的模型”身份和通用工具使用约束，
不包含工具目录/工具定义，工具增删不会改变系统提示词。
Agent 调用 MCP 工具时以**会话所属工作区**的绝对路径优先，而不是页面临时选择。
工作区路径选择通过 `/api/workspaces/pick` 调用本机原生目录窗口。会话支持改名、删除和
移动工作区（`/api/sessions/move`）；新会话自动生成的标题最多 10 个字，已有超长标题不会在
自动保存时被截断；删除是不可恢复操作，前端弹窗完整换行显示工作区和会话名称，要求输入完整名称，
后端 `/api/sessions/delete` 按完整标题再次校验；移动后每次 MCP 调用仍读取会话当前 `workspace_id`；
每轮结束自动保存；恢复时恢复历史、模型、MCP、工具和思考选择。打开 Agent 页、刷新或重新打开
浏览器时优先恢复最后一个非空 Agent 会话（`savedAgent` → `last_agent_session` → 全局最新，空
会话不作为默认），只有确实没有已保存会话时才建立新草稿。打开已有会话直接恢复最后一次保存的
上下文占用、缓存命中率和本轮/会话 token，不再用当前历史重新估算。Chat / Agent 侧边栏支持收起，
并可拖动右边缘调整宽度，状态保存在浏览器 localStorage。当前页签和最近会话也保存在
localStorage，并通过 URL hash（如 `#agent`）恢复，刷新/返回后不会掉回训练页。模型输出里的
外部 `http(s)` 链接在新标签页打开；相对路径、`file://` 等地址只提示无法跳转，不破坏当前页面。
未完成的模型/工具轮次不自动重放。
Chat / Agent 的多个会话可并行执行：前端按会话保存独立的 DOM、历史、usage、上下文和
AbortController，切换会话不中止后台流；同一会话只允许一个生成任务，停止按钮只停止当前会话。
会话打开时默认滚到最新消息，只加载最近 5 个**用户轮次**（不是 20 条消息）；只有用户主动
向上滚动且 `scrollTop` 变小并接近顶部时才按 `history_before` 补更早一页。程序化滚动
（打开会话、补页后保持位置、轮次跳转）用 `programmaticScroll` 锁住，不会自动补页；
初始页不足一屏时保留【加载更早消息】按钮。会话运行中也可以加载更早历史：只前插旧消息，
保留当前 live 轮次 DOM 与滚动位置。保存时用 `history_start` 合并旧前缀。
右侧是 DSH 风格居中紧凑轮次刻度：固定间距、内部滚动、当前轮高亮，可跳转，目标未加载时先补页。
用户消息在发送时写入 `ts`（本地完整时间），会话 JSON 持久化；发给模型前由后端剥离界面字段。
输入区不设“新对话”按钮，统一由侧边栏或收起后的侧栏【＋】新建会话。输入区工具栏有全屏按钮：
全屏复用同一个 textarea，Esc 退出；切会话、切页签、新建会话或发送后会退出全屏。
输入框文本草稿、光标/滚动位置按会话保存，图片/文件 pending 也按会话隔离；异步上传完成只写
发起会话，切换会话不会把内容或计数带到另一个会话。
输入框左侧【＋】菜单提供
图片、`.txt`/`.md` 文本文件和指令；模型与思考等级合并为一个按钮；MCP 只占一个按钮和浮层。
文本文件先经 `POST /api/attachments` 写入 `.cache/attachments/<会话 ID>/`，发送时把缓存绝对路径
以 `[附件] ...` 行追加到用户消息末尾，会话删除时清理对应目录，并在上传时顺带清理超过 7 天的
残留目录。附件路径只是字符串：Chat API 没有文件工具，Agent 的文件工具也可能因 `.cache` 不在
工作区内而拒绝访问。输入框下方状态栏显示上下文圆环、本轮/会话缓存命中率和本轮/会话 token。
模型 `input_modalities` 含 `image` 时【＋】菜单可选图片，最多 4 张、单张 6MB；也支持在
Chat / Agent 输入框直接粘贴剪贴板图片（`paste` 事件的 `clipboardData.items` / `files`），
与文件选择共用 `addImages` 校验、预览和 DataURL 发送链路。图片以 OpenAI
兼容 `image_url` 内容块发送，本地字符级模型拒绝。图片 token 按固定视觉 token 估算，不按
base64 字符数计费。聊天消息里的图片和输入框待发送图片预览都支持点击放大：事件委托监听
`.msgs img, .imagepreviews img`，打开 `#imageViewer` 遮罩层，点击遮罩、关闭按钮或按 Esc 关闭；
用户图片缩略图、Markdown 图片和待发送预览都适用。
输入区主按钮同一位置两态：空闲显示 `↑` 发送，生成中显示 `■` 停止；
图片/文件读取中或提交中禁用。

**生成停止**：提示词用 `用户：` / `助手：`；生成到下一个 `用户：` 直接截断；词表缺这两个标记时
自动切「续写模式」。

**训练中对话**：只允许换**不同**的模型；与训练配置同名的模型会被拒绝（拖慢且可能读到半成品）。

## 七、代码风格

- **文件头**：`# -*- coding: utf-8 -*-` + `r"""..."""`（用途、用法、注意事项）。
- **编码兜底**：所有入口先 `sys.stdout/stderr.reconfigure(encoding="utf-8", errors="replace")`
  或调 `common.setup_stdio()`。
- **注释用中文**，解释「为什么」，不复述代码；参数取值的依据写进注释。
- **失败即退出**：参数/环境/数据不合法时 `sys.exit(1)`，并给可执行的修复提示；不做兜底猜测。
- **不吞异常**：`except` 写具体类型；要么打印要么重抛。
- **打印格式**：`[标签] 内容`，标签用 `[数据]` / `[训练]` / `[设备]` / `[错误]` / `[警告]`；
  训练循环里带 `flush=True`。
- **命名**：函数/变量 `snake_case`，常量 `UPPER_SNAKE_CASE`，类 `CamelCase`；配置键与 `CONFIG` 一致。
- **不用类型注解**：与现有代码保持一致。
- **不引入日志框架**：`print(..., flush=True)`，或交给 webui 的日志队列。
- **模型唯一定义**：`code/model.py` 封装 `transformers.GPT2LMHeadModel`；`train.py` / `chat.py` /
  `http_server.py` 都从这里 import，不再各自复制网络定义。训练必须随机初始化，禁止加载任何第三方预训练权重。

## 八、已知限制

- **旧权重不兼容**：换成 GPT-2 后，旧版手写 GPT 的 `.pt` 参数名不同，不能直接加载；
  需要用本项目语料重新训练。
- **字符级 + 短上下文**：`block_size` 256 时一条长消息只能看到最后一段。
- **小模型会背语料**：同题复现能力强，换问法就露馅；不要拿训练题报分数。
- **桥接服务不是 agent**：不调用工具、不规划，只适合验证链路。
- **Agent 工具过多**：一次勾选 100+ 个 MCP 工具会占用大量上下文，并增加模型编造工具名或
  生成被截断 tool_call 的概率；创建大文件时应只选相关文件工具，并让模型分块写入。
- **WebUI 控制台只对本机**：控制台绑 `127.0.0.1` + 一次性 token。
- **CPU 训练**很慢且不启用 bf16，只建议小模型跑通流程。

## 九、参考资料

- 权重仓库：[ModelScope · donglouqiaoque/dlqq-llm-model](https://www.modelscope.cn/donglouqiaoque/dlqq-llm-model)
- 源码镜像：[GitHub](https://github.com/donglouqiaoque/dlqq-llm) ｜ [Gitee](https://gitee.com/donglouqiaoque/dlqq-llm)
- PyTorch 文档：<https://pytorch.org/docs/stable/index.html>
- nanoGPT：<https://github.com/karpathy/nanoGPT>
