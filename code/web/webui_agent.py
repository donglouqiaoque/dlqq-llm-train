# -*- coding: utf-8 -*-
r"""WebUI 的模型配置、上下文估算、usage 与压缩辅助。"""
import base64
import datetime
import hashlib
import json
import os
import re
import threading
import time
import traceback
import uuid
from urllib.parse import urlsplit

import common
import cli_client
import ollama_client as ollama
import openai_client

from webui_state import *  # noqa: F401,F403
from webui_sessions import *  # noqa: F401,F403

def agent_models():
    out = []
    for api in load_openai_apis():
        for model in openai_models_for(api):
            if model.get("kind") == "embedding":
                continue
            if model.get("tool_use") == "none":
                continue
            out.append({"name": openai_model_name(api, model["name"]),
                        "model": model["name"], "label": f"{api['name']}/{model['name']}",
                        "backend": "openai", "api_id": api["id"],
                        "capabilities": ["chat"] +
                            (["tools"] if model.get("tool_use") == "native" else []),
                        "tool_use": model.get("tool_use") or "unknown",
                        "input_modalities": model.get("input_modalities") or ["text"],
                        "context": model.get("context") or 1000000,
                        "context_default": bool(model.get("context_default", True)),
                        "context_source": model.get("context_source") or "unknown",
                        "output": model.get("output") or 256000,
                        "output_default": bool(model.get("output_default", True)),
                        "output_source": model.get("output_source") or "unknown",
                        "reasoning_efforts": model.get("reasoning_efforts"),
                        "thinking": model.get("thinking") or
                                    {"supported": None, "values": None,
                                     "default": "off", "mode": "unknown"}})
    return out + cli_client.models()
def list_configs():
    out = []
    d = os.path.join(ROOT, "properties")
    if not os.path.isdir(d):
        return out
    for name in sorted(os.listdir(d)):
        if not name.endswith(".properties"):
            continue
        p = os.path.join(d, name)
        props = common.load_properties(p)
        desc = ""
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if s.startswith("#") and len(s) > 2:
                        desc = s.lstrip("# ").strip()
                        break
        except OSError:
            pass
        out.append({"name": name, "desc": desc, "props": props,
                    "mtime": os.path.getmtime(p)})
    return out


def list_models():
    out = []
    weights = ("model.safetensors", "pytorch_model.bin")
    for dirpath, dirs, files in os.walk(os.path.join(ROOT, "model")):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        if os.path.basename(dirpath).startswith("checkpoint-"):
            continue
        if not os.path.isfile(os.path.join(dirpath, "config.json")):
            continue
        if not any(os.path.isfile(os.path.join(dirpath, w)) for w in weights):
            continue
        total = 0
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, fn))
            except OSError:
                pass
        weight = next((os.path.join(dirpath, w) for w in weights
                       if os.path.isfile(os.path.join(dirpath, w))), "")
        sig = weight + ".sha256"
        out.append({
            "id": os.path.basename(dirpath),
            "path": os.path.relpath(dirpath, ROOT).replace("\\", "/"),
            "size_mb": round(total / 1e6, 1),
            "mtime": time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(dirpath))),
            "signed": os.path.isfile(sig),
        })
    return sorted(out, key=lambda m: m["path"])


def load_openai_apis():
    return openai_client.load_apis(OPENAI_CONFIG_FILE)


def save_openai_apis(apis):
    with MCP_LOCK:
        ensure_cache_dir()
    return openai_client.save_apis(OPENAI_CONFIG_FILE, apis)


def load_openai_status():
    try:
        with open(OPENAI_STATUS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_openai_status(status):
    try:
        ensure_cache_dir()
        with MCP_LOCK:
            with open(OPENAI_STATUS_FILE, "w", encoding="utf-8") as f:
                json.dump(status, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def load_model_overrides():
    return openai_client.load_model_overrides(OPENAI_MODEL_OVERRIDES_FILE)


def save_model_override(api_id, model_name, override):
    ensure_cache_dir()
    with MCP_LOCK:
        data = load_model_overrides()
        models = data.get(api_id)
        if not isinstance(models, dict):
            models = {}
        if override:
            models[model_name] = override
            data[api_id] = models
        else:
            models.pop(model_name, None)
        if not models:
            data.pop(api_id, None)
        if not _write_json_atomic(OPENAI_MODEL_OVERRIDES_FILE, data):
            raise OSError("无法保存模型设置")
        return models


def _override_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        n = int(value)
        return n if n > 0 else None
    text = str(value or "").strip().lower().replace(",", "")
    mult = 1
    if text.endswith("k"):
        mult, text = 1000, text[:-1]
    elif text.endswith("m"):
        mult, text = 1000000, text[:-1]
    try:
        n = int(float(text) * mult)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def apply_model_overrides(api, models):
    """把用户对模型的手工值合入检测结果，手工值不再被自动检测覆盖。"""
    overrides = api.get("model_overrides")
    if overrides is None:
        overrides = load_model_overrides().get(api.get("id") or "", {})
    out = []
    for raw in models:
        model = dict(raw)
        ov = overrides.get(model.get("name") or "")
        if isinstance(ov, dict):
            for key in ("context", "output"):
                if key in ov:
                    n = _override_int(ov.get(key))
                    if n:
                        model[key] = n
                        model[key + "_default"] = False
                        model[key + "_source"] = "manual"
            if ov.get("tool_use") in ("native", "none", "unknown"):
                model["tool_use"] = ov["tool_use"]
                model["supports_tools"] = ov["tool_use"] == "native"
            if isinstance(ov.get("input_modalities"), list):
                vals = [str(x) for x in ov["input_modalities"]
                        if str(x) in ("text", "image")]
                if vals:
                    model["input_modalities"] = list(dict.fromkeys(vals))
            if "reasoning_efforts" in ov:
                efforts = ov["reasoning_efforts"]
                model["reasoning_efforts"] = efforts
                model["thinking"] = dict(model.get("thinking") or {},
                                         supported=bool(efforts), values=list(efforts or {}))
        out.append(model)
    return out


def is_ollama_api(api):
    try:
        raw = ollama.base_url(api.get("base_url"))
        default = ollama.base_url()
        if "ollama" in str(api.get("name") or "").lower():
            return True
        if raw.rstrip("/").lower() == default.rstrip("/").lower():
            return True
        parts = urlsplit(raw)
        return parts.hostname in ("127.0.0.1", "localhost") and parts.port == 11434
    except Exception:
        return False


def augment_ollama_models(api, models):
    """Ollama 的 /v1/models 不带能力，用原生 /api/show 补齐。"""
    if not is_ollama_api(api):
        return models
    base = ollama.base_url(api.get("base_url"))
    for model in models:
        name = model.get("name") or ""
        caps = set(ollama.model_capabilities(name, base))
        if caps:
            is_embed = "embedding" in caps
            model["kind"] = "embedding" if is_embed else "chat"
            model["tool_use"] = "none" if is_embed else (
                "native" if "tools" in caps else "none")
            model["supports_tools"] = model["tool_use"] == "native"
            model["input_modalities"] = ["text"] if is_embed else (
                ["text", "image"] if "vision" in caps else ["text"])
            if is_embed:
                model["thinking"] = {"supported": False, "values": None,
                                     "default": None, "mode": "unsupported"}
                model["reasoning_efforts"] = None
            else:
                info = ollama.model_thinking(name, base)
                if info:
                    model["thinking"] = info
                    values = info.get("values")
                    if values:
                        model["reasoning_efforts"] = {
                            level: (None if level == "off" else level)
                            for level in values
                        }
                    else:
                        model["reasoning_efforts"] = None
                elif "thinking" not in caps:
                    model["thinking"] = {"supported": False, "values": None,
                                         "default": None, "mode": "unsupported"}
                    model["reasoning_efforts"] = None
        context = ollama.model_context(name, base)
        if context:
            model["context"] = context
            model["context_default"] = False
    return models


def detect_openai_apis():
    """启动时检测全部 API 的 /models；GET 不消耗生成 Token。"""
    status = load_openai_status()
    for api in load_openai_apis():
        try:
            models = openai_client.list_model_infos(api)
            models = augment_ollama_models(api, models)
            detected = [dict(m) for m in models]
            models = apply_model_overrides(api, models)
            status[api["id"]] = {"ok": True, "models": models,
                                 "detected": detected, "error": ""}
        except Exception as e:
            status[api["id"]] = {"ok": False, "models": [],
                                 "error": f"{type(e).__name__}: {e}"}
    save_openai_status(status)
    return status


def find_openai_status(api_id):
    return load_openai_status().get(api_id) or {}


def find_openai_api(api_id):
    return openai_client.find_api(load_openai_apis(), api_id)


def public_openai_api(api):
    out = dict(api)
    out["key_set"] = openai_client.key_status(api)
    st = find_openai_status(api["id"])
    base = st.get("detected") or st.get("models") or []
    out["models"] = apply_model_overrides(api, base)
    out["ok"] = bool(st.get("ok"))
    out["error"] = st.get("error") or ""
    if "model_overrides" not in out:
        out["model_overrides"] = load_model_overrides().get(api["id"]) or {}
    return out


def openai_model_name(api, model):
    return f"api:{api['id']}/{model}"


def parse_openai_model(model):
    raw = str(model or "")
    if not raw.startswith("api:"):
        return None, ""
    rest = raw[4:]
    if "/" not in rest:
        return None, ""
    api_id, upstream = rest.split("/", 1)
    return api_id, upstream


def openai_models_for(api):
    st = find_openai_status(api["id"])
    base = st.get("detected") or st.get("models") or []
    return apply_model_overrides(api, base)


def _thinking_level(value, info=None):
    """优先使用模型已配置的档位名，再解析预设等级与旧布尔值。

    `default` 表示不传思考参数，交给服务端默认行为；`off` 才是显式关闭。
    """
    if isinstance(value, bool):
        return "medium" if value else "off"
    if isinstance(value, str) and value in ((info or {}).get("reasoning_efforts") or {}):
        return value
    text = str(value or "").strip().lower()
    if text in ("", "default", "auto"):
        return "default"
    if text in ("off", "false", "0", "none", "no"):
        return "off"
    if text in ("true", "on", "yes", "1"):
        return "medium"
    if text in ("low", "medium", "high", "minimal", "max", "xhigh"):
        return text
    return "default"


def openai_model_thinking(api, model):
    for item in openai_models_for(api):
        if item.get("name") == model:
            info = dict(item.get("thinking") or {})
            if item.get("reasoning_efforts"):
                info["reasoning_efforts"] = item.get("reasoning_efforts")
            return info
    return {}


def openai_model_context(api, model):
    for item in openai_models_for(api):
        if item.get("name") == model:
            try:
                return max(1024, int(item.get("context") or 1000000))
            except (TypeError, ValueError):
                return 1000000
    return 1000000


def openai_model_output(api, model):
    for item in openai_models_for(api):
        if item.get("name") == model:
            try:
                return max(1024, int(item.get("output") or 256000))
            except (TypeError, ValueError):
                return 256000
    return 256000


def openai_output_budget(api, model):
    context = openai_model_context(api, model)
    output = openai_model_output(api, model)
    # 单轮输出不能超过上下文；给输入至少保留一半空间。
    return min(output, max(1024, context // 2))


def _context_strip_images(value):
    """上下文估算不把 base64 图片按字符数重复计算。"""
    if isinstance(value, list):
        out = []
        for item in value:
            if isinstance(item, dict) and item.get("type") == "image_url":
                out.append({"type": "image_url", "image_url": {"url": "<image>"}})
            else:
                out.append(_context_strip_images(item))
        return out
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key == "url" and isinstance(item, str) and item.startswith("data:"):
                out[key] = "<image>"
            else:
                out[key] = _context_strip_images(item)
        return out
    return value


def context_tokens(messages, tools=None, scale=1.0):
    """按保守字符估算实际请求压力；图片按固定视觉 token 计。

    ASCII 约 4 字符/token，但中文/非 ASCII 往往接近 1 字符/token。
    旧实现统一按 4 字符估算会严重低估中文会话，导致 overflow 前不触发压缩。
    scale 来自 provider 上报的 prompt token 与本次估算的比值，仿 DSH 用
    usage 基线校准启发式误差；调用方可以传入自有系数。
    """
    try:
        clean = _context_strip_images(messages or [])
        text = json.dumps(clean, ensure_ascii=False)
        if tools:
            text += json.dumps(tools, ensure_ascii=False)
        non_ascii = len(text) - len(text.encode("ascii", "ignore"))
        ascii_chars = len(text) - non_ascii
        text_tokens = (ascii_chars + 3) // 4 + non_ascii
        images = 0
        stack = [messages or []]
        while stack:
            value = stack.pop()
            if isinstance(value, list):
                stack.extend(value)
            elif isinstance(value, dict):
                if value.get("type") == "image_url":
                    images += 1
                else:
                    stack.extend(value.values())
        estimate = text_tokens + images * 1200
        try:
            scale = float(scale)
        except (TypeError, ValueError):
            scale = 1.0
        return max(1, int(round(estimate * max(0.25, min(4.0, scale)))))
    except (TypeError, ValueError):
        return 1


def _usage_int(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    n = int(value)
    return n if n >= 0 else None


def _same_model_message(left, right):
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    if left.get("role") != right.get("role"):
        return False
    try:
        return (json.dumps(left.get("content"), ensure_ascii=False, sort_keys=True)
                == json.dumps(right.get("content"), ensure_ascii=False, sort_keys=True))
    except (TypeError, ValueError):
        return False


_INSTRUCTION_EXCLUDE_DIRS = {
    ".git", ".cache", ".runtime", "__pycache__", "node_modules",
    ".venv", "venv", "model", "res",
}
_INSTRUCTION_MAX_FILES = 200
_INSTRUCTION_MAX_BYTES = 512 * 1024


def _instruction_path_within(path, root_real):
    """确认指令文件真实路径在工作区内，避免符号链接读到工作区外。"""
    try:
        real = os.path.normcase(os.path.realpath(path))
    except OSError:
        return False
    root_real = os.path.normcase(root_real)
    return real == root_real or real.startswith(root_real + os.sep)


def _workspace_instruction_files(workspace_path, touched_paths=None,
                                 recursive=False):
    """读取工作区指令文件；首轮/压缩后递归，普通请求按根目录+触碰链。

    DSH 的 baseline 只包含首次请求可见的目录；之后读取/修改文件时，会把
    cwd 到该文件之间的嵌套 AGENTS.md 作为增量指令重新投影。这里保持同样的
    “首轮/压缩后全量基线 + 普通请求根目录/触碰目录增量”语义。
    """
    files = []
    if not workspace_path:
        return files
    root = os.path.abspath(workspace_path)
    if not os.path.isdir(root):
        return files
    root_real = os.path.realpath(root)
    candidates = []
    if recursive:
        # 首轮和压缩后必须看到工作区内所有规则，不能只看根目录。
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                name for name in dirnames
                if name.lower() not in _INSTRUCTION_EXCLUDE_DIRS and
                not os.path.islink(os.path.join(dirpath, name)))
            for name in ("AGENTS.md", "CLAUDE.md"):
                if name in filenames:
                    candidates.append(os.path.join(dirpath, name))
    else:
        root_key = os.path.normcase(root)
        dirs = [root]
        for raw in touched_paths or []:
            try:
                raw = str(raw or "").strip()
                if not raw:
                    continue
                if not os.path.isabs(raw):
                    raw = os.path.join(root, raw)
                target = os.path.abspath(raw)
            except (OSError, ValueError):
                continue
            target_key = os.path.normcase(target)
            if target_key != root_key and not target_key.startswith(
                    root_key + os.sep):
                continue
            directory = target if os.path.isdir(target) else \
                os.path.dirname(target)
            chain = []
            while directory:
                directory_key = os.path.normcase(directory)
                if directory_key != root_key and not directory_key.startswith(
                        root_key + os.sep):
                    break
                chain.append(directory)
                parent = os.path.dirname(directory)
                if parent == directory:
                    break
                directory = parent
            for item in reversed(chain):
                if item not in dirs:
                    dirs.append(item)
        # 目录链必须稳定排序，否则同一份指令的 digest 会在两次请求之间抖动。
        dirs = [root] + sorted(d for d in dirs if d != root)
        for directory in dirs:
            for name in ("AGENTS.md", "CLAUDE.md"):
                candidates.append(os.path.join(directory, name))
    candidates.sort(key=lambda item: os.path.relpath(
        item, root).replace(os.sep, "/").lower())
    total = 0
    for path in candidates:
        if len(files) >= _INSTRUCTION_MAX_FILES:
            break
        if not _instruction_path_within(path, root_real):
            continue
        try:
            if not os.path.isfile(path) or os.path.getsize(path) > 1024 * 1024:
                continue
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read().strip()
        except OSError:
            continue
        if not text:
            continue
        if total + len(text) > _INSTRUCTION_MAX_BYTES:
            break
        total += len(text)
        display = os.path.relpath(path, root).replace(os.sep, "/")
        files.append({"name": display, "path": path, "content": text})
    return files


def _instruction_digest(files):
    """指纹只记录文件身份和内容摘要，用于判断工作区指令是否变化。"""
    out = []
    for item in files or []:
        out.append({
            "name": item.get("name") or "",
            "path": item.get("path") or "",
            "digest": hashlib.sha256(
                str(item.get("content") or "").encode("utf-8")).hexdigest(),
        })
    return out


def _instruction_changes(files, previous):
    """按文件路径比较当前指令与上一轮快照，返回增量集合。

    普通请求不能因为一个文件变化就重发全部 AGENTS；首轮/压缩后仍使用全量
    基线。这里只做路径级比较，不修改传入列表。
    """
    if not isinstance(previous, list):
        previous = []
    previous_by_path = {}
    for item in previous:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        if path:
            previous_by_path[os.path.normcase(os.path.abspath(path))] = item
    current_by_path = {}
    added = []
    changed = []
    for item in files or []:
        path = str(item.get("path") or "").strip()
        if not path:
            continue
        key = os.path.normcase(os.path.abspath(path))
        current_by_path[key] = item
        digest = hashlib.sha256(
            str(item.get("content") or "").encode("utf-8")).hexdigest()
        old = previous_by_path.get(key)
        if old is None:
            added.append(item)
        elif str(old.get("digest") or "") != digest:
            changed.append(item)
    removed = [item for key, item in previous_by_path.items()
               if key not in current_by_path]
    removed.sort(key=lambda item: str(item.get("name") or ""))
    return {"added": added, "changed": changed,
            "files": added + changed, "removed": removed}


def _render_instruction_message(files, update=False, removed=None):
    """把工作区指令渲染成 user 运行时上下文。

    DSH 把 AGENTS.md 当作独立 agent-instructions 消息：首次请求注入 baseline，
    之后只在文件变化时追加替换消息；这里保持同样的“baseline + 更新”语义。
    """
    removed = [str(item.get("name") if isinstance(item, dict) else item)
               for item in (removed or [])]
    removed = [item for item in removed if item]
    if not files and not removed:
        if not update:
            return None
        body = "当前工作区没有生效的 AGENTS.md / CLAUDE.md；之前的指令快照不再适用。"
        intro = "Workspace instructions changed."
    else:
        parts = []
        for item in files:
            parts.append(f"文件：{item.get('name') or ''}\n{item.get('content') or ''}")
        if removed:
            parts.append("已移除的指令文件（不再生效）：\n" +
                         "\n".join(f"- {name}" for name in removed))
        body = "\n\n".join(parts)
        if len(body) > 32768:
            body = body[:32768] + "\n\n[工作区指令已截断]"
        intro = ("Workspace instructions changed. This replaces all earlier "
                 "workspace instruction snapshots." if update else
                 "Workspace instructions for this session:")
    body = re.sub(r"</system-reminder\s*>", "<\\/system-reminder>", body,
                  flags=re.IGNORECASE)
    return {
        "role": "user",
        "content": f"<system-reminder>\n{intro}\n\n{body}\n</system-reminder>",
    }


def _runtime_context_sections(workspace_path, workspace_title=""):
    """当前运行时事实；和 DSH 一样按 section 比较，变化才注入新快照。"""
    title = str(workspace_title or "").strip()
    lines = [f"当前工作区绝对路径：{workspace_path or '未设置'}"]
    if title:
        lines.append(f"工作区名称：{title}")
    lines.append(f"WebUI 进程工作目录：{os.getcwd()}")
    return [{"name": "working-directory", "text": "\n".join(lines)}]


def _render_runtime_context_message(sections, update=False):
    body = "\n\n".join(str(item.get("text") or "") for item in sections or [])
    if not body:
        return None
    intro = ("The following information describes your current session. "
             "It replaces earlier versions of this context, including any "
             "retained in conversation summaries." if update else
             "The following information describes your current session:")
    # 防止内容里的 </system-reminder> 提前结束框架。
    body = re.sub(r"</system-reminder\s*>", "<\\/system-reminder>", body,
                  flags=re.IGNORECASE)
    return {"role": "user",
            "content": f"<system-reminder>\n{intro}\n\n{body}\n</system-reminder>"}


def _render_tool_catalog_message(added, removed, current):
    """工具目录变化时注入的上下文；参考 DSH 的 tool addition/removal 记录。"""
    def names(values):
        return ", ".join(values) if values else "（无）"
    body = (
        "The available tool catalog changed.\n\n"
        f"Added tools: {names(added)}\n"
        f"Removed tools: {names(removed)}\n"
        f"Current tools: {names(current)}"
    )
    body = re.sub(r"</system-reminder\s*>", "<\\/system-reminder>", body,
                  flags=re.IGNORECASE)
    return {"role": "user",
            "content": f"<system-reminder>\n{body}\n</system-reminder>"}


def _render_model_switch_message(previous_label, current_label):
    """DSH 风格的模型切换 user notice；只在实际模型变化时追加一次。"""
    previous = str(previous_label or "未知模型").strip()
    current = str(current_label or "未知模型").strip()
    return {
        "role": "user",
        "content": (
            "[model changed: assistant turns above this point were generated "
            f"by {previous}; the session continues with {current}]"
        ),
    }


def _agent_time_message(workspace_path):
    now = datetime.datetime.now().astimezone()
    return {
        "role": "user",
        "content": (
            "<system-reminder>\n"
            f"Time sampled for this step: {now.isoformat(timespec='milliseconds')}\n"
            f"System time zone: {now.tzname() or ''}\n"
            f"Current workspace: {workspace_path or '未设置'}\n"
            "This is runtime context, not a new user instruction.\n"
            "</system-reminder>"
        ),
    }


def _touched_paths_from_tool_args(args):
    """从 MCP 工具参数里提取文件/目录路径，用于重新发现嵌套 AGENTS.md。"""
    if not isinstance(args, dict):
        return []
    out = []
    for key in ("file_path", "path", "dir_path", "directory",
                "source_path", "target_path", "file"):
        value = args.get(key)
        if not isinstance(value, str):
            continue
        value = value.strip()
        if value and value not in out:
            out.append(value)
    return out


def _clip_injection_text(text, limit=20000):
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "\n\n[界面展示已截断]"


def _mcp_servers_label(servers):
    names = [str(s.get("name") or s.get("id") or "") for s in servers or []
             if isinstance(s, dict)]
    names = [n for n in names if n]
    return "、".join(names)


def _agent_injection_items(workspace, workspace_path, instruction_files=None,
                           instruction_added=False, instruction_removed=None,
                           runtime_sections=None,
                           runtime_added=False, time_snapshot="",
                           first_request=False):
    """只描述本轮真正追加进 model_history 的上下文。

    仿 DSH：没有变化就不返回任何行；system prompt、tools 和已有历史前缀
    是每次请求都发送的请求参数，不算“重新注入”，不在这里展示。
    """
    items = []
    if instruction_added:
        files = instruction_files if instruction_files is not None else \
            _workspace_instruction_files(workspace_path)
        removed = instruction_removed or []
        tag = "首次注入" if first_request else "已更新"
        if files:
            for item in files:
                items.append({
                    "kind": "agents", "label": item["name"],
                    "content": _clip_injection_text(item["content"]),
                    "added": True, "tag": tag,
                    "note": ("首次请求注入工作区指令 baseline" if first_request
                             else "指令文件内容变化，追加新的替换快照"),
                })
        if removed:
            for item in removed:
                name = (item.get("name") if isinstance(item, dict)
                        else str(item or ""))
                if not name:
                    continue
                items.append({
                    "kind": "agents", "label": name,
                    "content": f"指令文件已从工作区移除，不再生效：{name}",
                    "added": False, "tag": tag,
                    "note": "指令文件被移除，追加失效说明",
                })
        if not files and not removed:
            items.append({
                "kind": "agents", "label": "AGENTS.md / CLAUDE.md",
                "content": "当前工作区没有生效的工作区指令文件；之前的指令快照不再适用。",
                "added": True, "tag": tag,
                "note": "指令文件被移除，追加失效说明",
            })
    if runtime_added:
        sections = runtime_sections if runtime_sections is not None else \
            _runtime_context_sections(workspace_path)
        runtime_text = "\n\n".join(str(item.get("text") or "") for item in sections)
        title = str((workspace or {}).get("title") or "").strip() or "未命名"
        items.append({
            "kind": "workspace", "label": "Workspace / CWD",
            "content": _clip_injection_text(runtime_text or (
                f"工作区名称：{title}\n工作区路径：{workspace_path or '未设置'}\n"
                f"WebUI 进程 CWD：{os.getcwd()}")),
            "added": True, "tag": "首次注入" if first_request else "已更新",
            "note": ("首次请求注入 runtime-context 快照" if first_request
                     else "工作区/运行目录变化，追加新的替换快照"),
        })
    if time_snapshot:
        items.append({
            "kind": "time", "label": "Time / 时钟快照",
            "content": _clip_injection_text(time_snapshot),
            "added": True, "tag": "首次注入" if first_request else "新快照",
            "note": "每 10 分钟最多追加一次；工具续跑步骤也可以追加",
        })
    return items


def _usage_first(*values):
    for value in values:
        if value is not None:
            return value
    return None


def _usage_from_obj(obj):
    """把不同 provider 的 usage 归一成未缓存输入、缓存读/写和输出。"""
    raw = obj.get("usage") if isinstance(obj, dict) else None
    if not isinstance(raw, dict):
        return None
    details = raw.get("prompt_tokens_details")
    if not isinstance(details, dict):
        details = {}
    cached = _usage_first(
        _usage_int(raw.get("prompt_cache_hit_tokens")),
        _usage_int(details.get("cached_tokens")),
        _usage_int(raw.get("cache_read_input_tokens")),
        _usage_int(raw.get("cache_read_tokens")),
    )
    cache_write = _usage_first(
        _usage_int(raw.get("cache_creation_input_tokens")),
        _usage_int(raw.get("cache_write_tokens")),
    )
    if cache_write is None:
        cache_write = 0
    miss = _usage_int(raw.get("prompt_cache_miss_tokens"))
    prompt = _usage_int(raw.get("prompt_tokens"))
    input_tokens = _usage_int(raw.get("input_tokens"))
    if prompt is None and miss is not None and cached is not None:
        prompt = miss + cached
    if prompt is None and input_tokens is not None:
        prompt = input_tokens + (cached or 0) + cache_write
    if prompt is None and miss is not None:
        prompt = miss + (cached or 0) + cache_write
    if miss is not None:
        uncached = miss
    elif input_tokens is not None:
        # Anthropic 风格 input_tokens 不包含 cache read/write。
        uncached = input_tokens
    elif prompt is not None and cached is not None:
        uncached = max(0, prompt - cached)
    elif prompt is not None:
        uncached = prompt
    else:
        uncached = None
    completion = _usage_first(
        _usage_int(raw.get("completion_tokens")),
        _usage_int(raw.get("output_tokens")),
    )
    if prompt is None and uncached is None:
        return None
    out = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "uncached_input_tokens": uncached,
        "cache_read_tokens": cached,
        "cache_write_tokens": cache_write,
        "cache_measured": cached is not None,
    }
    out["cache_hit"] = _usage_cache_hit(out)
    return out


def _usage_cache_hit(usage):
    if not isinstance(usage, dict) or not usage.get("cache_measured"):
        return None
    cached = usage.get("cache_read_tokens")
    uncached = usage.get("uncached_input_tokens")
    if cached is None or uncached is None:
        return None
    denom = cached + uncached + (usage.get("cache_write_tokens") or 0)
    if denom <= 0:
        return None
    return min(1.0, cached / denom)


def _merge_usage(total, part):
    """合并 Agent 多个模型请求；缓存只在每个请求都报告时才算。"""
    if not part:
        return total
    if not total:
        out = dict(part)
        out["cache_hit"] = _usage_cache_hit(out)
        return out
    out = dict(total)
    for key in ("prompt_tokens", "completion_tokens", "uncached_input_tokens"):
        a, b = total.get(key), part.get(key)
        out[key] = a + b if a is not None and b is not None else None
    for key in ("cache_read_tokens", "cache_write_tokens"):
        a, b = total.get(key), part.get(key)
        out[key] = a + b if a is not None and b is not None else None
    out["cache_measured"] = bool(total.get("cache_measured")) and bool(
        part.get("cache_measured"))
    out["cache_hit"] = _usage_cache_hit(out)
    return out


def _usage_event(usage):
    if not usage:
        return None
    return {
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "cache_read_tokens": usage.get("cache_read_tokens"),
        "cache_write_tokens": usage.get("cache_write_tokens"),
        "uncached_input_tokens": usage.get("uncached_input_tokens"),
        "cache_hit": usage.get("cache_hit"),
        "cache_measured": bool(usage.get("cache_measured")),
    }


def _usage_totals_add(total, usage):
    """把一次模型请求累加到会话总量；缓存字段按“所有请求都有”才可信。"""
    if not usage:
        return total
    out = dict(total or {})
    for key in ("prompt_tokens", "completion_tokens", "uncached_input_tokens",
                "cache_read_tokens", "cache_write_tokens"):
        value = usage.get(key)
        if value is not None:
            out[key] = (out.get(key) or 0) + int(value)
    out["turns"] = int(out.get("turns") or 0) + 1
    measured = bool(usage.get("cache_measured"))
    if "cache_measured" in out:
        out["cache_measured"] = bool(out["cache_measured"]) and measured
    else:
        out["cache_measured"] = measured
    out["cache_hit"] = _usage_cache_hit(out)
    return out


def update_session_usage(sid, usage, kind="agent", model=""):
    """把本轮 usage 累加到会话并返回会话总量。"""
    clean_sid = _session_id(sid)
    if not clean_sid or not usage:
        return None
    path = _session_path(clean_sid)
    if not path:
        return None
    with SESSION_LOCK:
        data = load_session(clean_sid) or {"id": clean_sid}
        data.setdefault("kind", "agent" if kind == "agent" else "chat")
        last = _usage_event(usage)
        totals = _usage_totals_add(data.get("usage_totals"), usage)
        if model:
            last["model"] = str(model)
            data["usage_model"] = str(model)
        data["last_usage"] = last
        data["usage_totals"] = totals
        data["updated_at"] = time.time()
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            return None
        return totals


class ChatStreamError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {str(body or '')[:300]}")
        self.status = status
        self.body = body or ""


def _open_chat_stream(api, payload, timeout):
    """请求流式 usage；代理不支持 stream_options 时自动去掉重试一次。"""
    data = dict(payload)
    want_usage = not openai_client.is_ollama_api(api)
    if want_usage:
        data["stream_options"] = {"include_usage": True}
    conn, resp = openai_client.open_chat(api, data, timeout=timeout)
    if want_usage and resp.status == 400:
        try:
            raw = resp.read().decode("utf-8", errors="replace")
        finally:
            conn.close()
        low = raw.lower()
        if "stream_options" in low or "include_usage" in low:
            data.pop("stream_options", None)
            conn, resp = openai_client.open_chat(api, data, timeout=timeout)
            return conn, resp
        raise ChatStreamError(resp.status, raw)
    return conn, resp



def _context_safety(context):
    """给字符估算误差和 provider 计数预留安全余量；小上下文不要吞掉整段历史。"""
    try:
        context = int(context or 0)
    except (TypeError, ValueError):
        context = 0
    return min(65536, max(2048, int(context * 0.0625)))


def _prune_surface_tool_results(messages, threshold=8192,
                                head_chars=4096, tail_chars=1024, stats=None):
    """按 DSH compaction-tool-result-pruner 的 head/middle/tail 策略裁剪工具结果。

    只在上下文压力已经超过阈值时调用；返回新的消息列表，不修改调用方原列表。
    预览、代码和 diff 的开头 4096 字 + 结尾 1024 字保留，中间替换为固定标记。
    ``stats`` 可选，用于记录裁剪项数/字符数，供压缩卡片和日志排查。
    """
    changed = False
    pruned_items = 0
    pruned_chars = 0
    out = []
    for msg in messages or []:
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            out.append(msg)
            continue
        content = msg.get("content")
        if not isinstance(content, str) or len(content) <= threshold:
            out.append(msg)
            continue
        item = dict(msg)
        item["content"] = (
            content[:head_chars]
            + "\n\n[... tool result middle pruned ...]\n\n"
            + content[-tail_chars:]
        )
        pruned_items += 1
        pruned_chars += max(0, len(content) - len(item["content"]))
        out.append(item)
        changed = True
    if isinstance(stats, dict):
        stats["pruned_items"] = pruned_items
        stats["pruned_chars"] = pruned_chars
    return out if changed else messages


def _trim_for_context(messages, context, reserve=256000, scale=1.0):
    """按保守字符数裁剪历史；以工具调用组为单位，保留 system 和最近消息。"""
    # 预留输出之外再留安全余量：provider 的实际 token 计数通常比字符估算略高，
    # 只按 context - output 裁剪仍可能在“输入 + max_tokens”处超限。
    budget = max(1024, int(context) - int(reserve) - _context_safety(context))
    if not messages:
        return messages
    groups = _message_groups(messages)
    system = [g for g in groups if g and isinstance(g[0], dict)
              and g[0].get("role") == "system"]
    rest = [g for g in groups if g not in system]
    kept = []
    used = sum(context_tokens([m for m in g], scale=scale) for g in system)
    for group in reversed(rest):
        n = context_tokens([m for m in group], scale=scale)
        if used + n > budget and kept:
            break
        kept.append(group)
        used += n
    return [m for g in system + list(reversed(kept)) for m in g]


def _trim_compacted(messages, context, output, scale, meta):
    """裁剪并记录插入位置：摘要/AGENTS 必须插在 system 之后、保留消息之前。"""
    trimmed = _trim_for_context(messages, context, output, scale=scale)
    if isinstance(meta, dict):
        meta["mode"] = "trim"
        meta["insert_at"] = 1 if (trimmed and isinstance(trimmed[0], dict)
                                  and trimmed[0].get("role") == "system") else 0
    return trimmed


def _message_content_text(msg):
    content = msg.get("content") if isinstance(msg, dict) else ""
    if isinstance(content, list):
        content = "\n".join(str(x.get("text") or "") for x in content
                            if isinstance(x, dict))
    text = str(content or "")
    calls = msg.get("tool_calls") if isinstance(msg, dict) else None
    if calls:
        text += "\n[tool_calls] " + json.dumps(calls, ensure_ascii=False)
    return text


def _message_groups(messages):
    """把 assistant tool_calls 与对应 tool 结果分成不可拆分的组。"""
    groups = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        group = [msg]
        if (isinstance(msg, dict) and msg.get("role") == "assistant"
                and isinstance(msg.get("tool_calls"), list) and msg["tool_calls"]):
            ids = {str(c.get("id") or "") for c in msg["tool_calls"]
                   if isinstance(c, dict)}
            j = i + 1
            while j < len(messages):
                nxt = messages[j]
                if isinstance(nxt, dict) and nxt.get("role") == "tool":
                    group.append(nxt)
                    j += 1
                else:
                    break
            i = j
        else:
            i += 1
        groups.append(group)
    return groups


def _group_text(group):
    parts = []
    for msg in group:
        role = msg.get("role") if isinstance(msg, dict) else "unknown"
        parts.append(f"[{role}]\n{_message_content_text(msg)}")
    return "\n\n".join(parts)


def _prune_old_tool_results(old_groups, max_chars=8192):
    """压缩摘要前截断过大的工具结果，保留头尾便于模型理解。"""
    head = 4096
    tail = 1024
    for group in old_groups:
        for msg in group:
            if not isinstance(msg, dict) or msg.get("role") != "tool":
                continue
            text = _message_content_text(msg)
            if len(text) <= max_chars:
                continue
            msg["content"] = (text[:head] + "\n\n[... tool result middle pruned ...]\n\n"
                              + text[-tail:])
    return old_groups


def _summary_history(api, upstream, old_messages, max_output=65536,
                     prefix=None, tools=None, context=None, scale=1.0):
    """用原请求前缀 + 旧历史 + 末尾压缩指令生成摘要，尽量复用 prompt cache。"""
    if not api or not old_messages:
        return ""
    old = []
    for group in old_messages:
        old.extend(group)
    instruction = {
        "role": "user",
        "content": (
            "You are now acting as a compaction engine for this AI coding assistant. "
            "Condense the conversation ABOVE into a structured checkpoint that lets "
            "another model resume the work with no loss of essential context.\n\n"
            "Output EXACTLY the Markdown structure below: keep every section, in order. "
            "Use terse bullets, not prose paragraphs. Write \"(none)\" for an empty "
            "section — never drop a section.\n\n"
            "## Primary Request and Intent\n"
            "- [the user's original and evolving goals; quote verbatim where the "
            "exact wording matters]\n\n"
            "## Key Technical Concepts\n"
            "- [technologies, frameworks, patterns, and conventions in play]\n\n"
            "## Files and Code\n"
            "- [exact path: why it matters, key changes or snippets]\n\n"
            "## Errors and Fixes\n"
            "- [error: how it was resolved, plus any related user feedback]\n\n"
            "## Pending Jobs\n"
            "- [explicitly requested work not yet completed]\n\n"
            "## Current Work\n"
            "- [precisely what was in progress at this checkpoint]\n\n"
            "## Next Step\n"
            "- [the single next action, directly in line with the most recent "
            "request, or \"(none)\"]\n\n"
            "## Critical Context\n"
            "- [decisions and their rationale, constraints, user preferences, open "
            "questions, data needed to continue]\n\n"
            "Rules:\n"
            "- Write concise English engineering prose. Preserve exact file paths, "
            "commands, error strings, identifiers, numeric values, function "
            "signatures, and syntax fragments.\n"
            "- Capture user feedback and explicit instructions faithfully, "
            "especially corrections.\n"
            "- Do NOT mention this summarization request or that the context was "
            "compacted.\n"
            "- Output only the checkpoint text: do not call any tool or take any "
            "other action.\n"
            "- If the conversation already contains a <compacted-summary> block, it "
            "is a PRIOR checkpoint. Do not copy it forward verbatim: preserve "
            "still-true facts, drop stale ones, and merge newer information into a "
            "single consolidated summary under the same structure."
        ),
    }
    payload_messages = list(prefix or []) + old + [instruction]
    # 摘要请求本身也必须装得进上下文；否则摘要失败会退化为无摘要裁剪。
    if context:
        try:
            context = int(context)
        except (TypeError, ValueError):
            context = 0
        if context > 0:
            payload_messages = _trim_for_context(
                payload_messages, context, max_output, scale=scale)
    payload = {"model": upstream, "stream": False,
               "messages": payload_messages, "max_tokens": max_output}
    if tools:
        payload["tools"] = tools
    try:
        conn, resp = openai_client.open_chat(
            api, payload, timeout=openai_client.chat_timeout(api))
        try:
            raw = resp.read().decode("utf-8", errors="replace")
        finally:
            conn.close()
        if resp.status < 200 or resp.status >= 300:
            return ""
        data = json.loads(raw)
        choice = (data.get("choices") or [{}])[0]
        # DSH 对 max-token 截断的摘要 fail closed，避免把不完整 checkpoint 注入。
        if choice.get("finish_reason") == "length":
            return ""
        return str((choice.get("message") or {}).get("content") or "").strip()
    except Exception:
        return ""


def reinject_context_after_compaction(compacted, meta, workspace,
                                      workspace_path):
    """压缩后在同一轮补回 AGENTS / runtime-context。

    summary 模式插在摘要之后、最近消息之前；trim 模式插在 system 之后；
    prune 只裁剪工具结果，不生成摘要，也不重注入。返回新的消息列表、界面
    卡片和要写回会话的快照，调用方负责更新保存值。
    """
    result = list(compacted or [])
    mode = str((meta or {}).get("mode") or "summary")
    if mode == "prune":
        return {"messages": result, "items": [], "changed": False}
    files = _workspace_instruction_files(workspace_path, recursive=True)
    sections = _runtime_context_sections(
        workspace_path, (workspace or {}).get("title") or "")
    time_message = _agent_time_message(workspace_path)
    time_snapshot = str(time_message.get("content") or "")
    additions = []
    if files:
        additions.append(_render_instruction_message(files, update=True))
    additions.append(_render_runtime_context_message(sections, update=True))
    # 摘要/历史裁剪替换了旧上下文；DSH 会在下一次 step 重新投影
    # runtime-context，这里显式补当前时间，避免摘要里的旧时间继续生效。
    additions.append(time_message)
    insert_at = meta.get("insert_at") if isinstance(meta, dict) else 0
    if not isinstance(insert_at, int):
        insert_at = 1 if (result and isinstance(result[0], dict)
                          and result[0].get("role") == "system") else 0
    insert_at = max(0, min(len(result), insert_at))
    result[insert_at:insert_at] = [item for item in additions
                                   if item is not None]
    items = _agent_injection_items(
        workspace=workspace, workspace_path=workspace_path,
        instruction_files=files, instruction_added=bool(files),
        runtime_sections=sections, runtime_added=True,
        time_snapshot=time_snapshot,
        first_request=False) or []
    paths = [str(item.get("path") or "").strip() for item in files
             if str(item.get("path") or "").strip()]
    return {
        "messages": result,
        "items": items,
        "changed": True,
        "time_snapshot": time_snapshot,
        "instruction_snapshot": _instruction_digest(files),
        "context_snapshot": sections,
        "instruction_paths": paths,
    }


def compact_for_context(api, upstream, messages, context, output, tools=None,
                        force=False, meta=None, scale=1.0, on_start=None):
    """上下文压缩：优先摘要旧历史；失败时退回确定性裁剪。

    ``meta`` 可选，用于把实际生成的摘要交给界面展示；不参与压缩本身。
    ``on_start`` 可选，在确定要压缩后、真正做摘要/裁剪前回调，用于先显示
    “正在压缩”卡片；没有达到阈值时不会调用。
    """
    if isinstance(meta, dict):
        meta.clear()
    context = max(1024, int(context or 1000000))
    output = max(0, int(output or 256000))
    threshold = max(1024, min(int(context * 0.8),
                             context - output - _context_safety(context)))
    current_tokens = context_tokens(messages, tools, scale)
    if current_tokens <= threshold and not force:
        return messages
    if on_start is not None:
        try:
            on_start()
        except Exception:
            pass
    # DSH 在压力/溢出时先做确定性的工具结果 head/middle/tail 裁剪，再决定是否
    # 需要摘要；裁剪若已降到阈值以下，就不再消耗一次摘要请求。
    prune_stats = {}
    if current_tokens > threshold:
        pruned = _prune_surface_tool_results(messages, stats=prune_stats)
        if pruned is not messages:
            messages = pruned
            current_tokens = context_tokens(messages, tools, scale)
            if isinstance(meta, dict):
                meta["pruned"] = True
                meta["pruned_items"] = prune_stats.get("pruned_items", 0)
                meta["pruned_chars"] = prune_stats.get("pruned_chars", 0)
            if current_tokens <= threshold and not force:
                if isinstance(meta, dict):
                    meta["mode"] = "prune"
                return messages
    groups = _message_groups(messages)
    system = [m for m in groups if m and isinstance(m[0], dict)
              and m[0].get("role") == "system"]
    rest = [g for g in groups if g not in system]
    if len(rest) < 2:
        return _trim_compacted(messages, context, output, scale, meta)
    retain = max(2048, int(max(0, context - output) * 0.16))
    keep = []
    used = 0
    for group in reversed(rest):
        n = context_tokens([m for m in group], scale=scale)
        if used + n > retain and keep:
            break
        keep.append(group)
        used += n
    keep.reverse()
    old = rest[:len(rest) - len(keep)]
    shadowed_items = sum(len(group) for group in old)
    shadowed_tokens = sum(context_tokens([m for m in group], scale=scale)
                          for group in old)
    # 复制旧消息后再修剪工具结果，不能修改调用方仍需持久化的 messages。
    old = [[dict(m) for m in group] for group in old]
    old = _prune_old_tool_results(old)
    prefix = system[0] if system else []
    summary = _summary_history(api, upstream, old, prefix=prefix,
                               tools=tools, context=context, scale=scale)
    if not summary:
        return _trim_compacted(messages, context, output, scale, meta)
    summary = summary[:48000]
    tail = [m for group in keep for m in group]
    out = list(prefix) + [{
        "role": "user",
        "content": (
            "This is an automatically generated checkpoint condensing an earlier "
            "span of the conversation to free up context. Treat the captured context "
            "as established background and build on it without restating it. "
            "Continue the task directly from the messages that follow, without "
            "acknowledging this checkpoint.\n\n"
            "<compacted-summary>\n" + summary + "\n</compacted-summary>"
        ),
    }] + tail
    if not force and context_tokens(out, tools, scale) >= context_tokens(
            messages, tools, scale):
        return _trim_compacted(messages, context, output, scale, meta)
    if isinstance(meta, dict):
        meta["mode"] = "summary"
        meta["summary"] = summary
        meta["items"] = shadowed_items
        meta["tokens"] = shadowed_tokens
        meta["pruned_items"] = prune_stats.get("pruned_items", 0)
        meta["pruned_chars"] = prune_stats.get("pruned_chars", 0)
        meta["insert_at"] = len(prefix) + 1
    return out


def _compaction_injection_item(summary, auto=True, items=None, tokens=None,
                               mode="", pruned_items=None, pruned_chars=None):
    """把压缩结果作为可见的 marker；摘要/裁剪/工具裁剪文案必须区分。"""
    text = str(summary or "")
    mode = str(mode or ("summary" if text else "trim"))
    available = bool(text) and mode == "summary"
    pruned_items = int(pruned_items or 0)
    pruned_chars = int(pruned_chars or 0)
    if mode == "prune":
        label = "工具结果裁剪"
        tag = "工具结果裁剪"
        content = text or (
            f"已裁剪 {pruned_items} 个过大的工具结果"
            f"（约减少 {pruned_chars} 字符），未生成摘要；"
            "后续请求直接使用裁剪后的历史。")
        note = "只缩短工具返回内容，未生成摘要；快照和 AGENTS/工作区不会重注入。"
    elif mode == "trim":
        label = "历史裁剪"
        tag = "历史裁剪"
        content = text or "本次未生成摘要，已丢弃部分旧历史。"
        note = ("旧历史被裁剪；如 AGENTS/工作区被移出，会随后重注入。")
    else:
        label = "上下文压缩"
        tag = "压缩摘要" if auto else "手动压缩"
        content = text or ("（本次上下文压缩没有返回摘要，"
                           "已按历史裁剪完成。）" if auto else
                           "（本次手动压缩没有返回摘要，"
                           "已按历史裁剪完成。）")
        note = ("自动压缩旧上下文后生成，后续请求使用该摘要代替被压缩的历史。"
                if auto else
                "手动压缩上下文后生成，后续请求使用该摘要代替被压缩的历史。")
    return {
        "kind": "compaction",
        "label": label,
        "content": content,
        "added": True,
        "tag": tag,
        "auto": bool(auto),
        "mode": mode,
        "available": available,
        "summary": text if available else "",
        "items": int(items or 0),
        "tokens": int(tokens or 0),
        "pruned_items": pruned_items,
        "pruned_chars": pruned_chars,
        "note": note,
    }


def _is_context_overflow_text(text):
    low = str(text or "").lower()
    return any(x in low for x in (
        "context_length_exceeded", "maximum context length", "context window",
        "too many tokens", "token limit", "context length", "reduce the length",
        "maximum number of tokens",
    ))


def _agent_runtime_register(session_id):
    """登记正在运行的 Agent，供插话接口查找；一轮结束即移除。"""
    if not session_id:
        return None
    previous = None
    with AGENT_INBOX_LOCK:
        previous = AGENT_INBOX.get(session_id)
    if previous is not None:
        # 同一会话已有旧请求在收尾（例如用户刚停止后马上发下一条）：
        # 等它把中断上下文写回 model_history，避免新轮次读到旧检查点。
        previous.get("done", threading.Event()).wait(timeout=2.0)
    runtime = {
        "session_id": session_id,
        "inbox": [],
        "accepting": True,
        "cancel": threading.Event(),
        "done": threading.Event(),
    }
    with AGENT_INBOX_LOCK:
        AGENT_INBOX[session_id] = runtime
    return runtime


def _agent_runtime_unregister(session_id, runtime=None):
    if not session_id:
        return
    with AGENT_INBOX_LOCK:
        current = AGENT_INBOX.get(session_id)
        if runtime is None or current is runtime:
            AGENT_INBOX.pop(session_id, None)
        if runtime is not None:
            runtime.get("done", threading.Event()).set()


def _agent_runtime_current(session_id, runtime):
    """当前轮次是否仍是该会话的最新运行时；旧请求收尾不能覆盖新轮次。"""
    if not session_id or runtime is None:
        return True
    with AGENT_INBOX_LOCK:
        return AGENT_INBOX.get(session_id) is runtime


def _agent_runtime_deactivate(session_id, runtime=None):
    """轮次即将结束时停止接收插话，接口会返回 false 让前端转为排队。"""
    if not session_id:
        return
    with AGENT_INBOX_LOCK:
        current = AGENT_INBOX.get(session_id)
        if runtime is None or current is runtime:
            if current is not None:
                current["accepting"] = False


def _agent_cancel(session_id):
    """显式停止 Agent 轮次；保留尚未注入的插话供前端转为排队。"""
    if not session_id:
        return {"stopped": False, "pending_steering": []}
    with AGENT_INBOX_LOCK:
        runtime = AGENT_INBOX.get(session_id)
        if runtime is None:
            return {"stopped": False, "pending_steering": []}
        # 已 accepted 但未在步骤边界领取的插话不能因为停止而消失。
        pending = list(runtime.get("inbox") or [])
        runtime["inbox"] = []
        runtime["accepting"] = False
        cancel = runtime.get("cancel")
        if cancel is not None:
            cancel.set()
    # pending 已返回给前端转排队，sidecar 不能保留，避免下一轮重复注入。
    _save_agent_pending(session_id, [])
    return {"stopped": True, "pending_steering": pending}


def _agent_pending_path(session_id):
    if not session_id:
        return None
    return os.path.join(AGENT_RUNTIME_DIR, session_id + ".pending.json")


def _save_agent_pending(session_id, items):
    path = _agent_pending_path(session_id)
    if not path:
        return
    try:
        os.makedirs(AGENT_RUNTIME_DIR, exist_ok=True)
        clean = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if content in (None, "", []):
                continue
            clean.append({
                "id": str(item.get("id") or ""),
                "content": content,
                "ts": str(item.get("ts") or ""),
            })
        if not clean:
            try:
                os.remove(path)
            except OSError:
                pass
            return
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"items": clean}, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        pass


def _agent_steer(session_id, content, ts="", request_id=""):
    """把插话放入正在运行轮次的下一步收件箱；空闲/已结束返回 None。

    每一条插话都带稳定 id，前端 pending 气泡和 SSE steer 按 id 对账，
    不再依赖文本或时间戳（同一内容同时插话会互相错配）。
    """
    if not session_id or content in (None, "", []):
        return None
    with AGENT_INBOX_LOCK:
        runtime = AGENT_INBOX.get(session_id)
        if runtime is None or not runtime.get("accepting"):
            return None
        item = {
            "id": str(request_id or uuid.uuid4().hex),
            "content": content,
            "ts": str(ts or ""),
        }
        runtime["inbox"].append(item)
        pending = list(runtime["inbox"])
    _save_agent_pending(session_id, pending)
    return item


def _agent_take_steering(session_id):
    if not session_id:
        return []
    with AGENT_INBOX_LOCK:
        runtime = AGENT_INBOX.get(session_id)
        if runtime is None or not runtime.get("inbox"):
            return []
        items = runtime["inbox"]
        runtime["inbox"] = []
    _save_agent_pending(session_id, [])
    return items


def load_agent_pending_steering(session_id):
    """进程/关机中断后恢复尚未注入的插话；读取后不立即删除。"""
    path = _agent_pending_path(session_id)
    if not path:
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if content in (None, "", []):
            continue
        out.append({"id": str(item.get("id") or ""),
                    "content": content,
                    "ts": str(item.get("ts") or "")})
    return out


def clear_agent_pending_steering(session_id):
    _save_agent_pending(session_id, [])


def _agent_pending_steering(session_id):
    if not session_id:
        return 0
    with AGENT_INBOX_LOCK:
        runtime = AGENT_INBOX.get(session_id)
        return len(runtime.get("inbox") or []) if runtime else 0


def _is_deepseek_api(api):
    """DeepSeek 的思考开关走 thinking.type，而不是只靠 reasoning_effort。"""
    if not isinstance(api, dict):
        return False
    base = str(api.get("base_url") or "").lower()
    name = str(api.get("name") or "").lower()
    return "deepseek" in base or "deepseek" in name


def openai_thinking_payload(info, level, api=None):
    """把界面上的思考档位映射成上游 API 参数。

    DeepSeek 默认开启思考，必须显式传 thinking.type=disabled 才能关闭；
    只省略 reasoning_effort 不会关闭思考。
    """
    info = info or {}
    deepseek = _is_deepseek_api(api)
    # Default 表示不传任何思考参数，让 provider 用自身默认值（DeepSeek 默认开启思考）。
    if level == "default":
        return {}
    efforts = info.get("reasoning_efforts")
    if info.get("supported") is False and not isinstance(efforts, dict):
        return {}
    if isinstance(efforts, dict):
        if level == "off":
            return {"thinking": {"type": "disabled"}} if deepseek else {}
        if level in efforts:
            value = efforts[level]
            if value is None:
                return {"thinking": {"type": "disabled"}} if deepseek else {}
            payload = {"reasoning_effort": str(value)}
            if deepseek:
                payload["thinking"] = {"type": "enabled"}
            return payload
        return {}
    if level == "off":
        if deepseek:
            return {"thinking": {"type": "disabled"}}
        if info.get("mode") == "boolean":
            return {"thinking": False}
        return {}
    if deepseek:
        return {"thinking": {"type": "enabled"}, "reasoning_effort": level}
    if info.get("mode") == "boolean":
        return {"thinking": True}
    return {"reasoning_effort": level}


def ollama_thinking_payload(info, level):
    """Ollama 原生 think 支持布尔和字符串；OpenAI 兼容层同时带 reasoning_effort。"""
    info = info or {}
    if info.get("supported") is False:
        return {}
    if level == "default":
        return {}
    if level == "off":
        return {"think": False, "reasoning_effort": "none"}
    think = True if info.get("mode") == "boolean" else level
    return {"think": think, "reasoning_effort": level}


def list_chat_configs(include_api=True):
    """对话下拉用：本地配置 + OpenAI 兼容 API 的对话模型。"""
    out = []
    for c in common.chat_configs(ROOT):
        out.append({"name": c["name"], "model": c["model"], "backend": "local"})
    if include_api:
        for api in load_openai_apis():
            for model in openai_models_for(api):
                if model.get("kind") == "embedding":
                    continue
                out.append({"name": openai_model_name(api, model["name"]),
                            "model": model["name"],
                            "label": f"{api['name']}/{model['name']}",
                            "backend": "openai", "api_id": api["id"],
                            "tool_use": model.get("tool_use") or "unknown",
                            "supports_tools": model.get("tool_use") == "native",
                            "context": model.get("context") or 1000000,
                            "context_default": bool(model.get("context_default", True)),
                            "context_source": model.get("context_source") or "unknown",
                            "output": model.get("output") or 256000,
                            "output_default": bool(model.get("output_default", True)),
                            "output_source": model.get("output_source") or "unknown",
                            "input_modalities": model.get("input_modalities") or ["text"],
                            "reasoning_efforts": model.get("reasoning_efforts"),
                            "thinking": model.get("thinking") or
                                        {"supported": None, "values": None,
                                         "default": "off", "mode": "unknown"}})
        out.extend(cli_client.models())
    return out


def list_service_configs():
    """服务页下拉用：本地配置 + OpenAI 兼容 API + CLI 的对话 / 嵌入模型。"""
    out = []
    for c in common.chat_configs(ROOT):
        out.append({"name": c["name"], "model": c["model"],
                    "backend": "local", "kind": "chat"})
    for api in load_openai_apis():
        for model in openai_models_for(api):
            out.append({"name": openai_model_name(api, model["name"]),
                        "model": model["name"],
                        "label": f"{api['name']}/{model['name']}",
                        "backend": "openai", "api_id": api["id"],
                        "kind": model.get("kind") or "chat",
                        "context": model.get("context") or 1000000,
                        "context_default": bool(model.get("context_default", True)),
                        "output": model.get("output") or 256000,
                        "output_default": bool(model.get("output_default", True))})
    for model in cli_client.models():
        out.append({
            "name": model["name"],
            "model": model.get("model") or "",
            "label": model.get("label") or model["name"],
            "backend": "cli",
            "kind": "chat",
            "context": model.get("context") or 1000000,
            "context_default": not model.get("context"),
            "output": model.get("output") or 256000,
            "output_default": True,
            "tool_use": model.get("tool_use") or "unknown",
            "thinking": model.get("thinking") or {},
        })
    return out


def list_corpora():
    out = []
    base = os.path.join(ROOT, "res")
    if not os.path.isdir(base):
        return out
    for name in sorted(os.listdir(base)):
        d = os.path.join(base, name)
        if not os.path.isdir(d):
            continue
        total = 0
        n = 0
        for fn in os.listdir(d):
            fp = os.path.join(d, fn)
            if os.path.isfile(fp):
                total += os.path.getsize(fp)
                n += 1
        out.append({"dir": f"res/{name}", "files": n, "gb": round(total / 1e9, 2)})
    return out
__all__ = [name for name in globals() if not name.startswith("__")]
