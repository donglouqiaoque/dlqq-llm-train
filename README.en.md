# dlqq-llm-train · Character-level GPT: training and chat

[中文](README.md) ｜ **English**

## 🎬 Agent demo

<video src="https://www.donglouqiaoque.com/git_res/dlqq-llm-agent.mp4" controls></video>

[▶ Play the Agent demo (MP4, 27 s)](https://www.donglouqiaoque.com/git_res/dlqq-llm-agent.mp4)

Weights trained by this project ｜ [ModelScope model hub](https://www.modelscope.cn/donglouqiaoque/dlqq-llm-model)

A minimal language-model toolchain built on transformers: character-level vocabulary, GPT-2
architecture, trained from scratch — **no pretrained weights, no HuggingFace tokenizer**.
Corpus in, model out — and you can chat with it when training finishes.

**Project history**: This project was migrated here from the `dlqq-llm` repository and is now named **`dlqq-llm-train`**. The old repository was deleted and rebuilt; this is a new repository with a fresh commit history; the open-source license was changed from Apache 2.0 to MIT.

```
corpus  →  character-level vocab  →  GPT-2 (from scratch)  →  AdamW training  →  sampling
```

The network is `GPT2LMHeadModel` from transformers; training starts from random initialisation
via `GPT2Config(...)` and uses only this project's corpus. Inference only calls `from_pretrained`
on a standard directory this project saved itself — **no third-party pretrained weights**.
The default tier has ~0.8 M parameters; an 8 GB laptop GPU trains it in minutes.

> The old hand-written GPT `.pt` files use different parameter names and **cannot be loaded
> directly**; retrain after switching.

---

## Contents

- [Quick start](#quick-start)
- [Requirements](#requirements)
- [Training a model](#training-a-model)
- [Chatting with a model](#chatting-with-a-model)
- [Using your own corpus](#using-your-own-corpus)
- [Tiers and parameters](#tiers-and-parameters)
- [Runtime modes and VRAM](#runtime-modes-and-vram)
- [Directory layout](#directory-layout)
- [FAQ](#faq)
- [Serving the model to DSH](#serving-the-model-to-dsh)

---

## Quick start

For a source checkout, first run `script\compile_start\compile_start_exe.bat` (add `-ai` for
automation) to build `.runtime\start.exe`; the release package already includes it.
Double-click `.runtime\start.exe`; the browser opens the local console at an address like
`http://127.0.0.1:49134/?t=...`. If the port is busy it does not switch silently: it asks for a
new port, and an empty Enter exits. Twelve tabs:

| Tab | What it does |
|---|---|
| Train | pick a config and corpus, press Start; logs stream live and land in `.cache\train-logs\`. The Train page restores training logs only; environment install logs stay on the Environment page |
| Chat | pick a config and type; the reply streams character by character, and reasoning uses the same collapsible timeline as Agent and is saved with the session; stop at any time |
| Agent | pick a tool-capable API model; run with MCP tools and built-in RAGFlow retrieval tools, or chat without tools |
| QQ | start the official QQ bot service; QQ messages are handled by the local Agent with built-in and MCP tools, and the page shows chat and runtime logs |
| API | connect any OpenAI-compatible service; only the API Key environment variable name is stored |
| CLI | select Codex to inspect login status, the installed model catalog and logs for individual calls |
| Server | run a local OpenAI-compatible bridge; every request shows up on the page in real time |
| Environment | inspect the project Python and accelerators, install / update torch / numpy / transformers; show the last RAGFlow status from startup or the RAG tab |
| Config | edit `properties\*.properties` in a form; comments and key order are preserved |
| Signature | compute or verify SHA-256 for the standard weight file in every `model\<name>\` |
| MCP | configure STDIO / HTTP MCP servers and inspect their tool lists |
| RAG | configure a RAGFlow address, port and API key environment variable; test the connection and load datasets; use the Workflow tab to control retrieval and the Logs tab to inspect each retrieval flow |
| Credits | list all bundled third-party components (frontend libraries, Python runtime/dependencies, Java runtime/libraries, build tools) plus user-installed training dependencies, with versions, licenses and local license paths; also acknowledge the DSH design reference and the QQ official Node.js SDK protocol reference with their MIT licenses |

> **Right-click the `start.exe` tray icon → Exit** to stop everything: training, the bridge and any
> signature job. Closing the browser tab is not an exit — training keeps running; reopen the URL.
> The tray menu also opens the WebUI, the launcher log and the install folder; startup output is
> written to `.cache\launcher.log`.

The command line is no longer a user entry point; `--config` / `--parent-pid` are an internal
protocol between the WebUI and its child processes.

## Requirements

Every Python entry point — WebUI, training, chat, bridge and signature — uses the project runtime:

```text
.runtime\python\python.exe
```

| Item | Requirement |
|---|---|
| WebUI | no system Python required; `start.exe` runs the project runtime directly |
| Training / chat / server | also run on the same project Python; a user Python is no longer consulted |
| Build time | `script\compile_start\compile_start_exe.bat` builds the launcher; `script\make_runtime\make_runtime_env.ps1` rebuilds the runtime |
| torch | 2.x; install from the WebUI Environment tab (PyPI / CUDA / ROCm / XPU) |
| transformers | 5.x; installed from the Environment tab together with torch and numpy |
| Accelerator | NVIDIA CUDA, AMD ROCm, Apple MPS, Intel XPU, Ascend NPU, Habana HPU, XLA/TPU and MTIA (requires the matching torch backend); CPU fallback when none is available |

### First-time training dependencies

1. Double-click `.runtime\start.exe`;
2. Open the **Environment** tab;
3. Press **Detect environment** next to Project Python: it detects the chip type and the
   accelerator exposed by the installed torch (NVIDIA CUDA, AMD ROCm, Apple MPS, Intel XPU,
   Ascend NPU, Habana HPU, XLA/TPU, MTIA), and fills the currently installed
   Torch / Numpy / transformers versions. If torch is already installed, the CUDA field follows
   the installed `+cuXXX` build (for example `2.11.0+cu128` fills 12.8) and the ROCm field follows
   `+rocmX.Y`; the actual detection policy is used only when torch is not installed;
4. Fill the install form row by row:
   - **PyTorch**: choose the chip type; enter the numeric CUDA version
     (e.g. CUDA `12.6`); the Torch library version may be empty (= latest) or pinned;
   - **Numpy**: empty means latest, or enter `2.5.4`;
   - **transformers**: empty means latest, or enter `5.22.2`;
5. Press **Install / update training dependencies** and wait for pip to finish;
   already-installed libraries with the same version are skipped;
6. Press **Detect environment** again to confirm the chip type/driver version and installed versions.

Detect environment handles the chip type/CUDA version and reads installed versions. If torch is
installed, the CUDA field follows the installed `+cuXXX` build (12.8 stays 12.8, even when the driver
reports a newer CUDA). Only when torch is not installed: below 12.6 shows
“未安装-未找到可用的PyTorch版本” and disables installation; 12.6–13.4 uses the actual version
(`cu128`, `cu132`, …); above 13.4 is clamped to the highest supported `cu134`.
The three training libraries PyTorch / Numpy / transformers are never shipped: `make_release`
limits the release Python to the interpreter, pip/ensurepip and the MCP BLE backend, removes other
user site-packages and dist-info, and verifies the result.
Empty version fields mean latest, or pin them manually.
The CUDA PyTorch package is large; pip’s native progress bar is rendered directly in the Environment
page’s terminal log, with an installing indicator and a Stop install button. The log uses xterm’s own
scroll viewport, so dragging works in both directions.
The install log is also written to `.cache\train-logs\env\install-*.log`; a browser refresh restores it
even after the SSE connection was lost. Live installs keep pip’s native progress bar, while historical
backfill strips intermediate progress frames and ANSI so replaying in a narrow window leaves no fragments.
`2.14.1` is only an example.

Ollama is no longer detected on the Environment tab; it is an OpenAI-compatible API config on the
**API** tab. The WebUI detects it at startup together with Python / MCP / other APIs, then does not
auto-detect again before training, chat, or server start.

Dependencies are installed into `.runtime\python\Lib\site-packages`, the same project Python that
runs the WebUI. The WebUI itself imports only the standard library and never imports torch, so the
UI stays usable during installation.

`script\make_runtime\make_runtime_env.ps1` only writes the CPython and `ensurepip` license texts to
`.runtime\python\licenses\`; it also installs `bleak` for the built-in MCP BLE backend into the new
runtime. torch, numpy and transformers are installed by the user into the project Python and are not
part of the distributed package. `make_release` limits the release Python to the interpreter,
pip/ensurepip and the MCP BLE backend, removes other user site-packages and dist-info, and verifies
the result. Files outside the Python environment are maintained manually; make does not create or
overwrite them.

### Rebuilding the project Python

If the runtime is missing or broken, run in PowerShell:

```text
script\make_runtime\make_runtime_env.ps1
```

It copies a complete CPython from the read-only sample `.env\bin\python`, then installs `bleak`
(the BLE dependency of the built-in MCP server) and its Windows packages through `ensurepip` + pip.
A failed install rolls back, so it cannot produce a runtime whose BLE backend is unusable.

- pass `-Source <dir>` to use another CPython directory;
- add `-NoPause` or `-Ai` for automation (no final key prompt);
- use `-Packages <pip requirements...>` to install a different dependency set.

The script copies only the interpreter, the standard library, `ensurepip` and the Windows runtime
DLLs. It **does not copy** torch, numpy, transformers or other user `site-packages`, tkinter or
Tcl/Tk. Training dependencies are lost after a rebuild; reinstall them from the Environment tab.

> An older `.runtime\python` may not contain `ensurepip`; run
> `script\make_runtime\make_runtime_env.ps1` once before using the Environment tab, otherwise pip
> cannot be bootstrapped.

### Building the release package

```text
script\make_release\make_release_env.ps1
```

The script reads `project_name` / `version` from `code\config\version.json`, builds
`.runtime\start.exe`, then creates `.release\<project_name>-<version>\`:

- `bin\`: launcher, `code`, `web`, `properties`, `.runtime` (minimal Python / Java / MCP jar),
  `model\chat_demo`, `res\chat_demo` and licenses; README files are intentionally not included;
- `zip\`: `*-win-x86_64-bin.tar.xz` (falls back to zip when `tar.exe` is unavailable);
- `exe\`: Inno Setup installer (pass `-Iscc <path>` when `ISCC.exe` is not on PATH). The default
  install directory is `D:\Soft\dlqq\dlt\<version>`; uninstall also removes the runtime-generated
  `code\__pycache__` and `code\web\__pycache__` directories, and shows a **Keep / Delete / Cancel**
  choice: **Keep** preserves `.cache` / `model` / `res` / the Agent workspace, while **Delete**
  removes that user data as well.

The project copyright notice is at the top of `LICENSE` (`Copyright (c) 2026 鸫楼桥鹊`); there is
no separate `COPYRIGHT` file. Third-party copyrights and licenses, plus the non-distributed
design/protocol references (DSH and the QQ official Node.js SDK), are in
`THIRD-PARTY-NOTICES.txt` and `licenses\`.

Add `-NoPause` or `-Ai` for automation; add `-SkipBuild` to package the existing launcher.

### Which Python is used

There is exactly one source:

```text
<project root>\.runtime\python\python.exe
```

- `python=` in `properties\*.properties` is no longer read;
- PATH is no longer searched for `python` / `python3` / `py`;
- if the project runtime is missing, the WebUI tells the user to run
  `script\make_runtime\make_runtime_env.ps1`;
  it never falls back to another interpreter;
- training, chat, server and signature all use the same project Python;
- restarting the WebUI clears environment-check results, so run the check again.

### Environment checks

- The **Environment** tab is the single source of truth; the shortcut check buttons on Train / Chat /
  Server all check the same project Python;
- The check reports Python version, architecture, torch / numpy / transformers, pip / ensurepip and CUDA;
- If training dependencies are missing, Train / Chat / Server refuse to start until they are installed
  from the Environment tab;
- There is no longer a “different Python per config” case, so multiple-interpreter conflicts are gone.

If the check has not run or fails, training / chat / server do not start; there is no PATH fallback.
CPU is selected automatically when CUDA is unavailable, at the cost of speed.

---

## Training a model

### Train from the Train tab (the only entry point)

1. Double-click `.runtime\start.exe`; the page opens on the **Train** tab;
2. pick a `properties\*.properties` in **Config** (the dropdown shows each file's header comment);
3. **Corpus** lists every directory under `res\` with file count and size — informational only,
   the directory actually used is `data_path` in the config;
4. press **Start**. The log streams live and is also written to
   `.cache\train-logs\<config>-<timestamp>.log`;
5. press **Stop** to stop. To continue from the last checkpoint, press **Resume training**
   (requires `checkpoint-<step>/optimizer.pt`).

### Where the configs are and how to edit them

All under **`properties\`**, one `key=value` per line, `#` starts a comment:

| File | Corpus | Tier | Notes |
|---|---|---|---|
| `chat_demo.properties` | `res\chat_demo\` | small (~0.9 M params) | 30 hand-written Q&A pairs, seconds |
| `dlqq_exam.properties` | `res\dlqq_exam\` | medium (12.55 M params) | 4,562 exam questions, a few minutes |
| `dlqq_llm.properties` | `res\dlqq_llm\` | large (31.44 M params) | GB-scale corpus |
| `dlqq_poem.properties` | `res\dlqq_poem\` | small (13.40 M params) | poetry (classical + Song ci + modern) |

**Every parameter lives in the file.** You can edit it on the **Config** tab: saving only rewrites
the values, keeping comments, blank lines and key order, and backs the old file up under
`.cache\cfg-backup\`. Changes apply to the next training run.

| Key | Meaning |
|---|---|
| `data_path` | Corpus **directory** (relative to the repo root; any number of `txt` / `jsonl` files) |
| `model` | Model name (no suffix; saved as the HF directory `model\<name>\`) |
| `cache_dir` | Where tokenised caches go (`.cache` by default) |
| `n_layer` / `n_head` / `n_embd` | Model shape |
| `block_size` / `batch_size` | Context length / samples per batch |
| `max_iters` / `eval_interval` | Training steps / evaluate every N steps |
| `lr` / `dropout` / `weight_decay` / `grad_clip` / `seed` | Optimisation |
| `max_vocab` / `val_frac` | Vocabulary cap / validation split |

Copy an existing file to add a config — the dropdown is scanned from `properties\` on each request,
so the new file shows up immediately.

### What happens without a config

If `data_path` is empty, training stops with a clear error asking for a corpus directory;
it never downloads data.

Every evaluation point prints the validation loss, and **only the best validation checkpoint is
saved**. After training a sample is generated so you can see where the model stands.

---

## Chatting with a model

### Chat through Codex CLI

Install Codex CLI under the account that starts the WebUI and sign in with `codex login`. The fifth startup check locates the executable, checks login status, and reads the visible entries from its installed catalog with `codex debug models --bundled`. The **CLI** provider menu currently lists **Codex**. Click **检测模型** (detect models) to refresh.

Select a specific model in **Chat**, **Agent**, or **QQ**, for example **Codex/GPT-6.2 Astra（CLI）**. The adapter passes its ID, `gpt-6.2-astra`, to `codex exec --model` and uses the existing login. It accepts text history and displays the answer when each generation step finishes. WebUI runs the tools selected for the Agent or QQ session. CLI models are also available in the Service bridge and RAG LLM retrieval.

WebUI starts Codex generation over HTTPS streaming so each new process skips the WebSocket handshake and fallback delay. This setting applies only to generation processes launched by WebUI. Codex selects the service endpoint for the active sign-in method. When a specific model is selected, generation reuses the bundled model catalog from the latest detection and skips the per-turn remote catalog refresh.

Open **CLI → 日志 (Logs)** to inspect startup checks, manual checks and individual Chat, Agent or QQ calls. The view follows the latest call by default. Pick a call from the menu to follow its output and exit status separately. Progress updates redraw in place. Login checks show only the result to protect account information. WebUI keeps running calls and the latest 24 finished calls in memory, with up to 1,048,576 characters per call. History survives page refreshes and starts fresh when WebUI restarts.

Use the **Chat** tab:

1. **Model** lists every standard model directory under `model\` with size, mtime and signature status;
2. adjust temperature / top_k / length (defaults come from `properties\<model>.properties`);
3. type and press Enter — the reply streams character by character; the bottom-right button is a
   single send/stop control (↑ when idle, ■ while generating) that stops the current session.

- Switching models does not need a page reload: the old model is released first (VRAM included);
- while training is running you may only pick a **different** model; the model named by the running
  config is rejected, so training is not slowed down and you never read a half-written file;
- the conversation is truncated to the model's `block_size`;
- assistant replies are rendered as Markdown, including `$...$` and `$$...$$` math via local KaTeX;
  user messages stay plain text;
- API models (including Ollama) combine the model and thinking level into one composer button
  based on detected metadata; local models do not show a thinking level. The first thinking
  option, `Default`, sends no thinking parameter and lets the provider use its own default; only
  `Off` explicitly disables thinking.

### Two modes

- **Dialogue mode**: your text becomes `用户：xxx` + `助手：`, and the model continues as the assistant;
- **Continuation mode**: your text is treated as ordinary prose and the model writes on.

If the model's vocabulary has no `用户：` / `助手：` characters it was not trained on dialogue data,
and the session **switches to continuation mode automatically**.

---

## Using your own corpus

**All corpora live in one directory** (`data_path` accepts directories only, not single files).

Create a folder under `res\`, e.g. `res\my_corpus\`, and drop files in:

```
res\
  my_corpus\
    part1.jsonl
    part2.jsonl        ← any number of files; merged in filename order
    notes.txt
```

Supported files:

| File | Handling |
|---|---|
| `.jsonl` with Q&A fields (`input`/`target`, …) | Joined as `用户：… / 助手：…` |
| `.jsonl` plain text (`{"text": "..."}`) | Fed as plain text |
| `.txt` | Fed as plain text (UTF-8 / GBK / BIG5 auto-detected) |

For a chat model, write the jsonl like this:

```json
{"input": "什么是过拟合", "target": "模型把训练数据背下来了，换一批新数据就不行了。"}
{"input": "那怎么缓解", "target": "加数据、加正则、减小模型容量，三条路一起走。"}
```

Then train:

```bat
# create a new file under properties\ with these three lines:
#   data_path=res/my_corpus
#   model=mymodel
#   max_iters=5000
```

Rough expectations:

| Corpus size | What you get |
|---|---|
| < 100 KB | Mostly **memorised**; exact questions work, rephrasings break |
| ~1 MB | Sentence patterns start to generalise |
| 10 MB+ | Short sentences are fluent, long ones drift |

Encodings are detected per file (UTF-8 / utf-8-sig / gb18030 / big5), so Notepad's GBK
files work as-is.

### Clean downloaded corpora first

Wikipedia dumps and web crawls cannot be fed directly (`{{templates}}`, `[[links]]`,
mixed languages and ads). Cleaning strips wiki markup, normalises whitespace, filters by
length and Chinese ratio, and de-duplicates lines. The helper scripts that do this are local
tools, not shipped with the repo — usage in AIRES.md.

It strips wiki markup, normalises whitespace, filters by length (`--min-chars`) and
Chinese ratio (`--min-zh`), de-duplicates lines, and writes a `.txt` (blank line between
paragraphs) or `.jsonl` the trainer can read.

---

## Tiers and parameters

| Tier | n_layer | n_head | n_embd | block | batch | Params | VRAM | Notes |
|---|---|---|---|---|---|---|---|---|
| `tiny` | 2 | 2 | 64 | 64 | 16 | ~0.2 M | < 0.5 G | Seconds per run; sanity check |
| `small` (default) | 4 | 4 | 128 | 128 | 32 | ~0.8 M | < 1 G | Visible results |
| `medium` | 6 | 6 | 384 | 256 | 32 | ~10 M | ~2–3 G | Clearly better with enough data |
| `large` | 8 | 8 | 512 | 256 | 32 | ~25 M | ~6–7 G | At the edge of 8 GB; do not go bigger |

Every config key can be edited on the Config tab, or directly in the properties file:

```properties
n_layer=6
n_embd=384
lr=0.001
max_iters=5000
```

Common keys:

| Key | Default | Meaning |
|---|---|---|
| `data_path` | none | Corpus directory; training errors out when it is empty |
| `out_path` | `model/mymodel` | Model output directory (HF standard directory) |
| `max_iters` | 2000 | Training steps — the simplest "how long" knob |
| `batch_size` | 32 | Samples per step; lower it when VRAM is tight |
| `block_size` | 128 | Context length; shrinks automatically on tiny corpora |
| `lr` | 3e-4 | Learning rate |
| `dropout` | 0.1 | Raise it for small corpora |
| `eval_interval` | 200 | Evaluate (and maybe save) every N steps |
| `max_vocab` | 8000 | Vocabulary cap: keep the N most frequent characters |
| `val_frac` | 0.05 | Tail fraction used for validation |
| `cache_dir` | `.cache` | Tokenised binary cache lives here |
| `prompt` | empty | Sampling prompt after training; auto-picked when empty |
| `data_format` | `auto` | `auto` / `txt` / `jsonl`; auto sniffs extension and header |
| `q_field` | empty | jsonl question field; inferred when empty |
| `a_field` | empty | jsonl answer field; inferred when empty |
| `eval_iters` | 50 | Batches per evaluation; 20 saves time on long runs |
| `grad_accum` | 1 | Gradient accumulation to fake a larger batch |
| `warmup_iters` | 0 | LR warmup steps; 1000–2000 for long runs |
| `lr_decay` | `cosine` | `cosine` decay / `none` constant |
| `min_lr_frac` | 0.1 | Decay floor = `lr × this` |
| `grad_checkpoint` | `False` | Checkpointing: less VRAM, ~20–30% slower |
| `save_every` | 0 | Extra forced save every N steps (0 = only keep the best model) |
| `keep_best_checkpoints` | 1 | Keep the latest N validation-best checkpoints; 0 = keep none, -1 = unlimited |
| `keep_forced_checkpoints` | 1 | Keep the latest N forced checkpoints; 0 = keep none, -1 = unlimited |
| `chat_mode` | `True` | `False` = pure continuation model (poetry), no `用户：/助手：` |
| `chat_temperature` | 0.8 | Sampling temperature; higher is wilder |
| `chat_top_k` | 40 | Sample from the top K; 0 = no truncation |
| `chat_max_new` | 180 | Max characters generated per turn |

`chat_*` keys are **dialogue parameters** stored in the checkpoint. Both the web chat and the
bridge resolve them by this priority (editing properties takes effect without retraining):

```
explicit parameter  >  properties\<config>.properties  >  value in the checkpoint  >  default
```

---

## Training `dlqq_llm` longer (optional)

`dlqq_llm` trains directly from `properties\dlqq_llm.properties`; to train longer, edit
that file — no extra config needed:

| Parameter | Effect |
|---|---|
| `max_iters` | Steps; multiply by `batch_size × block_size` to estimate tokens seen |
| `grad_accum` | Accumulate gradients to fake a bigger batch |
| `warmup_iters` / `lr_decay` / `min_lr_frac` | Warmup + cosine decay; a must for long runs |
| `grad_checkpoint` | Checkpointing: less VRAM, 20–30% slower |
| `save_every` | Extra forced checkpoint every N steps (0 = only keep the best model) |
| `keep_best_checkpoints` | Keep the latest N best checkpoints; 0 = none, -1 = unlimited |
| `keep_forced_checkpoints` | Keep the latest N forced checkpoints; 0 = none, -1 = unlimited |

Example: set `max_iters=60000`, run `.runtime\start.exe`, pick `dlqq_llm` on the Train tab and press
**Resume training** (the checkpoint must contain optimizer state).

---

## A tiny exam demo (`dlqq_exam`)

Repo size is limited (Gitee caps a single file at 50 MB). `chat_demo` is 30 hand-written
Q&A pairs (13 KB) — enough to smoke-test the pipeline, but thin to play with.
`dlqq_exam` uses an **exam question bank** instead: far more information per byte.

Two steps:

```bat
REM 1) Prepare the exam corpus: merge C-Eval / gaokao / biology into res\dlqq_exam\dlqq_exam.jsonl
REM    (the corpus is not in the repo — download and merge it yourself)

REM 2) Train and chat
REM    Double-click .runtime\start.exe, pick dlqq_exam on the Train tab.
REM    Then pick dlqq_exam on the Chat tab to chat.
```

Staying under 50 MB comes down to these lines in `properties\dlqq_exam.properties`:

```properties
# half-precision weights, half the size
save_dtype=fp16
# checkpoints always keep the optimizer; cap best and forced snapshots separately
keep_best_checkpoints=1
keep_forced_checkpoints=1
```

`model\dlqq_exam\` only holds the best weights and never contains an optimizer; checkpoints are for
resuming training.

Measured: 4,562 records tokenise to ~2.7 M tokens; 12.55 M parameters at fp16 give a release weight
of about **27 MB**. `chat_demo` is smaller still: 0.9 M parameters ≈ **1.9 MB**.

> **⚠ Attribute the source**: `dlqq_exam` trains on the questions themselves, so the model
> **memorises them**. Credit the datasets (ModelScope: C-Eval / gaokao-benchmark / …) and
> **do not** report benchmark scores on the same questions — that is self-grading, not ability.
> C-Eval is licensed CC BY-NC-SA 4.0 (non-commercial); do not redistribute this corpus.

### Where corpora come from (ModelScope only, direct in mainland China)

| Dataset (ModelScope repo) | Size | Use |
|---|---|---|
| `philexohf/LLM-Pretrain-Data` | ~24.6 GB / 4.96 B tokens | **Preferred pretraining**: web 55% + news 27% + wiki 12% + encyclopedia 6%, cleaned and deduped, one document per line |
| `AI-ModelScope/chinese-fineweb-edu` | ~290 GB | Subset when you only want web text |
| `OmniData/C-Eval` | 1.5 MB | 52-subject multiple choice |
| `opencompass/gaokao-benchmark` | 5.7 MB | Gaokao multiple choice |
| `pandayi/Biology_subject_of_college_entrance_examination` | 0.2 MB | Gaokao biology (with explanations) |
| `SHPDataGR/medical-exam-question-bank-json` | 35 MB | Medical exam bank |
| `tongyi_dianjin/CFLUE` | 66 MB | Finance qualification questions |

Downloads:

```bat
REM Exam data: download C-Eval / gaokao-benchmark / gaokao biology from ModelScope and merge
REM            (ModelScope only — no GitHub, no HuggingFace, no login)

REM Pretraining text: download, clean into jsonl, drop it into the corpus folder the config points at
```

Downloading and cleaning are done by local helpers (not shipped with the repo) — usage in
AIRES.md. The resulting jsonl goes straight into the corpus folder the config points at, so
download and train.

### How big is the pretraining corpus, and why 2 GB by default?

The helper can list the corpora and their sizes — usage in AIRES.md:

```
mix      philexohf/LLM-Pretrain-Data
         1 file available, 12.72 GB total
fineweb  AI-ModelScope/chinese-fineweb-edu
         302 files available, 311.44 GB total
```

| Corpus | Total | Notes |
|---|---|---|
| `mix` (train.txt) | **12.72 GB** ≈ 4.5 B tokens | web + news + wiki + encyclopedia, one doc per line |
| `fineweb` | **311 GB** (302 parquet shards) | Education-oriented web text, shard by shard |

2 GB is chosen from the model size:

- `dlqq_llm` is 31.44 M parameters; at "20 tokens per parameter" it needs ≈ **630 M tokens**;
- 2 GB of Chinese text ≈ 700 M tokens, plus the existing `firefly-train-1.1M.jsonl`
  (1.1 GB ≈ 400 M tokens) gives ~1.1 B tokens — already more than enough;
- Downloading all 12.7 GB buys a 29.4 M model nothing but 1–2 hours and 13 GB of disk.

For the full set pass `--max-mb 0` (download until done), or `--max-mb 8000`.

---

## Training on GB-scale corpora

1 GB of Chinese is roughly 350 M characters. Reading a whole file into memory and
encoding it into a Python list would take tens of GB — so the pipeline is **streaming**:

```
read in chunks → numpy counts characters → keep top max_vocab → encode to uint16 → write a cache file
training uses np.memmap and reads a few KB at random
```

**Memory use is independent of corpus size**; only `block_size` / `batch_size` matter.

### Feed JSONL directly, no conversion to txt

Point `data_path` at a directory containing `.jsonl` and the script finds the Q&A fields
and joins them into `用户：… / 助手：…` (**feeding raw jsonl teaches the model braces and
quotes, so this step matters**).

Field pairs tried in order:

```
input/target · q/a · question/answer · src/tgt · instruction/output
prompt/response · query/response · ask/answer · title/content
```

If none match, specify them: `q_field=... a_field=...`.

### Measured (1.12 GB in `res\dlqq_llm\`, 1,649,399 Q&A records)

| Metric | Value |
|---|---|
| Tokenisation time | **30 s** (including startup; reused afterwards) |
| Tokens produced | 425,220,455 |
| Vocabulary | 8000 (capped); only 210 k characters (0.05%) dropped |
| `data.bin` | 850 MB |
| Peak memory | ~1.5 GB (independent of corpus size) |
| Second run | 4.9 s (cache reused) |

Key settings to put into `properties\dlqq_llm.properties`:

```properties
data_path=res/dlqq_llm
model=dlqq_llm
max_vocab=8000
n_layer=8
n_head=8
n_embd=512
block_size=256
batch_size=32
max_iters=60000
lr=0.0003
eval_interval=2000
```

Measured speed on this corpus (29.4 M parameters, fits in 8 GB):

| Tier | Config | Speed | 60,000 steps |
|---|---|---|---|
| small | 4 layers / 128 dim / block 128 / batch 32 | 143 steps/s | ~7 min |
| large | 8 layers / 512 dim / block 256 / batch 32 | ~5 steps/s | ~3.3 h |

> The small tier (0.8 M parameters) badly underfits 1 GB — **use large for GB-scale data**.
> In the smoke test, large pushed validation loss from 9.06 to 5.72 within 30 steps,
> so the data path is sound.

Two caveats:

- Each corpus (together with `max_vocab` / `val_frac` / format / field settings) gets its
  own cache file; changing any of them writes a new one. So the demo `chat_demo\` and the
  GB-scale `dlqq_llm\` can **coexist** — switching back and forth never re-tokenises.
  Delete the cache folder to start over;
- The validation split is taken from the **tail** of the corpus. If the data is ordered by
  category (news first, dialogue later), shuffle the lines first — otherwise validation
  loss will not reflect real quality.

### Adding data: drop files into the directory

`data_path` accepts a directory; `dlqq_llm.properties` points at one:

```properties
data_path=res/dlqq_llm
```

The directory can hold any number of files; they are read in filename order and
concatenated into one stream:

| What you put in | Handling |
|---|---|
| `*.jsonl` with Q&A fields | Joined as `用户：… / 助手：…` |
| `*.jsonl` with only `{"text": "..."}` | Fed as plain text (pretraining data looks like this) |
| `*.txt` | Fed as plain text |
| Subdirectories | Scanned too (hidden ones skipped) |

Adding, removing or editing files changes the cache fingerprint, so **the next run
re-tokenises automatically** — no manual cache cleanup.

To grow the corpus, download from ModelScope (no GitHub / HuggingFace / login); downloading
and cleaning are done by local helpers — usage in AIRES.md.

It filters by length and Chinese ratio, de-duplicates lines, and writes
`pretrain-mix-000.jsonl`, `pretrain-mix-001.jsonl`, … at ~200 MB each. **Existing files are
never overwritten** (numbering continues). A progress bar runs during download and it prints
"corpus directory now has N files / X GB" at the end. Then double-click `.runtime\start.exe` and
pick `dlqq_llm` on the Train tab.

---

## Training a poetry model (`dlqq_poem`)

A small model dedicated to classical Chinese poetry: 6 layers × 384 dim (13.40 M parameters),
trained on **Tang/Song/Yuan/Ming/Qing poems + Song ci + modern poetry**; about 30 minutes on
8 GB VRAM.

The corpus holds **poem text only — no `诗：` / `词：` labels**, so the model writes poems
instead of repeating labels.

### 1. Download the corpus

The three sources (poems 43 MB, ci 19 MB, modern 57 MB) are downloaded and cleaned by local
helpers — usage in AIRES.md.

| Source | Repo | Size | Content |
|---|---|---|---|
| `shici` | `modelscope/chinese-poetry-collection` | 43.4 MB | Tang to Qing poems |
| `songci` | `peaceminuczy/songci` | 18.7 MB | Song ci |
| `modern` | `Iess/chinese_modern_poetry` (hf-mirror.com) | 56.6 MB | Modern poetry (Chinese poets + translations) |

Everything lands in `res\dlqq_poem\` as `shici-000.jsonl`, `songci-000.jsonl`,
`modern-000.jsonl`. Existing files are kept, a progress bar runs, and lines break at
punctuation.

> Older corpora carried `诗：` / `词：` prefixes. The script detects such files and **stops,
> telling you to delete them** (`del res\dlqq_poem\*.jsonl`); otherwise old and new files
> mix the labels into the text.

### 2. Train

```bat
REM Double-click .runtime\start.exe, then pick dlqq_poem on the Train tab.
```

`properties\dlqq_poem.properties` is tuned to the actual corpus:

| Item | Value | Rationale |
|---|---|---|
| Shape | 6 layers, 384 dim (13.40 M) | ~40 M characters / 13.4 M params ≈ 2.9 tokens per parameter |
| `block_size` | 256 | Modern poems average 210 chars, 90% under 136 — 256 fits a whole poem |
| `batch_size` | 32 | 32 × 256 = 8,192 tokens/step (same steps as 64×128, double the context) |
| `max_iters` | 15000 | ≈ 123 M tokens ≈ 3.1 passes over the 39.2 M-token corpus |
| `max_vocab` | 7000 | Covers >99.9% of characters |
| `chat_mode` | `false` | Tells `chat.py` this is a continuation model — no `用户：/助手：` |

Measured ~70 k tokens/s, **about 29 minutes** end to end; only the best validation checkpoint
is saved (fp16).

### 3. Let it write

The corpus is bare text, so "chatting" means **give it a start and it continues**:

```bat
REM Double-click .runtime\start.exe, then pick dlqq_poem on the Chat tab.
```

```
你  > 春
它  > 风暖鸟声碎，日高花影重。
      ...
```

- One or two characters → it starts a line from there;
- A line of poetry → it continues;
- A modern-poetry sentence → it continues in that style.

Because `chat_mode=false` is stored in the checkpoint, `chat.py` uses continuation mode
and never prepends `用户：/助手：`.

Sampling parameters also live in `properties\dlqq_poem.properties` and take effect
**without retraining**:

```properties
chat_mode=false
# 0.8 makes a small model loop ("他的女人，他的女人")
chat_temperature=1.0
# 0 = sample from the full vocabulary
chat_top_k=0
chat_max_new=200
```

The Chat and Server tabs both read these; to change them temporarily, edit the same keys in the
properties file and restart that tab/service.

---

## Runtime modes and VRAM

The training log and the **Environment** tab report the runtime environment:

```
[模式] GPU —— 混合精度 bf16（推荐：显存占用更低、张量核更快）
[设备] NVIDIA GeForce RTX 4060 Laptop GPU | sm_89
[显存] 总 8.0 GB，已用 1.1 GB（可用 6.9 GB）
```

The device is selected by `code\device_utils.py` in this order:

```text
cuda (NVIDIA CUDA or AMD ROCm)
  → xpu (Intel)
  → mps (Apple)
  → npu (Ascend)
  → hpu (Habana)
  → xla (TPU)
  → mtia
  → cpu
```

CUDA and XPU use bf16 autocast; MPS, NPU, HPU, XLA and MTIA currently run in fp32 to avoid
backend-specific autocast differences. Without an accelerator, training falls back to CPU.

| Mode | Trigger | Notes |
|---|---|---|
| **GPU · bf16 mixed precision** | CUDA or XPU device | Forward/backward in bf16; less VRAM, faster tensor cores |
| **GPU · fp32** | MPS / NPU / HPU / XLA / MTIA, or AMP off | Runs in fp32; performance varies by backend |
| **CPU · fp32** | No usable accelerator | Also reports **RAM** usage; bf16 on CPU is slower, so it is off |

When VRAM is short: lower `batch_size` → lower `block_size` → drop to a smaller tier.

---

## Directory layout
```
script\                 source build scripts (launcher, runtime, release)
  compile_start\        builds .runtime\start.exe (C launcher + icon)
  make_runtime\         make_runtime_env.ps1: rebuilds .runtime\python from .env\bin\python
  make_release\         make_release_env.ps1: produces .release\dlt-<version>\
.env\                   read-only upstream environment samples (bin\python, bin\java, bin\mingw64, zip)
.runtime\               local runtime and build output (not in git)
  start.exe             double-click tray entry: uses .runtime\python\python.exe to run code\webui.py
  logo.ico              executable / tray icon
  logo.png              high-resolution site icon (/logo.png), copied from the script folder by compile_start
  python\               project Python: stdlib + ensurepip + bleak for the MCP BLE backend (training deps installed from Environment tab)
  java\ libs\ dlqq_mcp_server.jar   built-in MCP server runtime
  default_workspace\    default Agent workspace
licenses\               bundled third-party license texts and licenses of non-distributed reference implementations
.release\               release output (bin / zip / exe, not in git)
code\                   all Python
  config\version.json   project_name / version (read when building a release)
  webui.py              local web service entry: sets module path and calls main
  web\                  WebUI implementation modules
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
  chat.py               chat core: ChatSession (load / streaming reply / set params)
  chat_worker.py        chat child: keeps ChatSession alive, JSON lines over stdin/stdout
  http_server.py        OpenAI-compatible bridge (local models + API / CLI proxy)
  ollama_client.py      Ollama native metadata helper (for API-config capability enrichment)
  openai_client.py      OpenAI-compatible API client (Base URL / env-var Key / SSE / embeddings)
  mcp_client.py         MCP client (STDIO / Streamable HTTP / tool schemas)
  agent_tools.py        Agent built-in tools (RAGFlow dataset list / search, no MCP)
  qq_client.py          QQ official bot WebSocket / REST client (stdlib, no Node)
  ragflow_client.py     RAGFlow HTTP API client (config, dataset list, retrieval)
  common.py             find_root / order-preserving properties I/O / watchdog / hide dir
  model.py              GPT-2 wrapper (transformers)
  model_signature.py    weight SHA-256 signatures (stdlib only)
web\                    frontend served by webui.py
  index.html            twelve tabs: train / chat / Agent / QQ / API / server / environment / config / signature / MCP / RAG / credits;
                        HTML structure only; styles and scripts are external files
  assert\
    css\
      app.css           main stylesheet
      markdown.css      chat Markdown styles (ours)
    js\
      markdown.js       Markdown/LaTeX renderer wrapper (ours; uses libraries under libs)
      core.js           base utilities, global state, tabs, and training terminal
      sessions.js       session/workspace open, save, delete, move, attachments
      composer.js       composer controls, popovers, MCP panel, and config forms
      models.js         model capability config, context labels, tool render helpers
      agent-timeline.js Agent timeline, tool cards, injections/steering, turn restore
      agent-chat.js     Agent new chat, compaction, send, thinking, and usage state
      settings.js       chat backend, environment/config/signature pages, training binding
      rag.js            RAGFlow config, workflow, retrieval tests and flow logs
      qq.js             QQ bot config, start/stop, chat and runtime logs
      main.js           chat UI, training controls, startup initialization, SSE sync
  libs\                 bundled third-party libraries: xterm.js / marked / DOMPurify / KaTeX
properties\             four training configs
res\                    corpora (not in git)
model\                  training output (model\<name>\ standard HF directory + checkpoint-<step>\ + .sha256)
                        config.json / model.safetensors / chars.json / meta.json
.cache\                 training cache/logs/config backups/MCP and API configs/workspace registry/sessions/composer attachments/DSH import media/Agent runtime checkpoints (directory tracked, contents ignored)
.ai_res\                AI scratch area (not in git, never used for training)
THIRD-PARTY-NOTICES.txt  license inventory for Python / dependencies / frontend libraries and non-distributed design/protocol references (manual)
```

- The project root is found by walking up to the directory containing `code\train.py`.
- Model id = directory name: `model\chat_demo\` → `chat_demo`.
- Resume directory: `model\<name>\checkpoint-<step>\` contains `config.json` / `model.safetensors` /
  `optimizer.pt` / `scheduler.pt` / `trainer_state.json` / `rng_state.pth`.

## FAQ

**Q: Double-clicking shows no window and no tray icon.**

`start.exe` is a tray application; it intentionally opens no console window. Check the notification
area first. If even the tray icon is missing, startup probably failed: open `.cache\launcher.log`
for the error, or run `start.exe` from a terminal and inspect that log.

**Q: "Missing dependency" at startup.**

Open the WebUI **Environment** tab, press **Check environment**, then **Install / update training
dependencies**. Dependencies go into the bundled project Python; do not install into a different
Python on PATH.

**Q: Training reports missing dependencies after rebuilding `.runtime\python`.**

`script\make_runtime\make_runtime_env.ps1` only rebuilds the minimal WebUI runtime without
torch / numpy / transformers. Reinstall them from the Environment tab after a rebuild.

**Q: Running from an IDE's Run button fails with "cannot read keyboard input".**

That mode has no interactive terminal, so `input()` gets EOF and the number prompt cannot
work. Two options:

1. **Double-click** `.runtime\start.exe` (a tray icon, no console window);
2. If you run `code\webui.py` directly and the port is busy, there is no terminal to enter a new
   port; use `.runtime\start.exe` or free the port first.

**Q: Will retraining with a different corpus collide with the model name?**

No. If the name exists you are asked whether to overwrite; answer `n` and pick another name.

**Q: I want to train but not with `chat_demo`.**

Create a corpus folder under `res\`, then copy a config and change two lines (the new
config is listed automatically):

```
# properties\my_corpus.properties
data_path=res\my_corpus      ← a directory holding jsonl / txt
model=mymodel
...（copy the rest of chat_demo.properties; adjust n_layer / max_iters as needed）
```

**`data_path` accepts directories only**; `txt` and `jsonl` are both supported and the
format is inferred from extension and header. For jsonl the Q&A fields are auto-detected
(single-field `{"text": ...}` is treated as plain text).

**Q: I want to change one parameter without editing the config.**

Call the training script directly; command-line values override the config:

```bat
# change in the config: data_path=res/chat_demo, model=chat_demo, max_iters=500
```

**Q: The model still parrots after a long training run.**

The corpus is too small. A character-level model under 100 KB is mostly reciting;
aim for 1 MB+ to see generalisation.

**Q: Can I train on CPU?**

Yes, but it is slow, and bf16 is disabled on CPU (it is slower there). Start with the
`tiny` tier to validate the pipeline.

**Q: How do I know a weight file was not altered or corrupted?**

Double-click `Verify on the Signature tab`: it walks every standard model directory under `model\`,
recomputes the weight file's SHA-256 and compares it with the adjacent `<weight-file>.sha256`; every
file must print PASS. Run it after training, or before uploading weights to the model hub.
Re-generate signatures with `Compute on the Signature tab` (mandatory once the weights change).

---

## Serving the model to DSH
On the **Server** tab, first confirm in the **Environment** tab that the project Python passes the
check. The server no longer checks a Python per config and has no “all configs / multiple Python”
conflict. With "check on server start" ticked, a missing check is done automatically before launch.
Set the port (default 49128) and press Start. The page shows `http://127.0.0.1:49128/v1`, which you put
into the DSH provider settings. Every request then appears in the session list below (fed by the
`@@EV@@` lines the service prints to stdout), so you debug from the page instead of the console.
Press Stop to shut it down — exiting the tray icon also stops it.

The service is OpenAI-compatible: `/v1/models`, `/v1/chat/completions` (with `stream`) and
`/v1/embeddings` (API embedding models). Local models generate and send token by token when
`stream=true`; API models proxy the upstream SSE and embeddings. The service page distinguishes
chat / embedding from API / CLI detection results, and embedding requests write the **Vectors** log with
model, count, dimensions, latency and the complete first vector in a collapsible detail; full
high-dimensional vectors are not placed in chat bubbles. Models come from the `properties\`
configs whose `model=` points at an existing standard model directory (no more directory
scanning), and chat parameters are read from the same config. Models load only on first use.
Detected Codex CLI models also appear on the Service tab; the bridge adds
`cli:<provider>/<model>` to `/v1/models` and answers through Codex CLI. CLI returns final text
only and does not support tool calls; with `stream=true` the answer is sent once after completion.

### Ollama as an API config

Ollama is merged into the OpenAI-compatible API and no longer uses separate `ollama/` model ids:

```text
name             Ollama
Base URL         http://127.0.0.1:11434/v1
Key env var      (leave empty)
```

At startup the WebUI requests `http://127.0.0.1:11434/v1/models`, then uses Ollama's `/api/show`
to enrich type, tool and thinking metadata. Models appear as:

```text
Ollama/qwen3.5:4b (API)
Ollama/bge-m3:latest (API · embedding)
```

Embedding models only appear on the Service page, never in Chat / Agent.

### MCP / Agent (optional)

The **MCP** tab stores multiple MCP server definitions and supports two transports:

```text
STDIO: command + args + cwd
HTTP : http://127.0.0.1:<port>/mcp
```

STDIO example:

```text
java -Dfile.encoding=UTF-8 -jar <MCP-SERVER-JAR>
```

HTTP example:

```text
http://127.0.0.1:<port>/mcp
```

Definitions are stored in `.cache\mcp_servers.json`. Even before that file exists, the first start
includes a built-in `dlqq-mcp` server: STDIO transport, command `.runtime\java\bin\java.exe`, args
`-Dfile.encoding=UTF-8 -jar <project>\.runtime\dlqq_mcp_server.jar`, and working directory
`<project>\.runtime\default_workspace`; it can be viewed or edited in the MCP tab like any other
server. After saving, press **Connect and list tools** to verify the connection and inspect tool
names. The WebUI also detects saved MCP servers at
startup and stores the result in `.cache\mcp_status.json`; **Detect all** in the MCP tab re-runs it.
Configured STDIO MCP processes start with the WebUI and stay resident instead of exiting after each
conversation; a config change restarts that process, and WebUI exit closes them all.
MCP connections recover automatically: after a STDIO process exit or a failed HTTP ping, the
WebUI reconnects in the background immediately instead of waiting for the next tool call. Retries
use a 500 ms → 30 s exponential backoff but never stop permanently. A successful reconnect
immediately re-fetches the tool list; the MCP tab and Agent tool list refresh together, and a
running server's `notifications/tools/list_changed` also triggers an immediate refresh. New tools
are selected by default, and removed tools are dropped from the selection. While an Agent turn is
running, a tool-catalog change is injected before the next model step and the `tools` declaration for
that step is updated immediately; it never waits for the next user turn. Non-idempotent tool calls
that were already dispatched are never replayed automatically.

### Connect RAGFlow (optional)

The **RAG** tab connects to a local or remote RAGFlow HTTP API:

- enter the service address and port (default `9380`), plus the **environment variable name** for
  the API key generated in RAGFlow under the avatar → **User settings → API**; the default name
  is `RAGFLOW_API_KEY`;
- the API key is read only from the WebUI process environment, never written into the page or
  config file. For example set `$env:RAGFLOW_API_KEY = "ragflow-..."` and restart WebUI; a
  persistent `setx` value also requires a restart;
- press **Test connection / load knowledge bases** to list the datasets accessible to the
  account; Ctrl/Cmd-click selects multiple datasets; retrieval requests default to a 30-second
  timeout and automatically widen to 60 seconds with one retry when RAGFlow is cold or candidates
  are slow;
- enter a test question to call `/api/v1/retrieval` and inspect the matched chunks; this is only a
  connection check and does not write to chat history;
- in the retrieval panel you can also pick an API or CLI model and press **LLM retrieval**: the model
  rewrites the question into a retrieval query, then RAGFlow is called with that query and the
  matched chunks are returned. The model only rewrites the query; it does not generate an answer
  and does not write to chat history. This model choice is saved and the Agent's built-in
  `ragflow_llm_search` tool uses the same model; CLI models run through the local Codex adapter;
- LLM retrieval searches with both the original question and the rewritten query, filters by a
  minimum similarity, and then asks the model to review the chunk topics, putting the reviewed
  chunks first. The review does not discard the original recall; when the review selects no chunks,
  it falls back to the original recall by default (returning empty only in strict mode, which can be
  enabled in Workflow). If the best score is too low or nothing is relevant, it reports that no
  sufficiently relevant chunks were found. The default minimum similarity is 0.3 and can be
  changed in Workflow;
- only the address, port, environment variable name, timeout, page size, default datasets and
  retrieval model are stored in `.cache\ragflow.json`; the API key itself is not stored.

The **RAG** tab connects to a local or remote RAGFlow HTTP API and has three inner tabs:

- **Config**: address, port, API key environment variable name, timeout, page size,
  knowledge bases and retrieval tests;
- **Workflow**: simple questions use direct retrieval; complex/ambiguous questions are rewritten.
  The question is then split into multiple short queries (for example “五险一金” becomes social
  insurance, housing fund, medical insurance, etc.), each searched separately and merged/deduped.
  Retrieval is graded by similarity, retried with a lower threshold and wider candidate set up to a
  configurable attempt limit, then falls back to raw retrieval with a low-confidence marker. LLM
  review runs only after evidence passes. Minimum similarity, maximum subqueries, maximum attempts
  and thinking level are configurable;
- **Logs**: shows the detailed flow of each LLM retrieval from the Config tab or Agent
  (classification, query decomposition, rewrite, per-query hit counts, similarity filtering,
  retries, fallback, review result, duration and errors).

Connection and retrieval steps:

- enter the service address and port (default `9380`), plus the **environment variable name** for
  the API key generated in RAGFlow under the avatar → **User settings → API**; the default name
  is `RAGFLOW_API_KEY`;
- the API key is read only from the WebUI process environment, never written into the page or
  config file. For example set `$env:RAGFLOW_API_KEY = "ragflow-..."` and restart WebUI; a
  persistent `setx` value also requires a restart;
- press **Test connection / load knowledge bases** to list the datasets accessible to the
  account; Ctrl/Cmd-click selects multiple datasets; retrieval requests default to a 30-second
  timeout and automatically widen to 60 seconds with one retry when RAGFlow is cold or candidates
  are slow;
- enter a test question to call `/api/v1/retrieval` and inspect the matched chunks; this is only a
  connection check and does not write to chat history;
- in the retrieval panel you can also pick an API or CLI model and press **LLM retrieval**: the workflow
  runs classification, direct or rewritten retrieval, evidence grading, retries and optional LLM
  review; the model only rewrites/reviews and does not generate an answer or write to chat history.
  This model choice is saved and the Agent's built-in `ragflow_llm_search` tool uses the same model;
  CLI models run through the local Codex adapter;
- LLM retrieval searches with both the original question and the rewritten query, filters by a
  minimum similarity, and then asks the model to review the chunk topics, putting the reviewed
  chunks first. The review does not discard the original recall; when the review selects no chunks,
  it falls back to the original recall by default (returning empty only in strict mode, which can be
  enabled in Workflow). If the best score is too low or nothing is relevant, it reports that no
  sufficiently relevant chunks were found. The default minimum similarity is 0.3 and can be
  changed in Workflow;
- only the address, port, environment variable name, timeout, page size, default datasets,
  retrieval model and workflow are stored in `.cache\ragflow.json`; the API key itself is not
  stored.

The RAGFlow server address, API key permissions and datasets must be prepared on the RAGFlow side.
At WebUI startup the boot overlay shows per-step progress (Python, RAGFlow, MCP, API models, CLI environment and models);
the **Skip detection** button enters the UI immediately without waiting for the remaining checks.
after RAGFlow is checked, the Environment page shows the dataset names and the RAG tab's dataset
list is populated as well. Press **Test connection / load knowledge bases** on the RAG tab to
re-check manually; the Environment page's **Detect environment** button does not probe RAGFlow
again. If datasets can be listed but retrieval reports `Network is unreachable` / `Errno 101`,
RAGFlow itself cannot reach its embedding/rerank model or the external network; check the RAGFlow
model-provider settings, whether the model has been downloaded, and Docker-container connectivity
to that model, not this WebUI connection.

### Connect a QQ bot (optional)

The **QQ** tab connects the local Agent to an official QQ bot:

1. create a bot on the QQ Open Platform and set its AppID/AppSecret environment variables before
   starting WebUI, for example `QQ_BOT_APP_ID` / `QQ_BOT_APP_SECRET`; the page stores only the
   variable names, never the secret;
2. press **Start QQ** on the QQ tab. The read-only root path defaults to `.runtime/qqbot`. Click **浏览工作区目录** to open the directory picker. While the bot is idle, choose an empty destination and confirm to relocate the root and its files. Cancel to keep the current root;
3. QQ private messages and group @ messages enter the local Agent, which uses the same built-in
   tools and enabled MCP tools as the Agent tab, and the final answer is sent back through the QQ
   API;
4. The first group or private message creates a fixed workspace at `<root>/<group ID or user ID>`. The tree shows the group name or private contact nickname when available. Use the pencil to set a display name while keeping the ID directory. Group members share the group’s current session. Each private chat has its own sessions. Select a session for a read-only Agent view with message bubbles, Markdown answers and recorded tool steps, or click **设为当前会话** to use it for the next reply.

The tree displays `<path>（QQ group name or private nickname）`. Starting the bot or opening the QQ tab while it runs queues profile lookups for saved group and user IDs. Incoming messages update names immediately or queue a lookup when the event omits the name. Changes are pushed to the page. A local alias changes only the heading. Failed lookups retain the last name and appear in the QQ log. Group profiles require platform allowlisting and user profiles require a friend relationship.

Ask the bot in a group or private chat to “send me `report.pdf` from this workspace.” The built-in `qq_send_file` tool replies to that message with the attachment. You can also ask the bot to generate a file with an MCP tool and send the result. The tool accepts a path inside the current chat's workspace and supports nonempty files up to 100 MiB. Files of 5 MiB or more use chunked upload. After QQ confirms the send, the tool step shows the filename and QQ message ID.

QQ discovers tools from the configured MCP servers before each conversation turn. The QQ status shows separate built-in and MCP tool counts. Session tool steps show calls and results, and the QQ log records server connection failures.

Use **＋** on a workspace row to create and activate a session there. Like `/session new`, it inherits that workspace’s current session model. The model selector beside the session title saves your selection for the viewed session. It takes effect on that session’s next message. Switching back restores its saved model.

The QQ session header stays on one line; long model names scroll horizontally. Its model button opens the same menu as Agent with the model’s supported reasoning levels. Default uses the provider setting. New sessions inherit both settings. Switching to a model that lacks the previous level restores Default.

In a QQ group or private chat, send `/model` to list the current model and numbered choices. Send `/model 2` or a full listed name such as `/model Codex/GPT-6.2 Astra（CLI）`. Send `/model thinking` to see the current and available reasoning levels, then use a listed value such as `/model thinking high`. The selection is saved to the current session, appears in the QQ tab and applies to the next message. Mention the bot if required in the group.

Use the pencil on a session row to rename it. Non-current sessions also have a delete button. Confirm both names to delete the session and its history. An unfinished reply must finish before deletion. Other session numbers stay the same.

Send `/session` in QQ to list the chat’s numbered sessions and current selection. Use `/session new [name]` to create and activate a session, or `/session 2` or `/session use 2` to switch to session number 2. Group commands follow the group mention setting. The selection survives restarts. When an existing chat contacts the upgraded bot, its original session ID becomes session 1.

QQ uses a standard-library Python WebSocket implementation and requires access to
`bots.qq.com` and `api.sgroup.qq.com`; Node/MCP is not involved. Group messages are processed only
when the bot is mentioned by default; mentioning another group member does not trigger a reply.
This can be changed on the QQ tab. The protocol client was
written with reference to Tencent's public `@tencent-connect/qqbot-nodejs` source, but the official
Node.js SDK is neither used at runtime nor distributed; see Credits and
`licenses\QQBOT-NODEJS-MIT.txt` for the MIT license.

The **Agent** tab lists detected Codex CLI and API models whose tool capability is not explicitly unsupported, plus
saved MCP servers. Model and thinking level are combined into one composer button. The tool button
shows `工具 · 146` (the total number of selected tools, including built-in and MCP tools). Opening it
shows a **full-screen tool list**: built-in RAGFlow tools (`ragflow_list_datasets` lists knowledge
bases, `ragflow_search` searches chunks, and `ragflow_llm_search` uses the API/CLI model selected on
the RAG tab to rewrite the question before searching) at the top, then the MCP server switches and
per-server MCP tools below. The built-in tools do not use MCP and appear when the WebUI process can
read `RAGFLOW_API_KEY` (or the environment variable configured on the RAG tab); they are
independent of the `MCP on/off` switch, selected by default, and can be unchecked individually. Opening the Agent tab for the first time creates a draft session and syncs the current
MCP configuration, so the button already shows the correct switch and tool count without opening
the MCP popover. The MCP popover lets you:

- use a master switch to disable/restore all MCP at once;
- enable or disable each server **individually** (for example enable A and disable B);
- choose which server's tools to edit via the “tool source” selector;
- search tools by name or description, select all/clear the current filter, and check individual
  tools.

Each server stores its own enabled state and tool selection; the session JSON keeps
`mcp_servers`, `mcp_tools`, and the master switch `mcp_enabled`. Toggling a server or tool saves
immediately only for a session that has already sent a user message; an empty draft whose only
change is MCP/model settings is not persisted and does not appear in the session list. When the
master switch or a specific server is off, that server's `tools` are not
sent to the model, while MCP processes stay resident and other sessions are unaffected. If two
enabled servers expose the same tool name, the backend keeps the first enabled server to avoid
ambiguous calls. A new session enables every configured MCP server and selects all tools after each
server's first tool load. Old sessions that only have the single `server` / `tools` fields are
migrated to one enabled server automatically. A new session is not saved as an empty shell; the first actual
user message creates and persists it, and it then survives a reload, workspace switch, or restart.
Refreshing while only MCP settings have changed discards that unsaved draft instead of creating an
empty session.
Model-facing MCP names are always `mcp__<serverName>__<rawName>` (normalized to the DeepSeek
function-name rule with a stable hash when too long); `tools/call` still uses the raw server name.
The WebUI currently uses Chat Completions, which has no DeepSeek Messages
`defer_loading` / `tool_addition` protocol. To reduce prompt-cache invalidation when MCP tools
change, the session stores a tool-declaration snapshot: MCP reconnects, tool reordering, or a
temporarily unavailable server reuse the exact same `tools` array while the user's selection and
the tool definitions are unchanged. New tools are appended to the old declaration prefix when
possible; removal or a same-name schema change rebuilds the declarations, and that one cache loss
is unavoidable. The first turn has no historical catalog baseline, so it only stores the snapshot
and does not inject a tool change. While a turn is running, a detected catalog change appends the
added/removed/current-tools context immediately and updates that step's declarations instead of
deferring the update to the next turn.

The Agent sidebar's **Import** button imports a **DSH v4 session ZIP** exported by the current
DeepSeek Harness (validated against its latest format; older or other formats are rejected). The
importer preserves the original user messages/images, AI text, reasoning, tool calls/results, and
context injections:
message and image counts follow the original events one-for-one with no merging or deduplication,
and turns without a final answer are imported as stopped/incomplete. Images are copied to
`.cache/dsh_imports/` and referenced through `/session-media/...`, so they are requested only when
the corresponding history page is rendered. The original workspace is read from the session header
`cwd` and recorded. The WebUI Import button targets the workspace currently selected in the
sidebar and shows the original path in the result; an API call without `workspace_id` matches
`cwd` against registered workspaces and falls back to the default workspace.
The import builds both a display history (raw append events) and a model history (folded DSH
surface append/replace events), so the model context keeps the original effective length; images
are converted to DataURLs only when a request is sent.
For each message:

```text
user message → model tool_calls → MCP tools/call → tool result → model continues
```

Each tool call sends the current Agent workspace's **absolute path** as
`params._meta["dsh/workspace"]`; the session and agent ids are sent as
`dsh/sessionId` and `dsh/agentId`. An MCP server can initialize and isolate the session workspace
from that path on its first request.

Execution is shown as a flat Agent timeline rather than nested bubbles: the turn header shows
status and elapsed time, and the current step status (for example "calling …" or "… done,
continuing…") sits immediately after "Running · N s". A collapsed turn keeps only user messages
(including steering), answers, and fatal errors that end the turn (for example a model request
timeout or max-token truncation). System prompt, tool definitions, tool changes, context injection,
reasoning, tool calls and compaction summaries are all hidden while the turn is
collapsed and remain collapsible when it is expanded. Every answer, reasoning row and tool call
carries a local-system `YYYY-MM-DD HH:mm:ss.SSS` timestamp. Clicking the
header expands the history, and each arguments/result block expands on its own. When the turn is
finished, stopped, or failed, the step status is cleared and no separate "done" text remains in
the composer. Only a session interrupted by a process/OS shutdown shows a **Continue** button;
a normally completed turn does not show it, and no text heuristic auto-resumes it. Context injection, reasoning, tool calls/results, and answer segments are persisted
in the session's UI timeline, so they remain available after a refresh or when reopening the
session; these fields are display-only, are not written into `model_history`, and never change the
context sent to the model. Reasoning / tool call / answer rows
follow in the model's actual output order. As soon as the tool name is known, the row shows
"preparing / calling"; it changes to "done" or "failed" after execution. Known tools show a Chinese
short label in the timeline, and unknown tools fall back to the raw name; this is display-only and
does not change model-facing tool names or routing. Arguments and results
are sent back to the model in full, with no hard truncation.
Tool results from `dlqq-mcp-server` are rendered by type: file reads as line-numbered code,
directory listings as trees, text searches as file/line/context cards, text edits as add/delete
diffs, JSON and key-value returns as structured content, and command/build output as monospace
text; each tool card still exposes the original raw return. Only tools selected for this request
are executed; if the model calls an unselected or unknown tool, the result is "tool does not
exist" and MCP is not called. With a thinking level selected, reasoning and tool calls are
interleaved above the answer in their actual order; a collapsed thinking row shows the last
non-empty line of its content after "Reasoning", and expanding it hides that preview and shows the full
reasoning. The first thinking option, `Default`, sends no thinking parameter; only `off` explicitly
disables thinking. DeepSeek thinks by default, so selecting
"off" explicitly sends `thinking: {"type": "disabled"}`; the remaining levels send
`thinking: enabled` plus the matching `reasoning_effort` instead of merely omitting the parameter.
**Context-injection** rows appear on the first request or when this turn actually appends context:
the full `system` prompt and `tools` definitions are shown on the first request, together with the
`AGENTS.md` / `CLAUDE.md` baseline, runtime-context snapshot, clock snapshot and tool-catalog
additions/removals. Later rows appear only when instructions, workspace facts, the clock or the tool
catalog change; unchanged requests do not repeat them. The system prompt and tool definitions use
content hashes and appear only on the first request or when their content changes. All injection
cards, including system prompt and tool definitions, start collapsed; expanding a card shows the
appended content, tagged “first injection / updated / new snapshot”. Manual and automatic
compaction both render a collapsible “Context compacted” card with the full summary (Markdown),
collapsed by default; when no summary is available it states that trimming completed instead.
Sending a steering message immediately renders a right-aligned steering bubble; the backend marks it
as injected when the step boundary claims it.
External `http(s)` links in model output open in a new tab; relative paths, `file://` URLs or
addresses the WebUI cannot serve only show a “cannot open link” notice instead of navigating the
current page to a 404. The page remembers the active tab and session; opening the Agent tab or
refreshing/reopening the browser restores the latest non-empty Agent conversation first instead of
starting a new empty chat. Refreshing or closing the
browser does not stop a running Agent turn: the backend keeps executing and persists the result, so
reopening the page shows it. Only the Stop button explicitly cancels a running turn.
Embedding models and local character-level models are not listed in Agent; local character-level
models do not support the thinking level. The bridge continues to forward client-provided `tools`
to the model as before; it does not execute MCP tools inside the bridge.

For large files, select only the relevant file tools (for example `dlqq_create_file` /
`dlqq_append_file` / `dlqq_overwrite_file`) and do not ask the model to emit the whole file in one
go. A very large tool list consumes context and makes the model more likely to invent a tool name
or produce a truncated `tool_call`.

### Workspaces, sessions, and the composer

Chat and Agent use a left navigation pane with conversation content on the right:

- **Chat** has only a session list and no workspace concept;
- **Agent** is a "workspace → session" tree: each workspace lists its own sessions, and one
  workspace can contain multiple saved sessions;
- session rows support rename, delete, and **move to another workspace**; titles auto-generated for
  new sessions are capped at 10 characters, while existing long titles are not truncated by
  automatic saves. The delete confirmation shows the full workspace and session names wrapped over
  multiple lines and requires the complete names; after moving, the next MCP tool call automatically
  uses the new workspace path;
- the left sidebar can be collapsed and resized by dragging its right edge; width and collapsed
  state are stored in browser local storage; on narrow windows it collapses by default so the
  message area gets the width, and Markdown tables/code blocks scroll horizontally;
- a new Agent session uses its owning workspace; when none is specified it uses the default
  workspace at `<project root>\.runtime\default_workspace`.

Each turn auto-saves to `.cache/session-<id>.json`, and a session stores its `workspace_id`.
Agent workspaces live in `.cache/workspaces.json`. Hovering a workspace row lets you rename it,
delete it, or create a session directly in it. When adding a workspace you can type an absolute
path or press **Browse…** to open the native directory picker.

Deleting a session opens an irreversible confirmation dialog. It requires the exact workspace
name and session name before the **Permanently delete** button becomes available; the backend
validates the same two names again.

Workspace rows can be renamed or deleted. The default workspace cannot be renamed or deleted;
deleting any other workspace requires typing its exact name and path in a custom dialog, and its
sessions are moved into the default workspace.

Chat and Agent sessions can run concurrently: switching sessions does not abort an in-flight
stream, background turns continue receiving tokens and save their own history, usage and model
state, and running rows show a blinking dot in the session list. A single session allows only one
generation at a time; Stop affects only the current session and leaves other runs untouched.

Opening a session scrolls to the latest message and loads only the most recent 5 **user turns**
(not 20 messages). Older pages load only after the user scrolls upward near the top; opening a
session or programmatic scrolling never auto-fills the rest of the history. If one page is still
shorter than the viewport, a **Load earlier messages** button stays at the top. Older pages can also
load while the session is running: only older rows are prepended, while the live turn and scroll
position stay intact. The right edge has
a DSH-style centered, compact turn rail with fixed spacing, internal scrolling, active-turn
highlighting, and click-to-jump (loading older pages first when needed). User messages record their
full local send time and persist it in the session JSON.

Every Agent MCP tool call uses the **session's owning workspace** absolute path as
`params._meta["dsh/workspace"]`, not the temporary page selection, so switching workspaces cannot
send the wrong cwd. An Agent session also stores the full model message log (including
`tool_calls`, tool results, and the previous assistant answer); the next request starts from that
log and appends the new user message, so prompt cache reuse is not broken by dropping tool
messages. The first request injects the workspace-instruction baseline (`AGENTS.md` /
`CLAUDE.md` from the workspace root, bounded in size) and a runtime-context snapshot (absolute
workspace path, process CWD, time zone). Later requests **compare before appending**, following
DSH: changed instruction files append a user message that supersedes the earlier instructions, changed runtime facts append a
new `<system-reminder>` snapshot that supersedes the earlier one, and unchanged content is not
injected again. After a tool reads or edits a file, nested `AGENTS.md` / `CLAUDE.md` files between
the workspace root and that file are rediscovered and only changes append an update. The clock is
checked per step and appends at most one snapshot every 10 minutes (including tool-continuation
steps). All dynamic context is appended to the end of the history; older snapshots remain in place
and the new snapshot declares that it supersedes them, without deleting or rewriting the existing
prompt prefix (this is essential for prompt-cache hits). Tool schemas are sorted by name for the
initial declaration and new tools are appended to the tail where possible, and
OpenAI-compatible tool rounds append only assistant/tool messages instead of an extra user message
that repeats all tool results; that compatibility hint is kept only for local Ollama/Qwen.
The system prompt describes only the identity of a model running on “Donglou Qiaoque AI Agent”
and generic tool-use constraints; it contains no tool catalog or tool definitions, so adding or
removing tools never changes the system prompt. Session rows support rename, delete, and moving to
another workspace. Restoring a session restores its history, model, MCP server, selected tools,
and thinking level; interrupted model/tool turns are not replayed automatically.

The **＋** menu at the left of the composer groups images, text files, and commands:

- **Images**: only shown as selectable when the model declares `input_modalities` containing
  `image`; up to four images of 6 MB each. You can also paste clipboard images (for example OS
  screenshots) directly into the Chat / Agent input. Paste and file selection share the same
  validation and preview flow. Images are sent as OpenAI-compatible `image_url` content blocks;
  local character-level models reject images. Image thumbnails in chat messages and pending image
  previews in the composer can both be clicked to open a larger preview; close it via the
  backdrop, the top-right button, or Esc. Old images are represented by placeholders or summaries
  during context compaction and are not charged again as base64 text.
- **Text files**: only `.txt` / `.md`, at most 1 MB each. Browsers do not expose the original
  absolute path of an ordinary file, so the server first writes the selected file to
  `.cache\attachments\<session id>\<uuid>.<ext>` and the composer appends that cache file's
  absolute path to the end of the user message as an `[attachment] ...` line. Attachment chips are
  cleared when the message is sent. Attachment folders are removed with their session, and folders
  older than 7 days are cleaned up on later uploads.
- **Commands**: Agent can run “Compact context” (same as `/compact`); both Chat and Agent can
  export the current session as Markdown; the model/thinking menu can also be reopened here.

> An attachment path is only a string: an Agent with file tools may be able to read it, but a Chat
> API has no file tools and only sees the path. If `.cache` is outside the Agent workspace, MCP file
> tools may refuse access as well.

### Connect an OpenAI-compatible API (optional)

The **API** tab stores multiple OpenAI-compatible service definitions:

```text
name
Base URL (for example https://api.openai.com/v1)
API Key environment variable name
```

Model names are no longer entered manually; capabilities are detected from `/models` first.
Unknown context, output, and tool support are shown as **unknown**, not as fixed values. Click a
model row on the API tab to override its context, maximum output, tool capability, input types,
and reasoning levels; overrides are stored in `.cache/openai_model_overrides.json` and are not
overwritten by later detection. `GET /models` does not consume completion tokens, but it is still
an HTTP request and may count toward rate limits.

Under **API → Model settings**, the output field name defaults to `max_tokens`. Select
`max_completion_tokens` if the provider requests it, or choose **Custom…** and enter its top-level
field name. Enter the token count under **Maximum output**. Reasoning levels also offer **Custom…**.
For example, name a level “Deep thinking” and enter `high` as its API value. After saving, choosing
“Deep thinking” in Chat, Agent, or a QQ session sends `"reasoning_effort": "high"`.

Definitions live in `.cache\openai_apis.json`; detection results live in
`.cache\openai_status.json`. **Only the environment variable name is stored, not the Key.** Set the
actual Key in the process environment before starting the WebUI, for example. Local services such
as Ollama may leave the env-var name empty, in which case no `Authorization` header is sent.
External API calls follow the system proxy (Windows Internet settings or `HTTP_PROXY` /
`HTTPS_PROXY`); loopback addresses still connect directly. If `api.openai.com` needs a proxy,
make sure the WebUI process inherits that proxy configuration.

```bat
set OPENAI_API_KEY=sk-...
start.exe
```

Configured services appear in Chat as `DeepSeek/deepseek-flash (API)`; models whose tool capability
is supported or unknown appear in Agent, while explicitly unsupported models do not. The Service
page lists every API model (chat / embedding) and detected CLI models, and the bridge proxies
`/v1/chat/completions` and `/v1/embeddings`; CLI models answer through local Codex, and embedding
requests are written to the Service page's Vectors log.
**Detect models** in the API tab only re-requests the selected API's `/models`; startup still
detects every saved API. The model list shows type, tool support, input types, reasoning levels,
and the context limit. Ollama chat requests use a 600-second timeout while other providers use
300 seconds. Context is read from `/models` fields such as `context_length`, `context_window`,
`max_model_len` and `top_provider.context_length`; when unavailable the UI shows
`unknown (provider default)` while a conservative internal budget is used. Request history is
compacted against the context after reserving output space using the DSH-style 80% threshold and
16% recent-retention budget: old history is replaced by a checkpoint summary, the summary request
reuses the original system prompt, tools, and old-message prefix and appends the compaction
instruction at the end so the provider's prompt cache can still help. Oversized tool results are
pruned first with the DSH 8192-character threshold and head/middle/tail policy (4096 head + 1024
tail); if summarization fails the code falls back to deterministic trimming while keeping
`tool_calls` / `tool_result` paired. A context-overflow error forces one compact-and-retry.
Chinese/non-ASCII text is estimated conservatively at about one token per character; after a
provider response, the reported `prompt_tokens` value smoothly calibrates a `token_scale` used by
the next pressure estimate (modeled on DSH's token-meter usage baseline). Each request also caps
`max_tokens` to `context window − current input − safety margin` as a final guard. A generated
compaction summary is shown as a DSH-style **Context compaction** marker: collapsed it shows the
compacted item count and estimated tokens, and expanding it renders the summary as Markdown; manual
`/compact` shows the same marker. Tool-result pruning and history trimming use distinct titles; a
tool-result-only prune does not generate a summary and does not clear or re-inject context snapshots.
While Agent is running, Enter queues a message and Ctrl+Enter steers it into the current turn at
the nearest step boundary; once the composer has content, **Queue** and **Steer** buttons appear
next to the stop button (the primary button still stops generation). Queued messages are sent
automatically after the turn completes and are listed above the composer with edit/remove/steer
actions. Each steering message has a stable request ID; pending bubbles and SSE `steer` events
reconcile by ID and never split the answer being streamed. If the turn is stopped before claim,
unclaimed steering is kept as queued messages.
Turns interrupted by Stop, a stream error, or context overflow persist completed user messages and
tool calls/results into `model_history`; missing tool results receive DSH-style
`TOOL_NOT_STARTED` / `TOOL_OUTCOME_UNKNOWN` results, so the next turn keeps the interrupted
segment. UI turns with tool/thinking steps but no final answer are also saved and reappear after
reopening the session. Refreshing or closing the browser tab does not stop a background Agent turn;
only Stop cancels it, and reopening the page restores the background-running state and refreshes the
final result.
At every model/tool step boundary the current `messages` are atomically written to
`.cache/agent_runtime/<session>.json`; normal completion removes the checkpoint, while a hard crash
lets the next request recover from it (modeled on DSH's durable checkpoint policy). Session and
workspace JSON files are also written atomically through a temp file plus `os.replace`. After a
process/OS shutdown, reopening the session shows an “interrupted” notice and a **Continue** button;
context saved at step boundaries is retained, and accepted-but-unclaimed steering is restored from
a sidecar before new messages are processed. Switching the Agent model appends a DSH-style
`[model changed: ...]` notice after the current user message and shows it as a model-switch context
card; changing only the thinking level does not. The old model's context occupancy, current-turn
cache, and current-turn token values are not reused: current-turn stats are cleared and the context
window is re-estimated for the new model. Session token totals are kept, but cache hit rate shows
“—” when it spans models. Manual compaction shows a “compacting” card first and updates the same
card with the summary/pruning result; manual compaction is available only while idle, while
automatic compaction still runs at step boundaries. Summary compaction re-injects the workspace,
current time, and every `AGENTS.md` / `CLAUDE.md` under the working directory; tool-result-only
pruning does not.
Agent's composer accepts `/compact`, and the same manual compaction is available from
**＋ → Compact context**. Note that Agent's "max_tokens output limit" error is the per-response
output cap, not the context window. There is no “New chat” button in the composer anymore; sessions
are created from the left sidebar or from the **＋** on the collapsed side rail. A fullscreen button
in the composer toolbar reuses the same textarea, exits with Esc, and closes
automatically when switching sessions/tabs, creating a session, or sending. Text drafts are stored
per session, so switching restores each session's text, caret, and scroll position; image/file
upload counters are per session too, so async completions never leak into another session. Below the composer
is a status bar: a ring and percentage for estimated context occupancy (character-based
approximation; images use a fixed visual-token estimate), the cache hit rates for the current turn
and the session side by side, and current-turn /
session input-output tokens. All three items stay visible and show "—" when unavailable, so a
config refresh or model switch cannot remove them; click any item for details and the output cap is
no longer always shown.
Chat and Agent answers are parsed as Markdown while streaming with about 100ms throttling; math is
shown as literal `$...$` during generation and fully rendered by KaTeX when the turn finishes.
After an API model finishes a turn, the UI shows both the current turn and the accumulated session
token usage: input (cached-hit / uncached), output, and cache hit rate. The rate is
`cache read / (uncached input + cache read + cache write)` and normalizes DeepSeek's
`prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`, OpenAI's
`prompt_tokens_details.cached_tokens`, and similar fields. Agent tool steps are aggregated by token
weight; missing cache fields show “—” rather than 0%. Session totals are persisted in the session
JSON and survive reopening the session. Opening an existing session restores the last saved context
ring, cache hit rate, and turn/session token display directly instead of estimating different values
from the current history; old sessions without a saved context snapshot fall back to the last real
`prompt_tokens`. Ollama's OpenAI-compatible responses do not expose cache-hit fields, so cache hit
shows “—” rather than a fabricated 0%; local character-level models have no token/cache metrics.

---

This project is released under the **MIT** license. See [LICENSE](LICENSE).

