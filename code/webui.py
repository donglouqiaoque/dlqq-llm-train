# -*- coding: utf-8 -*-
r"""本地 WebUI 服务
================================================================
一个进程同时提供：静态页面（web\）、JSON API、SSE 事件流，并管理所有子进程。

启动（一般由 .runtime\start.bat 调用）：
    .runtime\python\python.exe code\webui.py              # 默认 49134，端口被占用会提示输入
    .runtime\python\python.exe code\webui.py --port 8080  # 指定端口
    .runtime\python\python.exe code\webui.py --no-browser # 不开浏览器

生命周期：
    · 关掉 start.bat 的 cmd 窗口 = 退出，所有子进程一起结束；
    · 关浏览器标签不影响任何进程，重新访问控制台打印的地址即可。

安全：只绑 127.0.0.1；API 需要启动时生成的一次性 token（地址里带 ?t=）。
"""
import argparse
import atexit
import base64
import codecs
import concurrent.futures
import ctypes
import datetime
import hashlib
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import common                                                     # noqa: E402
import dsh_session_import                                         # noqa: E402
import ollama_client as ollama                                    # noqa: E402
import mcp_client                                                 # noqa: E402
import openai_client                                              # noqa: E402

common.setup_stdio()
ROOT = common.find_root()
WEB_DIR = os.path.join(ROOT, "web")
LOGO_PATH = os.path.join(ROOT, ".runtime", "logo.ico")
CACHE_DIR = os.path.join(ROOT, ".cache")
DEFAULT_WORKSPACE_DIR = os.path.join(ROOT, ".runtime", "default_workspace")
LOG_DIR = os.path.join(CACHE_DIR, "train-logs")
OLLAMA_URL_FILE = os.path.join(CACHE_DIR, "ollama_url.txt")
MCP_CONFIG_FILE = os.path.join(CACHE_DIR, "mcp_servers.json")
MCP_STATUS_FILE = os.path.join(CACHE_DIR, "mcp_status.json")
MCP_LOCK = threading.Lock()
MCP_STATUS_LOCK = threading.RLock()
MCP_CLIENTS = {}
MCP_CLIENTS_LOCK = threading.RLock()
MCP_RECONNECT_BASE = 0.5
MCP_RECONNECT_MAX = 30.0
MCP_HEALTH_INTERVAL = 2.0
MCP_MONITOR_INTERVAL = 0.5
MCP_MONITOR_STOP = threading.Event()
MCP_MONITOR_THREAD = None
MCP_RECONNECTING = set()
OPENAI_CONFIG_FILE = os.path.join(CACHE_DIR, "openai_apis.json")
OPENAI_STATUS_FILE = os.path.join(CACHE_DIR, "openai_status.json")
OPENAI_MODEL_OVERRIDES_FILE = os.path.join(CACHE_DIR, "openai_model_overrides.json")
WORKSPACE_FILE = os.path.join(CACHE_DIR, "workspaces.json")
LEGACY_WORKSPACE_FILE = os.path.join(CACHE_DIR, "workspace.json")
SESSIONS_DIR = CACHE_DIR
SESSION_LOCK = threading.RLock()
# 输入区粘贴/选择的文本文件先落到 .cache，再把绝对路径追加到用户消息末尾。
# 浏览器拿不到原始绝对路径，只能由服务端生成缓存路径；目录按会话隔离，方便删除时清理。
ATTACHMENT_DIR = os.path.join(CACHE_DIR, "attachments")
ATTACHMENT_EXTS = (".txt", ".md")
ATTACHMENT_MAX_BYTES = 1024 * 1024
ATTACHMENT_MAX_AGE = 7 * 24 * 3600
ATTACHMENT_PRUNE_AT = 0.0
# DSH 会话导入：媒体单独存放，会话 JSON 只保存 URL，避免图片重复膨胀。
DSH_IMPORT_DIR = os.path.join(CACHE_DIR, "dsh_imports")
DSH_IMPORT_MAX_ZIP = 320 * 1024 * 1024
DSH_MEDIA_PREFIX = "/session-media/"
# Agent 运行时 sidecar：仿 DSH 的 checkpoint，在每个模型/工具步骤边界把当前
# model_history 原子写盘；进程被强杀时下一次请求可以据此恢复。
AGENT_RUNTIME_DIR = os.path.join(CACHE_DIR, "agent_runtime")
# 正在运行的 Agent 会话收件箱：插话在步骤边界注入；空闲会话由前端转为排队。
AGENT_INBOX = {}
AGENT_INBOX_LOCK = threading.Lock()
STATE = {"token": "", "started": time.time(), "train": None, "server": None}


def ensure_cache_dir():
    os.makedirs(CACHE_DIR, exist_ok=True)
    common.hide_dir(CACHE_DIR)


def _canonical_path(path):
    return os.path.abspath(os.path.expanduser(str(path or ROOT)))


def workspace_id(path=None):
    return hashlib.sha256(
        os.path.normcase(_canonical_path(path or ROOT)).encode("utf-8")
    ).hexdigest()[:16]


def legacy_workspace_id():
    """旧版 workspace_id 没有 normcase；用于兼容旧会话文件。"""
    return hashlib.sha256(os.path.abspath(ROOT).encode("utf-8")).hexdigest()[:16]


def ensure_session_dir():
    ensure_cache_dir()
    return workspace_id(), CACHE_DIR


def _new_workspace(path, title=""):
    canonical = _canonical_path(path)
    now = time.time()
    return {
        "id": workspace_id(canonical),
        "path": canonical,
        "title": str(title or os.path.basename(canonical) or canonical)[:80],
        "created_at": now,
        "updated_at": now,
    }


def _default_workspace_dir():
    os.makedirs(DEFAULT_WORKSPACE_DIR, exist_ok=True)
    return DEFAULT_WORKSPACE_DIR


def _default_workspace_record():
    return _new_workspace(_default_workspace_dir(), "默认工作区")


def _normalize_workspace_registry(data):
    """确保注册表始终有默认工作区；旧工程根工作区迁移到 .runtime/default_workspace。"""
    changed = False
    if not isinstance(data, dict):
        data = {}
        changed = True
    if not isinstance(data.get("workspaces"), list):
        data["workspaces"] = []
        changed = True
    workspaces = []
    for w in data["workspaces"]:
        if not isinstance(w, dict) or not w.get("id") or not w.get("path"):
            changed = True
            continue
        workspaces.append(w)
    data["workspaces"] = workspaces
    default_dir = os.path.normcase(_default_workspace_dir())
    root_dir = os.path.normcase(_canonical_path(ROOT))
    default_ws = None
    root_ws = None
    for w in workspaces:
        path = os.path.normcase(_canonical_path(w.get("path")))
        if path == default_dir:
            default_ws = w
        elif path == root_dir:
            root_ws = w
    if default_ws is None:
        if root_ws is not None:
            root_ws["path"] = _canonical_path(DEFAULT_WORKSPACE_DIR)
            root_ws["title"] = "默认工作区"
            root_ws["updated_at"] = time.time()
            default_ws = root_ws
        else:
            default_ws = _default_workspace_record()
            data["workspaces"].append(default_ws)
        changed = True
    if not isinstance(data.get("last_agent_session"), dict):
        data["last_agent_session"] = {}
        changed = True
    if data.get("last_agent_workspace") != default_ws.get("id"):
        if data.get("last_agent_workspace") not in {
                w.get("id") for w in data["workspaces"]}:
            data["last_agent_workspace"] = default_ws.get("id")
            changed = True
    return data, changed


def load_workspace_registry():
    ensure_cache_dir()
    data = None
    legacy = False
    for path in (WORKSPACE_FILE, LEGACY_WORKSPACE_FILE):
        try:
            with open(path, "r", encoding="utf-8") as f:
                candidate = json.load(f)
            if isinstance(candidate, dict):
                data = candidate
                legacy = path == LEGACY_WORKSPACE_FILE
                if isinstance(candidate.get("workspaces"), list):
                    break
                if candidate.get("path") and candidate.get("id"):
                    break
        except (OSError, ValueError):
            continue
    if isinstance(data, dict) and isinstance(data.get("workspaces"), list):
        workspaces = [w for w in data["workspaces"]
                      if isinstance(w, dict) and w.get("id") and w.get("path")]
        data["workspaces"] = workspaces
    elif isinstance(data, dict) and data.get("path") and data.get("id"):
        # 迁移旧的单工作区 workspace.json
        w = _new_workspace(data["path"], data.get("title") or "")
        w["id"] = data["id"]
        last = data.get("last_session")
        last = last if isinstance(last, dict) else {}
        data = {"workspaces": [w],
                "last_chat_session": str(last.get("chat") or ""),
                "last_agent_session": ({w["id"]: str(last["agent"])}
                                       if last.get("agent") else {}),
                "last_agent_workspace": w["id"]}
    else:
        data = {"workspaces": [], "last_chat_session": "",
                "last_agent_session": {}, "last_agent_workspace": ""}
    data, changed = _normalize_workspace_registry(data)
    if changed or legacy:
        save_workspace_registry(data)
    return data


def save_workspace_registry(data):
    ensure_cache_dir()
    with SESSION_LOCK:
        with open(WORKSPACE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


def remember_last_session(sid, kind, workspace_id=""):
    """更新“最后活跃会话”；后台轮次落盘不走前端保存时也必须更新。"""
    sid = str(sid or "").strip()
    if not sid:
        return
    try:
        reg = load_workspace_registry()
        if kind == "chat":
            reg["last_chat_session"] = sid
        else:
            wid = str(workspace_id or "").strip()
            if not wid:
                data = load_session(sid) or {}
                wid = str(data.get("workspace_id") or "").strip()
            if not wid:
                wid = str((default_workspace(reg) or {}).get("id") or "")
            if not wid:
                return
            last = reg.get("last_agent_session")
            if not isinstance(last, dict):
                last = {}
            last[wid] = sid
            reg["last_agent_session"] = last
            reg["last_agent_workspace"] = wid
        save_workspace_registry(reg)
    except (OSError, TypeError, ValueError):
        pass


def default_workspace(registry=None):
    reg = registry or load_workspace_registry()
    default_dir = os.path.normcase(_canonical_path(DEFAULT_WORKSPACE_DIR))
    for w in reg.get("workspaces") or []:
        if os.path.normcase(_canonical_path(w.get("path"))) == default_dir:
            return w
    workspaces = reg.get("workspaces") or []
    return workspaces[0] if workspaces else _default_workspace_record()


def find_workspace(wid):
    for w in load_workspace_registry().get("workspaces") or []:
        if w.get("id") == wid:
            return w
    return None


def add_workspace(path, title=""):
    canonical = _canonical_path(path)
    if not os.path.isdir(canonical):
        raise ValueError("工作区路径不存在或不是目录")
    if ".dlqq" in canonical.lower().split(os.sep):
        raise ValueError("不能把 .dlqq 目录作为工作区")
    reg = load_workspace_registry()
    for w in reg.get("workspaces") or []:
        if os.path.normcase(_canonical_path(w.get("path"))) == os.path.normcase(canonical):
            return w
    w = _new_workspace(canonical, title)
    w["id"] = workspace_id(canonical)
    reg.setdefault("workspaces", []).append(w)
    save_workspace_registry(reg)
    return w


def pick_workspace_folder():
    """在 WebUI 所在桌面弹出原生目录选择框，返回绝对路径。"""
    if os.name != "nt":
        raise ValueError("当前系统不支持原生目录选择")
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "Add-Type -AssemblyName System.Windows.Forms;"
        "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
        "$d.Description='选择 Agent 工作区目录';"
        "$d.ShowNewFolderButton=$true;"
        "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK)"
        "{[Console]::Out.Write($d.SelectedPath)}"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-Command", script],
        capture_output=True, timeout=300, creationflags=flags)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(err or "目录选择窗口打开失败")
    path = proc.stdout.decode("utf-8", errors="replace").strip()
    if not path:
        return None
    if not os.path.isdir(path):
        raise ValueError("选择的目录不存在")
    return _canonical_path(path)


def rename_workspace(wid, title):
    reg = load_workspace_registry()
    for w in reg.get("workspaces") or []:
        if w.get("id") == wid:
            w["title"] = str(title or "").strip()[:80] or os.path.basename(w.get("path") or "")
            w["updated_at"] = time.time()
            save_workspace_registry(reg)
            return w
    return None


def _move_workspace_sessions(old_wid, target_wid):
    """把某工作区的 Agent 会话迁到默认工作区，返回被移动的会话 id。"""
    moved = []
    try:
        names = [n for n in os.listdir(SESSIONS_DIR)
                 if n.startswith("session-") and n.endswith(".json")]
    except OSError:
        return moved
    for name in names:
        sid = name[len("session-"):-5]
        data = load_session(sid)
        if not isinstance(data, dict):
            continue
        if (data.get("kind") or "chat") != "agent":
            continue
        if str(data.get("workspace_id") or "") != old_wid:
            continue
        data["workspace_id"] = target_wid
        data["updated_at"] = time.time()
        path = _session_path(sid)
        if not path:
            continue
        try:
            tmp = path + ".move.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            moved.append(sid)
        except OSError:
            try:
                os.remove(path + ".move.tmp")
            except OSError:
                pass
    return moved


def delete_workspace(wid, confirm_name=None, confirm_path=None):
    reg = load_workspace_registry()
    default = default_workspace(reg)
    if not default or wid == default.get("id"):
        return False
    target = None
    for w in reg.get("workspaces") or []:
        if w.get("id") == wid:
            target = w
            break
    if not target:
        return False
    if confirm_name is not None or confirm_path is not None:
        if confirm_name is None or confirm_path is None:
            return False
        expected = str(target.get("title") or "").strip() \
            or os.path.basename(str(target.get("path") or "")) or wid
        expected_path = os.path.normcase(os.path.normpath(
            str(target.get("path") or "")))
        actual_path = os.path.normcase(os.path.normpath(
            str(confirm_path or "").strip()))
        if (str(confirm_name or "").strip() != expected or
                actual_path != expected_path):
            return False
    # 工作区移除前先把会话迁到默认工作区，避免会话变成不可见的孤儿。
    moved = _move_workspace_sessions(wid, default.get("id"))
    before = len(reg.get("workspaces") or [])
    reg["workspaces"] = [w for w in reg.get("workspaces") or []
                         if w.get("id") != wid]
    if len(reg["workspaces"]) == before:
        return False
    last = reg.get("last_agent_session")
    if isinstance(last, dict):
        last.pop(wid, None)
        if moved and not last.get(default.get("id")):
            last[default.get("id")] = moved[-1]
        reg["last_agent_session"] = last
    if reg.get("last_agent_workspace") == wid:
        reg["last_agent_workspace"] = default.get("id")
    save_workspace_registry(reg)
    return True


def load_workspace():
    """兼容旧接口：返回默认工作区及最近会话。"""
    reg = load_workspace_registry()
    w = dict(default_workspace(reg))
    w["last_session"] = {
        "chat": reg.get("last_chat_session") or "",
        "agent": (reg.get("last_agent_session") or {}).get(w.get("id")) or "",
    }
    return w


def save_workspace(data):
    """兼容旧调用；现代码统一写 workspaces 注册表。"""
    if isinstance(data, dict) and isinstance(data.get("workspaces"), list):
        save_workspace_registry(data)
        return
    if isinstance(data, dict) and data.get("path"):
        w = _new_workspace(data["path"], data.get("title") or "")
        w["id"] = data.get("id") or w["id"]
        save_workspace_registry({"workspaces": [w],
                                 "last_chat_session": "",
                                 "last_agent_session": {},
                                 "last_agent_workspace": w["id"]})


def _session_id(value):
    text = str(value or "").strip()
    if re.fullmatch(r"[0-9a-f]{32}", text):
        return text
    return ""


def _session_path(sid):
    ws, d = ensure_session_dir()
    clean = _session_id(sid)
    if not clean:
        return None
    return os.path.join(d, "session-" + clean + ".json")


def _attachment_dir(sid):
    clean = _session_id(sid)
    if not clean:
        return None
    return os.path.join(ATTACHMENT_DIR, clean)


def _remove_attachment_folder(folder):
    if not folder:
        return
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        try:
            os.remove(os.path.join(folder, name))
        except OSError:
            pass
    try:
        os.rmdir(folder)
    except OSError:
        pass


def cleanup_attachments(sid):
    """删除会话时一并清掉该会话的附件缓存；失败不影响会话删除。"""
    _remove_attachment_folder(_attachment_dir(sid))


def _prune_attachments_once():
    """附件只是缓存：进程内每小时清一次超过 7 天的会话目录。"""
    global ATTACHMENT_PRUNE_AT
    now = time.time()
    if now - ATTACHMENT_PRUNE_AT < 3600:
        return
    ATTACHMENT_PRUNE_AT = now
    try:
        names = os.listdir(ATTACHMENT_DIR)
    except OSError:
        return
    for name in names:
        folder = os.path.join(ATTACHMENT_DIR, name)
        try:
            if not os.path.isdir(folder):
                continue
            if now - os.path.getmtime(folder) < ATTACHMENT_MAX_AGE:
                continue
        except OSError:
            continue
        _remove_attachment_folder(folder)


def save_attachment(session_id, name, content):
    """把浏览器上传的文本写入 .cache/attachments/<会话>/<uuid>.<ext>。

    文件名只用于展示和决定扩展名，不参与路径拼接；只接受 UTF-8 文本。
    """
    folder = _attachment_dir(session_id)
    if not folder:
        raise ValueError("会话 ID 不合法")
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    ext = os.path.splitext(base)[1].lower()
    if ext not in ATTACHMENT_EXTS:
        raise ValueError("只支持 .txt / .md 文本文件")
    text = content if isinstance(content, str) else ""
    raw = text.encode("utf-8")
    if len(raw) > ATTACHMENT_MAX_BYTES:
        raise ValueError("文本文件不能超过 1MB")
    ensure_cache_dir()
    _prune_attachments_once()
    os.makedirs(folder, exist_ok=True)
    filename = uuid.uuid4().hex + ext
    path = os.path.join(folder, filename)
    # newline="" 保留原始换行，避免把用户文件里的 LF 改写成本机 CRLF。
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return {"path": os.path.abspath(path), "name": base or filename,
            "size": len(raw), "ext": ext}


def _dsh_import_media_dir(sid):
    clean = _session_id(sid)
    if not clean:
        return ""
    return os.path.join(DSH_IMPORT_DIR, clean, "media")


def cleanup_dsh_import(sid):
    """删除导入会话时一并清理独立 media 目录；失败不影响会话删除。"""
    clean = _session_id(sid)
    if not clean:
        return
    folder = os.path.join(DSH_IMPORT_DIR, clean)
    if os.path.isdir(folder):
        shutil.rmtree(folder, ignore_errors=True)


def _dsh_workspace_for_cwd(path):
    """按 DSH 会话 header.cwd 查找已有 WebUI 工作区；只做路径匹配。"""
    raw = str(path or "").strip()
    if not raw:
        return None
    target = os.path.normcase(_canonical_path(raw))
    for workspace in load_workspace_registry().get("workspaces") or []:
        try:
            current = os.path.normcase(_canonical_path(workspace.get("path")))
        except OSError:
            continue
        if current == target:
            return workspace
    return None


def _dsh_media_file(sid, name):
    """解析 /session-media/<sid>/<name>，名字必须是安全单段文件名。"""
    clean = _session_id(sid)
    filename = str(name or "")
    if not clean or not re.fullmatch(r"[A-Za-z0-9._-]+", filename):
        return None
    media_dir = os.path.abspath(_dsh_import_media_dir(clean))
    path = os.path.abspath(os.path.join(media_dir, filename))
    if os.path.dirname(path) != media_dir or not os.path.isfile(path):
        return None
    return path


def session_title(history, body_title=""):
    title = str(body_title or "").strip()
    if title:
        return title[:80]
    for msg in history or []:
        if isinstance(msg, dict) and msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, list):
                content = " ".join(str(x.get("text") or "") for x in content
                                   if isinstance(x, dict))
            # 输入区附件会以 “[附件] 路径” 追加在用户消息末尾，标题只取真正的问题。
            lines = [line for line in str(content or "").splitlines()
                     if not line.strip().startswith("[附件]")]
            text = " ".join(" ".join(lines).split())
            if text:
                return text[:40]
    return "新会话"


def list_sessions(kind=None, workspace=None):
    ws, d = ensure_session_dir()
    reg = load_workspace_registry()
    default_id = (default_workspace(reg) or {}).get("id")
    legacy_id = legacy_workspace_id()
    out = []
    try:
        names = [n for n in os.listdir(d)
                 if n.startswith("session-") and n.endswith(".json")]
    except OSError:
        return out
    with AGENT_INBOX_LOCK:
        running_ids = set(AGENT_INBOX.keys())
    for name in names:
        try:
            with open(os.path.join(d, name), "r", encoding="utf-8") as f:
                data = json.load(f)
            item_kind = data.get("kind") or "chat"
            if kind and item_kind != kind:
                continue
            if item_kind == "agent":
                # 只有真正发送过用户消息的 Agent 会话才出现在列表里；
                # 仅改过 MCP/模型设置的空草稿不保存、也不展示。
                if not any(isinstance(m, dict) and m.get("role") == "user"
                           for m in (data.get("history") or [])):
                    continue
            if item_kind == "agent" and workspace:
                wid = data.get("workspace_id")
                legacy_ok = (wid == legacy_id and workspace == default_id)
                if wid != workspace and not legacy_ok:
                    continue
            out.append({"id": data.get("id"), "kind": item_kind,
                        "workspace_id": data.get("workspace_id") or "",
                        "title": data.get("title") or "新会话",
                        "updated_at": data.get("updated_at") or 0,
                        "model": data.get("model") or "",
                        "empty": not (data.get("history") or
                                      data.get("model_history")),
                        "running": bool(item_kind == "agent"
                                        and data.get("id") in running_ids)})
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda x: x.get("updated_at") or 0, reverse=True)


def _agent_session_running(session_id):
    if not session_id:
        return False
    with AGENT_INBOX_LOCK:
        return session_id in AGENT_INBOX


def load_session(sid):
    path = _session_path(sid)
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _history_preview(content, limit=80):
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif block.get("type") == "image_url":
                    parts.append("[图片]")
        text = " ".join(parts)
    else:
        text = str(content or "")
    text = " ".join(text.split())
    return text[:limit]


def session_history_page(data, before=None, limit=24, turns=None):
    """只返回最近一段历史，并附带用于跳转的全部用户轮次大纲。

    turns 指定时按「用户轮次」分页：取 end 之前最近 turns 个用户消息，
    从其中最早的一条开始返回，保证一页包含完整问答而不是半截助手回答。
    """
    history = data.get("history") if isinstance(data, dict) else None
    if not isinstance(history, list):
        history = []
    total = len(history)
    try:
        limit = max(1, min(100, int(limit or 24)))
    except (TypeError, ValueError):
        limit = 24
    try:
        end = total if before is None else max(0, min(total, int(before)))
    except (TypeError, ValueError):
        end = total
    try:
        want_turns = max(0, int(turns or 0))
    except (TypeError, ValueError):
        want_turns = 0
    if want_turns > 0:
        user_indexes = [i for i, msg in enumerate(history)
                        if isinstance(msg, dict) and msg.get("role") == "user"]
        candidates = [i for i in user_indexes if i < end]
        start = 0 if len(candidates) <= want_turns else candidates[-want_turns]
    else:
        start = max(0, end - limit)
    outline = []
    for index, msg in enumerate(history):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        outline.append({
            "index": index,
            "ts": str(msg.get("ts") or ""),
            "prompt": _history_preview(msg.get("content")),
        })
    return {
        "history": history[start:end],
        "history_total": total,
        "history_start": start,
        "history_end": end,
        "history_has_more": start > 0,
        "history_outline": outline,
    }


def _strip_ui_messages(messages):
    """去掉仅用于界面分页/时间显示的字段，避免把它们发给模型。"""
    clean = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        item = {"role": msg.get("role"), "content": msg.get("content")}
        for key in ("tool_calls", "tool_call_id", "name"):
            if key in msg:
                item[key] = msg[key]
        clean.append(item)
    return clean


def _repair_interrupted_tool_results(messages, started_call_ids=None):
    """持久化中断轮次前补齐缺失的 tool 结果。

    DSH 会把已发出的工具调用和中断结果都保留在事件日志里；这里不能把
    assistant(tool_calls) 单独写进 model_history，否则下一次请求缺少配对的
    tool 消息，DeepSeek/OpenAI 会拒绝整个历史。只补内部占位，不显示到 UI。
    已开始执行和未开始执行的工具使用 DSH 的不同措辞，避免模型把可能已有
    副作用的调用当成未执行而盲目重试。
    """
    started = {str(x) for x in (started_call_ids or [])}
    started_text = (
        "The tool call was interrupted after it was recorded, but no result was "
        "durably recorded. Its outcome is unknown. Decide whether to retry from "
        "the tool semantics: retry only if the operation is read-only or idempotent; "
        "if it may have side effects, first verify external state or ask the user. "
        "Do not retry blindly."
    )
    not_started_text = (
        "The tool call was interrupted before the Harness recorded it as started. "
        "Retry it if it is still needed."
    )
    out = []
    i = 0
    total = len(messages or [])
    while i < total:
        msg = messages[i]
        out.append(msg)
        if not (isinstance(msg, dict) and msg.get("role") == "assistant"
                and isinstance(msg.get("tool_calls"), list)
                and msg["tool_calls"]):
            i += 1
            continue
        call_ids = []
        for call in msg["tool_calls"]:
            if isinstance(call, dict):
                call_id = str(call.get("id") or "")
                if call_id and call_id not in call_ids:
                    call_ids.append(call_id)
        j = i + 1
        seen = set()
        while j < total and isinstance(messages[j], dict) \
                and messages[j].get("role") == "tool":
            out.append(messages[j])
            seen.add(str(messages[j].get("tool_call_id") or ""))
            j += 1
        for call_id in call_ids:
            if call_id in seen:
                continue
            out.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": started_text if call_id in started else not_started_text,
            })
        i = j
    return out


def _media_data_url(path):
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return ""
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


def _resolve_dsh_media_messages(messages, sid):
    """把导入会话 model_history 里的 dlqq-media:// 占位换成 DataURL。

    只生成发送给上游的副本，不修改持久化的 model_history，否则会话 JSON
    会被图片 base64 重复撑大。
    """
    if not sid or not messages:
        return messages
    cache = {}
    out = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        item = dict(msg)
        content = item.get("content")
        if isinstance(content, list):
            parts = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                part = dict(part)
                if part.get("type") == "image_url":
                    image = part.get("image_url")
                    if isinstance(image, dict):
                        image = dict(image)
                        url = str(image.get("url") or "")
                        if url.startswith(dsh_session_import.MEDIA_MARKER_PREFIX):
                            name = url[len(dsh_session_import.MEDIA_MARKER_PREFIX):]
                            path = _dsh_media_file(sid, name)
                            if path:
                                if name not in cache:
                                    cache[name] = _media_data_url(path)
                                if cache[name]:
                                    image["url"] = cache[name]
                        part["image_url"] = image
                parts.append(part)
            item["content"] = parts
        out.append(item)
    return out


def merge_session_history(sid, messages, history_start=0):
    """把懒加载返回的最近历史片段和会话文件中的旧历史拼成模型输入。"""
    clean = _strip_ui_messages(messages)
    try:
        start = max(0, int(history_start or 0))
    except (TypeError, ValueError):
        start = 0
    if not sid or start <= 0:
        return clean
    data = load_session(sid)
    old = data.get("history") if isinstance(data, dict) else None
    if not isinstance(old, list) or len(old) < start:
        return clean
    return _strip_ui_messages(old[:start]) + clean


def save_session(body):
    sid = _session_id(body.get("id"))
    history = body.get("history")
    if not isinstance(history, list):
        return None
    kind = "agent" if body.get("kind") == "agent" else "chat"
    old = load_session(sid) if sid else None
    now = time.time()
    # 懒加载会话只回传最近一段；保存时必须把未加载的旧历史和这段拼回去。
    try:
        history_start = int(body.get("history_start") or 0)
    except (TypeError, ValueError):
        history_start = 0
    old_history = old.get("history") if isinstance(old, dict) else None
    if (history_start > 0 and isinstance(old_history, list)
            and len(old_history) >= history_start):
        history = old_history[:history_start] + list(history)
    # 任何空 history 保存都不能覆盖已经开始的会话，否则首轮消息可能被
    # 延迟到达的空保存清掉，表现为“新会话消失”。
    if not history and history_start == 0 and isinstance(old_history, list) \
            and old_history:
        return old
    # Agent 会话只有在真正发送过用户消息后才落盘；仅修改 MCP/模型等
    # 设置的空草稿不创建 session 文件，避免列表里堆积“新会话”。
    if kind == "agent":
        def _has_user_message(items):
            return any(isinstance(item, dict) and item.get("role") == "user"
                       for item in (items or []))
        if not _has_user_message(history):
            return old if isinstance(old, dict) else None
    if not sid:
        sid = uuid.uuid4().hex
    title = str(body.get("title") or "").strip()
    if not title and old and old.get("title") and old.get("title") != "新会话":
        # 自动保存不能把用户手动改过的会话名覆盖回首条消息。
        # “新会话”是空会话的默认名，首条消息到达后应允许重新从内容生成标题。
        title = old["title"]
    title = session_title(history, title)
    if kind == "agent":
        reg = load_workspace_registry()
        wid = str(body.get("workspace_id") or "").strip()
        if not wid and old:
            wid = str(old.get("workspace_id") or "")
        if not find_workspace(wid):
            wid = default_workspace(reg).get("id")
    else:
        wid = ""
    mcp_enabled = body.get("mcp_enabled")
    if mcp_enabled is None:
        mcp_enabled = (old or {}).get("mcp_enabled", True)
    elif isinstance(mcp_enabled, str):
        mcp_enabled = mcp_enabled.strip().lower() not in ("0", "false", "off", "no", "")
    # 会话级 MCP 服务器集合：每台服务器单独启用/禁用，并保存各自的工具勾选。
    if "mcp_servers" in body:
        raw_mcp_servers = body.get("mcp_servers")
    else:
        raw_mcp_servers = (old or {}).get("mcp_servers") or []
    mcp_servers = []
    if isinstance(raw_mcp_servers, list):
        for item in raw_mcp_servers:
            sid_item = str(item or "").strip()
            if sid_item and sid_item not in mcp_servers:
                mcp_servers.append(sid_item)
    if "mcp_tools" in body:
        raw_mcp_tools = body.get("mcp_tools")
    else:
        raw_mcp_tools = (old or {}).get("mcp_tools") or {}
    mcp_tools = {}
    if isinstance(raw_mcp_tools, dict):
        for sid_item, names in raw_mcp_tools.items():
            sid_item = str(sid_item or "").strip()
            if not sid_item or not isinstance(names, list):
                continue
            clean_names = []
            for name in names:
                name = str(name or "").strip()
                if name and name not in clean_names:
                    clean_names.append(name)
            # 空数组也要保留：区分「启用但一个工具没选」和「没有保存过工具状态」。
            mcp_tools[sid_item] = clean_names
    if "mcp_available_tools" in body:
        raw_available_tools = body.get("mcp_available_tools")
    else:
        raw_available_tools = (old or {}).get("mcp_available_tools") or {}
    mcp_available_tools = {}
    if isinstance(raw_available_tools, dict):
        for sid_item, names in list(raw_available_tools.items())[:100]:
            sid_item = str(sid_item or "").strip()
            if not sid_item or not isinstance(names, list):
                continue
            clean_names = []
            for name in names[:2000]:
                name = str(name or "").strip()
                if name and name not in clean_names:
                    clean_names.append(name)
            mcp_available_tools[sid_item] = clean_names
    server_value = str(body.get("server") or "").strip()
    if not server_value and mcp_servers:
        server_value = mcp_servers[0]
    if "queue" in body:
        raw_queue = body.get("queue")
    else:
        raw_queue = (old or {}).get("queue") or []
    queue = []
    if isinstance(raw_queue, list):
        for item in raw_queue[:100]:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, (str, list)):
                continue
            entry = {
                "text": str(item.get("text") or "")[:8000],
                "content": content,
                "ts": str(item.get("ts") or ""),
            }
            images = item.get("images")
            if isinstance(images, list):
                entry["images"] = [str(x) for x in images[:8] if isinstance(x, str)]
            queue.append(entry)
    if "tools" in body and isinstance(body.get("tools"), list):
        flat_tools = body.get("tools")
    else:
        flat_tools = []
        for sid_item in mcp_servers:
            flat_tools.extend(mcp_tools.get(sid_item) or [])
    data = {
        "id": sid,
        "workspace_id": wid,
        "kind": kind,
        "title": title,
        "created_at": (old or {}).get("created_at") or now,
        "updated_at": now,
        "history": history,
        "queue": queue,
        "config": str(body.get("config") or ""),
        "model": str(body.get("model") or ""),
        "server": server_value,
        "tools": flat_tools,
        "mcp_servers": mcp_servers,
        "mcp_tools": mcp_tools,
        "mcp_available_tools": mcp_available_tools,
        "thinking": str(body.get("thinking") or "default"),
        # 关闭 MCP 和「启用但一个工具都没选」是两种状态，必须单独保存。
        "mcp_enabled": bool(mcp_enabled),
        "model_history": ((old or {}).get("model_history")
                          if kind == "agent" else None),
        "last_usage": (old or {}).get("last_usage"),
        "last_context": ((old or {}).get("last_context")
                         if isinstance((old or {}).get("last_context"), dict)
                         else None),
        "usage_totals": (old or {}).get("usage_totals"),
        "last_time_context": (old or {}).get("last_time_context"),
        # 仿 DSH tokenMeter 的 provider usage 校准系数；普通保存不能覆盖。
        "token_scale": (old or {}).get("token_scale"),
        # 工具目录快照：下一轮用于判断新增/移除了哪些工具。
        "tool_catalog_snapshot": (
            (old or {}).get("tool_catalog_snapshot")
            if isinstance((old or {}).get("tool_catalog_snapshot"), list)
            else ((old or {}).get("tools")
                  if isinstance((old or {}).get("tools"), list) else None)),
        # Chat Completions 没有 defer_loading 工具协议；保存会话级工具
        # 声明快照，MCP 重连/重排但有效工具未变时复用同一 tools 前缀。
        "tool_snapshot": (
            (old or {}).get("tool_snapshot")
            if isinstance((old or {}).get("tool_snapshot"), dict)
            else None),
        # DSH 风格上下文快照：前端保存会话时不能覆盖后端刚写入的基线/摘要。
        "context_snapshot": (old or {}).get("context_snapshot"),
        "instruction_snapshot": (old or {}).get("instruction_snapshot"),
        # 工具触碰过的目录：下一轮仍要包含这些目录下的嵌套 AGENTS.md，
        # 否则 digest 会来回变化，导致重复注入“指令已更新”。
        "instruction_paths": (old or {}).get("instruction_paths"),
        # 系统提示词/工具定义只在首次或内容变化时显示，避免每轮重复。
        "system_prompt_hash": (old or {}).get("system_prompt_hash"),
        "tools_schema_hash": (old or {}).get("tools_schema_hash"),
        # DSH 导入元数据（原工作区、media 清单）不能在前端普通保存时丢失。
        "dsh_import": (old or {}).get("dsh_import"),
        # 旧会话一次性恢复记录也保留，方便追溯恢复过哪些中断段。
        "recovered_context": (old or {}).get("recovered_context"),
    }
    path = _session_path(sid)
    with SESSION_LOCK:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    remember_last_session(sid, kind, wid)
    return data


def delete_session(sid, confirm_workspace=None, confirm_name=None):
    path = _session_path(sid)
    if not path or not os.path.isfile(path):
        return False
    # 前端删除弹窗要求用户输入工作区名和会话名；API 也做一次校验，
    # 防止直接调用接口绕过确认。内部清理调用不传 confirm_*，保持可用。
    if confirm_workspace is not None or confirm_name is not None:
        data = load_session(sid)
        if not isinstance(data, dict):
            return False
        kind = data.get("kind") or "chat"
        if kind == "agent":
            wid = str(data.get("workspace_id") or "")
            workspace = find_workspace(wid) or {}
            expected_workspace = (str(workspace.get("title") or "").strip()
                                  or str(workspace.get("path") or "").strip()
                                  or wid or "未命名工作区")
        else:
            expected_workspace = "对话"
        expected_name = str(data.get("title") or "新会话").strip() or "新会话"
        if (str(confirm_workspace or "").strip() != expected_workspace or
                str(confirm_name or "").strip() != expected_name):
            return False
    with SESSION_LOCK:
        try:
            os.remove(path)
        except OSError:
            # 某些隐藏缓存目录不允许删除文件；清空后 list/load 会忽略它。
            try:
                with open(path, "w", encoding="utf-8"):
                    pass
            except OSError:
                return False
    cleanup_attachments(sid)
    cleanup_dsh_import(sid)
    clear_agent_checkpoint(sid)
    # 删除会话后同步清掉“最近会话”指针，否则重启会去打开一个不存在的
    # session，看起来像新会话或工作区状态丢失。
    try:
        reg = load_workspace_registry()
        changed = False
        last = reg.get("last_agent_session")
        if isinstance(last, dict):
            for wid in list(last.keys()):
                if str(last.get(wid) or "") == sid:
                    last.pop(wid, None)
                    changed = True
            if changed:
                reg["last_agent_session"] = last
        if str(reg.get("last_chat_session") or "") == sid:
            reg["last_chat_session"] = ""
            changed = True
        if changed:
            save_workspace_registry(reg)
    except (OSError, TypeError, ValueError):
        pass
    return True


def save_session_model_history(sid, messages, updates=None):
    """保存 Agent 的完整模型消息，保证下一轮仍是上一轮请求的前缀。"""
    clean = _strip_ui_messages([m for m in messages or [] if isinstance(m, dict)])
    path = _session_path(sid)
    if not path or not clean:
        return False
    with SESSION_LOCK:
        data = load_session(sid) or {"id": sid, "kind": "agent"}
        data["model_history"] = clean
        data["updated_at"] = time.time()
        if isinstance(updates, dict):
            data.update(updates)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            remember_last_session(
                sid, data.get("kind") or "agent",
                data.get("workspace_id") or "")
            return True
        except OSError:
            return False


def _agent_checkpoint_path(sid):
    sid = _session_id(sid or "")
    if not sid:
        return None
    return os.path.join(AGENT_RUNTIME_DIR, sid + ".json")


def save_agent_checkpoint(sid, messages, updates=None, started_call_ids=None):
    """仿 DSH checkpoint：在模型/工具步骤边界保存运行中的 model_history。

    不写完整 session（导入会话可达几十 MB），只写体积小得多的 messages sidecar；
    正常结束时会清理；进程被强杀时留下，下次请求由 load_agent_checkpoint 恢复。
    """
    if not sid or not isinstance(messages, list):
        return False
    path = _agent_checkpoint_path(sid)
    if not path:
        return False
    clean = _strip_ui_messages([m for m in messages if isinstance(m, dict)])
    if not clean:
        return False
    data = {
        "session_id": sid,
        "saved_at": time.time(),
        "messages": clean,
        "started_tool_calls": sorted(str(x) for x in (started_call_ids or [])),
        "updates": updates if isinstance(updates, dict) else {},
    }
    try:
        os.makedirs(AGENT_RUNTIME_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _agent_started_path(sid):
    path = _agent_checkpoint_path(sid)
    if not path:
        return None
    return path[:-5] + ".started.json" if path.endswith(".json") else path + ".started.json"


def save_agent_started_calls(sid, started_call_ids):
    """只写很小的 started 标记，避免每次工具调用都重写完整 checkpoint。"""
    path = _agent_started_path(sid or "")
    if not path:
        return
    try:
        os.makedirs(AGENT_RUNTIME_DIR, exist_ok=True)
        data = {"session_id": sid,
                "started_tool_calls": sorted(str(x) for x in (started_call_ids or []))}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        pass


def load_agent_started_calls(sid):
    path = _agent_started_path(sid or "")
    if not path:
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return data.get("started_tool_calls") if isinstance(data, dict) else []


def load_agent_checkpoint(sid):
    path = _agent_checkpoint_path(sid or "")
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        return None
    extra_started = load_agent_started_calls(sid)
    if extra_started:
        merged = set(data.get("started_tool_calls") or [])
        merged.update(str(x) for x in extra_started)
        data["started_tool_calls"] = sorted(merged)
    return data


def clear_agent_checkpoint(sid):
    for path in (_agent_checkpoint_path(sid or ""),
                 _agent_started_path(sid or "")):
        if not path:
            continue
        try:
            os.remove(path)
        except OSError:
            pass


def _messages_are_prefix(short, long):
    """判断 checkpoint 是否只是 session 已有历史的旧前缀。

    用于避免“正常结束但 checkpoint 清理失败”时把更旧的快照盖回新历史；
    崩溃留下的 checkpoint 通常会多出未保存的用户/工具消息，不是旧前缀。
    """
    if not isinstance(short, list) or not isinstance(long, list):
        return False
    if len(short) > len(long):
        return False
    for left, right in zip(short, long):
        if not isinstance(left, dict) or not isinstance(right, dict):
            return False
        for key in ("role", "content", "tool_calls", "tool_call_id"):
            if json.dumps(left.get(key), ensure_ascii=False, sort_keys=True) != \
                    json.dumps(right.get(key), ensure_ascii=False, sort_keys=True):
                return False
    return True


def _session_public_meta(data):
    """保存/改名/移动接口只回传会话元数据，避免回传整段历史或 model_history。"""
    if not isinstance(data, dict):
        return None
    return {
        "id": data.get("id"),
        "kind": data.get("kind") or "chat",
        "title": data.get("title") or "新会话",
        "workspace_id": data.get("workspace_id") or "",
        "created_at": data.get("created_at") or 0,
        "updated_at": data.get("updated_at") or 0,
        "model": data.get("model") or "",
    }


def _dsh_public_session(data):
    """导入接口只返回元数据，避免把整段历史/model_history 再传回浏览器。"""
    if not isinstance(data, dict):
        return None
    return {
        "id": data.get("id"),
        "kind": data.get("kind") or "agent",
        "title": data.get("title") or "DSH 导入会话",
        "workspace_id": data.get("workspace_id") or "",
        "created_at": data.get("created_at") or 0,
        "updated_at": data.get("updated_at") or 0,
        "dsh_import": data.get("dsh_import") or {},
    }


def import_dsh_session_archive(zip_bytes, workspace_id="", source_name=""):
    """解析并保存一份 DSH v4 导出 ZIP，返回导入统计和会话元数据。"""
    if not isinstance(zip_bytes, (bytes, bytearray)) or not zip_bytes:
        raise ValueError("ZIP 数据为空")
    if len(zip_bytes) > DSH_IMPORT_MAX_ZIP:
        raise ValueError("ZIP 超过 320MB，拒绝导入")
    sid = uuid.uuid4().hex
    media_dir = _dsh_import_media_dir(sid)
    try:
        parsed = dsh_session_import.import_dsh_zip(
            zip_bytes, sid, media_dir=media_dir)
        header = parsed.get("header") if isinstance(parsed.get("header"), dict) else {}
        cwd = str(header.get("cwd") or "").strip()
        registry = load_workspace_registry()
        target = None
        if workspace_id:
            target = find_workspace(workspace_id)
            if not target:
                raise ValueError("指定的工作区不存在")
        if target is None:
            target = _dsh_workspace_for_cwd(cwd)
        if target is None:
            target = default_workspace(registry)
        if not target:
            raise ValueError("没有可用的 WebUI 工作区")
        target_path = str(target.get("path") or "")
        created = header.get("createdAt")
        try:
            created_at = float(created) / 1000.0
        except (TypeError, ValueError):
            created_at = time.time()
        body = {
            "id": sid,
            "kind": "agent",
            "workspace_id": target.get("id") or "",
            "history": parsed.get("history") or [],
            "title": parsed.get("title") or "DSH 导入会话",
            "model": "",
            "server": "",
            "tools": [],
            "mcp_enabled": False,
            "mcp_servers": [],
            "mcp_tools": {},
            "thinking": "default",
        }
        data = save_session(body)
        if not data:
            raise ValueError("创建导入会话失败")
        model_history = parsed.get("model_history") or []
        runtime_sections = _runtime_context_sections(target_path, target.get("title") or "")
        instruction_files = _workspace_instruction_files(target_path)
        instruction_digest = _instruction_digest(instruction_files)
        meta = {
            "session_id": str(header.get("id") or ""),
            "format_version": "4",
            "original_cwd": cwd,
            "source_name": str(source_name or ""),
            "imported_at": time.time(),
            "media_files": sorted((parsed.get("media") or {}).values()),
            "stats": parsed.get("stats") or {},
            "warnings": parsed.get("warnings") or [],
        }
        updates = {
            "created_at": created_at,
            "dsh_import": meta,
            "context_snapshot": runtime_sections,
            "instruction_snapshot": instruction_digest,
            "instruction_paths": [],
            "last_time_context": time.time(),
        }
        if model_history:
            save_session_model_history(sid, model_history, updates)
        # model_history 为空时 save_session_model_history 不写；补一次元数据。
        current = load_session(sid) or {}
        if not current.get("dsh_import"):
            current.update(updates)
            path = _session_path(sid)
            with SESSION_LOCK:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(current, f, ensure_ascii=False, indent=2)
        current = load_session(sid) or data
        return {
            "ok": True,
            "session": _dsh_public_session(current),
            "workspace": target,
            "original_cwd": cwd,
            "stats": parsed.get("stats") or {},
            "warnings": parsed.get("warnings") or [],
            "media_files": len(parsed.get("media") or {}),
        }
    except Exception:
        cleanup_dsh_import(sid)
        delete_session(sid)
        raise


def rename_session(sid, title):
    path = _session_path(sid)
    if not path or not os.path.isfile(path):
        return None
    with SESSION_LOCK:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        data["title"] = str(title or "").strip()[:80] or "新会话"
        data["updated_at"] = time.time()
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            return None
    return data


def move_session(sid, workspace_id):
    """把 Agent 会话移动到另一个工作区；下一次 tools/call 自动使用新路径。"""
    data = load_session(sid)
    if not data or (data.get("kind") or "chat") != "agent":
        return None
    target = find_workspace(workspace_id)
    if not target:
        return None
    old_wid = str(data.get("workspace_id") or "")
    if old_wid == target["id"]:
        return data
    data["workspace_id"] = target["id"]
    data["updated_at"] = time.time()
    path = _session_path(sid)
    with SESSION_LOCK:
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            return None
        reg = load_workspace_registry()
        last = reg.get("last_agent_session")
        if not isinstance(last, dict):
            last = {}
        if last.get(old_wid) == sid:
            last.pop(old_wid, None)
        last[target["id"]] = sid
        reg["last_agent_session"] = last
        reg["last_agent_workspace"] = target["id"]
        save_workspace_registry(reg)
    return data




def load_ollama_url():
    try:
        with open(OLLAMA_URL_FILE, "r", encoding="utf-8") as f:
            value = f.read().strip()
        if value:
            ollama.set_base_url(value)
    except (OSError, ValueError):
        pass


def save_ollama_url(value):
    try:
        ensure_cache_dir()
        with open(OLLAMA_URL_FILE, "w", encoding="utf-8") as f:
            f.write(value or "")
    except OSError:
        pass


def _normalize_mcp_server(item, fallback_id=""):
    if not isinstance(item, dict):
        raise ValueError("MCP 配置必须是对象")
    name = str(item.get("name") or "").strip()
    if not name:
        raise ValueError("MCP 配置缺少名称")
    transport = str(item.get("transport") or "stdio").lower()
    if transport not in ("stdio", "http"):
        raise ValueError("MCP 传输只能是 stdio 或 http")
    server_id = str(item.get("id") or fallback_id or "").strip()
    if not server_id:
        server_id = "mcp-" + str(int(time.time() * 1000))
    out = {"id": server_id, "name": name, "transport": transport}
    if transport == "stdio":
        command = str(item.get("command") or "").strip()
        if not command:
            raise ValueError("STDIO 配置缺少 command")
        out.update(command=command,
                   args=str(item.get("args") or "").strip(),
                   cwd=str(item.get("cwd") or "").strip())
    else:
        url = str(item.get("url") or "").strip()
        if not url:
            raise ValueError("HTTP 配置缺少 url")
        out["url"] = url
    return out


def load_mcp_servers():
    try:
        with open(MCP_CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    servers = data.get("servers") if isinstance(data, dict) else data
    out = []
    for i, item in enumerate(servers if isinstance(servers, list) else []):
        try:
            out.append(_normalize_mcp_server(item, f"mcp-{i + 1}"))
        except ValueError:
            continue
    return out


def save_mcp_servers(servers):
    clean = []
    for i, item in enumerate(servers if isinstance(servers, list) else []):
        clean.append(_normalize_mcp_server(item, f"mcp-{i + 1}"))
    with MCP_LOCK:
        ensure_cache_dir()
        with open(MCP_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"servers": clean}, f, ensure_ascii=False, indent=2)
    mcp_reconcile()
    return clean


def _mcp_signature(server):
    return json.dumps(server, ensure_ascii=False, sort_keys=True)


def stop_mcp_client(server_id):
    with MCP_CLIENTS_LOCK:
        entry = MCP_CLIENTS.pop(server_id, None)
    if entry:
        try:
            entry["client"].close()
        except Exception:
            pass


def start_mcp_client(server, force=False):
    """返回常驻 MCP 客户端；配置变化或进程退出时重启。"""
    sid = server["id"]
    sig = _mcp_signature(server)
    with MCP_CLIENTS_LOCK:
        entry = MCP_CLIENTS.get(sid)
        if (not force and entry and entry["signature"] == sig and
                entry["client"].alive()):
            entry["state"] = "connected"
            return entry["client"]
        if entry:
            try:
                entry["client"].close()
            except Exception:
                pass
            MCP_CLIENTS.pop(sid, None)
        client = mcp_client.client_for(server, timeout=30)
        MCP_CLIENTS[sid] = {"client": client, "signature": sig,
                            "config": server, "state": "connected",
                            "attempts": 0, "next_retry": 0.0,
                            "last_health": time.time(), "last_error": ""}
        return client


def ensure_mcp_client(server):
    """Agent 取客户端时，已标记断连的连接要强制重建。"""
    with MCP_CLIENTS_LOCK:
        entry = MCP_CLIENTS.get(server["id"])
        bad = bool(entry and entry.get("state") in ("reconnecting", "failed"))
    return start_mcp_client(server, force=bad)


def mcp_entry(sid):
    with MCP_CLIENTS_LOCK:
        return MCP_CLIENTS.get(sid)


def mcp_update_status(sid, **changes):
    with MCP_STATUS_LOCK:
        status = load_mcp_status()
        entry = status.get(sid)
        if not isinstance(entry, dict):
            entry = {}
        entry.update(changes)
        status[sid] = entry
        save_mcp_status(status)
    # MCP 页面和 Agent 页面都需要在断连/重连/工具变化时立即收到通知；
    # 这里通过全局 SSE 广播，前端收到后刷新工具缓存。
    hub = globals().get("HUB")
    if hub is not None:
        payload = {"server_id": sid}
        for key in ("ok", "state", "tools", "error", "attempts", "last_error"):
            if key in changes:
                payload[key] = changes[key]
        try:
            hub.push("mcp-status", payload)
        except (RuntimeError, ValueError):
            pass


def _mcp_start_reconnect(sid, server=None):
    """立即在后台重连；同一个服务器同时只允许一个重连线程。"""
    server = server or find_mcp_server(sid)
    if not server:
        return False
    with MCP_CLIENTS_LOCK:
        if sid in MCP_RECONNECTING:
            return False
        MCP_RECONNECTING.add(sid)
    threading.Thread(target=mcp_reconnect_worker,
                     args=(sid, server, True), daemon=True).start()
    return True


def mcp_mark_unhealthy(sid, error=""):
    with MCP_CLIENTS_LOCK:
        entry = MCP_CLIENTS.get(sid)
        if not entry:
            entry = {"attempts": 0}
            MCP_CLIENTS[sid] = entry
        entry["state"] = "reconnecting"
        entry["last_error"] = str(error or "")
        entry["next_retry"] = 0.0
        attempts = int(entry.get("attempts") or 0)
        entry["attempts"] = attempts
    mcp_update_status(sid, state="reconnecting", attempts=attempts,
                      last_error=entry["last_error"], ok=False,
                      error=entry["last_error"])
    # 发现断连后立即重连，不等下一次工具调用，也不等退避计时。
    _mcp_start_reconnect(sid)


def mcp_reconnect_worker(sid, server, claimed=False):
    with MCP_CLIENTS_LOCK:
        if sid in MCP_RECONNECTING and not claimed:
            return
        MCP_RECONNECTING.add(sid)
    try:
        client = start_mcp_client(server, force=True)
        with MCP_CLIENTS_LOCK:
            entry = MCP_CLIENTS.get(sid)
            if entry:
                entry["state"] = "connected"
                entry["attempts"] = 0
                entry["next_retry"] = 0.0
                entry["last_error"] = ""
                entry["last_health"] = time.time()
        mcp_update_status(sid, state="connected", attempts=0,
                          last_error="")
        try:
            tools = client.list_tools()
            mcp_update_status(sid, ok=True, tools=_mcp_public_tools(
                server, tools), error="")
        except Exception as e:
            mcp_mark_unhealthy(sid, f"刷新工具列表失败：{type(e).__name__}: {e}")
    except Exception as e:
        with MCP_CLIENTS_LOCK:
            entry = MCP_CLIENTS.get(sid)
            if not entry:
                entry = {"attempts": 0}
                MCP_CLIENTS[sid] = entry
            attempts = int(entry.get("attempts") or 0) + 1
            entry["attempts"] = attempts
            entry["last_error"] = f"{type(e).__name__}: {e}"
            # 不永久进入 failed：MCP 可能稍后恢复，保持自动重连，最大退避 30 秒。
            entry["state"] = "reconnecting"
            entry["next_retry"] = time.time() + min(
                MCP_RECONNECT_MAX, MCP_RECONNECT_BASE * (2 ** min(attempts, 6)))
        mcp_update_status(sid, ok=False,
                          state=entry.get("state") or "reconnecting",
                          attempts=entry.get("attempts") or 0,
                          last_error=entry.get("last_error") or "",
                          error=entry.get("last_error") or "")
    finally:
        with MCP_CLIENTS_LOCK:
            MCP_RECONNECTING.discard(sid)


def mcp_supervise_loop():
    while not MCP_MONITOR_STOP.wait(MCP_MONITOR_INTERVAL):
        try:
            servers = {s["id"]: s for s in load_mcp_servers()}
        except Exception:
            continue
        for sid, server in servers.items():
            with MCP_CLIENTS_LOCK:
                entry = MCP_CLIENTS.get(sid)
            if not entry:
                _mcp_start_reconnect(sid, server)
                continue
            state = entry.get("state") or "connected"
            client = entry.get("client")
            healthy = bool(client and client.alive())
            # MCP 服务端会在工具增删时发 notifications/tools/list_changed；
            # 收到后立即重新拉取工具列表并广播，不必等断连或下一次工具调用。
            if healthy and client is not None and state == "connected":
                try:
                    notifications = client.take_notifications()
                except (AttributeError, RuntimeError, ValueError):
                    notifications = []
                if any(isinstance(item, dict) and
                       item.get("method") == "notifications/tools/list_changed"
                       for item in notifications):
                    try:
                        tools = client.list_tools()
                        mcp_update_status(
                            sid, ok=True, state="connected",
                            tools=_mcp_public_tools(server, tools), error="")
                    except Exception as e:
                        mcp_mark_unhealthy(
                            sid, f"刷新工具列表失败：{type(e).__name__}: {e}")
            # HTTP 没有进程句柄，靠主动 ping 发现断连；间隔保持很短，
            # 满足“断连后立即重连”，而不是等下一次工具调用。
            if healthy and state == "connected" and client.__class__.__name__ == "HttpMCPClient":
                now = time.time()
                if now - float(entry.get("last_health") or 0) >= MCP_HEALTH_INTERVAL:
                    try:
                        client.ping(timeout=2)
                        entry["last_health"] = now
                    except Exception as e:
                        healthy = False
                        mcp_mark_unhealthy(sid, f"{type(e).__name__}: {e}")
            if not healthy:
                if state not in ("reconnecting", "disconnected", "failed"):
                    mcp_mark_unhealthy(sid, "MCP 连接已断开")
                elif time.time() >= float(entry.get("next_retry") or 0):
                    _mcp_start_reconnect(sid, server)
                continue
            if state in ("reconnecting", "disconnected", "failed"):
                if time.time() >= float(entry.get("next_retry") or 0):
                    _mcp_start_reconnect(sid, server)


def mcp_monitor_start():
    global MCP_MONITOR_THREAD
    MCP_MONITOR_STOP.clear()
    if MCP_MONITOR_THREAD and MCP_MONITOR_THREAD.is_alive():
        return
    MCP_MONITOR_THREAD = threading.Thread(target=mcp_supervise_loop, daemon=True)
    MCP_MONITOR_THREAD.start()


def mcp_start_all():
    for server in load_mcp_servers():
        try:
            start_mcp_client(server)
        except Exception:
            pass


def mcp_reconcile():
    servers = load_mcp_servers()
    keep = {s["id"]: s for s in servers}
    with MCP_CLIENTS_LOCK:
        stale = [sid for sid, entry in MCP_CLIENTS.items()
                 if sid not in keep or
                 entry["signature"] != _mcp_signature(keep[sid])]
    for sid in stale:
        stop_mcp_client(sid)
    for server in servers:
        try:
            start_mcp_client(server)
        except Exception:
            pass


def mcp_stop_all():
    MCP_MONITOR_STOP.set()
    with MCP_CLIENTS_LOCK:
        entries = list(MCP_CLIENTS.values())
        MCP_CLIENTS.clear()
    for entry in entries:
        try:
            entry["client"].close()
        except Exception:
            pass


atexit.register(mcp_stop_all)


def find_mcp_server(server_id):
    for item in load_mcp_servers():
        if item.get("id") == server_id:
            return item
    return None


def load_mcp_status():
    try:
        with open(MCP_STATUS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_mcp_status(status):
    try:
        ensure_cache_dir()
        with MCP_LOCK:
            with open(MCP_STATUS_FILE, "w", encoding="utf-8") as f:
                json.dump(status, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _mcp_public_tools(server, tools):
    """MCP 状态里的工具统一附带模型侧稳定公共名（mcp__server__raw）。"""
    server_name = str((server or {}).get("name") or
                      (server or {}).get("id") or "")
    out = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        raw_name = str(tool.get("name") or "").strip()
        if not raw_name:
            continue
        out.append({
            "name": raw_name,
            "public_name": mcp_client.public_tool_name(server_name, raw_name),
            "description": tool.get("description") or "",
        })
    return out


def _mcp_status_one(server, timeout=20):
    try:
        client = start_mcp_client(server)
        tools = client.list_tools()
        return {"ok": True, "state": "connected",
                "tools": _mcp_public_tools(server, tools), "error": ""}
    except Exception as e:
        return {"ok": False, "tools": [], "error": f"{type(e).__name__}: {e}"}


def detect_mcp_servers():
    servers = load_mcp_servers()
    for server in servers:
        result = _mcp_status_one(server)
        if result.get("ok"):
            mcp_update_status(server["id"], ok=True, state="connected",
                              tools=result.get("tools") or [], error="")
        else:
            mcp_mark_unhealthy(server["id"],
                               result.get("error") or "MCP 检测失败")
    return load_mcp_status()


def find_mcp_status(server_id):
    return load_mcp_status().get(server_id) or {}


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
    return out


load_ollama_url()


def tail_train_log(n=400):
    """取最新一份训练日志的末尾 n 行。

    内存队列被读过就出队了，刷新页面只能补一次；日志同时落盘在 train-logs\\，
    这里直接读文件，刷新多少次都能补回历史。
    """
    try:
        # 只认训练日志的命名：<配置名>-YYYYmmdd-HHMMSS.log，
        # 排除 server- / chat- / sign- / browser-open.log 等其它日志
        names = [f for f in os.listdir(LOG_DIR)
                 if re.search(r"-\d{8}-\d{6}\.log$", f)]
    except OSError:
        return []
    if not names:
        return []
    paths = sorted((os.path.join(LOG_DIR, f) for f in names), key=os.path.getmtime)
    try:
        with open(paths[-1], encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    return lines[-n:]


def tail_train_raw(max_bytes=200000):
    """取最新训练日志尾部的原始文本（保留 CR / ANSI），给 xterm 回填。"""
    try:
        names = [f for f in os.listdir(LOG_DIR)
                 if re.search(r"-\d{8}-\d{6}\.log$", f)]
    except OSError:
        return ""
    if not names:
        return ""
    paths = sorted((os.path.join(LOG_DIR, f) for f in names), key=os.path.getmtime)
    try:
        with open(paths[-1], "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return ""
    return data.decode("utf-8", "replace")


# ==================================================================
# 子进程生命周期：Job Object 兜底
# ==================================================================
# 关掉 start.bat 的 cmd 窗口时，WebUI 可能来不及执行清理代码就被系统结束。
# 把子进程放进一个 KILL_ON_JOB_CLOSE 的 Job：WebUI 进程一消失，内核自动
# 关掉 job 句柄，job 里的训练/服务/对话进程一起被杀。--parent-pid 看门狗
# 仍然保留，两层兜底。
JOB_HANDLE = None


def _make_job_object():
    """建一个“句柄关掉就杀光里面进程”的 Job；失败返回 None（只靠看门狗）。"""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        class _Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _Io(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _Extended(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _Basic),
                ("IoInfo", _Io),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000    # KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info),
                                                ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return None
        return job
    except (AttributeError, OSError):
        return None


def _join_job(proc):
    """把刚起的子进程放进 JOB_HANDLE；失败不影响功能（看门狗仍然有效）。"""
    if not JOB_HANDLE:
        return
    try:
        ctypes.windll.kernel32.AssignProcessToJobObject(JOB_HANDLE, int(proc._handle))
    except (AttributeError, OSError):
        pass


mcp_client.set_process_hook(_join_job)


# ==================================================================
# 子进程管理
# ==================================================================
class Child:
    """一个子进程 + 读线程；退出时统一清理。"""

    def __init__(self, args, cwd=None, log_path=None, on_line=None,
                 stdin_pipe=False, raw=False, on_raw=None):
        self.args = args
        self.raw = raw
        self.on_raw = on_raw
        self.log = None
        if log_path:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            common.hide_dir(CACHE_DIR)
            # raw 模式必须原样保留 \r，不能做 Windows 的 \n -> \r\n 转换
            self.log = open(log_path, "a", encoding="utf-8", buffering=1,
                            newline="" if raw else None)
        env = os.environ.copy()
        # 所有子进程都固定在项目 Python：不加载用户 site-packages，
        # 也不把当前目录/用户 PYTHONPATH 混进 import 搜索路径。
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONSAFEPATH"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        kwargs = dict(
            cwd=cwd or ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if (stdin_pipe and not raw) else subprocess.DEVNULL,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if raw:
            # 训练日志必须保留原始 \r / ANSI；不能让文本模式做 universal-newline。
            kwargs.update(text=False, bufsize=0)
        else:
            kwargs.update(text=True, encoding="utf-8", errors="replace", bufsize=1)
        self.proc = subprocess.Popen(args, **kwargs)
        _join_job(self.proc)
        self.lines = queue.Queue(maxsize=20000)
        self.on_line = on_line
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        if self.raw:
            return self._read_raw()
        try:
            for line in self.proc.stdout:
                line = line.rstrip("\n")
                if self.log:
                    try:
                        self.log.write(line + "\n")
                    except OSError:
                        pass
                if self.on_line:
                    try:
                        self.on_line(line)
                    except Exception:
                        traceback.print_exc()
                try:
                    self.lines.put_nowait(line)
                except queue.Full:
                    pass
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.proc.stdout.close()
            except (OSError, ValueError):
                pass

    def _read_raw(self):
        """二进制读取并保留 CR；xterm.js 自己解释回车和 ANSI。"""
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            fd = self.proc.stdout.fileno()
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                text = dec.decode(chunk)
                if not text:
                    continue
                if self.log:
                    try:
                        self.log.write(text)
                        self.log.flush()
                    except OSError:
                        pass
                if self.on_raw:
                    try:
                        self.on_raw(text)
                    except Exception:
                        traceback.print_exc()
            tail = dec.decode(b"", final=True)
            if tail:
                if self.log:
                    self.log.write(tail)
                    self.log.flush()
                if self.on_raw:
                    self.on_raw(tail)
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.proc.stdout.close()
            except (OSError, ValueError):
                pass

    def send(self, obj):
        """给子进程发一行 JSON（只对 stdin_pipe=True 的进程有效）。"""
        if not self.proc.stdin:
            return False
        try:
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def alive(self):
        return self.proc.poll() is None

    def stop(self, timeout=5):
        if not self.alive():
            return
        try:
            self.proc.terminate()
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                           capture_output=True)
        except OSError:
            pass
        if self.log:
            try:
                self.log.close()
            except OSError:
                pass


CHILDREN = []


def stop_all():
    for c in list(CHILDREN):
        try:
            c.stop()
        except Exception:
            traceback.print_exc()
    CHILDREN.clear()


def spawn(args, log_name=None, on_line=None, stdin_pipe=False,
          raw=False, on_raw=None):
    log_path = os.path.join(LOG_DIR, log_name) if log_name else None
    c = Child(args, ROOT, log_path, on_line, stdin_pipe, raw=raw, on_raw=on_raw)
    CHILDREN.append(c)
    return c


# ==================================================================
# SSE 广播
# ==================================================================
class Hub:
    def __init__(self):
        self.clients = []
        self.lock = threading.Lock()

    def add(self):
        q = queue.Queue(maxsize=2000)
        with self.lock:
            self.clients.append(q)
        return q

    def drop(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def push(self, event, data):
        payload = (event, data)
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass


HUB = Hub()


# ==================================================================
# 业务：配置 / 模型 / 语料
# ==================================================================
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
    try:
        with open(OPENAI_MODEL_OVERRIDES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_model_overrides(data):
    ensure_cache_dir()
    with MCP_LOCK:
        with open(OPENAI_MODEL_OVERRIDES_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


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
            if isinstance(ov.get("reasoning_efforts"), dict):
                model["reasoning_efforts"] = {
                    str(k): (None if v is None else str(v))
                    for k, v in ov["reasoning_efforts"].items()
                }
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


def _thinking_level(value):
    """把旧布尔值或思考等级统一成 default/off/low/medium/high。

    `default` 表示不传思考参数，交给服务端默认行为；`off` 才是显式关闭。
    """
    if isinstance(value, bool):
        return "medium" if value else "off"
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


def _workspace_instruction_files(workspace_path, touched_paths=None):
    """读取工作区根目录和工具触碰目录链上的 AGENTS.md / CLAUDE.md。

    DSH 的 baseline 只包含首次请求可见的目录；之后读取/修改文件时，会把
    cwd 到该文件之间的嵌套 AGENTS.md 作为增量指令重新投影。这里保持同样的
    “根目录 baseline + 工具触碰目录增量”语义，避免会话中途看不到子目录规则。
    """
    files = []
    if not workspace_path:
        return files
    root = os.path.abspath(workspace_path)
    root_key = os.path.normcase(root)
    dirs = [root]
    for raw in touched_paths or []:
        try:
            raw = str(raw or "").strip()
            if not os.path.isabs(raw):
                raw = os.path.join(root, raw)
            target = os.path.abspath(raw)
        except (OSError, ValueError):
            continue
        target_key = os.path.normcase(target)
        if target_key != root_key and not target_key.startswith(root_key + os.sep):
            continue
        directory = target if os.path.isdir(target) else os.path.dirname(target)
        chain = []
        while directory:
            directory_key = os.path.normcase(directory)
            if directory_key != root_key and not directory_key.startswith(root_key + os.sep):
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
    seen = set()
    for directory in dirs:
        for name in ("AGENTS.md", "CLAUDE.md"):
            path = os.path.join(directory, name)
            try:
                if not os.path.isfile(path) or os.path.getsize(path) > 1024 * 1024:
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read().strip()
            except OSError:
                continue
            if not text or text in seen:
                continue
            seen.add(text)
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


def _render_instruction_message(files, update=False):
    """把工作区指令渲染成 user 运行时上下文。

    DSH 把 AGENTS.md 当作独立 agent-instructions 消息：首次请求注入 baseline，
    之后只在文件变化时追加替换消息；这里保持同样的“baseline + 更新”语义。
    """
    if not files:
        if not update:
            return None
        body = "当前工作区没有生效的 AGENTS.md / CLAUDE.md；之前的指令快照不再适用。"
        intro = "Workspace instructions changed."
    else:
        parts = []
        for item in files:
            parts.append(f"文件：{item.get('name') or ''}\n{item.get('content') or ''}")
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
                           instruction_added=False, runtime_sections=None,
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
        else:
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


def update_session_usage(sid, usage, kind="agent"):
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
                                head_chars=4096, tail_chars=1024):
    """按 DSH compaction-tool-result-pruner 的 head/middle/tail 策略裁剪工具结果。

    只在上下文压力已经超过阈值时调用；返回新的消息列表，不修改调用方原列表。
    预览、代码和 diff 的开头 4096 字 + 结尾 1024 字保留，中间替换为固定标记。
    """
    changed = False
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
        out.append(item)
        changed = True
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


def compact_for_context(api, upstream, messages, context, output, tools=None,
                        force=False, meta=None, scale=1.0):
    """上下文压缩：优先摘要旧历史；失败时退回确定性裁剪。

    ``meta`` 可选，用于把实际生成的摘要交给界面展示；不参与压缩本身。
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
    # DSH 在压力/溢出时先做确定性的工具结果 head/middle/tail 裁剪，再决定是否
    # 需要摘要；裁剪若已降到阈值以下，就不再消耗一次摘要请求。
    if current_tokens > threshold:
        pruned = _prune_surface_tool_results(messages)
        if pruned is not messages:
            messages = pruned
            current_tokens = context_tokens(messages, tools, scale)
            if isinstance(meta, dict):
                meta["pruned"] = True
            if current_tokens <= threshold and not force:
                if isinstance(meta, dict):
                    meta["mode"] = "prune"
                return messages
    groups = _message_groups(messages)
    system = [m for m in groups if m and isinstance(m[0], dict)
              and m[0].get("role") == "system"]
    rest = [g for g in groups if g not in system]
    if len(rest) < 2:
        if isinstance(meta, dict):
            meta["mode"] = "trim"
        return _trim_for_context(messages, context, output, scale=scale)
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
        if isinstance(meta, dict):
            meta["mode"] = "trim"
        return _trim_for_context(messages, context, output, scale=scale)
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
        if isinstance(meta, dict):
            meta["mode"] = "trim"
        return _trim_for_context(messages, context, output, scale=scale)
    if isinstance(meta, dict):
        meta["mode"] = "summary"
        meta["summary"] = summary
        meta["items"] = shadowed_items
        meta["tokens"] = shadowed_tokens
    return out


def _compaction_injection_item(summary, auto=True, items=None, tokens=None,
                               mode=""):
    """把压缩摘要作为可见的 DSH 风格 compaction marker。"""
    text = str(summary or "")
    if not text:
        text = ("（本次上下文压缩没有返回摘要，已按工具结果/历史裁剪完成。）"
                if auto else
                "（本次手动压缩没有返回摘要，已按工具结果/历史裁剪完成。）")
    return {
        "kind": "compaction",
        "label": "Context compaction",
        "content": text,
        "added": True,
        "tag": "压缩摘要" if auto else "手动压缩",
        "auto": bool(auto),
        "mode": str(mode or ("summary" if summary else "trim")),
        "available": bool(summary),
        "summary": str(summary or ""),
        "items": int(items or 0),
        "tokens": int(tokens or 0),
        "note": ("自动压缩旧上下文后生成，后续请求使用该摘要代替被压缩的历史。"
                 if auto else
                 "手动压缩上下文后生成，后续请求使用该摘要代替被压缩的历史。"),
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
    """显式停止 Agent 轮次；浏览器断开 SSE 不再等同于用户点击停止。"""
    if not session_id:
        return False
    with AGENT_INBOX_LOCK:
        runtime = AGENT_INBOX.get(session_id)
        if runtime is None:
            return False
        runtime["accepting"] = False
        cancel = runtime.get("cancel")
        if cancel is not None:
            cancel.set()
        return True


def _agent_steer(session_id, content, ts=""):
    """把插话放入正在运行轮次的下一步收件箱；空闲/已结束返回 False。"""
    if not session_id or content in (None, "", []):
        return False
    with AGENT_INBOX_LOCK:
        runtime = AGENT_INBOX.get(session_id)
        if runtime is None or not runtime.get("accepting"):
            return False
        runtime["inbox"].append({"content": content, "ts": str(ts or "")})
        return True


def _agent_take_steering(session_id):
    if not session_id:
        return []
    with AGENT_INBOX_LOCK:
        runtime = AGENT_INBOX.get(session_id)
        if runtime is None or not runtime.get("inbox"):
            return []
        items = runtime["inbox"]
        runtime["inbox"] = []
        return items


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
    return out


def list_service_configs():
    """服务页下拉用：本地配置 + OpenAI 兼容 API 的对话 / 嵌入模型。"""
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


# ==================================================================
# HTTP
# ==================================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "dlqq-webui/1.0"

    def log_message(self, fmt, *args):        # 静音默认访问日志
        return

    # ---- 工具 ----
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _err(self, code, msg):
        self._json({"ok": False, "error": msg}, code)

    def _sse_start(self):
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, OSError):
            if getattr(self, "_sse_ignore_broken", False):
                self._sse_client_gone = True
                return
            raise

    def _sse(self, event, data):
        if getattr(self, "_sse_client_gone", False):
            return
        payload = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        try:
            self.wfile.write(payload.encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Agent 轮次不能因为浏览器刷新/关闭标签就中止；客户端断开后
            # 继续执行并落盘，等用户下次打开页面读取最终结果。
            if getattr(self, "_sse_ignore_broken", False):
                self._sse_client_gone = True
                return
            raise

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _auth(self, qs):
        tok = (qs.get("t") or [""])[0]
        if tok != STATE["token"]:
            self._err(403, "token 无效，请用控制台打印的完整地址打开")
            return False
        return True

    # ---- 静态 ----
    def _static(self, path):
        rel = path.lstrip("/") or "index.html"
        if ".." in rel:
            self._err(400, "bad path")
            return
        if rel == "logo.ico":                      # 站点图标用 .runtime 里那张
            fp = LOGO_PATH
        else:
            fp = os.path.join(WEB_DIR, rel)
        if not os.path.isfile(fp):
            # 模型输出的链接可能是相对路径/本地路径；直接给浏览器 404 会让
            # 用户离开 WebUI。浏览器导航请求返回一个“无法跳转”的提示页，
            # 返回按钮会回到原来的 WebUI（页面会恢复上次的页签和会话）。
            if "text/html" in (self.headers.get("Accept") or "").lower():
                rel_text = (str(rel).replace("&", "&amp;").replace("<", "&lt;")
                            .replace(">", "&gt;").replace('"', "&quot;"))
                body = (
                    "<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
                    "<title>无法打开链接</title>"
                    "<style>body{background:#0f1115;color:#e6e8ee;font:14px/1.6 "
                    "\"Microsoft YaHei\",system-ui;display:flex;min-height:100vh;"
                    "align-items:center;justify-content:center;margin:0}"
                    ".card{max-width:560px;padding:24px 28px;border:1px solid #2a3140;"
                    "border-radius:12px;background:#171a21;box-shadow:0 16px 50px #0006}"
                    "h1{font-size:18px;margin:0 0 10px}p{color:#9aa6b8;word-break:break-all}"
                    "button{margin-top:16px;padding:7px 16px;border:1px solid #3a4b64;"
                    "border-radius:7px;background:#1d2633;color:#dce7f7;cursor:pointer}"
                    "button:hover{background:#263449}</style>"
                    "<div class=\"card\"><h1>无法打开这个链接</h1>"
                    "<p>该地址不是 WebUI 可访问的页面：<b>" + rel_text + "</b></p>"
                    "<p>可以点击下面的按钮回到刚才的页面。</p>"
                    "<button onclick=\"history.length > 1 ? history.back() : "
                    "location.href='/'\">返回</button></div></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            self._err(404, f"没有文件：{rel}")
            return
        ext = os.path.splitext(fp)[1].lower()
        ctype = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
                 ".ico": "image/x-icon", ".woff2": "font/woff2", ".woff": "font/woff",
                 ".ttf": "font/ttf", ".otf": "font/otf",
                 ".txt": "text/plain; charset=utf-8"}.get(ext, "application/octet-stream")
        if ext == "" and os.path.basename(fp).lower().startswith("license"):
            ctype = "text/plain; charset=utf-8"
        with open(fp, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # 页面/脚本更新后避免浏览器拿旧 index.html 或旧 JS
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _session_media(self, path):
        """提供导入会话的图片；路径是 /session-media/<sid>/<safe-name>。

        这里故意不 load_session：图片懒加载会逐个请求，读取几十 MB 的会话 JSON
        只为校验一个文件名不值得；目录和随机会话 ID 已限定在导入媒体侧车。
        """
        rel = path[len(DSH_MEDIA_PREFIX):]
        parts = rel.split("/", 1)
        if len(parts) != 2:
            self._err(404, "media 不存在")
            return
        sid = unquote(parts[0])
        name = unquote(parts[1])
        fp = _dsh_media_file(sid, name)
        if not fp:
            self._err(404, "media 不存在")
            return
        try:
            with open(fp, "rb") as f:
                raw = f.read()
        except OSError:
            self._err(404, "media 不存在")
            return
        ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "max-age=31536000, immutable")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query, keep_blank_values=True)
        path = u.path
        if path.startswith(DSH_MEDIA_PREFIX):
            self._session_media(path)
            return
        if not path.startswith("/api/"):
            self._static(path)
            return
        if not self._auth(qs):
            return

        if path == "/api/configs":
            self._json({"ok": True, "configs": list_configs()})
        elif path == "/api/sessions":
            reg = load_workspace_registry()
            sid = (qs.get("id") or [""])[0]
            if sid:
                data = load_session(sid)
                if not data:
                    return self._err(404, "会话不存在")
                # 完整模型历史只给后端续聊用，不回传浏览器；导入会话可能很大。
                data = dict(data)
                data.pop("model_history", None)
                # 工具声明快照只给后端复用缓存前缀，不把完整 schema 回传浏览器。
                data.pop("tool_snapshot", None)
                data["running"] = _agent_session_running(sid)
                extra = {}
                if (qs.get("history_page") or [""])[0]:
                    page = session_history_page(
                        data,
                        (qs.get("history_before") or [None])[0],
                        (qs.get("history_limit") or ["24"])[0],
                        (qs.get("history_turns") or [None])[0])
                    data = dict(data)
                    data["history"] = page.pop("history")
                    extra = page
                return self._json({"ok": True, "workspaces": reg.get("workspaces") or [],
                                   "workspace": default_workspace(reg),
                                   "session": data, **extra})
            kind = (qs.get("kind") or [""])[0] or None
            workspace = (qs.get("workspace") or [""])[0] or None
            self._json({"ok": True, "workspaces": reg.get("workspaces") or [],
                        "workspace": default_workspace(reg),
                        "last_agent_workspace": reg.get("last_agent_workspace") or "",
                        "last_agent_session": reg.get("last_agent_session") or {},
                        "last_chat_session": reg.get("last_chat_session") or "",
                        "sessions": list_sessions(kind, workspace)})
        elif path == "/api/workspaces":
            reg = load_workspace_registry()
            self._json({"ok": True, "workspaces": reg.get("workspaces") or [],
                        "default": default_workspace(reg),
                        "last_agent_workspace": reg.get("last_agent_workspace") or ""})
        elif path == "/api/workspace":
            self._json({"ok": True, "workspace": load_workspace()})
        elif path == "/api/models":
            self._json({"ok": True, "models": list_models()})
        elif path == "/api/chat/configs":
            self._json({"ok": True, "configs": list_chat_configs()})
        elif path == "/api/service/configs":
            self._json({"ok": True, "configs": list_service_configs()})
        elif path == "/api/corpora":
            self._json({"ok": True, "corpora": list_corpora()})
        elif path == "/api/train/status":
            c = STATE["train"]
            self._json({"ok": True, "running": bool(c and c.alive()),
                        "config": STATE.get("train_config")})
        elif path == "/api/train/log":
            c = STATE["train"]
            if c:                       # 顺手清空内存队列，避免长时间训练把内存吃满
                while True:
                    try:
                        c.lines.get_nowait()
                    except queue.Empty:
                        break
            self._json({"ok": True, "lines": tail_train_log(400),
                        "raw": tail_train_raw()})
        elif path == "/api/server/status":
            c = STATE["server"]
            self._json({"ok": True, "running": bool(c and c.alive()),
                        "port": STATE.get("server_port")})
        elif path == "/api/env":
            check = (qs.get("check") or ["0"])[0] not in ("", "0", "false")
            py, source = common.resolve_python(ROOT)
            c = STATE.get("env_install")
            installing = bool(c and c.alive())
            if not py:
                return self._json({"ok": False, "python": "", "source": source,
                                   "error": source, "info": None, "missing": [],
                                   "installing": installing})
            known = verified_info(py)
            info = known["info"] if known else None
            if check:
                info = probe_python(py, use_cache=False)
                if info.get("ok"):
                    remember_verified(py, info)
            missing = [n for n in ("torch", "numpy", "transformers")
                       if not (info or {}).get(n)]
            gpu = detect_nvidia()
            recommend = recommend_torch(gpu, info)
            return self._json({
                "ok": bool(info and info.get("ok") and not missing),
                "python": py,
                "source": source,
                "verified": bool(info and info.get("ok")),
                "info": info,
                "missing": missing,
                "installing": installing,
                "webui_python": sys.executable,
                "system": {"gpu": gpu, "torch_recommend": recommend},
            })
        elif path == "/api/env/latest":
            py, _ = common.resolve_python(ROOT)
            known = verified_info(py) if py else None
            info = known["info"] if known else None
            if py and not info:
                info = probe_python(py, use_cache=True)
            gpu = detect_nvidia()
            latest = latest_versions(info, gpu)
            self._json(latest)
        elif path == "/api/env/ollama":
            urls = qs.get("url")
            custom = ""
            if urls is not None:
                custom = (urls[0] or "").strip()
                try:
                    custom = ollama.set_base_url(custom)
                    save_ollama_url(custom or "")
                except ValueError as e:
                    return self._err(400, str(e))
            self._json(ollama.detect_environment(custom))
        elif path == "/api/mcp/configs":
            self._json({"ok": True, "servers": load_mcp_servers(),
                        "status": load_mcp_status()})
        elif path == "/api/openai/configs":
            self._json({"ok": True,
                        "apis": [public_openai_api(a) for a in load_openai_apis()],
                        "status": load_openai_status()})
        elif path == "/api/agent/configs":
            self._json({"ok": True, "models": agent_models(),
                        "servers": load_mcp_servers(),
                        "status": load_mcp_status()})
        elif path == "/api/agent/tools":
            sid = (qs.get("server") or [""])[0]
            server = find_mcp_server(sid)
            if not server:
                return self._err(404, "MCP 服务器不存在")
            status = find_mcp_status(sid)
            if not status.get("tools"):
                status = _mcp_status_one(server)
                st = load_mcp_status()
                st[sid] = status
                save_mcp_status(st)
            server_name = str(server.get("name") or sid or "")
            public_tools = []
            for tool in status.get("tools") or []:
                if not isinstance(tool, dict):
                    continue
                raw_name = str(tool.get("name") or "")
                public_tools.append({
                    "name": raw_name,
                    "public_name": mcp_client.public_tool_name(
                        server_name, raw_name),
                    "description": tool.get("description") or "",
                })
            self._json({"ok": bool(status.get("ok")),
                        "tools": public_tools,
                        "error": status.get("error") or ""})
        elif path == "/api/events":
            self._events()
        else:
            self._err(404, f"未知接口：{path}")

    def _import_dsh(self, qs):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0:
            return self._err(400, "ZIP 数据为空")
        if length > DSH_IMPORT_MAX_ZIP:
            return self._err(400, "ZIP 超过 320MB，拒绝导入")
        try:
            raw = self.rfile.read(length)
            workspace_id = (qs.get("workspace_id") or [""])[0]
            name = (qs.get("name") or [""])[0]
            result = import_dsh_session_archive(
                raw, workspace_id=workspace_id, source_name=name)
            reg = load_workspace_registry()
            self._json({"ok": True, **result,
                        "sessions": list_sessions(),
                        "workspaces": reg.get("workspaces") or []})
        except ValueError as e:
            self._err(400, str(e))
        except Exception as e:
            self._err(500, f"{type(e).__name__}: {e}")

    def do_POST(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        path = u.path
        if not self._auth(qs):
            return
        if path == "/api/sessions/import-dsh":
            self._import_dsh(qs)
            return
        body = self._body()

        try:
            if path == "/api/config/save":
                self._config_save(body)
            elif path == "/api/env/install":
                self._env_install(body)
            elif path == "/api/train/start":
                self._train_start(body)
            elif path == "/api/train/stop":
                self._stop("train")
            elif path == "/api/chat":
                self._chat(body, qs)
            elif path == "/api/server/start":
                self._server_start(body)
            elif path == "/api/server/stop":
                self._stop("server")
            elif path == "/api/mcp/configs":
                try:
                    servers = save_mcp_servers(body.get("servers") or [])
                except ValueError as e:
                    return self._err(400, str(e))
                self._json({"ok": True, "servers": servers})
            elif path == "/api/mcp/test":
                self._mcp_test(body)
            elif path == "/api/mcp/detect":
                status = detect_mcp_servers()
                self._json({"ok": True, "status": status})
            elif path == "/api/mcp/restart":
                self._mcp_restart(body)
            elif path == "/api/openai/configs":
                try:
                    apis = save_openai_apis(body.get("apis") or [])
                except ValueError as e:
                    return self._err(400, str(e))
                status = detect_openai_apis()
                self._json({"ok": True,
                            "apis": [public_openai_api(a) for a in apis],
                            "status": status})
            elif path == "/api/openai/detect":
                status = detect_openai_apis()
                self._json({"ok": True, "status": status})
            elif path == "/api/openai/test":
                self._openai_test(body)
            elif path == "/api/openai/model":
                self._openai_model_save(body)
            elif path == "/api/sessions":
                data = save_session(body)
                if not data:
                    return self._err(400, "会话数据不合法")
                self._json({"ok": True, "session": _session_public_meta(data),
                            "sessions": list_sessions(),
                            "workspaces": load_workspace_registry().get("workspaces") or []})
            elif path == "/api/sessions/delete":
                confirm_workspace = body.get("confirm_workspace")
                confirm_name = body.get("confirm_name")
                if confirm_workspace is None or confirm_name is None:
                    return self._err(
                        400, "删除会话需要输入工作区名称和会话名称确认")
                ok = delete_session(
                    body.get("id") or "",
                    confirm_workspace=confirm_workspace,
                    confirm_name=confirm_name)
                if not ok:
                    return self._err(
                        400, "删除失败：工作区名称或会话名称不正确，或会话不存在")
                self._json({"ok": ok, "sessions": list_sessions()})
            elif path == "/api/sessions/rename":
                data = rename_session(body.get("id") or "", body.get("title") or "")
                if not data:
                    return self._err(404, "会话不存在")
                self._json({"ok": True, "session": _session_public_meta(data)})
            elif path == "/api/sessions/move":
                data = move_session(body.get("id") or "", body.get("workspace_id") or "")
                if not data:
                    return self._err(400, "会话或工作区不存在，且只有 Agent 会话可以移动")
                self._json({"ok": True, "session": _session_public_meta(data),
                            "sessions": list_sessions()})
            elif path == "/api/attachments":
                # 输入区粘贴/选择的 .txt/.md 先缓存，前端再把返回的绝对路径追加到消息里。
                try:
                    info = save_attachment(body.get("session_id"),
                                           body.get("name"),
                                           body.get("content"))
                except ValueError as e:
                    return self._err(400, str(e))
                self._json({"ok": True, **info})
            elif path == "/api/workspaces/pick":
                try:
                    picked = pick_workspace_folder()
                except Exception as e:
                    return self._err(500, f"{type(e).__name__}: {e}")
                self._json({"ok": True, "path": picked or ""})
            elif path == "/api/workspaces":
                action = str(body.get("action") or "add").lower()
                if action == "rename":
                    w = rename_workspace(body.get("id") or "", body.get("title") or "")
                    if not w:
                        return self._err(404, "工作区不存在")
                    reg = load_workspace_registry()
                    return self._json({"ok": True, "workspace": w,
                                       "workspaces": reg.get("workspaces") or []})
                if action == "delete":
                    confirm_name = body.get("confirm_name")
                    confirm_path = body.get("confirm_path")
                    if confirm_name is None or confirm_path is None:
                        return self._err(
                            400, "删除工作区需要输入工作区名称和路径确认")
                    ok = delete_workspace(
                        body.get("id") or "",
                        confirm_name=confirm_name,
                        confirm_path=confirm_path)
                    if not ok:
                        return self._err(
                            400, "删除失败：默认工作区不能删除，或工作区名称/路径不正确")
                    reg = load_workspace_registry()
                    return self._json({"ok": True,
                                       "workspaces": reg.get("workspaces") or [],
                                       "default": default_workspace(reg),
                                       "sessions": list_sessions()})
                try:
                    w = add_workspace(body.get("path") or "", body.get("title") or "")
                except ValueError as e:
                    return self._err(400, str(e))
                reg = load_workspace_registry()
                self._json({"ok": True, "workspace": w,
                            "workspaces": reg.get("workspaces") or []})
            elif path == "/api/agent/inbox":
                sid = _session_id(body.get("session_id") or body.get("id"))
                if not sid:
                    return self._err(400, "缺少会话 ID")
                content = body.get("content")
                if isinstance(content, list):
                    content = [p for p in content if isinstance(p, dict)]
                elif not isinstance(content, str):
                    content = ""
                accepted = _agent_steer(sid, content, body.get("ts") or "")
                self._json({"ok": True, "accepted": accepted,
                            "placement": "steering" if accepted else "queue"})
            elif path == "/api/agent/stop":
                sid = _session_id(body.get("session_id") or body.get("id"))
                if not sid:
                    return self._err(400, "缺少会话 ID")
                self._json({"ok": True, "stopped": _agent_cancel(sid)})
            elif path == "/api/agent/chat":
                self._agent_chat(body)
            elif path == "/api/sign":
                self._sign(body)
            else:
                self._err(404, f"未知接口：{path}")
        except Exception as e:
            traceback.print_exc()
            self._err(500, f"{type(e).__name__}: {e}")

    # ---- 业务处理 ----
    def _config_save(self, body):
        name = body.get("name") or ""
        updates = body.get("updates") or {}
        if not name.endswith(".properties") or "/" in name or "\\" in name:
            return self._err(400, "配置名不合法")
        p = os.path.join(ROOT, "properties", name)
        if not os.path.isfile(p):
            return self._err(404, f"没有这个配置：{name}")
        backup = os.path.join(CACHE_DIR, "cfg-backup")
        ensure_cache_dir()
        os.makedirs(backup, exist_ok=True)
        import shutil
        shutil.copy2(p, os.path.join(backup, f"{name}.{int(time.time())}.bak"))
        changed, added = common.save_properties(p, updates)
        self._json({"ok": True, "changed": changed, "added": added})

    def _env_install(self, body):
        """用项目内置 Python 安装训练 / 对话依赖。"""
        c = STATE.get("env_install")
        if c and c.alive():
            return self._err(409, "环境依赖正在安装，请等待完成")
        if (STATE.get("train") and STATE["train"].alive()) or (
                STATE.get("server") and STATE["server"].alive()):
            return self._err(409, "训练或桥接服务正在运行，请先停止再安装依赖")
        with CHAT_LOCK:
            _stop_worker()                # 避免 pip 覆盖正在使用的 torch DLL
        py, source = common.resolve_python(ROOT)
        if not py:
            return self._err(400, source)
        index = (body.get("torch_index") or "auto").strip()
        torch_type = (body.get("torch_type") or "").strip().lower()
        spec = (body.get("torch_version") or "").strip()
        torch_version = spec
        suffix = ""
        if spec:
            m = re.fullmatch(r"([0-9][0-9A-Za-z.!_-]*)(?:\+(cpu|cu\d+|xpu))?", spec)
            if not m:
                return self._err(400, "torch_version 不合法，示例：2.14.1 或 2.14.1+cu126")
            torch_version = m.group(1)
            suffix = m.group(2) or ""
        if suffix:
            index = suffix
        elif torch_type in ("cpu", "xpu"):
            index = torch_type
        elif torch_type == "gpu" and index not in ("cu126", "cu128"):
            index = recommend_torch(detect_nvidia())["index"]
        if (index not in ("auto", "cpu", "cu126", "cu128", "cu130", "xpu")
                and not index.startswith(("https://", "http://"))):
            return self._err(400, "torch_index 不合法")
        if index == "auto":
            index = recommend_torch(detect_nvidia())["index"]
        numpy_version = (body.get("numpy_version") or "").strip()
        transformers_version = (body.get("transformers_version") or "").strip()
        for label, value in (("numpy_version", numpy_version),
                             ("transformers_version", transformers_version)):
            if value and not re.fullmatch(r"[0-9][0-9A-Za-z.!_-]*", value):
                return self._err(400, f"{label} 不合法，示例：2.5.4")

        known = verified_info(py)
        info = known["info"] if known else probe_python(py, use_cache=True)
        installed_torch = (info.get("torch_version") or "").strip()
        installed_base = installed_torch.split("+", 1)[0]
        m = re.search(r"\+(cpu|cu\d+|xpu)", installed_torch)
        installed_channel = m.group(1) if m else ""
        torch_match = (index == installed_channel) if installed_channel else (index == "cpu")
        skip_torch = bool(info.get("torch")) and (
            (not torch_version or torch_version == installed_base) and torch_match)
        skip_numpy = bool(info.get("numpy")) and (
            not numpy_version or numpy_version == (info.get("numpy_version") or ""))
        skip_transformers = bool(info.get("transformers")) and (
            not transformers_version or
            transformers_version == (info.get("transformers_version") or ""))
        if skip_torch and skip_numpy and skip_transformers:
            return self._json({"ok": True, "skipped": True,
                               "message": "已安装，无需重复安装"})

        args = [py, os.path.join(ROOT, "code", "env_install.py"),
                "--torch-index", index]
        if skip_torch:
            args.append("--skip-torch")
        if skip_numpy:
            args.append("--skip-numpy")
        if skip_transformers:
            args.append("--skip-transformers")
        if torch_version and not skip_torch:
            args += ["--torch-version", torch_version]
        if numpy_version and not skip_numpy:
            args += ["--numpy-version", numpy_version]
        if transformers_version and not skip_transformers:
            args += ["--transformers-version", transformers_version]
        if body.get("no_cache"):
            args.append("--no-cache-dir")
        name = f"env-install-{time.strftime('%Y%m%d-%H%M%S')}.log"
        PROBE_CACHE.clear()
        VERIFIED.clear()
        STATE["env_install"] = spawn(
            args, name,
            on_line=lambda line: HUB.push("env-log", {"line": line}))
        self._json({"ok": True, "log": name})

    def _train_start(self, body):
        cfg = body.get("config") or ""
        if not cfg.endswith(".properties"):
            return self._err(400, "请选择一个 .properties 配置")
        p = os.path.join(ROOT, "properties", os.path.basename(cfg))
        if not os.path.isfile(p):
            return self._err(404, f"没有这个配置：{cfg}")
        c = STATE["train"]
        if c and c.alive():
            return self._err(409, "已有训练在跑")
        name = os.path.splitext(os.path.basename(p))[0]
        py, src = common.resolve_python(ROOT)
        if not py:
            return self._err(400, src)
        known = verified_info(py)
        if not known:
            return self._err(400, "项目 Python 还没检测过；请先在「环境」页点“检测环境”")
        info = known["info"]
        miss = [n for n in ("torch", "numpy", "transformers") if not info.get(n)]
        if miss:
            return self._err(400, f"项目 Python 缺少 {' / '.join(miss)}；请先在「环境」页安装训练依赖")
        try:
            ver = tuple(int(x) for x in info["version"].split(".")[:2])
        except (KeyError, ValueError):
            ver = (0, 0)
        if ver < (3, 11):
            return self._err(400, f"Python 版本过低（需要 3.11+）：{info['version']}")
        log_name = f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        args = [py, os.path.join(ROOT, "code", "train.py"),
                "--config", os.path.relpath(p, ROOT), "--parent-pid", str(os.getpid())]
        # resume 由界面按钮决定：开始训练=从头，继续训练=接着存档（没有存档时训练脚本会自动从头）
        args.append("resume=true" if body.get("resume") else "resume=false")
        STATE["train"] = spawn(
            args, log_name, raw=True,
            on_raw=lambda data: HUB.push("train-raw", {"data": data}))
        STATE["train_config"] = os.path.basename(p)
        self._json({"ok": True, "log": log_name})

    def _stop(self, which):
        c = STATE.get(which)
        if c and c.alive():
            c.stop()
        STATE[which] = None
        self._json({"ok": True})

    def _chat(self, body, qs, lan=False):
        raw_cfg = str(body.get("config") or "").strip()
        if raw_cfg.startswith("api:"):
            api_id, upstream = parse_openai_model(raw_cfg)
            if not api_id or not upstream:
                return self._err(400, "API 模型名不合法")
            return self._chat_openai(api_id, upstream, body, lan)
        cfg = common.config_stem(raw_cfg)
        model = body.get("model") or ""
        # 前端传 messages（多轮）；也兼容旧的单条 text
        msgs = body.get("messages")
        if isinstance(msgs, list) and msgs:
            parts = []
            for i, m in enumerate(msgs):
                c = m.get("content") or ""
                if isinstance(c, list):
                    c = "".join(p.get("text", "") for p in c
                                if isinstance(p, dict) and p.get("type") == "text")
                c = str(c)
                if m.get("role") == "user":
                    parts.append(c if i == 0 else "用户：" + c)
                else:
                    parts.append("助手：" + c)
            text = "\n".join(parts)
        else:
            text = (body.get("text") or "").strip()
        if not text:
            return self._err(400, "消息为空")

        # Ollama 模型：直接把原始 messages 转给 Ollama，不进入本地 ChatSession
        if ollama.is_remote(cfg):
            if not ollama.is_chat_model(ollama.model_tag(cfg)):
                return self._err(400, "这个 Ollama 模型不支持对话")
            return self._chat_ollama(cfg, body, text, lan)

        # 按配置加载：模型路径和对话参数都来自 properties\<配置>.properties
        if cfg:
            if "/" in cfg or "\\" in cfg or cfg.startswith("."):
                return self._err(400, "配置名不合法")
            path, _props = common.config_model(ROOT, cfg)
            if not path:
                return self._err(404, f"配置 {cfg} 对应的权重不存在（检查 model=）")
        else:
            # 兼容老页面：只给相对模型目录
            path = os.path.join(ROOT, model.replace("/", os.sep)) if model else ""
            if not path or not os.path.isdir(path):
                return self._err(404, f"模型目录不存在：{model}")
        # 训练中且同名模型 → 拒绝（与方案一致）
        running = STATE.get("train") and STATE["train"].alive()
        training_model = ""
        if running and STATE.get("train_config"):
            props = common.load_properties(os.path.join(ROOT, "properties", STATE["train_config"]))
            training_model = (props.get("model") or "").strip()
        mid = os.path.basename(os.path.normpath(path))
        if running and training_model and mid == training_model:
            return self._err(409, f"{mid} 正在训练，换一个模型对话")

        key = cfg or mid
        py, src = common.resolve_python(ROOT)
        if not py:
            return self._err(400, src)
        known = verified_info(py)
        if not known:
            if not lan:
                return self._err(400, "项目 Python 还没检测过；请先在「环境」页点“检测环境”")
            probe = probe_python(py, use_cache=False)
            if not probe.get("ok") or not probe.get("torch") or not probe.get("transformers"):
                return self._err(400, "对话失败：项目 Python 环境检测不通过：" +
                                 (probe.get("error") or "缺少 torch / transformers"))
            remember_verified(py, probe)
            known = {"info": probe}
        if not known["info"].get("torch") or not known["info"].get("transformers"):
            return self._err(400, "项目 Python 缺少 torch / transformers；请先在「环境」页安装训练依赖")
        with CHAT_LOCK:
            try:
                w = ensure_worker(key, py, key)
            except RuntimeError as e:
                return self._err(502, str(e))
            rid = f"{int(time.time() * 1000)}-{threading.get_ident()}"
            if not w["child"].send({"id": rid, "op": "chat", "text": text}):
                _stop_worker()
                return self._err(502, "对话进程已退出，请重试")
            self._sse_start()
            deadline = time.time() + CHAT_TIMEOUT
            try:
                while True:
                    if time.time() > deadline:
                        self._sse("error", {"error": "生成超时"})
                        break
                    try:
                        msg = w["queue"].get(timeout=1.0)
                    except queue.Empty:
                        if not w["child"].alive():
                            _stop_worker()
                            self._sse("error", {"error": "对话进程已退出"})
                            break
                        continue
                    if msg.get("id") != rid:
                        continue
                    ev = msg.get("event")
                    if ev == "meta":
                        self._sse("meta", {"model": mid, "config": cfg or None,
                                           "info": msg.get("info") or {}})
                    elif ev == "token":
                        self._sse("token", {"text": msg.get("text") or ""})
                    elif ev == "done":
                        self._sse("done", {"text": msg.get("text") or ""})
                        break
                    elif ev == "error":
                        self._sse("error", {"error": msg.get("error") or "未知错误"})
                        break
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def _chat_ollama(self, cfg, body, text, lan=False):
        """把 WebUI 的对话请求转给 Ollama，并把 SSE 转成前端 token 事件。"""
        tag = ollama.model_tag(cfg)
        msgs = body.get("messages")
        if not isinstance(msgs, list) or not msgs:
            msgs = [{"role": "user", "content": text}]
        payload = {"model": tag, "messages": msgs, "stream": True}
        for key in ("temperature", "top_p", "max_tokens",
                    "max_completion_tokens", "tools"):
            if key in body and body[key] is not None:
                payload[key] = body[key]
        if "thinking" in body:
            level = _thinking_level(body["thinking"])
            payload.update(ollama_thinking_payload(
                ollama.model_thinking(tag), level))

        try:
            conn, resp = ollama.open_chat(payload, timeout=600)
        except Exception as e:
            return self._err(502, f"无法连接 Ollama：{type(e).__name__}: {e}")

        if resp.status < 200 or resp.status >= 300:
            try:
                raw = resp.read().decode("utf-8", errors="replace")
            except Exception:
                raw = ""
            conn.close()
            return self._err(resp.status, f"Ollama 返回错误：{raw[:500]}")

        self._sse_start()
        parts = []
        reasoning_parts = []
        try:
            self._sse("meta", {"model": cfg, "config": cfg,
                               "info": {"backend": "ollama",
                                        "thinking": bool(body.get("thinking"))}})
            for obj in ollama.iter_sse(resp):
                reason = ollama.delta_reasoning(obj)
                if reason:
                    reasoning_parts.append(reason)
                    self._sse("reasoning", {"text": reason})
                piece = ollama.delta_text(obj)
                if piece:
                    parts.append(piece)
                    self._sse("token", {"text": piece})
            self._sse("done", {"text": "".join(parts),
                               "reasoning": "".join(reasoning_parts)})
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        except Exception as e:
            try:
                self._sse("error", {"error": f"{type(e).__name__}: {e}"})
            except OSError:
                pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _chat_openai(self, api_id, model, body, lan=False):
        """把 WebUI 对话转给用户配置的 OpenAI 兼容服务。"""
        api = find_openai_api(api_id)
        if not api:
            return self._err(404, "API 服务不存在")
        msgs = body.get("messages")
        if not isinstance(msgs, list) or not msgs:
            text = (body.get("text") or "").strip()
            if not text:
                return self._err(400, "消息为空")
            msgs = [{"role": "user", "content": text}]
        msgs = merge_session_history(
            _session_id(body.get("session_id")), msgs, body.get("history_start"))
        payload = {"model": model, "messages": msgs, "stream": True}
        for key in ("temperature", "top_p", "max_tokens", "max_completion_tokens"):
            if key in body and body[key] is not None:
                payload[key] = body[key]
        output_budget = openai_output_budget(api, model)
        payload.setdefault("max_tokens", output_budget)
        if "thinking" in body:
            level = _thinking_level(body.get("thinking"))
            payload.update(openai_thinking_payload(
                openai_model_thinking(api, model), level, api=api))
        overflow_retries = 0
        while True:
            payload["messages"] = compact_for_context(
                api, model, msgs, openai_model_context(api, model),
                output_budget, body.get("tools"),
                force=overflow_retries > 0)
            try:
                conn, resp = _open_chat_stream(
                    api, payload, timeout=openai_client.chat_timeout(api))
            except ChatStreamError as e:
                if overflow_retries < 1 and _is_context_overflow_text(e.body):
                    overflow_retries += 1
                    continue
                return self._err(e.status, f"API 返回错误：{e.body[:500]}")
            except Exception as e:
                return self._err(502, f"无法连接 API：{type(e).__name__}: {e}")
            if resp.status < 200 or resp.status >= 300:
                try:
                    raw = resp.read().decode("utf-8", errors="replace")
                except Exception:
                    raw = ""
                conn.close()
                if overflow_retries < 1 and _is_context_overflow_text(raw):
                    overflow_retries += 1
                    continue
                return self._err(resp.status, f"API 返回错误：{raw[:500]}")
            break

        self._sse_start()
        parts = []
        reasoning_parts = []
        usage_total = None
        try:
            self._sse("context", {
                "used": context_tokens(payload.get("messages")),
                "total": openai_model_context(api, model),
                "output": openai_output_budget(api, model),
            })
            self._sse("meta", {"model": f"{api['name']}/{model}", "config": f"{api['name']}/{model}",
                               "info": {"backend": "openai",
                                        "thinking": _thinking_level(
                                            body.get("thinking")) not in (
                                                "off", "default")}})
            for obj in ollama.iter_sse(resp):
                part = _usage_from_obj(obj)
                if part:
                    usage_total = part
                reason = ollama.delta_reasoning(obj)
                if reason:
                    reasoning_parts.append(reason)
                    self._sse("reasoning", {"text": reason})
                piece = ollama.delta_text(obj)
                if piece:
                    parts.append(piece)
                    self._sse("token", {"text": piece})
            done = {"text": "".join(parts),
                    "reasoning": "".join(reasoning_parts)}
            usage = _usage_event(usage_total)
            if usage:
                done["usage"] = usage
                totals = update_session_usage(
                    _session_id(body.get("session_id")), usage_total, "chat")
                if totals:
                    done["session_usage"] = totals
            self._sse("done", done)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        except Exception as e:
            try:
                self._sse("error", {"error": f"{type(e).__name__}: {e}"})
            except OSError:
                pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _server_start(self, body):
        c = STATE["server"]
        if c and c.alive():
            return self._err(409, "服务已在运行")
        port = int(body.get("port") or 49128)
        if port_in_use(port):
            return self._err(409, f"端口 {port} 已被占用（可能有上次残留的服务进程），"
                                  "请先结束它，或换一个端口")
        raw_targets = [str(n).strip() for n in (body.get("configs") or [])
                       if isinstance(n, str) and str(n).strip()]
        cfgs = [common.config_stem(n) for n in raw_targets
                if not n.startswith("api:")]
        api_ids = [n[4:].split("/", 1)[0] for n in raw_targets
                   if n.startswith("api:")]
        targets = raw_targets or [c["name"] for c in common.chat_configs(ROOT)]
        local_targets = [common.config_stem(n) for n in targets
                         if not n.startswith("api:") and not ollama.is_remote(n)]
        if not local_targets and not api_ids:
            # “全部配置”时 API 配置由 http_server 默认全部加载
            api_ids = []
        probe = local_targets[0] if local_targets else ""
        if not probe:
            all_cfgs = common.chat_configs(ROOT)
            probe = all_cfgs[0]["name"] if all_cfgs else ""
        if not local_targets and not api_ids and raw_targets:
            return self._err(400, "没有可用配置，无法启动桥接服务")
        py, source = common.resolve_python(ROOT)
        if not py:
            return self._err(400, source)
        known = verified_info(py)
        if not known:
            info = probe_python(py, use_cache=False)
            if not info.get("ok"):
                return self._err(400, info.get("error") or "项目 Python 检测失败")
            remember_verified(py, info)
            known = {"info": info}
        if not known["info"].get("torch") or not known["info"].get("transformers"):
            return self._err(400, "项目 Python 缺少 torch / transformers；请先在「环境」页安装训练依赖")
        args = [py, os.path.join(ROOT, "code", "http_server.py"),
                "--port", str(port), "--events", "--parent-pid", str(os.getpid()),
                "--ollama-url", ollama.base_url()]
        for name in local_targets:
            args += ["--config", name]
        for api_id in api_ids:
            args += ["--openai-api", api_id]

        def on_line(line):
            if line.startswith("@@EV@@ "):
                try:
                    ev = json.loads(line[7:])
                    if isinstance(ev, dict) and ev.get("t") == "embedding":
                        HUB.push("server-embedding", ev)
                    else:
                        HUB.push("server-chat", ev)
                except ValueError:
                    pass
            HUB.push("server-log", {"line": line})

        STATE["server"] = spawn(args, f"server-{port}.log", on_line=on_line)
        STATE["server_port"] = port
        self._json({"ok": True, "port": port})

    def _mcp_test(self, body):
        try:
            cfg = _normalize_mcp_server(body.get("server") or {})
            saved = find_mcp_server(cfg["id"])
            persistent = bool(saved and _mcp_signature(saved) == _mcp_signature(cfg))
            if persistent:
                tools = start_mcp_client(saved).list_tools()
            else:
                client = mcp_client.client_for(cfg)
                try:
                    tools = client.list_tools()
                finally:
                    client.close()
        except Exception as e:
            return self._err(502, f"MCP 连接失败：{type(e).__name__}: {e}")
        status = load_mcp_status()
        public_tools = _mcp_public_tools(cfg, tools)
        status[cfg["id"]] = {
            "ok": True,
            "tools": public_tools,
            "error": "",
        }
        save_mcp_status(status)
        if persistent:
            mcp_update_status(cfg["id"], ok=True, state="connected",
                              tools=public_tools, error="")
        self._json({"ok": True, "server": cfg["name"], "tools": public_tools})

    def _mcp_restart(self, body):
        sid = str(body.get("id") or "").strip()
        server = find_mcp_server(sid)
        if not server:
            return self._err(404, "MCP 服务器不存在")
        stop_mcp_client(sid)
        try:
            client = start_mcp_client(server)
            tools = client.list_tools()
        except Exception as e:
            mcp_update_status(sid, ok=False, state="reconnecting",
                              attempts=0,
                              last_error=f"{type(e).__name__}: {e}",
                              error=f"{type(e).__name__}: {e}")
            _mcp_start_reconnect(sid, server)
            return self._err(502, f"MCP 重启失败：{type(e).__name__}: {e}")
        public_tools = _mcp_public_tools(server, tools)
        mcp_update_status(sid, ok=True, state="connected", attempts=0,
                          last_error="", error="", tools=public_tools)
        self._json({"ok": True, "state": "connected", "tools": public_tools})

    def _openai_test(self, body):
        try:
            cfg = openai_client.normalize_api(body.get("api") or {})
        except ValueError as e:
            return self._err(400, str(e))
        try:
            models = openai_client.list_model_infos(cfg)
            models = augment_ollama_models(cfg, models)
            detected = [dict(m) for m in models]
            models = apply_model_overrides(cfg, models)
        except Exception as e:
            return self._err(502, f"API 连接失败：{type(e).__name__}: {e}")
        saved = find_openai_api(cfg.get("id") or "")
        if saved:
            status = load_openai_status()
            status[cfg["id"]] = {"ok": True, "models": models,
                                 "detected": detected, "error": ""}
            save_openai_status(status)
        self._json({"ok": True, "name": cfg["name"], "models": models,
                    "saved": bool(saved)})

    def _openai_model_save(self, body):
        api_id = str(body.get("api_id") or "").strip()
        model_name = str(body.get("model") or "").strip()
        if not api_id or not model_name:
            return self._err(400, "缺少 api_id 或 model")
        if not find_openai_api(api_id):
            return self._err(404, "API 配置不存在")
        raw = body.get("override")
        if not isinstance(raw, dict):
            raw = {}
        ov = {}
        for key in ("context", "output"):
            if key in raw:
                if raw.get(key) in (None, ""):
                    continue
                n = _override_int(raw.get(key))
                if not n:
                    return self._err(400, f"{key} 必须是正整数")
                ov[key] = n
        if raw.get("tool_use") in ("native", "none", "unknown"):
            ov["tool_use"] = raw["tool_use"]
        modalities = raw.get("input_modalities")
        if isinstance(modalities, list):
            vals = [str(x) for x in modalities if str(x) in ("text", "image")]
            if vals:
                ov["input_modalities"] = list(dict.fromkeys(vals))
        efforts = raw.get("reasoning_efforts")
        if isinstance(efforts, dict):
            clean = {}
            for level, value in efforts.items():
                level = str(level or "").strip().lower()
                if not level:
                    continue
                if value is None or value == "":
                    clean[level] = None
                else:
                    clean[level] = str(value).strip()
            if clean:
                ov["reasoning_efforts"] = clean

        data = load_model_overrides()
        per_api = data.get(api_id)
        if not isinstance(per_api, dict):
            per_api = {}
        if ov:
            per_api[model_name] = ov
        else:
            per_api.pop(model_name, None)
        if per_api:
            data[api_id] = per_api
        else:
            data.pop(api_id, None)
        save_model_overrides(data)

        status = load_openai_status()
        entry = status.get(api_id) or {}
        base = entry.get("detected") or entry.get("models") or []
        models = apply_model_overrides({"id": api_id}, base)
        if entry:
            status[api_id] = dict(entry, models=models)
            save_openai_status(status)
        self._json({"ok": True, "models": models,
                    "overrides": data.get(api_id) or {}})

    def _agent_chat(self, body):
        model = str(body.get("model") or "").strip()
        server_id = str(body.get("server") or "").strip()
        # 会话级 MCP 开关：关闭时不发送 server/tools，Agent 退化为普通对话。
        # servers 是多个 MCP 服务器 id 的列表；旧前端只传 server，仍兼容。
        mcp_enabled = body.get("mcp_enabled")
        if mcp_enabled is None:
            mcp_enabled = True
        elif isinstance(mcp_enabled, str):
            mcp_enabled = mcp_enabled.strip().lower() not in ("0", "false", "off", "no", "")
        server_ids = []
        raw_servers = body.get("servers")
        if isinstance(raw_servers, list):
            for item in raw_servers:
                sid = str(item or "").strip()
                if sid and sid not in server_ids:
                    server_ids.append(sid)
        if not server_ids and server_id:
            server_ids.append(server_id)
        if not mcp_enabled:
            server_ids = []
        api = None
        if model.startswith("api:"):
            api_id, upstream = parse_openai_model(model)
            if not api_id or not upstream:
                return self._err(400, "API 模型名不合法")
            api = find_openai_api(api_id)
            if not api:
                return self._err(400, "API 服务不存在，请先在 API 页保存")
            allowed = {m.get("name") for m in openai_models_for(api)
                       if m.get("tool_use") != "none"}
            if upstream not in allowed:
                return self._err(400, "这个 API 模型明确不支持工具调用")
            try:
                openai_client.api_key(api)
            except Exception as e:
                return self._err(400, str(e))
            tag = upstream
            backend = "openai"
            model_label = f"{api['name']}/{upstream}"
        else:
            if not ollama.is_remote(model):
                return self._err(400, "Agent 只支持 Ollama 模型或 API 服务")
            tag = ollama.model_tag(model)
            caps = set(ollama.model_capabilities(tag))
            if "tools" not in caps or not (caps & {"completion", "chat"}):
                return self._err(400, "这个 Ollama 模型不支持工具调用")
            backend = "ollama"
            model_label = model
        server_entries = []
        for sid in server_ids:
            srv = find_mcp_server(sid)
            if srv:
                server_entries.append(srv)
        msgs = body.get("messages")
        if not isinstance(msgs, list) or not msgs:
            text = str(body.get("text") or "").strip()
            if not text:
                return self._err(400, "消息不能为空")
            msgs = [{"role": "user", "content": text}]
        thinking = _thinking_level(body.get("thinking"))
        thinking_info = openai_model_thinking(api, upstream) if backend == "openai" else {}

        # 浏览器刷新/关闭标签会断开 SSE；Agent 轮次仍要后台跑完并落盘。
        self._sse_ignore_broken = True
        self._sse_client_gone = False
        self._sse_start()
        server_clients = {}
        tools = []
        allowed_tool_server = {}
        tool_errors = []
        agent_runtime = None
        try:
            selected = body.get("tools")
            selected_names = None
            if isinstance(selected, list) and selected:
                selected_names = {str(x) for x in selected}
            current_catalog_names = []
            if server_entries and selected_names:
                for srv in server_entries:
                    try:
                        client = ensure_mcp_client(srv)
                        all_tools = client.list_tools()
                    except Exception as e:
                        tool_errors.append(
                            f"{srv.get('name') or srv.get('id')}: {e}")
                        continue
                    server_clients[srv["id"]] = client
                    chosen = [t for t in all_tools
                              if isinstance(t, dict) and t.get("name") in selected_names]
                    valid_chosen = [t for t in chosen
                                    if str(t.get("name") or "").strip()]
                    server_name = str(srv.get("name") or srv.get("id") or "")
                    projected = mcp_client.openai_tools(
                        valid_chosen,
                        name_fn=lambda raw, sn=server_name:
                        mcp_client.public_tool_name(sn, raw))
                    for raw_tool, tool in zip(valid_chosen, projected):
                        fn = tool.get("function") if isinstance(tool, dict) else None
                        name = fn.get("name") if isinstance(fn, dict) else None
                        raw_name = str(raw_tool.get("name") or "").strip()
                        # 多个服务器的公共名冲突时只保留先启用的一台。
                        if not name or not raw_name or name in allowed_tool_server:
                            continue
                        allowed_tool_server[name] = {
                            "server_id": srv["id"],
                            "raw_name": raw_name,
                        }
                        tools.append(tool)
                        current_catalog_names.append(name)
            allowed_names = set(allowed_tool_server)
            # Prompt cache 按前缀匹配；工具 schema 顺序必须稳定。MCP 服务器
            # 返回顺序或前端勾选顺序变化都会让整个 tools 前缀失效。
            tools.sort(key=lambda tool: str(
                ((tool.get("function") or {}).get("name") or "")
                if isinstance(tool, dict) else ""))
            current_catalog_names = sorted(set(current_catalog_names))
            current_selection = sorted(
                str(x) for x in (selected_names or set()) if str(x).strip())
            server_label = _mcp_servers_label(server_entries)
            session_id = _session_id(body.get("session_id")) or _session_id(body.get("id"))
            # 先等旧请求完成中断上下文落盘，再读取 model_history；否则同会话
            # 停止后立刻发下一条会读到旧检查点，看起来像“中断段丢了”。
            agent_runtime = _agent_runtime_register(session_id)
            session = load_session(session_id) if session_id else None

            # DSH 在 DeepSeek Messages 协议里用 defer_loading/tool_addition
            # 保留工具前缀；Chat Completions 没有该协议。这里用会话级工具
            # 声明快照做等价折中：只要用户勾选和工具定义没变，MCP 重连、
            # 重排或暂时不可用都复用上一轮完全相同的 tools 数组，避免无谓
            # 的 prompt cache 失效。用户显式增删工具或同名 schema 变化时
            # 才重建快照（这一次缓存损失无法避免）。
            session_tool_snapshot = (
                session.get("tool_snapshot")
                if isinstance(session, dict) and
                isinstance(session.get("tool_snapshot"), dict) else None)

            def _json_signature(value):
                return json.dumps(value, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":"))

            def _snapshot_reuse():
                if not session_tool_snapshot:
                    return False
                if session_tool_snapshot.get("selection") != current_selection:
                    return False
                snap_tools = session_tool_snapshot.get("tools")
                snap_routes = session_tool_snapshot.get("routes")
                if not isinstance(snap_tools, list) or not isinstance(snap_routes, dict):
                    return False
                if tool_errors:
                    # 服务器暂时不可用不等于工具被删除：保留旧声明，等恢复。
                    return True
                return (_json_signature(snap_tools) == _json_signature(tools) and
                        _json_signature(snap_routes) ==
                        _json_signature(allowed_tool_server))

            if _snapshot_reuse():
                tools = list(session_tool_snapshot.get("tools") or [])
                allowed_tool_server = dict(
                    session_tool_snapshot.get("routes") or {})
                allowed_names = set(allowed_tool_server)
                tool_snapshot = session_tool_snapshot
            else:
                merged_snapshot = None
                # DSH 的 addition-only 路径把新工具追加在旧声明之后；
                # Chat Completions 也尽量保持旧 tools 前缀，只在尾部追加。
                if session_tool_snapshot and not tool_errors:
                    old_selection = list(
                        session_tool_snapshot.get("selection") or [])
                    old_tool_list = session_tool_snapshot.get("tools")
                    old_routes = session_tool_snapshot.get("routes")
                    if (isinstance(old_tool_list, list) and
                            isinstance(old_routes, dict) and
                            not (set(old_selection) - set(current_selection))):
                        old_by_name = {}
                        for tool in old_tool_list:
                            fn = tool.get("function") if isinstance(tool, dict) else None
                            n = fn.get("name") if isinstance(fn, dict) else None
                            if n:
                                old_by_name[n] = tool
                        current_by_name = {}
                        current_routes = {}
                        for tool in tools:
                            fn = tool.get("function") if isinstance(tool, dict) else None
                            n = fn.get("name") if isinstance(fn, dict) else None
                            if n:
                                current_by_name[n] = tool
                                current_routes[n] = allowed_tool_server.get(n)
                        unchanged = bool(old_by_name)
                        for name, tool in old_by_name.items():
                            if (_json_signature(current_by_name.get(name)) !=
                                    _json_signature(tool) or
                                    _json_signature(current_routes.get(name)) !=
                                    _json_signature(old_routes.get(name))):
                                unchanged = False
                                break
                        if unchanged:
                            appended = [tool for name, tool in current_by_name.items()
                                        if name not in old_by_name]
                            appended.sort(
                                key=lambda tool: str(
                                    ((tool.get("function") or {}).get("name") or "")))
                            merged_tools = list(old_tool_list) + appended
                            merged_routes = dict(old_routes)
                            for tool in appended:
                                fn = tool.get("function") or {}
                                name = str(fn.get("name") or "")
                                if name:
                                    merged_routes[name] = current_routes.get(name)
                            merged_snapshot = {
                                "selection": current_selection,
                                "tools": merged_tools,
                                "routes": merged_routes,
                            }
                if merged_snapshot is None:
                    merged_snapshot = {
                        "selection": current_selection,
                        "tools": tools,
                        "routes": allowed_tool_server,
                    }
                tool_snapshot = merged_snapshot
                tools = list(tool_snapshot.get("tools") or [])
                allowed_tool_server = dict(tool_snapshot.get("routes") or {})
                allowed_names = set(allowed_tool_server)
                if isinstance(session, dict):
                    session["tool_snapshot"] = tool_snapshot

            def agent_cancelled():
                """用户显式点停止才取消；浏览器关闭 SSE 不取消后台轮次。"""
                cancel = (agent_runtime or {}).get("cancel")
                return bool(cancel is not None and cancel.is_set())
            # 参考 DSH 的 checkpoint：进程被强杀时 session 里可能还是旧
            # model_history，但步骤边界已经留下 sidecar；优先用它恢复运行中轮次。
            runtime_checkpoint = load_agent_checkpoint(session_id)
            checkpoint_recovered = False
            if runtime_checkpoint and isinstance(session, dict):
                cp_messages = runtime_checkpoint.get("messages")
                stored_existing = session.get("model_history")
                if isinstance(cp_messages, list) and cp_messages and not (
                        isinstance(stored_existing, list) and stored_existing and
                        _messages_are_prefix(cp_messages, stored_existing)):
                    cp_updates = runtime_checkpoint.get("updates")
                    if isinstance(cp_updates, dict):
                        for key in ("last_time_context", "context_snapshot",
                                    "instruction_snapshot", "instruction_paths",
                                    "tool_catalog_snapshot", "tool_snapshot",
                                    "last_context", "last_usage", "usage_totals",
                                    "system_prompt_hash",
                                    "tools_schema_hash", "token_scale"):
                            if key in cp_updates:
                                session[key] = cp_updates[key]
                    stored_history = _repair_interrupted_tool_results(
                        cp_messages,
                        runtime_checkpoint.get("started_tool_calls") or [])
                    session["model_history"] = stored_history
                    checkpoint_recovered = True
            elif runtime_checkpoint and not session:
                # 会话文件不可读时 checkpoint 也无从挂载，留给后续人工处理。
                pass
            # checkpoint 可能保存了比 session 更晚的工具声明快照；优先使用它，
            # 避免恢复轮次时又切回旧 tools 前缀。
            if isinstance(session, dict):
                cp_tool_snapshot = session.get("tool_snapshot")
                if (isinstance(cp_tool_snapshot, dict) and
                        _json_signature(cp_tool_snapshot) !=
                        _json_signature(tool_snapshot)):
                    tool_snapshot = cp_tool_snapshot
                    tools = list(tool_snapshot.get("tools") or [])
                    allowed_tool_server = dict(
                        tool_snapshot.get("routes") or {})
                    allowed_names = set(allowed_tool_server)
            stored_history = (session.get("model_history")
                              if isinstance(session, dict) else None)
            if isinstance(stored_history, list) and stored_history:
                msgs = _strip_ui_messages(msgs)
            else:
                msgs = merge_session_history(
                    session_id, msgs, body.get("history_start"))
            reg = load_workspace_registry()
            wid = ""
            if session:
                # 会话一旦保存，工作区以会话归属为准，避免页面切换后把工具 cwd 带错。
                wid = str(session.get("workspace_id") or "")
            if not wid:
                wid = str(body.get("workspace_id") or "").strip()
            workspace = find_workspace(wid) or default_workspace(reg)
            # 新会话的第一条消息在进入模型前先落一次 session：即使前端首轮保存
            # 失败、生成中被刷新或进程重启，会话也已经带上工作区和用户消息。
            if session_id and (not isinstance(session, dict)
                               or (not session.get("history")
                                   and not session.get("model_history"))):
                try:
                    ui_history = _strip_ui_messages(msgs)
                    if ui_history:
                        save_session({
                            "id": session_id,
                            "kind": "agent",
                            "workspace_id": wid,
                            "history": ui_history,
                            "history_start": 0,
                            "model": model_label,
                            "server": (server_entries[0].get("id")
                                       if server_entries else ""),
                            "servers": [s.get("id") for s in server_entries],
                            "tools": sorted(allowed_names),
                            "mcp_enabled": mcp_enabled,
                            "thinking": thinking,
                        })
                except (OSError, TypeError, ValueError):
                    pass
            tool_catalog_names = list(current_catalog_names)
            previous_tool_names = (session.get("tool_catalog_snapshot")
                                   if isinstance(session, dict) else None)
            if (not isinstance(previous_tool_names, list) and
                    isinstance(session, dict) and
                    isinstance(session.get("tools"), list)):
                # 兼容旧会话：用上次保存的扁平工具列表作为变化基线。
                previous_tool_names = session.get("tools")
            # 连接失败时 tools 会暂时为空；不能把“服务器暂时不可用”误报成
            # 工具被删除，保留上一次的目录快照，等恢复后再比较。
            tool_catalog_unstable = bool(tool_errors) and isinstance(
                previous_tool_names, list)
            if tool_catalog_unstable:
                tool_catalog_names = sorted(
                    str(x) for x in previous_tool_names if str(x).strip())
            tool_catalog_changed = False
            tool_catalog_message = None
            if isinstance(previous_tool_names, list):
                previous_tool_names = sorted(
                    str(x) for x in previous_tool_names if str(x).strip())
                if previous_tool_names != tool_catalog_names:
                    tool_catalog_changed = True
                    added_tools = [x for x in tool_catalog_names
                                   if x not in previous_tool_names]
                    removed_tools = [x for x in previous_tool_names
                                     if x not in tool_catalog_names]
                    tool_catalog_message = _render_tool_catalog_message(
                        added_tools, removed_tools, tool_catalog_names)
            last_context_data = (
                session.get("last_context")
                if isinstance(session, dict) and
                isinstance(session.get("last_context"), dict) else None)
            if body.get("compact"):
                _agent_runtime_deactivate(session_id, agent_runtime)
                history = (session.get("model_history")
                           if isinstance(session, dict) else None)
                if not isinstance(history, list) or not history:
                    self._sse("error", {"error": "当前会话还没有可压缩的历史"})
                    return
                if backend != "openai":
                    self._sse("error", {"error": "手动压缩只支持 API 模型"})
                    return
                ctx = openai_model_context(api, upstream)
                out_budget = openai_output_budget(api, upstream)
                before = context_tokens(history, tools, token_scale)
                compact_meta = {}
                compacted = compact_for_context(
                    api, upstream, history, ctx, out_budget, tools, force=True,
                    meta=compact_meta, scale=token_scale)
                after = context_tokens(compacted, tools, token_scale)
                last_context_data = {"used": after, "total": ctx,
                                     "output": out_budget}
                saved = save_session_model_history(
                    session_id, compacted,
                    {"last_time_context": session.get("last_time_context"),
                     # 压缩可能带走运行时快照；下一轮重新注入。
                     "context_snapshot": None, "instruction_snapshot": None,
                     "tool_catalog_snapshot": tool_catalog_names,
                     "tool_snapshot": tool_snapshot,
                     "last_context": last_context_data,
                     "system_prompt_hash": (session or {}).get(
                         "system_prompt_hash"),
                     "tools_schema_hash": (session or {}).get(
                         "tools_schema_hash"),
                     "token_scale": token_scale})
                if saved:
                    clear_agent_checkpoint(session_id)
                summary = str(compact_meta.get("summary") or "")
                self._sse("inject", {"items": [
                    _compaction_injection_item(
                        summary, auto=False,
                        items=compact_meta.get("items"),
                        tokens=compact_meta.get("tokens"),
                        mode=compact_meta.get("mode"))]})
                self._sse("meta", {"model": model_label,
                                   "server": server_label,
                                   "servers": [s.get("name") or s.get("id")
                                               for s in server_entries],
                                   "tools": len(tools), "thinking": thinking,
                                   "tool_errors": tool_errors,
                                   "backend": backend})
                self._sse("context", {"used": after, "total": ctx,
                                      "output": out_budget})
                self._sse("done", {"text": "", "compacted": {
                    "before": before, "after": after,
                    "removed": max(0, before - after)}})
                return
            agent_meta = {
                "dsh/sessionId": session_id or ("adhoc-" + uuid.uuid4().hex),
                "dsh/agentId": "dlqq-llm-agent",
                "dsh/workspace": workspace.get("path") or _default_workspace_dir(),
            }
            self._sse("meta", {"model": model_label,
                               "server": server_label,
                               "servers": [s.get("name") or s.get("id")
                                           for s in server_entries],
                               "tools": len(tools), "thinking": thinking,
                               "tool_errors": tool_errors,
                               "backend": backend})
            last_user = None
            for item in reversed(msgs):
                if isinstance(item, dict) and item.get("role") == "user":
                    last_user = item
                    break
            # 系统提示词不携带工具目录/工具定义：工具变化不应改写 system prompt，
            # 否则会破坏前缀缓存；工具定义仍作为请求参数和独立注入卡片展示。
            system_prompt = (
                "你是运行在「鸫楼桥鹊 AI Agent」上的模型。请直接、准确地回答用户。"
                "当前请求如果提供了 tools，只能调用其中真实存在的工具名，不要编造"
                "工具名，也不要把工具调用写进普通文本；没有提供 tools 时不要生成"
                "工具调用。")
            # 系统提示词和工具定义不进入 model_history，但 DSH 会在时间线显示
            # 完整的 system prompt / 工具目录；这里按内容哈希只显示首次和更新。
            system_prompt_hash = hashlib.sha256(
                system_prompt.encode("utf-8")).hexdigest()
            tools_definition_text = (
                json.dumps(sorted(
                    tools,
                    key=lambda t: str((t.get("function") or {}).get("name") or "")
                    if isinstance(t, dict) else ""),
                    ensure_ascii=False, indent=2)
                if tools else "[]")
            tools_schema_hash = hashlib.sha256(
                tools_definition_text.encode("utf-8")).hexdigest()
            system_prompt_changed = (
                (session or {}).get("system_prompt_hash") != system_prompt_hash)
            tools_schema_changed = (
                (session or {}).get("tools_schema_hash") != tools_schema_hash)
            model_history = stored_history
            workspace_path = workspace.get("path") or _default_workspace_dir()
            first_request = not (isinstance(stored_history, list) and stored_history)
            try:
                token_scale = float((session or {}).get("token_scale") or 1.0)
            except (TypeError, ValueError):
                token_scale = 1.0
            token_scale = max(0.5, min(3.0, token_scale))
            try:
                last_tc = float(session.get("last_time_context") or 0) \
                    if isinstance(session, dict) else 0.0
            except (TypeError, ValueError):
                last_tc = 0.0

            # 工作区指令：baseline 只在首次请求注入；文件变化时追加一条替换快照。
            known_instruction_paths = []
            if isinstance(session, dict) and isinstance(
                    session.get("instruction_paths"), list):
                for item in session["instruction_paths"]:
                    value = str(item or "").strip()
                    if value and value not in known_instruction_paths:
                        known_instruction_paths.append(value)
            known_instruction_paths = known_instruction_paths[-200:]
            instruction_files = _workspace_instruction_files(
                workspace_path, known_instruction_paths)
            instruction_digest = _instruction_digest(instruction_files)
            previous_instructions = (session.get("instruction_snapshot")
                                     if isinstance(session, dict) else None)
            instruction_added = (bool(instruction_files) if first_request
                                 else instruction_digest != previous_instructions)
            instruction_message = (_render_instruction_message(
                instruction_files, update=not first_request)
                if instruction_added else None)

            # runtime-context：和 DSH 一样按 section 比较，未变化不重复注入。
            runtime_sections = _runtime_context_sections(
                workspace_path, (workspace or {}).get("title") or "")
            previous_runtime = (session.get("context_snapshot")
                                if isinstance(session, dict) else None)
            runtime_added = first_request or previous_runtime != runtime_sections
            runtime_message = (_render_runtime_context_message(
                runtime_sections, update=not first_request)
                if runtime_added else None)

            time_context_at = last_tc
            time_snapshot = ""
            if isinstance(model_history, list) and model_history:
                # DSH 的上下文快照是 append-only：旧快照保留在历史前缀中，
                # 新快照用文字说明“取代旧版本”。这里不能删旧快照或去重，
                # 否则会改写已缓存的 prompt 前缀，显著拉低 prompt cache 命中率。
                messages = _strip_ui_messages(model_history)
                if messages and messages[0].get("role") == "system":
                    messages[0] = {"role": "system", "content": system_prompt}
                else:
                    messages.insert(0, {"role": "system", "content": system_prompt})
                added_user = False
                if (last_user is not None and
                        (not messages or not _same_model_message(
                            messages[-1], last_user))):
                    messages.append(last_user)
                    added_user = True
                # 新快照只追加，不删除旧快照；最新快照的正文明确说明它取代
                # 之前的版本（和 DSH 的 RuntimeContextProjection 一致）。
                if instruction_added and instruction_message is not None:
                    messages.append(instruction_message)
                if runtime_added and runtime_message is not None:
                    messages.append(runtime_message)
                if tool_catalog_changed and tool_catalog_message is not None:
                    messages.append(tool_catalog_message)
                # 时钟快照：每个 step 都可检查；这里先处理第一步。
                if added_user and time.time() - last_tc >= 600:
                    snapshot = _agent_time_message(workspace_path)
                    messages.append(snapshot)
                    time_snapshot = snapshot["content"]
                    time_context_at = time.time()
                    last_tc = time_context_at
            else:
                messages = list(msgs)
                messages.insert(0, {"role": "system", "content": system_prompt})
                # DSH 的顺序是：用户消息在前，随后是工作区指令、runtime-context、时钟。
                if instruction_added and instruction_message is not None:
                    messages.append(instruction_message)
                if runtime_added and runtime_message is not None:
                    messages.append(runtime_message)
                if tool_catalog_changed and tool_catalog_message is not None:
                    messages.append(tool_catalog_message)
                snapshot = _agent_time_message(workspace_path)
                messages.append(snapshot)
                time_snapshot = snapshot["content"]
                time_context_at = time.time()
                last_tc = time_context_at
            user_query = ""
            for item in reversed(msgs):
                if isinstance(item, dict) and item.get("role") == "user":
                    user_query = _message_content_text(item)
                    break
            # 上下文注入只用于界面展示；只有本轮真正追加了 user 上下文消息才发送，
            # 没变化时前端不会出现“上下文注入”行。
            try:
                injection_items = []
                if system_prompt_changed:
                    injection_items.append({
                        "kind": "system_prompt",
                        "label": "系统提示词",
                        "content": system_prompt,
                        "tag": "首次注入" if first_request else "已更新",
                    })
                if tools_schema_changed:
                    injection_items.append({
                        "kind": "tool_definitions",
                        "label": "工具定义",
                        "content": tools_definition_text,
                        "tag": "首次注入" if first_request else "已更新",
                    })
                injection_items.extend(_agent_injection_items(
                    workspace=workspace, workspace_path=workspace_path,
                    first_request=first_request, time_snapshot=time_snapshot,
                    instruction_files=instruction_files,
                    instruction_added=instruction_added,
                    runtime_sections=runtime_sections,
                    runtime_added=runtime_added) or [])
                if tool_catalog_changed and tool_catalog_message is not None:
                    injection_items = list(injection_items or [])
                    injection_items.append({
                        "kind": "tools",
                        "label": "Tool catalog",
                        "content": tool_catalog_message["content"],
                        "added": True,
                        "tag": "工具更新",
                        "note": "MCP 工具列表变化；已注入新增/移除的工具名称。",
                    })
                if injection_items:
                    self._sse("inject", {"items": injection_items})
            except (OSError, TypeError, ValueError):
                pass
            turn_usage = None
            turn_usage_missing = False
            overflow_retries = 0
            context_compacted = False
            model_history_saved = False
            last_compaction_summary = ""
            started_tool_calls = set()
            last_checkpoint_signature = None
            last_context_data = (
                session.get("last_context")
                if isinstance(session, dict) and
                isinstance(session.get("last_context"), dict) else None)

            def persist_agent_model_history(extra_text=""):
                """把当前模型消息持久化；中断/报错/成功都走同一出口。

                DSH 的会话日志按事件持久化，不能被中断的轮次整段丢失。这里在
                done/error/overflow/BrokenPipe 各出口都保存已完成的 tool 轮次和
                用户消息；缺失的 tool 结果由 _repair_interrupted_tool_results 补齐。
                """
                nonlocal model_history_saved
                if model_history_saved or not session_id or not messages:
                    return
                if not _agent_runtime_current(session_id, agent_runtime):
                    return
                model_history_saved = True
                history_messages = _repair_interrupted_tool_results(
                    list(messages), started_tool_calls)
                if extra_text:
                    history_messages.append({"role": "assistant",
                                             "content": extra_text})
                # 浏览器刷新/关闭时前端不会再执行 UI 落盘；后端把最终回答
                # 同步写进 history，刷新后仍能看到结果（正常在线时前端随后
                # 会用带 steps 的完整时间线覆盖它）。
                ui_updates = {}
                if extra_text and getattr(self, "_sse_client_gone", False):
                    current = load_session(session_id) or {}
                    ui_history = list(current.get("history") or [])
                    last = ui_history[-1] if ui_history else None
                    same_answer = (isinstance(last, dict) and
                                   last.get("role") == "assistant" and
                                   str(last.get("content") or "") == extra_text)
                    if not same_answer:
                        ui_history.append({
                            "role": "assistant",
                            "content": extra_text,
                            "ts": datetime.datetime.now().strftime(
                                "%Y-%m-%d %H:%M:%S.%f")[:-3],
                        })
                        ui_updates["history"] = ui_history
                try:
                    saved = save_session_model_history(
                        session_id, history_messages,
                        {"last_time_context": time_context_at,
                         # 新建会话在这一轮才第一次落盘；必须同时写入归属，
                         # 否则前端首轮保存失败时 session 文件没有 workspace_id，
                         # 刷新后不会出现在任何工作区，看起来像“会话消失”。
                         "workspace_id": wid,
                         "title": ((session or {}).get("title")
                                   if isinstance(session, dict) else "") or
                                  session_title(history_messages),
                         "context_snapshot": (None if context_compacted
                                              else runtime_sections),
                         "instruction_snapshot": (None if context_compacted
                                                  else instruction_digest),
                         "instruction_paths": known_instruction_paths,
                         "tool_catalog_snapshot": tool_catalog_names,
                         "tool_snapshot": tool_snapshot,
                         "last_context": last_context_data,
                         "system_prompt_hash": system_prompt_hash,
                         "tools_schema_hash": tools_schema_hash,
                         "token_scale": token_scale,
                         **ui_updates})
                    if saved:
                        clear_agent_checkpoint(session_id)
                except (OSError, TypeError, ValueError):
                    pass

            def checkpoint_agent_runtime(force=False):
                """DSH 风格步骤边界 checkpoint；失败不阻断继续生成。

                完整 messages 可能达到数 MB；只在消息集合/压缩状态变化时落盘，
                避免每个工具结果都重写大文件拖慢生成。
                """
                nonlocal last_checkpoint_signature
                if not session_id or not messages:
                    return
                signature = (
                    len(messages),
                    len(started_tool_calls),
                    token_scale,
                    bool(context_compacted),
                    bool(_agent_runtime_current(session_id, agent_runtime)),
                )
                if not force and signature == last_checkpoint_signature:
                    return
                saved = save_agent_checkpoint(
                    session_id, messages,
                    {"last_time_context": time_context_at,
                     "context_snapshot": (None if context_compacted
                                          else runtime_sections),
                     "instruction_snapshot": (None if context_compacted
                                              else instruction_digest),
                     "instruction_paths": known_instruction_paths,
                     "tool_catalog_snapshot": tool_catalog_names,
                     "tool_snapshot": tool_snapshot,
                     "last_context": last_context_data,
                     "system_prompt_hash": system_prompt_hash,
                     "tools_schema_hash": tools_schema_hash,
                     "token_scale": token_scale},
                    started_tool_calls)
                if saved:
                    last_checkpoint_signature = signature

            def drain_agent_steering():
                """在步骤边界领取插话；只有运行中的轮次能收到。"""
                items = _agent_take_steering(session_id)
                inserted = False
                for item in items:
                    content = item.get("content")
                    if content in (None, "", []):
                        continue
                    messages.append({"role": "user", "content": content})
                    inserted = True
                    try:
                        self._sse("steer", {"content": content,
                                            "ts": item.get("ts") or ""})
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        raise
                return inserted

            # 初始 user/上下文在进入第一个 step 前也先落 checkpoint。
            checkpoint_agent_runtime()
            while True:
                if agent_cancelled():
                    persist_agent_model_history()
                    self._sse("done", {"text": "", "stopped": True})
                    return
                # DSH 的 steering 在最近步骤边界注入，不会打断正在流式输出的 token。
                drain_agent_steering()
                # 仿 DSH checkpoint-policy：派生下一次模型请求前先落盘当前轮次。
                checkpoint_agent_runtime()
                # DSH 的 time-context 是 step 级：工具续跑很久时也能在后面的 step 追加。
                if time.time() - last_tc >= 600:
                    snapshot = _agent_time_message(workspace_path)
                    messages.append(snapshot)
                    time_snapshot = snapshot["content"]
                    time_context_at = time.time()
                    last_tc = time_context_at
                    # 工具续跑超过 10 分钟时也要补显示这一次真正追加的时钟快照。
                    try:
                        late_items = _agent_injection_items(
                            workspace=workspace, workspace_path=workspace_path,
                            first_request=False, time_snapshot=time_snapshot)
                        if late_items:
                            self._sse("inject", {"items": late_items})
                    except (OSError, TypeError, ValueError):
                        pass
                base_output_budget = (openai_output_budget(api, upstream)
                                      if backend == "openai" else 256000)
                output_budget = base_output_budget
                payload = {"model": tag, "messages": messages,
                           "stream": True, "max_tokens": output_budget}
                if tools:
                    payload["tools"] = tools
                context_total = (openai_model_context(api, upstream)
                                 if backend == "openai" else
                                 (ollama.model_context(tag) or 1000000))
                if backend == "openai":
                    compact_meta = {}
                    compacted = compact_for_context(
                        api, upstream, messages, context_total,
                        base_output_budget, payload.get("tools"),
                        meta=compact_meta, scale=token_scale)
                    if compacted is not messages:
                        context_compacted = True
                        summary = str(compact_meta.get("summary") or "")
                        marker = summary or ("trim:" + str(compact_meta.get("mode") or ""))
                        if marker != last_compaction_summary:
                            last_compaction_summary = marker
                            self._sse("inject", {"items": [
                                _compaction_injection_item(
                                    summary, auto=True,
                                    items=compact_meta.get("items"),
                                    tokens=compact_meta.get("tokens"),
                                    mode=compact_meta.get("mode"))]})
                    payload["messages"] = compacted
                    messages = compacted
                elif context_tokens(messages, payload.get("tools"),
                                    token_scale) > max(
                        1024, context_total - output_budget):
                    messages = _trim_for_context(
                        messages, context_total, output_budget,
                        scale=token_scale)
                    payload["messages"] = messages
                # 即使压缩估算有偏差，也不能请求“输入 + 本次最大输出”超过上下文；
                # 把 max_tokens 压到当前剩余空间，作为最后一道保险。
                used_now = context_tokens(payload.get("messages"),
                                          payload.get("tools"),
                                          token_scale)
                available = max(1024, context_total - used_now
                                - _context_safety(context_total))
                if output_budget > available:
                    output_budget = available
                    payload["max_tokens"] = output_budget
                if used_now >= max(1024, context_total - 1024):
                    if backend == "openai":
                        compact_meta = {}
                        compacted = compact_for_context(
                            api, upstream, messages, context_total,
                            output_budget, payload.get("tools"), force=True,
                            meta=compact_meta, scale=token_scale)
                        if compacted is not messages:
                            context_compacted = True
                            summary = str(compact_meta.get("summary") or "")
                            marker = summary or ("trim:" + str(compact_meta.get("mode") or ""))
                            if marker != last_compaction_summary:
                                last_compaction_summary = marker
                                self._sse("inject", {"items": [
                                    _compaction_injection_item(
                                        summary, auto=True,
                                        items=compact_meta.get("items"),
                                        tokens=compact_meta.get("tokens"),
                                        mode=compact_meta.get("mode"))]})
                        payload["messages"] = compacted
                        messages = compacted
                    else:
                        messages = _trim_for_context(
                            messages, context_total, output_budget,
                            scale=token_scale)
                        payload["messages"] = messages
                    used_now = context_tokens(payload.get("messages"),
                                              payload.get("tools"),
                                              token_scale)
                    available = max(1024, context_total - used_now
                                    - _context_safety(context_total))
                    output_budget = min(output_budget, available)
                    payload["max_tokens"] = output_budget
                last_context_data = {
                    "used": used_now,
                    "total": context_total,
                    "output": output_budget,
                }
                self._sse("context", last_context_data)
                if backend == "openai":
                    payload.update(openai_thinking_payload(
                        thinking_info, thinking, api=api))
                    payload["messages"] = _resolve_dsh_media_messages(
                        payload.get("messages"), session_id)
                    try:
                        conn, resp = _open_chat_stream(
                            api, payload, timeout=openai_client.chat_timeout(api))
                    except ChatStreamError as e:
                        if (overflow_retries < 1 and
                                _is_context_overflow_text(e.body)):
                            overflow_retries += 1
                            before = context_tokens(messages, tools, token_scale)
                            compact_meta = {}
                            compacted = compact_for_context(
                                api, upstream, messages,
                                openai_model_context(api, upstream),
                                output_budget, tools, force=True,
                                meta=compact_meta, scale=token_scale)
                            if compacted is not messages:
                                context_compacted = True
                                summary = str(compact_meta.get("summary") or "")
                                marker = summary or ("trim:" + str(compact_meta.get("mode") or ""))
                                if marker != last_compaction_summary:
                                    last_compaction_summary = marker
                                    self._sse("inject", {"items": [
                                        _compaction_injection_item(
                                            summary, auto=True,
                                            items=compact_meta.get("items"),
                                            tokens=compact_meta.get("tokens"),
                                            mode=compact_meta.get("mode"))]})
                            messages = compacted
                            if context_tokens(messages, tools, token_scale) < before:
                                continue
                        persist_agent_model_history()
                        self._sse("error", {"error": f"API 返回错误：{e.body[:500]}"})
                        return
                else:
                    payload.update(ollama_thinking_payload(
                        ollama.model_thinking(tag), thinking))
                    payload["messages"] = _resolve_dsh_media_messages(
                        payload.get("messages"), session_id)
                    conn, resp = ollama.open_chat(payload, timeout=600)
                if resp.status < 200 or resp.status >= 300:
                    raw = resp.read().decode("utf-8", errors="replace")
                    conn.close()
                    if (backend == "openai" and overflow_retries < 1 and
                            _is_context_overflow_text(raw)):
                        overflow_retries += 1
                        before = context_tokens(messages, tools, token_scale)
                        compact_meta = {}
                        compacted = compact_for_context(
                            api, upstream, messages,
                            openai_model_context(api, upstream),
                            output_budget, tools, force=True,
                            meta=compact_meta, scale=token_scale)
                        if compacted is not messages:
                            context_compacted = True
                            summary = str(compact_meta.get("summary") or "")
                            marker = summary or ("trim:" + str(compact_meta.get("mode") or ""))
                            if marker != last_compaction_summary:
                                last_compaction_summary = marker
                                self._sse("inject", {"items": [
                                    _compaction_injection_item(
                                        summary, auto=True,
                                        items=compact_meta.get("items"),
                                        tokens=compact_meta.get("tokens"),
                                        mode=compact_meta.get("mode"))]})
                        messages = compacted
                        if context_tokens(messages, tools, token_scale) < before:
                            continue
                    persist_agent_model_history()
                    self._sse("error", {"error": f"{backend} {resp.status}：{raw[:500]}"})
                    return
                parts = []
                calls = {}
                finish_reason = ""
                call_usage = None
                stream_error = ""
                try:
                    for obj in ollama.iter_sse(resp):
                        if agent_cancelled():
                            break
                        if backend == "openai":
                            part = _usage_from_obj(obj)
                            if part:
                                call_usage = part
                        error_obj = obj.get("error") if isinstance(obj, dict) else None
                        if error_obj:
                            if isinstance(error_obj, dict):
                                stream_error = str(error_obj.get("message")
                                                   or json.dumps(
                                                       error_obj,
                                                       ensure_ascii=False))
                            else:
                                stream_error = str(error_obj)
                            break
                        choices = obj.get("choices") or []
                        if not choices:
                            continue
                        finish_reason = (choices[0] or {}).get("finish_reason") or finish_reason
                        delta = (choices[0] or {}).get("delta") or {}
                        reason = ollama.delta_reasoning(obj)
                        if reason:
                            self._sse("reasoning", {"text": reason})
                        piece = ollama.delta_text(obj)
                        if piece:
                            parts.append(piece)
                            self._sse("token", {"text": piece})
                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index") or 0)
                            slot = calls.setdefault(idx, {
                                "id": "", "type": "function",
                                "function": {"name": "", "arguments": ""},
                                "_index": idx,
                            })
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                if not slot.get("_announced"):
                                    slot["_announced"] = True
                                    self._sse("tool_pending",
                                              {"name": fn["name"], "index": idx})
                                slot["function"]["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += fn["arguments"]
                finally:
                    conn.close()
                if agent_cancelled():
                    persist_agent_model_history()
                    self._sse("done", {"text": "".join(parts), "stopped": True})
                    return
                if stream_error:
                    if (backend == "openai" and overflow_retries < 1 and
                            _is_context_overflow_text(stream_error)):
                        overflow_retries += 1
                        before = context_tokens(messages, tools, token_scale)
                        compact_meta = {}
                        compacted = compact_for_context(
                            api, upstream, messages,
                            openai_model_context(api, upstream),
                            output_budget, tools, force=True,
                            meta=compact_meta, scale=token_scale)
                        if compacted is not messages:
                            context_compacted = True
                            summary = str(compact_meta.get("summary") or "")
                            marker = summary or ("trim:" + str(compact_meta.get("mode") or ""))
                            if marker != last_compaction_summary:
                                last_compaction_summary = marker
                                self._sse("inject", {"items": [
                                    _compaction_injection_item(
                                        summary, auto=True,
                                        items=compact_meta.get("items"),
                                        tokens=compact_meta.get("tokens"),
                                        mode=compact_meta.get("mode"))]})
                        messages = compacted
                        if context_tokens(messages, tools, token_scale) < before:
                            continue
                    persist_agent_model_history()
                    self._sse("error", {"error": f"API 返回错误：{stream_error[:500]}"})
                    return
                if backend == "openai":
                    if call_usage:
                        # 仿 DSH tokenMeter：provider 上报的 prompt_tokens 是比字符
                        # 启发式更可靠的基线；用它与本地估算的比值校准下一轮压力。
                        actual_prompt = _usage_int(call_usage.get("prompt_tokens"))
                        estimated = context_tokens(messages, tools, 1.0)
                        if actual_prompt and estimated > 0:
                            ratio = actual_prompt / float(estimated)
                            token_scale = max(
                                0.5, min(3.0, token_scale * 0.5 + ratio * 0.5))
                        turn_usage = _merge_usage(turn_usage, call_usage)
                    else:
                        turn_usage_missing = True
                call_list = [calls[k] for k in sorted(calls)]
                indexes = []
                for i, call in enumerate(call_list):
                    indexes.append(call.pop("_index", i))
                    call.pop("_announced", None)
                    if not call.get("id"):
                        call["id"] = f"call_{i}"
                if finish_reason == "length":
                    persist_agent_model_history()
                    self._sse("error", {"error":
                        f"模型输出达到单轮 max_tokens={output_budget} 的上限（不是上下文上限）；"
                        "回答或工具参数可能被截断。请减少工具数量，或让模型把内容拆成多次创建/追加。"})
                    return
                if call_list:
                    messages.append({"role": "assistant",
                                     "content": "".join(parts),
                                     "tool_calls": call_list})
                    # 工具副作用前先持久化调用 intent；崩溃后由 repair 补 unknown。
                    checkpoint_agent_runtime()
                    round_results = []
                    touched_paths = []
                    for i, call in enumerate(call_list):
                        fn = call.get("function") or {}
                        name = str(fn.get("name") or "")
                        raw_args = fn.get("arguments") or "{}"
                        try:
                            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                            if not isinstance(args, dict):
                                args = {}
                        except ValueError:
                            args = {}
                        touched_paths.extend(_touched_paths_from_tool_args(args))
                        self._sse("tool", {"name": name, "arguments": args,
                                           "index": indexes[i]})
                        if name not in allowed_names or name not in allowed_tool_server:
                            text = f"工具不存在：{name}"
                            is_error = True
                        else:
                            route = allowed_tool_server.get(name) or {}
                            tool_server_id = route.get("server_id")
                            raw_name = route.get("raw_name") or name
                            tool_server = next(
                                (s for s in server_entries
                                 if s.get("id") == tool_server_id), None)
                            if tool_server is None:
                                text = (f"工具所在 MCP 服务器当前不可用：{name}；"
                                        "请先重连服务器或改用其他工具")
                                is_error = True
                            else:
                                tool_client = server_clients.get(tool_server_id)
                                try:
                                    entry_now = mcp_entry(tool_server_id)
                                    if (tool_client is None or not tool_client.alive() or
                                            (entry_now and entry_now.get("state") in
                                             ("reconnecting", "failed"))):
                                        tool_client = ensure_mcp_client(tool_server)
                                        server_clients[tool_server_id] = tool_client
                                    started_tool_calls.add(str(call.get("id") or ""))
                                    save_agent_started_calls(
                                        session_id, started_tool_calls)
                                    result = tool_client.call_tool(
                                        raw_name, args, meta=agent_meta)
                                    text = mcp_client.tool_result_text(result)
                                    is_error = bool(result.get("isError")) if isinstance(result, dict) else False
                                except Exception as e:
                                    text = f"MCP 工具调用失败：{type(e).__name__}: {e}"
                                    is_error = True
                                    # 工具调用层异常通常意味着连接已失效；立即标记并重连，
                                    # 不等下一次工具调用或监控轮询。
                                    if tool_server:
                                        mcp_mark_unhealthy(tool_server.get("id"), text)
                        self._sse("tool_result", {"name": name, "text": text,
                                                   "index": indexes[i],
                                                   "is_error": is_error})
                        messages.append({"role": "tool",
                                         "tool_call_id": call.get("id") or f"call_{i}",
                                         "content": text})
                        round_results.append((name, text))
                    # DSH/OpenAI 兼容请求在 tool 结果后直接继续下一步请求，
                    # 不额外追加一条重复所有工具结果的 user 消息；那会把
                    # 每轮工具结果再写一遍，既膨胀上下文又拉低 prompt cache。
                    # 只有本地 Ollama/Qwen 的续跑兼容逻辑需要这条提示。
                    if backend != "openai":
                        result_text = "\n\n".join(
                            f"【{name}】\n{text}" for name, text in round_results)
                        messages.append({"role": "user", "content":
                            f"用户请求：{user_query}\n\n"
                            f"工具执行结果：\n{result_text}\n\n"
                            "请根据以上工具结果继续完成用户请求。"})
                    # DSH：工具触碰文件后，重新发现 cwd→文件之间的嵌套 AGENTS.md/
                    # CLAUDE.md；只有内容变化时才追加新快照（旧快照保留，保证缓存前缀）。
                    if touched_paths:
                        for path in touched_paths:
                            if path not in known_instruction_paths:
                                known_instruction_paths.append(path)
                        known_instruction_paths = known_instruction_paths[-200:]
                        refreshed_files = _workspace_instruction_files(
                            workspace_path, known_instruction_paths)
                        refreshed_digest = _instruction_digest(refreshed_files)
                        if refreshed_digest != instruction_digest:
                            instruction_files = refreshed_files
                            instruction_digest = refreshed_digest
                            update_message = _render_instruction_message(
                                instruction_files, update=True)
                            if update_message is not None:
                                messages.append(update_message)
                                try:
                                    late_items = _agent_injection_items(
                                        workspace=workspace,
                                        workspace_path=workspace_path,
                                        instruction_files=instruction_files,
                                        instruction_added=True,
                                        first_request=False)
                                    if late_items:
                                        self._sse("inject", {"items": late_items})
                                except (OSError, TypeError, ValueError):
                                    pass
                    if agent_cancelled():
                        persist_agent_model_history()
                        self._sse("done", {"text": "", "stopped": True})
                        return
                    continue
                text = "".join(parts)
                # 轮次即将结束：先关闭插话接收，再领取最后一次到达的插话，
                # 避免“已接受但轮次立刻结束”导致消息丢失。
                if session_id:
                    _agent_runtime_deactivate(session_id, agent_runtime)
                if drain_agent_steering():
                    if text:
                        messages.append({"role": "assistant", "content": text})
                    continue
                done = {"text": text}
                usage = _usage_event(turn_usage) if backend == "openai" else None
                if usage:
                    if turn_usage_missing:
                        usage["cache_hit"] = None
                    done["usage"] = usage
                    totals = update_session_usage(session_id, turn_usage, "agent")
                    if totals:
                        done["session_usage"] = totals
                if session_id:
                    # 先发一个无副作用事件探测 SSE 是否还活着；客户端已刷新/
                    # 关闭时这里会把 _sse_client_gone 置位，随后把最终回答补进
                    # UI history，保证下次打开还能看到结果。
                    self._sse("keepalive", {})
                    persist_agent_model_history(text)
                self._sse("done", done)
                return
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 用户停止/关闭页面时客户端先断开，必须把已经完成的 tool 轮次和
            # 用户消息写回 model_history；否则下一轮会从旧检查点继续，丢掉中断段。
            if "persist_agent_model_history" in locals():
                try:
                    persist_agent_model_history()
                except (OSError, TypeError, ValueError):
                    pass
            pass
        except Exception as e:
            if "persist_agent_model_history" in locals():
                try:
                    persist_agent_model_history()
                except (OSError, TypeError, ValueError):
                    pass
            try:
                self._sse("error", {"error": f"{type(e).__name__}: {e}"})
            except OSError:
                pass
        finally:
            if agent_runtime is not None:
                _agent_runtime_unregister(
                    locals().get("session_id") or "", agent_runtime)

    def _sign(self, body):
        mode = "verify" if (body.get("mode") == "verify") else "compute"
        args = [sys.executable, os.path.join(ROOT, "code", "model_signature.py"),
                "--mode", mode, "--parent-pid", str(os.getpid())]
        one = (body.get("file") or "").strip()
        if one:
            args += ["--file", one]
        try:
            r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=300)
            self._json({"ok": r.returncode == 0, "mode": mode,
                        "out": (r.stdout or "")[-8000:], "err": (r.stderr or "")[-4000:]})
        except subprocess.TimeoutExpired:
            self._err(500, "签名任务超时")

    def _events(self):
        q = HUB.add()
        self._sse_start()
        try:
            self._sse("hello", {"ok": True})
            while True:
                try:
                    event, data = q.get(timeout=15)
                    self._sse(event, data)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            HUB.drop(q)


class LANHandler(Handler):
    """局域网只读对话页：只放行页面、模型清单和对话接口。

    训练 / 配置 / 签名 / 服务管理 / SSE 一概 403，避免把控制台暴露到内网。
    """

    server_version = "dlqq-webui-lan/1.0"
    GET_WHITELIST = ("/", "/chat.html", "/logo.ico", "/api/models", "/api/chat/configs")
    POST_WHITELIST = ("/api/chat",)

    def _auth(self, qs):
        return True                              # 内网对话页不带 token

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/vendor/"):
            self._static(path)
            return
        if path not in self.GET_WHITELIST:
            self._err(403, "局域网只开放对话页")
            return
        if path in ("/", "/chat.html"):
            self._send_file(os.path.join(WEB_DIR, "chat.html"),
                            "text/html; charset=utf-8")
        elif path == "/logo.ico":
            self._send_file(LOGO_PATH,
                            "image/x-icon")
        elif path == "/api/chat/configs":
            self._json({"ok": True, "configs": list_chat_configs(include_api=False)})
        else:
            self._json({"ok": True, "models": list_models()})

    def do_POST(self):
        if urlparse(self.path).path not in self.POST_WHITELIST:
            self._err(403, "局域网只开放对话页")
            return
        body = self._body()
        allowed = {c["name"] for c in list_chat_configs(include_api=False)}
        if (body.get("config") or "").strip() not in allowed:
            self._err(400, "配置不在清单里")
            return
        try:
            self._chat(body, {}, lan=True)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        except Exception as e:
            traceback.print_exc()
            try:
                self._err(500, f"{type(e).__name__}: {e}")
            except OSError:
                pass

    def _send_file(self, fp, ctype):
        try:
            with open(fp, "rb") as f:
                data = f.read()
        except OSError:
            self._err(404, "文件不存在")
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


CHAT_LOCK = threading.RLock()
CHAT_TIMEOUT = 600
CHAT_WORKER = {"key": "", "child": None, "queue": None}


def _stop_worker():
    """停掉对话子进程（换配置、进程死掉、退出时都走这里）。"""
    w = CHAT_WORKER
    child = w.get("child")
    if child:
        child.send({"op": "quit"})
        child.stop()
    w.update(key="", child=None, queue=None)


def ensure_worker(key, py, config_name):
    """按配置保证有一个可用的对话子进程；调用方必须持有 CHAT_LOCK。"""
    w = CHAT_WORKER
    if w["child"] and w["child"].alive() and w["key"] == key:
        return w
    _stop_worker()
    q = queue.Queue()

    def on_line(line):
        try:
            q.put(json.loads(line))
        except ValueError:
            pass

    child = spawn([py, os.path.join(ROOT, "code", "chat_worker.py"),
                   "--config", config_name, "--parent-pid", str(os.getpid())],
                  f"chat-{config_name}.log", on_line=on_line, stdin_pipe=True)
    try:
        msg = q.get(timeout=120)
    except queue.Empty:
        child.stop()
        raise RuntimeError("对话进程启动超时（看 chat-*.log）")
    if msg.get("event") == "error":
        child.stop()
        raise RuntimeError(msg.get("error") or "对话进程启动失败")
    w.update(key=key, child=child, queue=q)
    return w


def detect_nvidia():
    """查询本机 NVIDIA 显卡和驱动；没有 nvidia-smi 时返回不可用。"""
    exe = "nvidia-smi"
    cmd = [exe, "--query-gpu=name,driver_version", "--format=csv,noheader"]
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        line = (r.stdout or "").strip().splitlines()
        line = line[0].strip() if line else ""
        if not line:
            return {"nvidia": False, "name": "", "driver": "",
                    "error": (r.stderr or "nvidia-smi 无输出").strip()[-300:]}
        name, _, driver = line.rpartition(",")
        return {"nvidia": True, "name": name.strip(), "driver": driver.strip(),
                "error": ""}
    except (OSError, subprocess.SubprocessError) as e:
        return {"nvidia": False, "name": "", "driver": "",
                "error": f"{type(e).__name__}: {e}"}


def recommend_torch(gpu, info=None):
    """按显卡/驱动给出 torch 安装建议；版本可被 UI 文本框覆盖。"""
    info = info or {}
    installed = (info.get("torch_version") or "").split("+", 1)[0]
    base_version = installed or "2.14.1"

    def rec(index, reason):
        return {"index": index,
                "version": base_version,
                "install": f"{base_version}+{index}",
                "reason": reason}

    if not gpu.get("nvidia") and not info.get("cuda"):
        return rec("cpu", "未检测到 NVIDIA CUDA 显卡，推荐 CPU 版 torch")
    if info.get("cuda") and not gpu.get("nvidia"):
        return rec("cu126", "当前 torch 已检测到 CUDA，推荐 CUDA 12.6 版 torch")
    driver = (gpu.get("driver") or "").strip()
    m = re.match(r"(\d+)", driver)
    major = int(m.group(1)) if m else 0
    gpu_name = gpu.get("name") or info.get("gpu") or "NVIDIA GPU"
    if major >= 570:
        return rec("cu128", f"检测到 {gpu_name}（驱动 {driver}），推荐 CUDA 12.8 版 torch")
    if major >= 525:
        return rec("cu126", f"检测到 {gpu_name}（驱动 {driver}），推荐 CUDA 12.6 版 torch")
    return rec("cpu", f"检测到 {gpu_name}，但驱动 {driver or '未知'} 较旧；"
                      "建议更新驱动，或手动填写 CUDA 版本")


def latest_versions(info=None, gpu=None):
    """查询 PyPI / PyTorch 源，返回实际可选的 PyTorch 变体和最新版本。

    变体不是写死的 UI 分类：只有在该 PyTorch 源里确实查到 wheel 的变体才会返回。
    """
    info = info or {}
    gpu = gpu or {}
    cache = LATEST_CACHE.get("all")
    now = time.time()
    if cache and now - cache[0] < 1800:
        return cache[1]

    def get_json(url):
        req = urllib.request.Request(url, headers={"User-Agent": "dlqq-llm-webui/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def get_text(url):
        req = urllib.request.Request(url, headers={"User-Agent": "dlqq-llm-webui/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def pypi(name):
        data = get_json(f"https://pypi.org/pypi/{name}/json")
        return str((data.get("info") or {}).get("version") or "")

    def channel_label(channel):
        if channel == "cpu":
            return "CPU"
        if channel == "xpu":
            return "XPU"
        if re.fullmatch(r"cu\d+", channel):
            digits = channel[2:]
            return f"GPU / CUDA {digits[:-1]}.{digits[-1]}"
        return channel

    def channel_cuda(channel):
        if re.fullmatch(r"cu\d+", channel):
            digits = channel[2:]
            return f"{digits[:-1]}.{digits[-1]}"
        return ""

    def torch_channel(channel):
        html = unquote(get_text(f"https://download.pytorch.org/whl/{channel}/torch/"))
        versions = {}
        for mm in re.finditer(r"torch-([0-9][0-9A-Za-z.]*)(?:\+([0-9A-Za-z]+))?-", html):
            base, tag = mm.group(1), mm.group(2) or channel
            versions[f"{base}+{tag}"] = (base, tuple(int(x) for x in re.findall(r"\d+", base)))
        if not versions:
            return "", ""
        full = max(versions, key=lambda v: versions[v][1])
        return versions[full][0], full

    result = {"ok": False, "torch": "", "torch_base": "", "torch_variant": "",
              "torch_cuda": "", "torch_variants": [], "numpy": "", "transformers": "",
              "source": "network", "error": ""}
    errors = []

    # 已知 PyTorch wheel 源；只有真正返回 wheel 的源才会进入下拉框。
    channels = ["cpu", "cu126", "cu128", "cu130", "xpu"]
    torch_results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = {
            "numpy": pool.submit(pypi, "numpy"),
            "transformers": pool.submit(pypi, "transformers"),
        }
        for ch in channels:
            futures["torch:" + ch] = pool.submit(torch_channel, ch)
        for key, fut in futures.items():
            try:
                value = fut.result()
            except (OSError, ValueError, urllib.error.URLError) as e:
                errors.append(f"{key}: {type(e).__name__}")
                continue
            if key == "numpy":
                result["numpy"] = value
            elif key == "transformers":
                result["transformers"] = value
            else:
                channel = key.split(":", 1)[1]
                base, full = value
                if full:
                    torch_results[channel] = {"id": channel,
                                              "label": channel_label(channel),
                                              "cuda": channel_cuda(channel),
                                              "torch": base, "full": full}

    for ch in channels:
        if ch in torch_results:
            result["torch_variants"].append({k: v for k, v in torch_results[ch].items()
                                             if k != "full"})

    installed = (info.get("torch_version") or "").strip()
    m = re.search(r"\+(cpu|cu\d+|xpu)", installed)
    rec = recommend_torch(gpu, info)
    selected = m.group(1) if m else rec.get("index") or "cpu"
    if selected not in torch_results and torch_results:
        selected = next(iter(torch_results))
    if selected in torch_results:
        result["torch"] = torch_results[selected]["full"]
        result["torch_base"] = torch_results[selected]["torch"]
        result["torch_variant"] = selected
        result["torch_cuda"] = torch_results[selected]["cuda"]
    else:
        full = rec.get("install") or ""
        base = full.split("+", 1)[0] if full else ""
        result["torch"] = full
        result["torch_base"] = base
        result["torch_variant"] = selected
        result["torch_cuda"] = channel_cuda(selected)
        result["torch_variants"] = [{"id": selected,
                                     "label": channel_label(selected),
                                     "cuda": channel_cuda(selected),
                                     "torch": base}]
        result["source"] = "fallback"
    if not result["numpy"]:
        result["numpy"] = info.get("numpy_version") or ""
    if not result["transformers"]:
        result["transformers"] = info.get("transformers_version") or ""
    result["error"] = "；".join(errors)
    result["ok"] = bool(result["torch"] or result["numpy"] or result["transformers"])
    if result["ok"]:
        LATEST_CACHE["all"] = (now, result)
    return result


LATEST_CACHE = {}
PROBE_CACHE = {}


def probe_python(py, use_cache=True):
    """探测解释器：版本 / 位数 / torch / numpy / transformers / CUDA。

    结果按 (exe, mtime) 缓存 10 分钟；点“测试环境”时传 use_cache=False 拿实时结果。
    """
    try:
        key = (os.path.abspath(py), os.path.getmtime(py))
    except OSError:
        key = (py, 0)
    now = time.time()
    if use_cache:
        hit = PROBE_CACHE.get(key)
        if hit and now - hit[0] < 600:
            return hit[1]

    code = ("import json,sys,platform;"
            "import importlib.util;"
            "d={'version':sys.version.split()[0],'arch':platform.architecture()[0],"
            "'exe':sys.executable,"
            "'torch':importlib.util.find_spec('torch') is not None,"
            "'numpy':importlib.util.find_spec('numpy') is not None,"
            "'transformers':importlib.util.find_spec('transformers') is not None,"
            "'pip':importlib.util.find_spec('pip') is not None,"
            "'ensurepip':importlib.util.find_spec('ensurepip') is not None};"
            "print(json.dumps(d))")
    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONSAFEPATH"] = "1"
    env.pop("PYTHONPATH", None)
    try:
        r = subprocess.run([py, "-s", "-P", "-c", code], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "tried": [py]}
    lines = (r.stdout or "").strip().splitlines()
    if not lines:
        return {"ok": False, "error": (r.stderr or "探测没有输出").strip()[-500:],
                "tried": [py]}
    try:
        info = json.loads(lines[-1])
    except ValueError:
        return {"ok": False, "error": "解析探测输出失败", "tried": [py]}
    info["ok"] = True
    if info.get("torch"):
        try:
            r2 = subprocess.run(
                [py, "-s", "-P", "-c", "import torch;print(torch.__version__);"
                           "print(int(torch.cuda.is_available()));"
                           "print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=120, env=env)
            lines2 = (r2.stdout or "").strip().splitlines()
            info["torch_version"] = lines2[0] if lines2 else ""
            info["cuda"] = bool(int(lines2[1])) if len(lines2) > 1 else False
            info["gpu"] = lines2[2] if len(lines2) > 2 else ""
        except (OSError, ValueError, subprocess.TimeoutExpired):
            info["torch_version"] = ""
            info["cuda"], info["gpu"] = False, ""
    else:
        info["torch_version"] = ""
        info["cuda"], info["gpu"] = False, ""
    info["numpy_version"] = ""
    info["transformers_version"] = ""
    try:
        r3 = subprocess.run(
            [py, "-s", "-P", "-c",
             "import importlib.metadata as m\n"
             "for n in ('numpy','transformers'):\n"
             "    try: print(n + '=' + m.version(n))\n"
             "    except Exception: print(n + '=')"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, env=env)
        for line in (r3.stdout or "").splitlines():
            if line.startswith("numpy="):
                info["numpy_version"] = line.split("=", 1)[1].strip()
            elif line.startswith("transformers="):
                info["transformers_version"] = line.split("=", 1)[1].strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    if use_cache:
        PROBE_CACHE[key] = (now, info)
    return info


VERIFIED = {}


def _py_key(exe):
    return os.path.normcase(os.path.abspath(exe))


def verified_info(exe):
    return VERIFIED.get(_py_key(exe))


def remember_verified(exe, info):
    VERIFIED[_py_key(exe)] = {"exe": exe, "info": info, "ts": time.time()}


def port_in_use(port, host="127.0.0.1", timeout=0.3):
    """端口上已经有人在听？用来在启动服务前挡住重复实例。"""
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()





def _lan_ipv4_from_adapters():
    """用 GetAdaptersInfo 找“像样的”局域网 IPv4：192.168.x.x、有网关、非虚拟网卡。"""
    if os.name != "nt":
        return ""
    from ctypes import wintypes

    class IP_ADDR_STRING(ctypes.Structure):
        pass

    IP_ADDR_STRING._fields_ = [
        ("Next", ctypes.POINTER(IP_ADDR_STRING)),
        ("IpAddress", ctypes.c_char * 16),
        ("IpMask", ctypes.c_char * 16),
        ("Context", wintypes.DWORD),
    ]

    class IP_ADAPTER_INFO(ctypes.Structure):
        pass

    IP_ADAPTER_INFO._fields_ = [
        ("Next", ctypes.POINTER(IP_ADAPTER_INFO)),
        ("ComboIndex", wintypes.DWORD),
        ("AdapterName", ctypes.c_char * 260),
        ("Description", ctypes.c_char * 132),
        ("AddressLength", wintypes.UINT),
        ("Address", ctypes.c_ubyte * 8),
        ("Index", wintypes.DWORD),
        ("Type", wintypes.UINT),
        ("DhcpEnabled", wintypes.UINT),
        ("CurrentIpAddress", ctypes.POINTER(IP_ADDR_STRING)),
        ("IpAddressList", IP_ADDR_STRING),
        ("GatewayList", IP_ADDR_STRING),
        ("DhcpServer", IP_ADDR_STRING),
        ("HaveWins", wintypes.BOOL),
        ("PrimaryWinsServer", IP_ADDR_STRING),
        ("SecondaryWinsServer", IP_ADDR_STRING),
        ("LeaseObtained", wintypes.DWORD),
        ("LeaseExpires", wintypes.DWORD),
    ]

    iphlpapi = ctypes.windll.iphlpapi
    size = wintypes.ULONG(0)
    iphlpapi.GetAdaptersInfo(None, ctypes.byref(size))      # 先问需要多大
    buf = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetAdaptersInfo(buf, ctypes.byref(size)) != 0:
        return ""

    skip = ("vmware", "virtual", "hyper-v", "wsl", "loopback", "tap", "npcap", "vpn", "ppp")
    found = []
    node = ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_INFO))
    while node:
        a = node.contents
        desc = a.Description.decode("mbcs", "replace").lower()
        ip = a.IpAddressList.IpAddress.decode("ascii", "replace").rstrip("\x00")
        gw = a.GatewayList.IpAddress.decode("ascii", "replace").rstrip("\x00")
        if (ip.startswith("192.168.") and gw not in ("", "0.0.0.0")
                and not any(k in desc for k in skip)):
            found.append(ip)
        node = a.Next
    return found[0] if found else ""


def local_ip():
    """本机在局域网里的 IPv4。

    优先物理网卡的 192.168.x.x（虚拟网卡、VPN 会被跳过）；实在找不到
    才退回默认路由的出口地址。拿不到就返回 127.0.0.1。
    """
    try:
        ip = _lan_ipv4_from_adapters()
        if ip:
            return ip
    except (AttributeError, OSError, ValueError):
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))          # UDP connect 不发包，只为让系统选出口网卡
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()








class WebUIServer(ThreadingHTTPServer):
    """WebUI 主端口独占：端口被占用时不要静默复用。"""
    allow_reuse_address = False


def bind_port(host, want):
    """绑定 WebUI 端口；被占用时询问新端口，直接回车退出。"""
    while True:
        try:
            return WebUIServer((host, want), Handler), want
        except OSError as e:
            print(f"[错误] 端口 {want} 被占用：{e}")
            if not sys.stdin or not sys.stdin.isatty():
                print("[错误] 当前不是交互终端，无法询问新端口；"
                      "请用 --port 指定空闲端口，或关掉占用该端口的程序。")
                sys.exit(1)
            try:
                ans = input("       直接回车退出；或输入新的端口号：").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[退出] 已取消启动。")
                sys.exit(1)
            if not ans:
                print("[退出] 已取消启动。")
                sys.exit(0)
            try:
                n = int(ans)
                if not (1 <= n <= 65535):
                    raise ValueError
            except ValueError:
                print(f"[错误] 端口号不合法：{ans}（应为 1–65535）")
                continue
            want = n


def main():
    global JOB_HANDLE
    ap = argparse.ArgumentParser(description="dlqq-llm 本地 WebUI")
    ap.add_argument("--port", type=int, default=0,
                    help="端口，默认 49134；被占用时会询问新端口")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址，默认只绑本机")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--lan-port", type=int, default=49135,
                    help="局域网对话页端口，默认 49135")
    ap.add_argument("--lan-host", default="0.0.0.0",
                    help="局域网对话页监听地址，默认所有网卡")
    ap.add_argument("--no-lan", action="store_true", help="不启动局域网对话页")
    a = ap.parse_args()

    JOB_HANDLE = _make_job_object()
    STATE["token"] = secrets.token_urlsafe(12)
    want = a.port or 49134
    common.hide_dir(os.path.join(ROOT, ".ai_res"))
    ensure_cache_dir()
    os.makedirs(LOG_DIR, exist_ok=True)
    mcp_start_all()
    mcp_monitor_start()

    httpd, port = bind_port(a.host, want)
    url = f"http://{a.host}:{port}/?t={STATE['token']}"
    print("=" * 66)
    print("  dlqq-llm WebUI")
    print("=" * 66)
    print(f"[地址] {url}")

    lan = None
    if not a.no_lan:
        try:
            lan = ThreadingHTTPServer((a.lan_host, a.lan_port), LANHandler)
        except OSError as e:
            print(f"[警告] 局域网对话页没起来（{a.lan_host}:{a.lan_port}）：{e}")
        else:
            lan.daemon_threads = True
            threading.Thread(target=lan.serve_forever, daemon=True,
                             name="lan-chat").start()
            print(f"[内网] http://{local_ip()}:{a.lan_port}/   （只有对话页）")
            print("[提示] 首次可能需要在 Windows 防火墙里允许 Python 访问专用网络")

    print("[注意] 关掉本窗口 = 退出，所有子进程（训练/服务）一起结束")
    print("[提示] 关浏览器不影响运行，重新访问上面的地址即可")
    print("=" * 66, flush=True)

    httpd.daemon_threads = True
    if not a.no_browser:
        try:
            webbrowser.open(url)   # 先监听成功再开浏览器，避免打开时页面还没起来
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[退出] 收到 Ctrl+C")
    finally:
        stop_all()
        if lan:
            try:
                lan.server_close()
            except OSError:
                pass
        print("[退出] 子进程已清理")


if __name__ == "__main__":
    main()
