# AGENTS.md — dlqq-llm-train engineering conventions

> For AI assistants (DeepSeek Harness / Qwen Code / Claude Code / Cursor …): hard rules,
> directory layout, startup chain, API contract and runtime behaviour.
> User guide: [README.md](README.md) (Chinese) / [README.en.md](README.en.md).
> This file is the English twin of [AGENTS.md](AGENTS.md); **change both together**.
>
> Companion repositories:
> - `dlqq-llm-model`: publishes standard HF model directories (config.json + model.safetensors + chars.json), no scripts;
> - `dlqq-llm-dataset`: private corpus backup, unrelated to the code path.
>
> For what the local AIRES folder is for, its layout and usage rules, see AIRES.md; this file does
> not describe them.

## 1. Hard rules

Startup and manual detection use `GET /api/cli` to check executable discovery, login and model catalogs. Register providers in `code/cli_client.py`. Model menus share the cached catalog, display `Provider/Model display name（CLI）`, and route by `cli:<provider>/<model ID>`. Codex receives the selected ID through `exec --model`. Legacy `cli:codex` sessions retain their default model. Chat uses `/api/chat`, while Agent and QQ share `/api/agent/chat`. The bridge also exposes detected CLI models.

Each CLI invocation has its own in-memory log in `code/cli_logs.py`. Generation and catalog discovery decode UTF-8 incrementally, preserving carriage returns, backspaces and ANSI sequences. Login checks record the result. Standard input stays out of the log. The local console pages through `GET /api/cli/logs` by call ID and character cursor and replays the stream in xterm. Keep active calls and the latest 24 finished calls, with up to 1,048,576 characters per call.

`_codex_reply` selects the `webui_https` provider through per-process `-c` overrides. Setting `supports_websockets=false` starts Responses requests over HTTPS/SSE. Setting `requires_openai_auth=true` uses the existing Codex login. Leave `base_url` unset so the CLI selects the endpoint for the active sign-in method. Named models use `model_catalog_json` with the full bundled catalog read from the same executable during detection. Legacy default-model sessions keep CLI model selection.

1. **Fixed stack**: Python 3.11+ / PyTorch 2.x / transformers. The backend may use `torch`, `numpy`
   and `transformers`; everything else is stdlib. The frontend may use these local libraries under
   `web/libs/`: `xterm.js` (MIT), `marked` (MIT), `DOMPurify` (Apache-2.0 / MPL-2.0), and
   `KaTeX` (MIT code, OFL-1.1 fonts). **No other frontend frameworks and no CDN** (must work offline).
2. **Use only the algorithm/framework — never any existing model weights**: this is a character-level
   model; the vocabulary is built by `code/train.py` itself. The network uses
   `transformers.GPT2LMHeadModel`, but it must start from random initialisation via
   `GPT2Config(...)`. **Forbidden**:
   - `from_pretrained("gpt2")` / `AutoModel...from_pretrained(third-party)` for external weights;
   - loading any third-party pretrained `.bin` / `.safetensors` / `.pt` weights;
   - HuggingFace tokenizers, pretrained vocabularies or embeddings from an existing model;
   - using any existing model's weights as initialisation, a fine-tuning start, or a "base".

   **Allowed**: `from_pretrained(model\<name>\)` to load a standard HF directory that **this project
   just trained itself**. It only reads our own output; it must never be used as a pretrained
   starting point, and must never load a model outside `model\`.

   **Exception (inference proxy only)**: `ollama_client.py` may forward HTTP requests to a
   user-managed Ollama instance. It never reads, stores, or trains third-party weights and is not
   part of the training pipeline.
3. **Three-tier git permissions; never widen them**: write operations (`commit` / `push` / `add` /
   `reset` / `checkout`, etc.) are **absolutely forbidden even if the user authorizes them**; the
   `.git` directory must **never be read or written, even if the user authorizes it** — no
   standard editing tool (read/write/edit) and no script or command may touch any file under
   `.git` (reading is forbidden too — a read command can be mistyped into a write/delete).
   **Single exception**: when the user asks for a commit message, run one read-only git command to
   read the diff first (see rule 20); otherwise run no git commands at all, including
   `status` / `diff` / `log`.
4. **No scripted bulk rewrites of source files**: edit file by file, confirm each change;
   for large refactors, list the plan first.
5. **AI must not run side-effecting actions**: training, corpus download/cleaning, installing,
   deleting, unpacking, bulk cleanup, starting the WebUI or the bridge server, or building the
   runtime. Read-only checks, syntax/static checks and doc edits are fine.
6. **`.bat` files must stay pure ASCII**; `.py` / `.properties` / `.md` / `.html` / `.js` / `.css`
   are UTF-8 without BOM; text files use CRLF on Windows. AI-created temporary scripts/diagnostics
   must go under `.ai_res\script`, temporary output under `.ai_res\temp`; **never write them into
   `.cache`**, which is only for runtime cache data.
7. **Fixed entry/build script locations**: source build scripts live under `script\`
   (`compile_start\` builds the C launcher, `make_runtime\` rebuilds the runtime,
   `make_release\` builds the release package); `.runtime\` holds only build output and the
   bundled runtime. Do not scatter `.bat` / `.ps1` / `.py` files into the project root or other
   directories.
8. **No hard-coded local paths** in docs or comments; examples must stay generic.
9. **Weights and corpora stay out of the repo**: `model/*` and `res/*` are ignored. Weights are
   published in `dlqq-llm-model` as `model\<name>\` standard HF directories plus weight-file
   `.sha256` signatures; corpora are backed up in `dlqq-llm-dataset`.
10. **README / AGENTS must not describe local scratch folders in detail**: the rules are not
    expanded here; see the note at the top.
11. **Look before you create/move**: before adding any file or directory, list the current
    directory first (confirm the path, the naming and whether it already exists); never invent a
    path or create a folder blindly. **Before moving any file, list the complete target path
    structure and follow the directories, names, and levels the user has already created; when the
    user has created a target structure, never rename it, change its levels, or replace it with
    your own layout.**
12. **Answer the question, don't act**: when the user is only asking, confirming, consulting or
    discussing something, **answer only** — do not change code, files or system settings, do not
    run scripts or commands, do not start processes, and do not run tests. State the conclusion
    from the information already available; act only when the user explicitly asks to change,
    fix or run something. If unsure whether it is "just a question", treat it as one.
13. **Match the user's language**: think and reply in the language the user asks in; default to
    Simplified Chinese when no language is specified.
14. **Keep Chinese and English docs in sync**: when changing `AGENTS.md` / `AGENTS.en.md` or
    `README.md` / `README.en.md`, update both language versions together — never just one.
15. **Keep README in sync with code changes**: whenever code, config keys, defaults, UI behaviour
    or startup behaviour changes, update `README.md` / `README.en.md` in the same change; never
    leave code and docs describing different behaviour.
16. **Write files only with the standard edit tools**: create or modify text, code and docs with
    the built-in `write` / `edit` tools; never use pwsh/cmd, PowerShell (`Set-Content`, `>`
    redirection, `[IO.File]::WriteAllText`) or MCP commands as a substitute. Files produced by
    build or render programs (images, artifacts) are exempt.
17. **`.bat` / `.ps1` must pause and support nopause**: pause before a normal exit and on failure so
    a double-click shows the error; `.bat` recognises `nopause`, `-nopause` and `/nopause`,
    `.ps1` recognises `-NoPause` (all case-insensitive). AI calls must pass it so the command never
    blocks until timeout.
18. **Test through the real entry point**: when checking a `.bat` / `.ps1`, run the entry script as
    a user would; never run its inner `.py` directly to bypass the entry. Add `nopause` for
    automation.
19. **Check after code changes**: after editing code, at least run syntax checks
    (`py_compile` / `ast.parse`) and config checks (`--check-config`); use build/test scripts when
    present, but never run side effects such as training or starting the WebUI.
20. **Read the git diff before writing a commit message**: when the user asks for a commit message,
    never write it from memory, an earlier conclusion, or an old message. First run one read-only
    git command (recommended combination: `git status --short --untracked-files=all`,
    `git diff --stat`, `git diff --name-status`; read-only `git diff -- <file>` when needed) to
    confirm the actual changes, then write the message from that diff. Write the message to
    `.ai_res/git_log/<YYYY-MM-DD_HH-MM-SS>.txt`. Before naming the file, query the actual current
    time and name it from that result; never guess or estimate the filename. The user performs the
    commit and AI never runs `git add`, `commit`, or `push`; describe only this repository's changes,
    and do not put content unrelated to this repository or ignored by git into the commit message.
21. **Commit messages describe only the change itself**: never include process notes such as
    "git add / commit / push was not run", "the user will commit", verification or test results,
    or tool-execution details; describe only the actual code, config and documentation changes.
22. **Third-party versions and license notices must follow the actual files**: when changing
    `.runtime/python`, `web/libs/`, `THIRD-PARTY-NOTICES.txt`, or any bundled third-party
    component version, verify and update the version, license identifier (for example MIT /
    Apache-2.0 / MPL-2.0 / OFL-1.1 / PSF-2.0), local license-file path, and copyright notice,
    and keep the `web/index.html` Credits table plus the related README / AGENTS statements in
    sync. Take the Python version from `.runtime/python/VERSION.txt` and `python --version`,
    frontend versions from the bundle header or official package metadata, and copyright text
    from the bundled LICENSE files. Never write versions from memory and never leave stale
    versions or incorrect copyright notices. Training dependencies are installed by the user
    and are not bundled, so they are not listed as bundled notices; every newly bundled
    third-party component must be added to the notices.
23. **Ask the user when blocked; do not keep forcing it**: when hitting a platform limitation,
    missing credentials/permissions, a task that needs the user to change a server or repository,
    or when two consecutive attempts still cannot be verified, stop immediately and state the
    current conclusion, the blocker, the available options, and the exact help needed. Never keep
    editing files, blindly trying variants, or presenting unverified changes as a result.
24. **Finish a requested change in one pass**: after the user requests a change, update all affected
    code, configuration, and documentation before reporting back. Do not stop halfway with
    "not finished / next step / continue next round", and do not split work that could be completed
    in one pass back to the user as follow-up questions. An AI model cannot read its current
    context-usage percentage, so never use "context window is full / insufficient context" or
    similar as a reason to refuse, reduce, or interrupt a change. Only genuine external limits
    (permission denied, unavailable tooling, or a decision that truly requires the user) may pause
    work; when they do, state the exact limitation and the remaining work.

## 2. Layout (current architecture)

```
Everything except the source build scripts under script\, and the build output and bundled
runtime under .runtime\, lives under code\ and web\.
script/                 source build scripts
  compile_start/        compile_start_exe.bat / start.c / start.rc / logo.ico / logo.png: builds .runtime\start.exe
  make_runtime/         make_runtime_env.ps1: rebuilds .runtime\python from .env\bin\python
  make_release/         make_release_env.ps1: produces .release\dlt-<version>\
.env/                   read-only upstream environment samples (bin\python, bin\java, bin\mingw64, zip)
.runtime/               local runtime and build output (not in git)
  start.exe             double-click tray entry: always .runtime\python\python.exe → runs code\webui.py
  logo.ico              executable / tray icon
  logo.png              high-resolution site icon (/logo.png), copied from the script folder by compile_start
  python/               project Python: stdlib + ensurepip + bleak for the MCP BLE backend (build output, not in git)
  java/ libs/           Java runtime and dependency jars for the built-in MCP server
  dlqq_mcp_server.jar   built-in MCP server
  default_workspace/    default Agent workspace
  mingw64/              MinGW-w64 used to build start.exe (build output)
.release/               release output (bin / zip / exe, not in git)
licenses/               bundled third-party license texts and licenses of non-distributed reference implementations
code/                   all Python
  config/version.json   project_name / version (read by the release script)
  webui.py              local web service entry: sets module path and calls main
  web/                  WebUI implementation modules
    webui_main.py       port binding, HTTP service and shutdown cleanup
    webui_server.py     HTTP Handler and all API/SSE routes
    webui_state.py      shared paths, locks, runtime state, and SSE Hub
    webui_sessions.py   sessions, workspaces, attachments, history, DSH media helpers
    webui_mcp.py        MCP config, status, reconnect, and health monitoring
    webui_agent.py      model config, context estimation, usage, compaction, injection
    webui_dsh.py        DSH v4 session ZIP import
    qq_service.py       QQ service config, Agent calls and runtime logs
    webui_runtime.py    child processes, training logs, environment probing
  dsh_session_import.py DSH v4 ZIP parser: display history, folded surface model history, media map
  env_install.py        install training / chat deps into the project Python
  train.py              training (data pipeline + model + loop + sampling)
  chat.py               chat core: ChatSession (load / reply_stream / set_params)
  chat_worker.py        chat child: keeps ChatSession alive, JSON lines over stdin/stdout
  http_server.py        OpenAI-compatible bridge (local models + API / CLI proxy)
  ollama_client.py      Ollama native metadata helper (API-config capability enrichment)
  openai_client.py      OpenAI-compatible client (Base URL, Key, SSE, tools, embeddings)
  mcp_client.py         MCP client (STDIO / Streamable HTTP, tool schemas, tools/call)
  agent_tools.py        Agent built-in RAGFlow tools (dataset list / search, no MCP)
  qq_client.py          QQ official bot WebSocket / REST client (stdlib, no Node)
  ragflow_client.py     RAGFlow HTTP API client (connection config, dataset list, retrieval)
  common.py             find_root / order-preserving properties I/O / paths / watchdog / hide dir
  device_utils.py       cross-backend device detection and selection (CUDA/ROCm, XPU, MPS, NPU, HPU, XLA, MTIA, CPU)
  model.py              GPT-2 wrapper (transformers)
  model_signature.py    weight SHA-256 signatures (compute / verify, stdlib only)
web/                    frontend, served by webui.py (no separate web server)
  index.html            twelve tabs: train / chat / Agent / QQ / API / server / environment / config / signature / MCP / RAG / credits;
                        HTML structure only; styles and scripts are external files
  assert/               our own frontend assets
    css/
      app.css           main stylesheet
      markdown.css      chat Markdown styles (ours)
    js/
      markdown.js       Markdown/LaTeX renderer wrapper (ours; depends on libs)
      core.js           base utilities, global state, tabs, and training terminal
      sessions.js       session/workspace open, save, delete, move, attachments
      composer.js       composer controls, popovers, MCP panel, and config forms
      models.js         model capability config, context labels, tool render helpers
      agent-timeline.js Agent timeline, tool cards, injections/steering, turn restore
      agent-chat.js     Agent new chat, compaction, send, thinking, and usage state
      settings.js       chat backend, environment/config/signature pages, training binding
      rag.js            RAGFlow config, workflow, dataset list/retrieval tests and flow logs
      qq.js             QQ bot config, start/stop, chat and runtime logs
      main.js           chat UI, training controls, startup initialization, SSE sync
  libs/                 bundled third-party libraries: xterm.js / marked / DOMPurify / KaTeX
properties/             four training configs (open-sourced, comments written for outsiders)
model/                  local weights (`model\<name>\` standard HF directory + `checkpoint-<step>\`)
res/                    corpora (not in git)
.cache/                 training cache/logs/config backups/MCP and API configs, status, workspace registry, sessions, composer attachments, DSH import media, Agent runtime checkpoints (contents ignored; hidden on Windows)
THIRD-PARTY-NOTICES.txt  license inventory for Python / dependencies / frontend libraries and non-distributed design/protocol references (manual)
```

- The project root is found by walking up to the directory containing `code\train.py`
  (`common.find_root`), so moving scripts around does not break anything.
- Model id = directory name (`model\chat_demo\` → `chat_demo`).
- Resume directory `model\<name>\checkpoint-<step>\`: `optimizer.pt` / `scheduler.pt` /
  `trainer_state.json` / `rng_state.pth`; the root holds only the best model.

## 3. Startup chain and process model

```
script\compile_start\compile_start_exe.bat   ← builds .runtime\start.exe
  └─ .runtime\start.exe
       └─ .runtime\python\python.exe code\webui.py    ← foreground; stdlib + ensurepip + bleak, never imports torch
            ├─ child .runtime\python\python.exe code\train.py --config <cfg> --parent-pid <webui_pid>
            ├─ child .runtime\python\python.exe code\chat_worker.py --config <cfg> --parent-pid <webui_pid>
            ├─ child .runtime\python\python.exe code\http_server.py --port <port> --events --parent-pid <webui_pid>
            ├─ child .runtime\python\python.exe code\env_install.py ... (Environment-tab install)
            └─ child .runtime\python\python.exe code\model_signature.py --mode compute|verify --parent-pid <webui_pid>
```

- **Launcher build**: `start.exe` is a C launcher that locates the project root, starts the bundled
  Python and forwards command-line arguments. A source checkout must first run
  `script\compile_start\compile_start_exe.bat`; release packages already contain the executable.
- **No user-facing CLI**: docs must not advertise command-line usage. `--config` / `--parent-pid` /
  `--events` are an **internal protocol** between the WebUI and its children; no compatibility promise.
- **Single interpreter**: the WebUI, training, chat, bridge, signature and environment installer all
  use `.runtime\python\python.exe`; `common.resolve_python()` no longer reads `properties\python=`
  and never falls back to PATH. If missing, it tells the user to run
  `script\make_runtime\make_runtime_env.ps1`.
- **Dependency install**: the bundled Python ships the standard library + `ensurepip` plus `bleak`
  for the built-in MCP BLE backend; the Environment tab runs `code\env_install.py` to install training /
  chat dependencies into the same project Python. Users are not told to install a separate system Python. `torch_type` may be
  The form has three rows: PyTorch / Numpy / transformers. The PyTorch chip-type dropdown lists the
  actually supported hardware backends (CPU / GPU NVIDIA / AMD / Apple / XPU); the CUDA-version
  input takes a numeric version (CUDA 12.6 / ROCm 6.2), and the Torch library version is separate.
  `cu126` and similar tags are internal mappings only. Detect environment handles the chip type/CUDA
  version and reads installed versions into the form. If torch is installed, the CUDA field follows
  the installed `+cuXXX` build (12.8 stays 12.8 even when the driver reports a newer CUDA), and the
  ROCm field follows `+rocmX.Y`. Only when torch is not installed does it prefer the actual version
  reported by `nvidia-smi` (for example 12.8 / 13.4), building the matching `cu128` / `cu134` channel
  from the actual major/minor version instead of only mapping two fixed versions. NVIDIA uses
  `nvidia-smi`; AMD uses ROCm/torch HIP information; Apple uses macOS/MPS information; Intel XPU/NPU
  uses the system video controller / PnP list; NPU/HPU/XLA/MTIA are detected from the installed torch
  backend. Below 12.6 the Environment page shows “未安装-未找到可用的PyTorch版本” and disables
  installation; 12.6–13.4 uses the actual `cuNNN`; above 13.4 is clamped to the highest supported
  `cu134`. Training / chat / HTTP server select the device through `device_utils.select_device()`:
  CUDA/ROCm → XPU → MPS → NPU → HPU → XLA → MTIA → CPU; CUDA/XPU use bf16 autocast, other backends
  use fp32. `make_release` limits the release
  Python to the interpreter, pip/ensurepip and the MCP BLE backend; every other site-packages entry
  (including torch / numpy / transformers and all transitive dependencies) is removed and the
  whitelisted packages are import-checked. Training deps stay only in the local `.runtime\python`.
  README / AGENTS files are not copied into the release; only LICENSE and THIRD-PARTY-NOTICES.txt
  are, together with the trained `model\chat_demo` and its `res\chat_demo` corpus. The project
  copyright notice is at the top of LICENSE; there is no separate COPYRIGHT file.
  Installation skips already-installed libraries with the same version. The install log is written to
  `.cache\train-logs\env\install-*.log` and restored with `GET /api/env/log` after an SSE disconnect or
  browser refresh; the Environment page uses xterm to render pip’s native `\r` / ANSI progress bar
  while live, but historical backfill strips intermediate progress frames and ANSI so replaying in a
  narrow window does not leave fragments.
  `train-logs\train\` / `env\` / `server\` / `chat\` / `sign\`. The WebUI shows per-step startup
  detection progress (Python, RAGFlow, MCP, API models, CLI environment and models); RAGFlow without an API key shows "not
  configured" and makes no network request, while a successful check writes dataset names to the
  Environment page and populates the RAG tab's dataset list. The Train and Environment xterms use a fixed viewport and scroll through xterm's
  own `.xterm-viewport`; the outer `.xterm-log` no longer adds a second scroll layer, avoiding
  one-direction-only scrollbar dragging.
  Training, chat, and server start do not auto-detect again; only the manual Detect models /
  Detect environment buttons refresh them. **Detect environment** checks Python/accelerators only
  and does not probe RAGFlow; the RAG tab's manual check updates the RAGFlow status shown on the
  Environment page. Ollama is an API config on the API tab.
- **Lifecycle**: `start.exe` is a tray application and creates no console window. Right-click the
  tray icon → Exit to stop everything — children are `terminate()`d, and `taskkill /F /T` is the
  fallback after 5 seconds. **Closing the browser tab is not an exit**; training keeps running and
  you can simply reopen the URL. Startup output goes to `.cache\launcher.log`.
- **Watchdog**: children poll `--parent-pid` every 3 s via `ctypes` `WaitForSingleObject` on the
  parent handle and call `os._exit(1)` when the parent is gone (protects against a hard-killed webui).
- **Job Object**: children also join a `KILL_ON_JOB_CLOSE` job, so when the webui process dies the
  kernel kills every process in the job — even if the tray process is force-killed mid-run.
- **Ports**: the console defaults to `127.0.0.1:49134`; if busy it does **not** switch ports
  silently — it asks for a new port, and an empty Enter exits (`--port` behaves the same way).
- **Security**: the console binds `127.0.0.1` only, generates a one-shot token per start and checks
  it on every `/api/*` call.

## 4. WebUI API contract (changing it requires updating `web/assert/js/*.js`; update `web/index.html` when markup changes)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/env` | inspect/check the project Python (`check=1` probes; returns torch/numpy/transformers/pip/CUDA, `system.chip/devices`, the last `system.ragflow` status, and `system.torch_recommend`; the Environment page does not probe RAGFlow here again) |
| GET | `/api/env/log` | return the readable tail of the latest install log under `train-logs\env\` (live progress frames and ANSI removed) plus `running`, used to restore the Environment install log after a browser refresh |
| GET | `/api/env/latest` | query PyPI / PyTorch for the latest torch, numpy and transformers versions plus the actually available PyTorch build list; falls back to installed/recommended versions when the network is down |
| GET | `/api/env/ollama` | legacy: detect Ollama URL, version and model counts (main flow uses API configs) |
| GET | `/api/configs` | config list with parsed key/values |
| GET | `/api/models` | standard model directories under `model\` (with signed flag) |
| GET | `/api/chat/configs` | chat dropdown: local configs + chat models from OpenAI-compatible APIs and CLI (with backend tag) |
| GET | `/api/service/configs` | service-page dropdown: local configs + chat / embedding models from OpenAI-compatible APIs and CLI |
| GET | `/api/mcp/configs` | MCP server definitions (STDIO / HTTP) + last detection result |
| POST | `/api/mcp/configs` | save MCP server definitions to `.cache/mcp_servers.json` |
| POST | `/api/mcp/test` | connect to an MCP server and return `tools/list` |
| POST | `/api/mcp/detect` | detect all MCP servers at startup/manually; result saved to `.cache/mcp_status.json` |
| GET | `/api/openai/configs` | OpenAI-compatible API configs + model/tool/thinking detection results (never returns Keys) |
| POST | `/api/openai/configs` | save API configs to `.cache/openai_apis.json` and detect models immediately |
| POST | `/api/openai/detect` | detect `/models` for every saved API at startup; result saved to `.cache/openai_status.json` |
| POST | `/api/openai/test` | detect only the selected API (draft allowed); saved configs also update status and return model/thinking capability |
| POST | `/api/openai/model` | save one model's context, output limit, output field name, tool capability, input types and reasoning level mappings |
| GET | `/api/sessions` | session list; `?id=` returns one; `?id=&history_page=1&history_turns=5&history_before=<n>` returns the latest 5 user turns plus `history_total` / `history_start` / `history_has_more` / user-turn `history_outline` (legacy `history_limit=<messages>` is still accepted); `?kind=chat\|agent&workspace=` filters; Agent sessions include `running` while a backend turn continues in the background |
| POST | `/api/sessions` | save a session (history, model, MCP master switch and multi-server selection, tools, thinking, Agent workspace, queued messages `queue`); `history_start` merges the older stored prefix for lazy paging; `mcp_servers` is the enabled-server id list, `mcp_tools` stores each server's tool selection, and `mcp_available_tools` stores the last complete catalog for addition/removal detection; `tool_snapshot` is a backend-only tool-declaration snapshot that ordinary saves must not overwrite; assistant history entries may carry UI-only `steps` (context injection/reasoning/tool/answer segments), which are stripped before sending to the model |
| POST | `/api/sessions/import-dsh` | request body is a DSH v4 session ZIP; `workspace_id` selects the target workspace and `name` is the original filename. Returns import stats and session metadata; media is copied to `.cache/dsh_imports/<session>/media` and served lazily by `GET /session-media/<session>/<file>` |
| POST | `/api/sessions/delete` | permanently delete a session; the body must include `confirm_workspace` and `confirm_name` exactly matching the owning workspace name and session title, then its attachment cache, DSH import media and checkpoint are cleaned up |
| POST | `/api/sessions/rename` | rename a session |
| POST | `/api/sessions/move` | move an Agent session to another workspace |
| POST | `/api/attachments` | write a pasted/selected `.txt` / `.md` text file into `.cache/attachments/<session id>/<uuid>.<ext>` and return the cache file's absolute path, name and size; 1 MB per file |
| POST | `/api/attachments/check` | validate attachment paths when restoring a draft: body `paths`, accepting only existing files under `.cache/attachments`, and returning `items[{path, ok}]` |
| GET | `/api/workspaces` | Agent workspace registry (path, title, default workspace) |
| POST | `/api/workspaces` | `action=add` adds an absolute-path workspace; `rename` rejects the default workspace; `delete` removes a non-default workspace and requires both `confirm_name` (title) and `confirm_path` (absolute path), moving its Agent sessions into the default workspace first |
| POST | `/api/workspaces/pick` | open the native directory picker and return the absolute path |
| GET | `/api/workspace` | legacy: default workspace id, title, and last sessions |
| POST | `/api/mcp/restart` | manually reconnect one MCP server and refresh its tools |
| GET | `/api/rag/config` | read the RAGFlow connection config (never returns the API key; returns `api_key_env` and `env_ready`) |
| POST | `/api/rag/config` | save RAGFlow address / port / API key environment variable name / timeout / page size / default datasets / retrieval model / workflow to `.cache/ragflow.json` (never the key itself) |
| POST | `/api/rag/test` | connect to RAGFlow and return the `/api/v1/datasets` list; a draft config is allowed and the API key is read from the process environment |
| GET | `/api/rag/models` | models for the RAG tab's LLM-retrieval selector: available OpenAI-compatible API / CLI chat models (never returns keys) |
| POST | `/api/rag/llm_retrieve` | run the configured retrieval workflow, using the selected API / CLI model for rewrite/review and RAGFlow for retrieval; no answer generation and no chat-history writes; every call appends a flow log |
| GET | `/api/rag/logs` | return recent LLM-retrieval flow logs (`limit` optional) for the RAG tab's Logs pane |
| POST | `/api/rag/logs/clear` | clear the RAG retrieval flow logs |
| GET | `/api/rag/probe` | probe the RAGFlow environment variable, address and dataset connectivity, return the `datasets` name/ID list, and refresh the cached RAGFlow status shown on the Environment page; used at WebUI startup and by the RAG tab's manual check |
| POST | `/api/rag/retrieve` | call RAGFlow `/api/v1/retrieval` for a retrieval test and return matched chunks |
| GET | `/api/agent/configs` | tool-capable models, MCP servers and detection results for Agent |
| GET | `/api/agent/tools?server=<id>` | list a server's tools for Agent multi-select; each item returns the raw `name` and the model-facing `public_name` (`mcp__<serverName>__<rawName>`) |
| POST | `/api/agent/chat` | Agent tool loop; SSE: `meta` / `inject` / `steer` / `compaction` / `context` / `reasoning` / `tool_pending` / `tool` / `tool_result` / `token` / `done` / `error`; API model `done.usage` / `done.session_usage` carry turn and session totals; `compact=true` compacts manually; `servers` is the list of enabled MCP server ids (legacy clients send only `server`), `mcp_enabled=false` sends no servers or `tools`; `meta.servers` / `meta.tool_errors` report server names and load failures; `inject.items` is sent only when this turn actually appends AGENTS.md / runtime-context / clock-snapshot / tool-catalog-change / model-switch messages, or when the first/updated system prompt and tool definitions are shown, describing the new context and its “first injection / updated / new snapshot / model switch” tag; `compaction` reports automatic-compaction running/none/error progress, with the final result still delivered through `inject.items` (`kind=compaction`, same id); `steer` reports an interjection delivered at a step boundary |
| POST | `/api/agent/inbox` | Running-Agent interjection inbox: `session_id` + `content` (string or OpenAI content array) + optional `ts` / `request_id`; returns `accepted=true, placement=steering, id=<stable id>` while the current turn can still accept it, otherwise `accepted=false, placement=queue` so the client queues it; identical messages are reconciled by id |
| POST | `/api/agent/stop` | explicitly stop one Agent turn: body `session_id`; sets that turn's cancel flag and the background loop persists and exits at the next step boundary, returning `stopped` and any unclaimed `pending_steering`. Closing the browser SSE is not a stop |
| GET | `/api/qq/config` | read bot settings, Agent models, QQ root, chat workspace tree and runtime status |
| POST | `/api/qq/config` | save credential environment variable names and group mention settings |
| POST | `/api/qq/session/model` | persist the routing model ID for the specified workspace and session. Legacy sessions recover their last requested model or the legacy config. New sessions inherit the workspace’s current session model. Each reply uses the session and model selected at dispatch |
| QQ command | `/model [number or name]` | handled before Agent dispatch. Numbers refer to the list last shown in the session. Switching shares the UI’s model validation, persistence and change notification |
| QQ command | `/model thinking [level]` | list or set a level supported by the session model. The command and UI share model/level validation. Persist, inherit and dispatch the settings together. Older sessions without a level use default |
| GET | `/api/qq/workspaces`, `/api/qq/history` | read the workspace tree or verify workspace/session ownership and return history |
| POST | `/api/qq/root`, `/api/qq/session` | relocate the root or create/switch a session in one chat |
| POST | `/api/qq/workspace/name` | save a display name; clear it to use the group name or private nickname supplied by QQ. Directories use target IDs |
| SSE | `qq-workspace-name` | gateway events and profile lookups update the tree without reloading the transcript. Startup and tab entry enqueue saved target IDs with separate rate limits and duplicate suppression for groups and users |
| POST | `/api/qq/session/rename`, `/api/qq/session/delete` | rename a tree entry or delete an idle, non-current session by workspace and session ID. Deletion verifies both names, preserves other session numbers, and records pending cleanup before removing history |
| POST | `/api/qq/start` | start the official QQ bot WebSocket service; QQ messages run through the local Agent with built-in/MCP tools |
| POST | `/api/qq/stop` | stop the QQ bot service |
| GET | `/api/qq/logs` | return QQ chat/runtime logs (`since` optional) for QQ page backfill |
| POST | `/api/qq/logs/clear` | clear QQ page logs |
| GET | `/api/corpora` | corpus directories under `res\` (file count, size) |
| GET | `/api/train/status` `train/log` | training state and incremental log |
| GET | `/api/server/status` | bridge state and port |
| GET | `/api/events` | SSE: `train-raw` / `server-log` / `server-chat` / `server-embedding` / `env-raw` / `mcp-status` / `qq-log`; `train-raw` and `env-raw` keep `\r` for xterm; `mcp-status` is pushed on MCP disconnect/reconnect/tool-list refresh |
| POST | `/api/config/save` | line-level value update (keeps comments/order), backs up first |
| POST | `/api/env/install` | install torch / numpy / transformers into the project Python; `torch_type=cpu|gpu|xpu|auto`; `torch_version` / `numpy_version` / `transformers_version` may be empty; `torch_index` accepts `auto` / `cpu` / `xpu` / any `cuNNN` / `rocmX.Y` / a wheel index URL; Apple MPS uses an empty index and the default PyPI; raw output via `env-raw` |
| POST | `/api/env/stop` | stop a running dependency install and force-kill the pip process tree; returns `stopped` |
| POST | `/api/train/start` `train/stop` | start / stop the training child |
| POST | `/api/chat` | chat, returns SSE: `context` / `meta` / `reasoning` / `token` / `done` / `error`; API model `done.usage` / `done.session_usage` carry turn and session totals |
| POST | `/api/server/start` `server/stop` | start / stop the bridge child |
| POST | `/api/sign` | `mode=compute|verify`, runs the signature tool |

- The bridge prints one `@@EV@@ {json}` line per completed chat (`--events`); the webui reader
  turns it into an SSE `server-chat` event, which the "server" tab renders as a Q&A list.
  Successful embeddings become `server-embedding` and are summarized in the Vectors tab.
- SSE frames are `data: <json>\n\n`; one thread per connection, so new long-lived endpoints
  must consider the thread budget.

## 5. Config (properties) conventions

- **Syntax**: one `key=value` per line; `#` starts a whole-line comment.
- **No trailing comments**: the parser uses `split("=", 1)`, so `key=1  # note` breaks the value.
- **Keep the four configs isomorphic**: `chat_demo` / `dlqq_exam` / `dlqq_llm` / `dlqq_poem`
  must share the same key set, order and sections.
- **Only keys that exist in `CONFIG`**: `code/train.py`'s `CONFIG` is the single source of truth.
- **Saving rules**: always go through `common.save_properties` (value-only edits, comments and
  order preserved) and back up per the scratch-folder note at the top.
- **No `python=` key**: the interpreter is fixed to `.runtime\python\python.exe`; a legacy
  `python=` is ignored and never resolved.
- **Resume is a UI action**: the "Resume training" button sends `resume=true`; the config files no
  longer carry a `resume` key.

| Key | Meaning |
|---|---|
| `data_path` | corpus **directory** (relative to the project root) |
| `model` | model name → standard HF directory `model\<name>\` |
| `cache_dir` | tokenisation cache dir (`.cache` by default) |
| `chat_mode` / `chat_temperature` / `chat_top_k` / `chat_max_new` | chat-time settings |
| `n_layer` / `n_head` / `n_embd` / `block_size` / `batch_size` | architecture and tokens per step |
| `max_iters` / `eval_interval` / `eval_iters` | step count and eval cadence |
| `lr` / `warmup_iters` / `lr_decay` / `min_lr_frac` / `weight_decay` / `grad_clip` / `dropout` / `seed` | optimisation |
| `grad_accum` / `grad_checkpoint` | effective batch / memory saving |
| `save_every` / `keep_best_checkpoints` / `keep_forced_checkpoints` / `save_dtype` | periodic checkpoint / best checkpoint cap / forced checkpoint cap / dtype |
| `max_vocab` / `val_frac` | vocabulary cap / tail validation split |

## 6. Runtime behaviour (understand before editing)

**Training log restore**: `/api/train/log` only reads training logs under `train-logs\train\`;
environment, server, chat and sign logs live under `train-logs\env\` / `server\` / `chat\` /
`sign\`. Each page reads only its own directory instead of guessing by filename in a flat directory.

**Data pipeline**: read in 4M-char chunks → `np.bincount` frequency count → keep top `max_vocab`
chars → `searchsorted` encode to uint16 cache → train via `np.memmap` random reads. Memory does not
grow with corpus size. Cache fingerprint = source absolute path + per-file (rel path, size, mtime,
format, Q/A fields) + `max_vocab` + `val_frac`; **changing any of these invalidates the cache**
(≈5 minutes to re-tokenise 15 GB).

**Validation** is split from the **tail** of the corpus; shuffle category-sorted corpora first.

**Context auto-shrink**: `_safe_T = min(train tokens, val tokens) - 2`; a larger `block_size`
is reduced automatically with a warning.

**Checkpoint policy**: when validation loss improves, update the best model in
`model\<name>\` and write a `checkpoint-<step>\`; `save_every > 0` writes extra checkpoints.
Checkpoints always keep `optimizer.pt` / `scheduler.pt` / `rng_state.pth` for resuming;
`keep_best_checkpoints` / `keep_forced_checkpoints` independently cap the latest N best/forced
checkpoints (0 = keep none, -1 = unlimited). The root directory
always contains only `config.json` / `model.safetensors` / `chars.json` / `meta.json`, never an
optimizer, so it can be published directly.

**Chat parameter precedence**: explicit args > `properties\<config>.properties` > values stored in
the model directory (`meta.json`) > defaults (used by both the web chat and the bridge; implemented
twice in `chat.py` and `http_server.py` — keep them in sync).

**API (OpenAI-compatible, including Ollama)**: `openai_client.py` uses only the standard library
for chat completions, models and embeddings requests. Configs live in
`.cache/openai_apis.json` and store only `name`, `base_url`, `api_key_env`; an empty env var means
no Authorization header, which is what local Ollama uses. Models are discovered from `/models`; an
Ollama config is enriched through `/api/show` with type, tool, thinking and context metadata. Each
model uses `api:<config-id>/<model>` as its id with kind `chat` / `embedding`; Chat/Agent use chat
only and Service lists both. The bridge proxies `/v1/chat/completions` and `/v1/embeddings`.
Ollama chat requests use a 600-second timeout; other providers use 300 seconds, so long local
reasoning is not cut off as a 300-second failure.
Model capability uses automatic detection plus manual overrides:

- Context and maximum output: when detection is missing the UI shows "unknown (provider default)"
  while a conservative internal budget is used;
- Each API model can set `output_field` to the top-level request key for its output budget.
  The WebUI defaults to `max_tokens`. The selector also offers `max_completion_tokens`
  and a custom name. Streaming chat, Agent, QQ, context summaries and RAG chat requests
  share the mapping when sending a request.
- Tool capability: `tool_use` is `native` / `none` / `unknown`, never guessed from the model name;
  Agent allows `native` and `unknown`, hiding only explicit `none`;
- Input types: `input_modalities` contains at least `text`, optionally `image`;
- Thinking: `reasoning_efforts` maps a level to its actual API value; `off` is `null`;
  the UI also offers `default` (Default, sends no thinking parameter) and keeps it distinct from
  an explicit `off`; unknown models get no fabricated four-level list.
  Custom level names retain their case. Chat, Agent and QQ look up the API value by that name.

Clicking a model row on the API tab overrides these fields in
`.cache/openai_model_overrides.json`; later detection does not overwrite manual values. Context is
read from `/models` fields such as `context_length` / `context_window` / `max_model_len`. API
requests compact history using the DSH-style 80% threshold and 16% recent-retention budget: old
history is replaced by a checkpoint summary; the summary request reuses the original system prompt,
tools and old-message prefix, appending the compaction instruction at the end so the provider's
warm prefix can still be reused. Oversized tool results are pruned first; if summarization fails the
code falls back to tool-group-safe trimming, keeping `tool_calls` / `tool_result` paired. A
context-overflow error forces one compact-and-retry. Under pressure the DSH tool-result-pruner
policy runs first (8192-character threshold, 4096 head + 1024 tail) before deciding whether a
summary is still needed. Chinese/non-ASCII text is estimated conservatively at about one token per
character; provider `prompt_tokens` smoothly calibrates a `token_scale` used by the next pressure
estimate (modeled on the DSH token-meter usage baseline), and `max_tokens` is capped to
`context window − current input − safety margin`. Compaction and overflow-retry summaries are
shown through `inject.items` (`kind=compaction`) as a DSH-style marker: collapsed it shows the
compacted item count and estimated tokens; expanding renders the summary as Markdown. Manual
`/compact` shows the same marker. Tool-result pruning and history trimming use the same marker
family but render “tool-result pruning” / “history trimming”; only `prune` skips the summary,
keeps context snapshots, and does not re-inject AGENTS/runtime context. Summary compaction
re-injects the workspace, current time, and every `AGENTS.md` / `CLAUDE.md` under the working
directory; tool-result-only pruning does not. Manual compaction first shows a “compacting” card
and updates that same card with the result; it is available only while idle, while automatic
compaction still runs at step boundaries. Agent's composer accepts `/compact`, and the
same manual compaction is reachable from **＋ → Compact context**. Agent's `max_tokens` defaults to
256K (a model output field wins, bounded by context); it is a per-response output cap, not the
context limit. A status bar below the Chat / Agent composer shows an estimated context ring, the
current-turn and session cache hit rates side by side, and current-turn / session input-output
tokens. All three items stay visible and show “—” when data is unavailable; a config refresh or
model switch must not clear the current session's statistics. Switching the actual Agent model
appends a DSH-style `[model changed: ...]` context and shows a model-switch card; thinking-only
changes do not. After a model switch the old model's current-turn context/cache/token values are
cleared and re-estimated against the new window; session token totals remain, but a cross-model
cache hit rate shows “—”. Ollama exposes no cache-hit fields, so cache hit shows “—” rather than a
fabricated 0%. Clicking an item opens details and the output cap is no longer always shown. Images use
a fixed visual-token estimate rather than base64 character count. Streaming answers are parsed as
Markdown with about 100 ms throttling (KaTeX is skipped during streaming and math shows literal
`$...$`), then fully rendered when the turn ends.
After an API turn, the UI shows provider-reported current-turn and accumulated-session
tokens: input, output, cached-hit / uncached input and cache hit rate. The rate is
cache read / (uncached input + cache read + cache write). It normalizes DeepSeek's
`prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` and OpenAI's
`prompt_tokens_details.cached_tokens`; Agent steps are weighted by tokens, missing cache fields
show “—”, and local/Ollama models without cache stats show “—” rather than a fake 0%. Session totals are persisted in
the session JSON under `usage_totals` and survive reopening. Non-Ollama API streams try
`stream_options.include_usage` and retry once without it when the proxy rejects the option.

**Agent built-in tools**: `agent_tools.py` defines MCP-free RAGFlow tools
`ragflow_list_datasets` / `ragflow_search` / `ragflow_llm_search`. When the WebUI process can read
the RAGFlow API key environment variable, the tool list shows these tools (selected by default,
individually toggleable); the composer tool button opens a full-screen panel containing both
built-in and MCP tools. `ragflow_llm_search` uses the API/CLI model saved by the RAG tab
(`llm_model` in `ragflow.json`) to rewrite the question before retrieval; it searches with both the
original question and the rewritten query, filters by a minimum similarity, then puts the reviewed
chunks first without discarding the original recall. When the review selects no chunks it falls back
to the original recall by default; strict mode can be enabled in Workflow to return empty instead.
The default minimum similarity is 0.3 and can be changed in Workflow. If no model is selected, the
call returns a clear error.
The retrieval steps are controlled by the RAG tab's Workflow pane: a length/clause heuristic first
classifies simple questions (direct retrieval) versus complex/ambiguous questions (query rewrite).
The question is then decomposed into multiple short queries (for example “五险一金” becomes social
insurance, housing fund, medical insurance, etc.), each searched separately and merged/deduped.
Retrieval is graded by the minimum similarity; failures retry with a lower threshold and wider
candidate set up to a configurable attempt limit, then fall back to raw ranking with a
low-confidence marker. Optional LLM review runs only after evidence passes. Thinking level
(automatic by question difficulty or a fixed off/low/medium/high level) is also configurable. Every
call appends a flow log to `.cache/ragflow-trace.jsonl`, shown in the RAG tab's
Logs pane for both Config-tab and Agent runs (classification, attempts, hit counts, adjustments,
fallback, duration and errors).
`_agent_chat` only appends the selected definitions to `tools` and routes them inside the current
process instead of MCP. They are independent of the MCP master switch and are not listed as MCP
tools.

**QQ bot**: `qq_client.py` implements the QQ Open Platform access token, WebSocket gateway
(HELLO/Identify/heartbeat/reconnect) and C2C/group @ replies using only the standard library.
`web/qq_service.py` manages `.cache/qq_bot.json` (AppID/Secret environment variable names only),
collects built-in and MCP tools, calls the local `/api/agent/chat` for the full Agent loop, and
sends the final answer back to QQ. The QQ tab selects the model and root, defaulting to `.runtime/qqbot`. Each target ID has a fixed direct child directory. The workspace tree and current sessions persist in `.cache/qq_workspaces.json`; history uses the existing Agent session store. The first session retains the legacy ID. The bot handles `/session` before model routing. The tab configures group @
behavior, starts/stops the service and shows chat/runtime logs; logs stream over the `qq-log` SSE
event and can be backfilled from `/api/qq/logs`. The read-only root path uses the native picker with `scope=qq` and confirmation for relocation. QQ reuses the Agent message and step renderers with an explicit QQ container. New turns persist reasoning, tools and answers in the same playback format. QQ runs only inside the WebUI process and uses
its internal port and one-time token. The protocol client was written with reference to Tencent's
public `@tencent-connect/qqbot-nodejs` source; the official Node.js SDK is not used at runtime and
is not distributed. Its MIT license is in `licenses\QQBOT-NODEJS-MIT.txt` and
`THIRD-PARTY-NOTICES.txt`.

QQ submits raw MCP tool names in the `tools` request field. Agent assigns model-facing names per server and dispatches calls by their original names. A temporary reply key, workspace and session bind `qq_send_file` to a live QQ turn. The model supplies the file path. The gateway event determines the recipient and the message being answered. Regular files use upload type 4 and message type 7. File and text replies to the same inbound message share an increasing sequence. Chunking starts at 5 MiB and regular files are limited to 100 MiB.

**MCP / Agent**: `mcp_client.py` uses only the standard library and supports STDIO (one JSON per
line) and Streamable HTTP (JSON-RPC POST + Mcp-Session-Id). Configured MCP clients are created at
WebUI startup and stay resident; a STDIO process lives as long as the WebUI, is restarted only when
its config changes, and is closed when the WebUI exits. A background monitor checks STDIO every
0.5 seconds and HTTP with a 2-second `ping`; a disconnect starts a background reconnect immediately,
without waiting for the next tool call. Retries use a 500 ms → 30 s exponential backoff but never
stop permanently. A successful reconnect immediately re-fetches the tool list and broadcasts an SSE
`mcp-status` event; the MCP tab and Agent tool cache refresh together. A running server's
`notifications/tools/list_changed` also triggers an immediate tool-list refresh. Removed tools are
dropped and new tools are selected by default. Each request compares the actual tool catalog with
`tool_catalog_snapshot` and, when it changes, injects a “The available tool catalog changed”
context listing added/removed/current tools (modeled on DSH's tool addition/removal records). On the
first turn there is no historical baseline, so it only saves the snapshot and does not inject a tool
change. A running Agent turn also re-fetches MCP tool catalogs before every model step; when tools were added
or removed, it injects the update into the current `messages` and updates that step's `tools`
declaration immediately instead of deferring it to the next turn. An already dispatched
non-idempotent tool call is never replayed automatically.
Model-facing MCP names are `mcp__<serverName>__<rawName>` (normalized to DeepSeek function-name
rules with a stable hash for long/invalid names); `tools/call` still uses the raw name.
`/api/agent/tools` returns both the raw `name` and `public_name`; the Agent selector displays
`public_name` but stores the raw selection. The WebUI uses Chat Completions, which has no DeepSeek
Messages `defer_loading` / `tool_addition` protocol. To reduce prompt-cache invalidation, the
session JSON stores a backend-only `tool_snapshot` (`selection` / `tools` / `routes`): while the
user selection and tool definitions are unchanged, MCP reconnects, reordering, or a temporarily
unavailable server reuse exactly the same `tools` array; new tools are appended to the old
declaration tail when possible; tool removal or a same-name schema change rebuilds declarations
and accepts that one cache loss. While a turn is running, a detected catalog change appends the
added/removed/current-tools context and updates that step's `tools` immediately instead of waiting
for the next turn. `GET /api/sessions?id=` omits the full `tool_snapshot`.
Agent accepts API models whose `tool_use` is `native` or `unknown`, hiding only explicit `none`;
MCP is multi-server: `mcp_enabled` is the session master switch, `mcp_servers` stores the enabled
server id list, and `mcp_tools` stores each server's tool selection. The composer popover can
enable A while disabling B and uses a “tool source” selector to edit one server's tools at a
time. Sending passes the enabled server list and the merged tool names to `/api/agent/chat`; the
backend pulls tools from every enabled server and routes each call back to the owning server.
When two enabled servers expose the same tool name, the first enabled server wins. A new session
enables every configured MCP server and selects all tools after each server's first tool load; old
sessions with only the single `server` / `tools` fields are migrated to one enabled server. With the
master switch or a specific server off, its tools are neither sent nor executed while MCP
processes stay resident; enabled-but-zero-tools also sends no `tools`, and the two states are
stored separately. Server/tool changes are saved immediately only for a session that has already
sent a user message; an empty draft whose only change is MCP/model settings is not persisted and
does not appear in the session list. A new session
is not saved as an empty shell when **＋** is pressed; the first actual user message creates and
persists it. Refreshing after only MCP settings changed discards that unsaved draft instead of
creating an empty session. That
first-turn model-history save also writes `workspace_id` and a title, so a session does not become
invisible when the front-end save fails. The
first time the Agent tab opens, a draft session is created and the MCP master switch/tool count is
synchronized from the loaded configuration; the button must show the correct state immediately
rather than waiting for the MCP popover to be opened. The Agent sidebar **Import** button accepts a
DSH v4 session ZIP
exported by the current DeepSeek Harness; older or other formats are rejected. Import builds the
UI `history` from raw append events one-for-one (user messages, AI text, reasoning, tool
calls/results, context injections, and images are never merged or deduplicated; turns without a
final answer stay stopped/incomplete). Media is copied to `.cache/dsh_imports/<session>/media` and
the history stores only `/session-media/<session>/<file>` references, served by an unauthenticated
localhost GET route only when a page renders. `model_history` is folded from the DSH surface
append/replace events to preserve the effective context; images become DataURLs only in the
request copy via `_resolve_dsh_media_messages` and are not written back. `GET /api/sessions?id=`
does not return `model_history`. The target workspace comes from the request `workspace_id`;
without it, `header.cwd` is matched against registered workspaces and then the default workspace
is used. `dsh_import` metadata must survive normal save/move and be removed with its media folder
on delete. A running Agent accepts Enter to queue and Ctrl+Enter to steer: queued messages are
kept in the front-end session state and saved with the session, then sent automatically after the
turn completes; queued rows can be edited, removed, or turned into steering. Steering goes
through `POST /api/agent/inbox` into the in-memory inbox, and the backend appends the user message
at the nearest step boundary and emits an SSE `steer` event rendered as a user-interjection card.
Each interjection carries a stable id so pending bubbles and SSE `steer` events reconcile by id;
pending bubbles stay outside the answer flow and move into the transcript only after claim.
`POST /api/agent/stop` returns still-unclaimed `pending_steering`; the client converts them into
session-level queue items instead of dropping them. Just before a turn finishes it still stops
accepting steering and drains the last accepted item; any still-rejected interjection is converted
to a queued message by the client. Refreshing or closing the
browser disconnects SSE but the backend Agent turn continues in the background and persists; only
`POST /api/agent/stop` explicitly cancels it. Reopening the page restores a background session from
`running` and polls until it finishes. Explicit stop, stream errors and context-overflow failures pass
through one persistence helper that writes completed user messages, tool calls and tool results back
to `model_history`, synthesizing DSH-style `TOOL_NOT_STARTED` / `TOOL_OUTCOME_UNKNOWN` results so the
next turn does not lose the interrupted segment. UI turns with tool/thinking steps but no final answer
also persist their `steps`; when the client is gone the final answer is also written into UI `history`
so it remains visible after refresh. At every model/tool step boundary the current `messages` are atomically written to
`.cache/agent_runtime/<session>.json` (a DSH-style checkpoint); normal completion/error persistence
removes it, while a hard crash lets the next request compare it with the stored `model_history` and
recover the in-flight messages. A saved
`model_history` never auto-replays unfinished model/tool work, but its context is retained.
Session and workspace JSON files are written atomically through a same-directory temp file plus
`os.replace`. After a process/OS interruption, `GET /api/sessions?id=` returns an `interrupted`
summary, and the client shows an interruption notice plus a **Continue** entry point. Accepted but
unclaimed steering is persisted to `.cache/agent_runtime/<session>.pending.json` and restored before
new messages on the next turn.
With tools it loops over
`tool_calls → tools/call → tool result` until the model stops requesting tools; the fixed
8-round cap is removed and the user can stop at any time;
each round uses SSE, the final answer streams token by token; the turn header shows status and
elapsed time, and the current step status (for example "calling …" or "… done, continuing…")
sits immediately after "Running · N s"; it is cleared when the turn finishes, stops, or fails, and
no separate "done" status remains in the composer. Only a session interrupted by a process/OS
shutdown shows an interruption notice and a **Continue** button; a normally completed turn does not
show it, and no text heuristic is used to auto-resume. **Timeline folding rule: when a turn is
collapsed, only user messages (including steering), answers, and fatal errors that end the turn
remain visible. System prompt, tool definitions, tool changes, context injection, reasoning, tool
calls, and compaction summaries must all be collapsible/hidden; expanding the turn exposes them
again.** Clicking the header expands it and each argument/result block expands independently.
Context injection, reasoning, tool calls/results, and answer segments are persisted in the
UI-only `steps` field of each assistant `history` entry and rebuilt when the session is reopened;
`_strip_ui_messages` removes `steps` before sending to the model, so the model context still comes
only from `model_history` and is unchanged.
A collapsed thinking row shows the last non-empty line of its content after “Reasoning”; expanding it
hides that preview and shows the full reasoning text. Turn-status text is driven by explicit phases
(connecting/waiting, thinking, tool-argument generation, tool call, answer); the idle timer only shows
a neutral hint while connecting/waiting and never labels reasoning or answer as tool arguments.
An `inject` event is sent when this turn actually appends `AGENTS.md` / runtime-context / clock
snapshot / tool-catalog-change messages, and on the first request it also shows the complete
`system` prompt and `tools` definitions. Later requests show only content-hash changes; unchanged
requests do not repeat them. All injection cards, including system prompt and tool definitions,
start collapsed and stay folded until the user expands the turn/card. Injection is scoped to the
Agent session that issued the request.
Manual and automatic compaction both inject the full summary into that session and render a
collapsed “Context compacted” card (with a trimming note when no summary is available). Sending a
steering message immediately renders a right-aligned bubble, marked injected when the step boundary
claims it. Expanding a row shows the appended content, tagged “first injection / updated / new
snapshot”. `inject` is display-only and not written into session history.
Tool results from `dlqq-mcp-server` are rendered by type: file reads as line-numbered code,
directory trees, search-result cards, text-edit diffs, JSON/key-value, and command output; each
tool card still keeps the raw return. Tool arguments and results are sent back to the model in
full without hard truncation; only tools selected for this request are executed, and an unselected
or unknown tool returns "tool does not exist" without calling MCP. Timeline tool titles prefer a
Chinese short label and fall back to the raw name for unknown tools; this is display-only and does
not change model-facing tool names, history `step.name`, or routing. Every reasoning row, answer, and
tool call shows a `YYYY-MM-DD HH:mm:ss.SSS` timestamp in the browser's local system time zone.
Agent requests may include a `tools` name list for multi-select filtering;
`thinking` supports `default/off/low/medium/high` and maps through `reasoning_efforts` to the
actual API value; `default` sends no thinking parameter, while `off` explicitly disables
thinking; unknown models do not fabricate levels. Local character-level models do not support
that control.
DeepSeek thinks by default. For a DeepSeek endpoint (detected from API base URL/name), `off` must
explicitly send `thinking: {"type": "disabled"}`; non-off, non-default levels send
`thinking: enabled` plus the mapped `reasoning_effort`; `default` sends no thinking field and
therefore uses DeepSeek's default (enabled) thinking. Merely omitting `reasoning_effort` does not
mean `off`. After tool results, only local Ollama/Qwen adds an internal continuation user turn so
a pure tool turn is not rejected with "no user query found in messages"; OpenAI-compatible APIs
add no extra user message repeating tool results, preserving DSH-style prefix-cache hits. Server
definitions live in `.cache/mcp_servers.json`; startup detects all
servers and writes `.cache/mcp_status.json`. When that config is missing, the built-in `dlqq-mcp`
server is added automatically (STDIO; `.runtime\java\bin\java.exe -Dfile.encoding=UTF-8 -jar
.runtime\dlqq_mcp_server.jar`; cwd `.runtime\default_workspace`) and behaves like a normal editable
entry in the MCP tab.
Each `tools/call` carries the session id, agent id, and the **session's owning workspace**
absolute path in `params._meta` under `dsh/sessionId`, `dsh/agentId`, and `dsh/workspace`; an MCP
server can isolate session workspaces from that path. `mcp_client.MCPClient.call_tool(name, args, meta=...)`
puts `_meta` into the request parameters.

**Sessions / workspaces / composer**: sessions live in `.cache/session-<id>.json`; the Agent
workspace registry lives in `.cache/workspaces.json`, defaults to
`<project root>\.runtime\default_workspace`, and can add other absolute paths. The Agent sidebar is
a "workspace → sessions" tree; each workspace shows only its own sessions and can contain multiple
sessions. A new Agent session uses the current workspace, or the default when none is specified.
A session stores its `workspace_id` and full `model_history` (system, tool_calls, tool results,
and the final answer); the next request starts from that history and appends the new user message,
so dropped tool messages cannot break prompt-cache reuse. The first request injects the
workspace-instruction baseline (root `AGENTS.md` / `CLAUDE.md`, bounded) and a runtime-context
snapshot (absolute workspace path, process CWD, time zone). Later requests compare before
appending, following DSH: changed instruction files or runtime facts append one replacement user
message, unchanged content is not injected again, and a nested `AGENTS.md` / `CLAUDE.md` found by a
tool touching a file is rediscovered; the clock is checked per step and appends at most once every
10 minutes (including tool-continuation steps). Context snapshots are append-only, following DSH:
older snapshots stay in the history prefix and the new snapshot text says it supersedes them;
deleting or rewriting old messages would invalidate the prompt cache after that point. Tool schemas
are sorted by name for the initial declaration and new tools are appended to the tail where
possible, and OpenAI-compatible tool rounds do not append an extra user message that
repeats all tool results; that compatibility hint is kept only for local Ollama/Qwen. The session
JSON stores `context_snapshot`, `instruction_snapshot`, and `instruction_paths`; frontend saves
must not overwrite these fields.
The system prompt only states that the model runs on “Donglou Qiaoque AI Agent” and gives generic
tool-use constraints; it contains no tool catalog or definitions, so tool changes never rewrite it.
MCP tool calls prefer the
**session's owning workspace** path over the temporary page selection. Workspace paths are chosen
through `/api/workspaces/pick`, which opens the native directory dialog. Sessions support rename,
delete, and moving to another
workspace (`/api/sessions/move`); deletion is irreversible, the front-end dialog requires the
workspace and session names, and `/api/sessions/delete` validates both again using the complete
title. Titles auto-generated for new sessions are capped at 10 characters; existing long titles are
not truncated by automatic saves. The delete dialog displays full names wrapped over multiple
lines. Session titles are capped at 10 characters (auto titles use the first 10 characters of the
first user message, and manual renames follow the same limit); after a move, every MCP call still
reads the session's current `workspace_id`. Each turn auto-saves; restoring a session restores
history, model, MCP, tools, and thinking. Opening the Agent tab, refreshing, or reopening
the browser prefers the latest non-empty Agent session (`savedAgent` → `last_agent_session` →
global latest; empty sessions are not the default), and only creates a new draft when no saved
conversation exists. Opening an existing session restores the last saved context occupancy, cache
hit rate, and turn/session token values instead of re-estimating from the current history. The Chat / Agent sidebar can be collapsed and resized by dragging its right edge; the
state is stored in browser localStorage. The active tab and most recent session are also stored in
localStorage and restored through the URL hash (for example `#agent`), so refresh/back does not fall
back to the training tab. External `http(s)` links in model output open in a new tab; relative paths
and `file://` URLs only show a “cannot open link” notice without destroying the current page.
Interrupted model/tool turns are not replayed. Multiple
Chat and Agent sessions run concurrently: the frontend keeps per-session DOM, history, usage,
context and AbortController, so switching sessions does not abort background streams. A session
allows only one generation at a time, and Stop affects only the current session. Opening a session
scrolls to the latest message and loads only the newest 5 **user turns** (not 20 messages); older
pages load only after the user scrolls upward (`scrollTop` decreasing, near the top) using
`history_before`. Programmatic scrolling (opening a session, preserving position after a page load,
turn jumps) is guarded by `programmaticScroll` and never auto-loads. When the initial page is
shorter than the viewport a **Load earlier messages** button stays at the top. Older pages can also
load while a turn is running: only older rows are prepended, preserving the live turn DOM and scroll
position. Saves merge with `history_start`. The right edge is a DSH-style centered compact turn rail with fixed spacing,
internal scrolling, an active-turn highlight, and click-to-jump that loads older pages first when
needed. User messages store their full local send time in `ts`, persisted in the session JSON; the
backend strips UI-only fields before sending to the model. The composer has no “New chat” button;
sessions are created from the sidebar or the **＋** on the collapsed side rail. A fullscreen button
in the composer toolbar reuses the same textarea, exits with Esc, and closes when switching
sessions/tabs, creating a session, or sending. Text drafts and caret/scroll positions are stored per
session; image/file pending counters are per session too, so async uploads only update the session
that started them. The **＋** menu at
the left of the composer offers images, `.txt`/`.md` text files and commands; model and thinking
level are combined into one button, and MCP is a single button with a popover. Text files are first
written by `POST /api/attachments` into `.cache/attachments/<session id>/`, and when sending, the
cache absolute path is appended to the end of the user message as `[attachment] ...` lines. The
folder is removed with its session, and leftovers older than 7 days are pruned on later uploads.
An attachment path is only a string: a Chat API has no file tools, and Agent file tools may refuse
access when `.cache` is outside the workspace. A status bar below the composer shows the context
ring, cache hit rate, and turn/session tokens. The current-turn and session cache hit rates are
shown side by side. When a
model's `input_modalities` contains `image`, the **＋** menu offers images (at most 4 images, 6 MB
each); Chat / Agent inputs also accept pasted
clipboard images through the `paste` event's `clipboardData.items` / `files`, sharing the
`addImages` validation, preview and DataURL path with file selection. Images are sent as
OpenAI-compatible `image_url` blocks and local character-level models reject them. Image tokens use
a fixed visual estimate, not base64 character count. Images inside chat messages and pending image
previews in the composer can both be clicked to open a larger preview: a delegated listener watches
`.msgs img` and `.imagepreviews img` and shows `#imageViewer`; close it via the backdrop, the close
button, or Esc. This covers user image thumbnails, Markdown images, and pending previews.
The composer's primary button is a single
two-state control: `↑` to send when idle and `■` to stop while generating; it is disabled while
images/files are being read or the request is starting.

**Stopping**: prompts use `用户：` / `助手：`; generation stops at the next `用户：`. If the vocabulary
lacks those markers, the session falls back to plain continuation mode.

**Chatting while training**: only a **different** model is allowed; the model named by the running
training config is rejected (it would slow training and may read a half-written file).

## 7. Code style

- **File header**: `# -*- coding: utf-8 -*-` plus an `r"""..."""` block (purpose, usage, caveats).
- **Encoding guard**: call `common.setup_stdio()` (or reconfigure stdout/stderr to UTF-8 with
  `errors="replace"`) in every entry point.
- **Comments in Chinese**, explaining *why*, not restating the code; record the measurements that
  justify defaults.
- **Fail fast**: invalid args/env/data → `sys.exit(1)` with an actionable hint; no guessing fallbacks.
- **Never swallow exceptions**: catch concrete types; print or re-raise.
- **Print format**: `[tag] message` with `[数据]` / `[训练]` / `[设备]` / `[错误]` / `[警告]`;
  use `flush=True` inside training loops.
- **Naming**: `snake_case` functions/variables, `UPPER_SNAKE_CASE` constants, `CamelCase` classes;
  config keys match `CONFIG`.
- **No type annotations**: stay consistent with the existing code.
- **No logging framework**: `print(..., flush=True)` or the webui log queue.
- **Single model definition**: `code/model.py` wraps `transformers.GPT2LMHeadModel`; `train.py` /
  `chat.py` / `http_server.py` all import it and no longer keep inline copies. Training must start
  from random initialisation; loading any third-party pretrained weights is forbidden.

## 8. Known limitations

- **Old weights are incompatible**: after switching to GPT-2, the old hand-written GPT `.pt`
  files use different parameter names and cannot be loaded; retrain on this project's corpus.
- **Character level + short context**: with `block_size` 256 only the tail of a long message is seen.
- **Small models memorise**: they replay training answers; do not benchmark on the training set.
- **The bridge is not an agent**: no tool calling, no planning; it only validates the pipeline.
- **Too many Agent tools**: selecting 100+ MCP tools consumes a lot of context and makes the model
  more likely to invent a tool name or emit a truncated tool_call; for large files, select only the
  relevant file tools and let the model write in chunks.
- **The WebUI console is local-only**: it binds `127.0.0.1` with a one-shot token.
- **CPU training** is very slow and has no bf16; use it only to smoke-test tiny models.

## 9. References

- Weights: [ModelScope · donglouqiaoque/dlqq-llm-model](https://www.modelscope.cn/donglouqiaoque/dlqq-llm-model)
- Source mirrors: [GitHub](https://github.com/donglouqiaoque/dlqq-llm) ｜ [Gitee](https://gitee.com/donglouqiaoque/dlqq-llm)
- PyTorch docs: <https://pytorch.org/docs/stable/index.html>
- nanoGPT: <https://github.com/karpathy/nanoGPT>
