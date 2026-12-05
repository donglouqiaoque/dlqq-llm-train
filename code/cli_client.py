# -*- coding: utf-8 -*-
r"""本地 CLI 文本推理。WebUI 按固定适配器名调用，不接收浏览器传入的命令。"""
import codecs
from concurrent.futures import ThreadPoolExecutor, wait
import errno
import json
import os
from pathlib import Path
import shutil
import re
import signal
import subprocess
import tempfile
import threading
import time
import uuid

import cli_logs


def _read_output(pipe, log, capture):
    # read1 不等待换行；增量解码保留跨块 UTF-8、回车、退格和 ANSI 序列。
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    parts = []
    tail = ""
    while raw := pipe.read1(16384):
        text = decoder.decode(raw)
        log.write(text)
        if capture:
            parts.append(text)
        else:
            tail = (tail + text)[-600:]
    final = decoder.decode(b"", final=True)
    log.write(final)
    return "".join(parts) + final if capture else (tail + final)[-600:]


def _write_prompt(pipe, prompt):
    try:
        with pipe:
            pipe.write(prompt)
    except OSError as exc:
        # Windows 在子进程提前关闭 stdin 时也可能报告 EINVAL。
        if not isinstance(exc, BrokenPipeError) and not (os.name == "nt" and exc.errno == errno.EINVAL):
            raise


def _run_logged(args, log, *, timeout, cwd=None, prompt=None, poll=None, catalog=False):
    # 生成命令的两个输出流接到同一管道，保留写入顺序。目录命令单独解析 stdout JSON。
    with subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE if prompt is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE if catalog else subprocess.STDOUT,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                          start_new_session=os.name != "nt") as proc, ThreadPoolExecutor(max_workers=2) as io:
        output = io.submit(_read_output, proc.stdout, log, catalog)
        other = None
        if catalog:
            other = io.submit(_read_output, proc.stderr, log, False)
        elif prompt is not None:
            other = io.submit(_write_prompt, proc.stdin, prompt)
        streams = [output, other] if other is not None else [output]
        deadline = time.monotonic() + timeout
        finished = False
        try:
            while not finished:
                interval = min(1, max(0, deadline - time.monotonic()))
                try:
                    proc.wait(timeout=interval)
                except subprocess.TimeoutExpired:
                    pass
                else:
                    # Unix 启动器可能先退出，子进程仍占用输出管道；继续检查取消和超时。
                    _, pending = wait(streams, timeout=min(interval, max(0, deadline - time.monotonic())))
                    finished = not pending
                if not finished:
                    if poll and poll():
                        log.outcome = "已取消"
                        return None
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(args, timeout)
        finally:
            if not finished:
                if os.name == "nt":
                    if proc.poll() is None:
                        proc.kill()
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.wait()
        if other is not None:
            other.result()
        return proc.returncode, output.result()


def _codex_path():
    if os.name != "nt":
        return shutil.which("codex")
    # npm 的 cmd 包装器会额外启动子进程，直接找原生程序以便停止生成。
    wrapper = shutil.which("codex.cmd")
    if wrapper:
        package = Path(wrapper).parent / "node_modules/@openai/codex"
        for folder in (package / "node_modules/@openai", package):
            for pattern in ("codex-win32-*/vendor/*/bin/codex.exe",
                            "codex-win32-*/vendor/*/codex/codex.exe",
                            "vendor/*/codex/codex.exe"):
                executable = next(folder.glob(pattern), None)
                if executable:
                    return str(executable)
    return shutil.which("codex.exe")


def _codex_reply(executable, model, messages, tools, poll, effort, log):
    request = {"messages": messages}
    instructions = "Answer the latest user message using the supplied conversation history."
    with tempfile.TemporaryDirectory(prefix="dlqq-cli-") as folder:
        answer = Path(folder) / "answer.txt"
        # 内置 openai 提供方不能覆盖传输设置。单独声明 HTTP/SSE 提供方，
        # 由 Codex 根据登录方式选择默认端点，避免每个临时进程先重试 WebSocket。
        args = [executable, "exec", "--ephemeral", "--skip-git-repo-check",
                "--ignore-user-config", "--sandbox", "read-only", "--json",
                "-c", 'model_provider="webui_https"',
                "-c", 'model_providers.webui_https={name="OpenAI", wire_api="responses", '
                      'requires_openai_auth=true, supports_websockets=false, '
                      'env_http_headers={OpenAI-Organization="OPENAI_ORGANIZATION", OpenAI-Project="OPENAI_PROJECT"}}',
                "-c", 'web_search="disabled"', "-o", str(answer)]
        if model:
            args.extend(["--model", model])
            # 具名模型来自启动检测的内置目录，复用完整元数据以跳过远程目录刷新。
            bundled = _codex_bundled_catalog
            if bundled and bundled[0] == executable:
                catalog_path = Path(folder) / "models.json"
                catalog_path.write_text(bundled[1], encoding="utf-8")
                args.extend(["-c", "model_catalog_json=" + json.dumps(str(catalog_path), ensure_ascii=False)])
        if effort:
            args.extend(["-c", "model_reasoning_effort=" + json.dumps(effort)])
        for feature in ("shell_tool", "unified_exec", "apps", "plugins", "hooks",
                        "computer_use", "browser_use", "multi_agent", "view_image",
                        "image_generation"):
            args.extend(["--disable", feature])
        if tools:
            request["tools"] = tools
            instructions += (" Use only the listed host tools. To request a call, return its"
                             " name and JSON-encoded object arguments. Otherwise return the"
                             " answer in content with an empty calls array.")
            call_schema = {"type": "object", "additionalProperties": False,
                           "properties": {"name": {"type": "string"},
                                          "arguments": {"type": "string"}},
                           "required": ["name", "arguments"]}
            schema = {"type": "object", "additionalProperties": False,
                      "properties": {"content": {"type": "string"},
                                     "calls": {"type": "array", "items": call_schema}},
                      "required": ["content", "calls"]}
            schema_path = Path(folder) / "response.json"
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            args.extend(["--output-schema", str(schema_path)])
        prompt = (instructions + "\n" + json.dumps(request, ensure_ascii=False)).encode("utf-8")
        try:
            result = _run_logged(args + ["-"], log, cwd=folder, prompt=prompt, poll=poll, timeout=600)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Codex CLI 响应超时") from exc
        if result is None:
            return {}
        code, detail = result
        if code:
            raise RuntimeError(f"Codex CLI 退出码 {code}：{detail.strip()}")
        if not answer.is_file() or not (text := answer.read_text(encoding="utf-8").strip()):
            raise ValueError("Codex CLI 未返回回答")
        if not tools:
            return {"content": text}
        result = json.loads(text)
        calls = []
        for index, call in enumerate(result["calls"]):
            if not isinstance(json.loads(call["arguments"]), dict):
                raise ValueError("Codex CLI 工具参数必须是 JSON 对象")
            calls.append({"index": index, "id": uuid.uuid4().hex, "type": "function",
                          "function": {"name": call["name"], "arguments": call["arguments"]}})
        return {"content": result["content"], "tool_calls": calls}


def _codex_login_status(executable):
    try:
        with cli_logs.call("Codex · login status") as log:
            # 原始登录输出可能包含账户或密钥，只保留登录结果。
            result = subprocess.run([executable, "login", "status"], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            status = ("已登录" if result.returncode == 0 else
                      "未确认登录，请在同一账户的终端运行 codex login status")
            log.write(status + "\r\n")
            log.outcome = f"退出码 {result.returncode}"
            return status
    except (OSError, subprocess.TimeoutExpired):
        return "登录状态检测失败"


def _codex_models(executable):
    global _codex_bundled_catalog
    # 使用当前安装版本自带的目录，环境检测不发起模型请求。
    with cli_logs.call("Codex · debug models --bundled") as log:
        code, output = _run_logged([executable, "debug", "models", "--bundled"], log,
                                   timeout=8, catalog=True)
        if code:
            raise ValueError(f"无法读取模型目录（退出码 {code}），请确认 Codex 支持 debug models --bundled")
        rows = json.loads(output)["models"]
    out = []
    for row in rows:
        slug = row.get("slug") or ""
        if row.get("visibility") != "list" or not re.fullmatch(r"[\w.-]+", slug):
            continue
        title = row.get("display_name") or slug
        title = re.sub(r"^(GPT-[0-9.]+)-", r"\1 ", title, flags=re.I)
        efforts = [v["effort"] for v in row.get("supported_reasoning_levels") or []
                   if re.fullmatch(r"[a-z]+", v.get("effort") or "")]
        out.append({"model": slug, "title": title, "context": row.get("context_window"),
                    "thinking": {"supported": bool(efforts), "values": efforts}})
    _codex_bundled_catalog = (executable, output)
    return out


ADAPTERS = {"cli:codex": ("Codex", _codex_path, _codex_reply, _codex_login_status,
                          _codex_models)}
_catalog = None
_codex_bundled_catalog = None
_catalog_lock = threading.Lock()


def status(refresh=False):
    global _catalog
    with _catalog_lock:
        if _catalog is not None and not refresh:
            return _catalog
        out = []
        for name, (label, locate, _, check, discover) in ADAPTERS.items():
            executable = locate()
            item = {"name": name, "label": label, "available": bool(executable), "models": []}
            if executable:
                item["login"] = check(executable)
                try:
                    for model in discover(executable):
                        item["models"].append(dict(model, name=name + "/" + model["model"],
                            label=f"{label}/{model['title']}（CLI）", backend="cli",
                            output_default=True, context_default=not model.get("context"),
                            input_modalities=["text"], tool_use="native", capabilities=["chat", "tools"]))
                except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
                    item["error"] = str(exc)
            else:
                with cli_logs.call(f"{label} · 环境检测") as log:
                    log.write("未找到可执行文件，请检查安装和 PATH\r\n")
                    log.outcome = "未安装或不在 PATH"
            out.append(item)
        _catalog = out
        return out


def models():
    return [model for item in status() for model in item["models"]]


def model_info(name):
    adapter, _, slug = name.partition("/")
    if adapter not in ADAPTERS:
        raise ValueError("未知 CLI 工具")
    if name == adapter:
        # 旧会话只有提供方标识，继续使用当时的 CLI 默认模型。
        return {"label": ADAPTERS[adapter][0], "model": "", "thinking": {}}
    for item in models():
        if item["name"] == name:
            return item
    raise ValueError(f"CLI 模型 {slug} 不在当前目录中，请重新检测或选择模型")


def reply(name, messages, tools, poll, thinking=None, source="对话"):
    info = model_info(name)
    label, locate, generate, _, _ = ADAPTERS[name.partition("/")[0]]
    with cli_logs.call(f"{source} · {label} exec · {info['model'] or '默认模型'}") as log:
        executable = locate()
        if not executable:
            raise ValueError(f"未找到 {label}，请在 CLI 页重新检测")
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, list) and any(not isinstance(part, dict) or
                                                 part.get("type") != "text" for part in content):
                raise ValueError(f"{label} 当前只支持文本会话")
        try:
            effort = thinking if thinking in (info["thinking"].get("values") or []) else None
            return generate(executable, info["model"], messages, tools, poll, effort, log)
        except (BrokenPipeError, ConnectionResetError):
            raise
        except OSError as exc:
            # HTTP 处理器把 OSError 视为浏览器断线；CLI 启动失败应显示给用户。
            raise RuntimeError(f"{label} 运行失败：{exc}") from exc
