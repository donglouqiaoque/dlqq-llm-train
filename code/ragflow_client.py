# -*- coding: utf-8 -*-
r"""RAGFlow 连接配置与 HTTP API 客户端。

只使用标准库。配置保存在 .cache/ragflow.json：
    base_url     RAGFlow 服务地址，例如 http://127.0.0.1
    port         HTTP API 端口，默认 9380
    api_key_env  API Key 的环境变量名，默认 RAGFLOW_API_KEY
    timeout      请求超时秒数
    top_k        检索返回片段数
    dataset_ids  默认检索的知识库 ID 列表

API Key 不写入配置文件、不存浏览器；请求时从当前进程的环境变量读取。
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import common

LOCK = threading.RLock()
CACHE_DIR = os.path.join(common.find_root(), ".cache")
CONFIG_FILE = os.path.join(CACHE_DIR, "ragflow.json")
TRACE_FILE = os.path.join(CACHE_DIR, "ragflow-trace.jsonl")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TRACE_LIMIT = 200

DEFAULTS = {
    "base_url": "http://127.0.0.1",
    "port": 9380,
    "api_key_env": "RAGFLOW_API_KEY",
    "timeout": 30,
    "top_k": 5,
    "dataset_ids": [],
    "llm_model": "",
    "workflow": {
        "rewrite": True,
        "original": True,
        "decompose": True,
        "max_subqueries": 4,
        "rerank": True,
        "rerank_fallback": True,
        "min_similarity": 0.3,
        "thinking": "auto",
        "max_attempts": 2,
    },
}


class RAGFlowError(Exception):
    """RAGFlow 连接或 API 返回错误。"""


def _ensure_cache():
    os.makedirs(CACHE_DIR, exist_ok=True)
    common.hide_dir(CACHE_DIR)


def _int(value, default, low, high):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _float(value, default, low, high):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _bool(value, default=True):
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text in ("1", "true", "on", "yes"):
        return True
    if text in ("0", "false", "off", "no"):
        return False
    return default


def _normalize_base(base_url, port):
    """把用户填写的地址/端口规范化成不带 /api/v1 的根地址。"""
    raw = str(base_url or "").strip()
    if not raw:
        raw = DEFAULTS["base_url"]
    if "://" not in raw:
        raw = "http://" + raw
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise RAGFlowError("RAGFlow 地址不合法，请填写 http://主机 或 https://主机")
    try:
        url_port = parts.port
    except ValueError as e:
        raise RAGFlowError("RAGFlow 地址端口不合法") from e
    path = parts.path.rstrip("/")
    if path.endswith("/api/v1"):
        path = path[:-7].rstrip("/")
    # URL 明确带有端口时以 URL 为准；否则使用单独的端口字段。
    netloc = parts.netloc
    has_port = url_port is not None
    if not has_port:
        netloc = parts.hostname
        if ":" in netloc and not netloc.startswith("["):
            netloc = "[" + netloc + "]"
        netloc += ":" + str(_int(port, DEFAULTS["port"], 1, 65535))
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, "", "")).rstrip("/")


def normalize_config(data=None, existing=None):
    """合并并校验配置；API Key 只保存环境变量名。"""
    data = data if isinstance(data, dict) else {}
    old = existing if isinstance(existing, dict) else {}
    merged = dict(DEFAULTS)
    merged.update(old)
    for key in ("base_url", "port", "api_key_env", "timeout", "top_k",
                "dataset_ids", "llm_model"):
        if key in data:
            merged[key] = data[key]
    base_url = str(merged.get("base_url") or DEFAULTS["base_url"]).strip()
    port = _int(merged.get("port"), DEFAULTS["port"], 1, 65535)
    timeout = _int(merged.get("timeout"), DEFAULTS["timeout"], 1, 120)
    top_k = _int(merged.get("top_k"), DEFAULTS["top_k"], 1, 100)
    api_key_env = str(merged.get("api_key_env") or DEFAULTS["api_key_env"]).strip()
    if not ENV_NAME_RE.fullmatch(api_key_env):
        raise RAGFlowError("API Key 环境变量名不合法，例如 RAGFLOW_API_KEY")
    dataset_ids = merged.get("dataset_ids") or []
    if not isinstance(dataset_ids, list):
        dataset_ids = []
    dataset_ids = [str(x).strip() for x in dataset_ids if str(x).strip()]
    llm_model = str(merged.get("llm_model") or "").strip()
    old_workflow = old.get("workflow") if isinstance(old.get("workflow"), dict) else {}
    raw_workflow = data.get("workflow") if isinstance(data.get("workflow"), dict) else {}
    workflow = dict(DEFAULTS["workflow"])
    workflow.update(old_workflow)
    workflow.update(raw_workflow)
    workflow = {
        "rewrite": _bool(workflow.get("rewrite"), True),
        "original": _bool(workflow.get("original"), True),
        "decompose": _bool(workflow.get("decompose"), True),
        "max_subqueries": _int(workflow.get("max_subqueries"), 4, 1, 6),
        "rerank": _bool(workflow.get("rerank"), True),
        "rerank_fallback": _bool(workflow.get("rerank_fallback"), True),
        "min_similarity": _float(workflow.get("min_similarity"), 0.3, 0.0, 1.0),
        "thinking": str(workflow.get("thinking") or "auto").strip().lower(),
        "max_attempts": _int(workflow.get("max_attempts"), 2, 1, 5),
    }
    if workflow["thinking"] not in (
            "auto", "default", "off", "low", "medium", "high"):
        workflow["thinking"] = "auto"
    if not workflow["rewrite"] and not workflow["original"]:
        # 至少保留一种检索查询，否则工作流没有可执行的检索入口。
        workflow["original"] = True
    # 只校验地址并保存规范化形式，避免 URL 带 /api/v1 时拼接重复。
    base_url = _normalize_base(base_url, port)
    return {
        "base_url": base_url,
        "port": port,
        "api_key_env": api_key_env,
        "timeout": timeout,
        "top_k": top_k,
        "dataset_ids": dataset_ids,
        "llm_model": llm_model,
        "workflow": workflow,
    }


def load_config():
    with LOCK:
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            raw = {}
    return normalize_config(raw)


def save_config(data):
    with LOCK:
        try:
            with open(CONFIG_FILE, encoding="utf-8") as f:
                existing = json.load(f)
        except (OSError, ValueError):
            existing = {}
        cfg = normalize_config(data, existing)
        _ensure_cache()
        tmp = CONFIG_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, CONFIG_FILE)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
    return cfg


def public_config(cfg=None):
    cfg = cfg or load_config()
    env_name = cfg.get("api_key_env") or DEFAULTS["api_key_env"]
    return {
        "base_url": cfg.get("base_url") or DEFAULTS["base_url"],
        "port": cfg.get("port") or DEFAULTS["port"],
        "api_key_env": env_name,
        "env_ready": bool(str(os.environ.get(env_name) or "").strip()),
        "timeout": cfg.get("timeout") or DEFAULTS["timeout"],
        "top_k": cfg.get("top_k") or DEFAULTS["top_k"],
        "dataset_ids": cfg.get("dataset_ids") or [],
        "llm_model": str(cfg.get("llm_model") or ""),
        "workflow": dict(cfg.get("workflow") or DEFAULTS["workflow"]),
    }


def append_trace(entry):
    """追加一条检索流程日志；写盘失败不影响检索本身。"""
    if not isinstance(entry, dict):
        return False
    try:
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return False
    with LOCK:
        try:
            _ensure_cache()
            lines = []
            try:
                with open(TRACE_FILE, "r", encoding="utf-8") as f:
                    lines = [x for x in f if x.strip()]
            except OSError:
                lines = []
            lines = (lines + [line + "\n"])[-TRACE_LIMIT:]
            tmp = TRACE_FILE + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.writelines(lines)
                os.replace(tmp, TRACE_FILE)
            finally:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass
            return True
        except OSError:
            return False


def load_traces(limit=50):
    """按时间倒序返回最近的检索流程日志。"""
    try:
        limit = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        limit = 50
    with LOCK:
        try:
            with open(TRACE_FILE, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except OSError:
            return []
    out = []
    for line in lines[-limit:]:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    out.reverse()
    return out


def clear_traces():
    with LOCK:
        try:
            if os.path.exists(TRACE_FILE):
                os.remove(TRACE_FILE)
            return True
        except OSError:
            return False


def resolve_api_key(cfg):
    """从当前进程环境变量读取 API Key；缺失时给出明确错误。"""
    env_name = str(cfg.get("api_key_env") or DEFAULTS["api_key_env"]).strip()
    api_key = str(os.environ.get(env_name) or "").strip()
    if not api_key:
        raise RAGFlowError(f"环境变量 {env_name} 未设置，无法连接 RAGFlow")
    return api_key


def probe(cfg=None, timeout=4):
    """环境页「检测环境」用：检查 RAGFlow 配置、环境变量和数据集连通性。

    不抛异常；返回状态供 UI 展示。没有环境变量时不会发网络请求。
    """
    cfg = cfg or load_config()
    public = public_config(cfg)
    out = {
        "ok": False,
        "status": "unknown",
        "reachable": False,
        "dataset_count": 0,
        "datasets": [],
        "error": "",
        "base_url": public.get("base_url") or DEFAULTS["base_url"],
        "port": public.get("port") or DEFAULTS["port"],
        "api_key_env": public.get("api_key_env") or DEFAULTS["api_key_env"],
        "env_ready": bool(public.get("env_ready")),
    }
    if not out["env_ready"]:
        out["status"] = "no_key"
        out["error"] = f"环境变量 {out['api_key_env']} 未设置"
        return out
    probe_cfg = dict(cfg)
    try:
        probe_cfg["timeout"] = max(1, min(int(timeout or 4), 15))
        datasets = list_datasets(probe_cfg)
    except RAGFlowError as e:
        out["status"] = "error"
        out["error"] = str(e)
        return out
    except (OSError, TypeError, ValueError) as e:
        out["status"] = "error"
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    out.update({
        "ok": True,
        "status": "ok",
        "reachable": True,
        "dataset_count": len(datasets),
        "datasets": [
            {"id": str(item.get("id") or ""),
             "name": str(item.get("name") or item.get("id") or "")}
            for item in datasets if isinstance(item, dict) and item.get("id")
        ],
        "error": "",
    })
    out["dataset_count"] = len(out["datasets"])
    return out


def _api_url(cfg, path):
    base = _normalize_base(cfg.get("base_url"), cfg.get("port"))
    return base + "/api/v1/" + str(path).lstrip("/")


def _request(cfg, path, payload=None):
    url = _api_url(cfg, path)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    headers["Authorization"] = "Bearer " + resolve_api_key(cfg)
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    timeout = _int(cfg.get("timeout"), DEFAULTS["timeout"], 1, 120)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        message = ""
        try:
            parsed = json.loads(raw)
            message = str(parsed.get("message") or parsed.get("error") or "")
        except (ValueError, AttributeError):
            message = raw[:300]
        raise RAGFlowError(f"RAGFlow HTTP {e.code}：{message or e.reason}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RAGFlowError(f"无法连接 RAGFlow：{getattr(e, 'reason', e)}") from e
    try:
        body = json.loads(raw)
    except ValueError as e:
        raise RAGFlowError("RAGFlow 返回的不是 JSON") from e
    if not isinstance(body, dict):
        raise RAGFlowError("RAGFlow 返回格式不合法")
    code = body.get("code")
    if code not in (None, 0, "0"):
        raise RAGFlowError(str(body.get("message") or f"RAGFlow 错误码 {code}"))
    # RAGFlow 的认证/业务错误有时仍是 HTTP 200 + code=0 + data=false。
    if body.get("data") is False:
        raise RAGFlowError(str(body.get("message") or "RAGFlow 请求未授权或失败"))
    return body


def list_datasets(cfg):
    body = _request(cfg, "datasets?page=1&page_size=100")
    data = body.get("data")
    if isinstance(data, dict):
        data = data.get("datasets") or data.get("data") or []
    if not isinstance(data, list):
        data = []
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        did = item.get("id") or item.get("dataset_id") or item.get("datasetId")
        name = item.get("name") or item.get("title") or str(did or "")
        if did:
            out.append({"id": str(did), "name": str(name)})
    return out


def retrieve(cfg, question, dataset_ids=None, top_k=None):
    question = str(question or "").strip()
    if not question:
        raise RAGFlowError("检索问题不能为空")
    ids = [str(x) for x in (dataset_ids or []) if str(x).strip()]
    page_size = _int(top_k or cfg.get("top_k"), DEFAULTS["top_k"], 1, 100)
    payload = {
        "question": question,
        "page": 1,
        "page_size": page_size,
        "similarity_threshold": 0.2,
        "keywords_similarity_weight": 0.7,
        "knn_top_k": 1024,
    }
    if ids:
        payload["dataset_ids"] = ids
    # 检索比连接探测慢得多，至少要给 30 秒；用户配置更高时尊重用户值。
    retrieval_timeout = max(
        30, _int(cfg.get("timeout"), DEFAULTS["timeout"], 1, 120))
    retrieval_cfg = dict(cfg)
    retrieval_cfg["timeout"] = retrieval_timeout
    try:
        body = _request(retrieval_cfg, "retrieval", payload)
    except RAGFlowError as e:
        # RAGFlow 的检索要跑向量召回和可选 rerank，冷启动时可能超过
        # 连接探测用的短超时；超时后只重试一次，并放宽到至少 60 秒。
        if "timed out" not in str(e).lower() and \
                "timeout" not in str(e).lower():
            raise
        retry_cfg = dict(cfg)
        retry_cfg["timeout"] = max(60, retrieval_timeout * 2)
        try:
            body = _request(retry_cfg, "retrieval", payload)
        except RAGFlowError as retry_error:
            raise RAGFlowError(
                f"{retry_error}（检索超时，已自动重试一次；"
                "可在 RAG 配置把超时调大，例如 60 秒）") from retry_error
    data = body.get("data")
    if isinstance(data, dict):
        chunks = data.get("chunks") or []
    elif isinstance(data, list):
        chunks = data
    else:
        chunks = []
    out = []
    for item in chunks:
        if not isinstance(item, dict):
            continue
        out.append({
            "content": str(item.get("content") or item.get("content_with_weight") or ""),
            "document": str(item.get("document_keyword") or item.get("document_name") or
                            item.get("document_id") or ""),
            "dataset": str(item.get("dataset_name") or item.get("dataset_id") or ""),
            "similarity": item.get("similarity"),
            "term_similarity": item.get("term_similarity"),
            "vector_similarity": item.get("vector_similarity"),
        })
    return out
