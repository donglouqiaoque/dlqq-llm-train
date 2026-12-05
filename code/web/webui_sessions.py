# -*- coding: utf-8 -*-
r"""WebUI 会话、工作区、附件和 DSH 媒体辅助。"""
import base64
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

import common
import dsh_session_import

from webui_state import *  # noqa: F401,F403
from qq_workspaces import QQ_SPACES


def _write_json_atomic(path, data, indent=2):
    """原子写 JSON：先写同目录临时文件并刷盘，再 os.replace。

    Windows 更新/强制关机可能在写会话文件中间断电；直接覆盖会把
    session JSON 截断。临时文件+replace 保证旧文件要么完整保留，要么
    被完整的新文件替换。
    """
    if not path:
        return False
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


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
        if not _write_json_atomic(WORKSPACE_FILE, data, indent=2):
            raise OSError(f"写入工作区注册表失败：{WORKSPACE_FILE}")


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
            if wid.startswith("qq-"):
                return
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
    if str(wid).startswith("qq-"):
        return QQ_SPACES.workspace(wid)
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


def pick_workspace_folder(initial_path=""):
    """在 WebUI 所在桌面弹出原生目录选择框，返回绝对路径。"""
    if os.name != "nt":
        raise ValueError("当前系统不支持原生目录选择")
    # 用一个 TopMost 的隐藏 owner 承载 FolderBrowserDialog：
    # 浏览器窗口在后台时，普通对话框可能被压到浏览器下面；owner 置顶后
    # 系统会把模态对话框保持在最前，避免用户必须最小化浏览器。
    script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "Add-Type -AssemblyName System.Windows.Forms;"
        "$owner=New-Object System.Windows.Forms.Form;"
        "$owner.Text='浏览工作区目录';"
        "$owner.TopMost=$true;"
        "$owner.ShowInTaskbar=$false;"
        "$owner.FormBorderStyle=[System.Windows.Forms.FormBorderStyle]::None;"
        "$owner.StartPosition=[System.Windows.Forms.FormStartPosition]::CenterScreen;"
        "$owner.Width=1;"
        "$owner.Height=1;"
        "$owner.Opacity=0;"
        "$owner.Show();"
        "$owner.Activate();"
        "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
        "$d.Description='浏览工作区目录';"
        "if($env:DLQQ_PICK_INITIAL){$d.SelectedPath=$env:DLQQ_PICK_INITIAL};"
        "$d.ShowNewFolderButton=$true;"
        "if($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK)"
        "{[Console]::Out.Write($d.SelectedPath)};"
        "$owner.Dispose()"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-Command", script],
        capture_output=True, timeout=300, creationflags=flags,
        env=dict(os.environ, DLQQ_PICK_INITIAL=initial_path))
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
    default = default_workspace(reg)
    if default and wid == default.get("id"):
        return None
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
    # 已有标题（包括旧会话的超长标题）原样保留，避免自动保存时截断；
    # 只有从首条用户消息自动生成的标题才限制在 10 个字以内。
    title = str(body_title or "").strip()
    if title:
        return title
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
                return text[:10]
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
            if str(data.get("workspace_id") or "").startswith("qq-"):
                continue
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
        for key in ("tool_calls", "tool_call_id", "name", "reasoning_content"):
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
        if str((old or {}).get("workspace_id") or "").startswith("qq-"):
            wid = old["workspace_id"]
        if wid.startswith("qq-") and not QQ_SPACES.owns(wid, sid):
            raise ValueError("QQ 会话与工作区不匹配")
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
    # Agent 内置工具（RAGFlow）独立于 MCP 服务器，单独保存勾选列表。
    if "local_tools" in body:
        raw_local_tools = body.get("local_tools")
    else:
        raw_local_tools = (old or {}).get("local_tools")
    local_tools = None
    if isinstance(raw_local_tools, list):
        local_tools = []
        for name in raw_local_tools:
            name = str(name or "").strip()
            if name and name not in local_tools:
                local_tools.append(name)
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
        "local_tools": local_tools,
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
        "last_request_model": (old or {}).get("last_request_model"),
        "last_request_model_label": (old or {}).get("last_request_model_label"),
        "usage_model": (old or {}).get("usage_model"),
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
        if not _write_json_atomic(path, data, indent=2):
            raise OSError(f"写入会话失败：{path}")
    remember_last_session(sid, kind, wid)
    return data


def delete_session(sid, confirm_workspace=None, confirm_name=None):
    if QQ_SPACES.manages_session(sid):
        return False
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
    if not remove_session_files(sid):
        return False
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


def remove_session_files(sid):
    path = _session_path(sid)
    if not path:
        return False
    with SESSION_LOCK:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            try:
                with open(path, "w", encoding="utf-8"):
                    pass
            except OSError:
                return False
    cleanup_attachments(sid)
    cleanup_dsh_import(sid)
    clear_agent_checkpoint(sid)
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
            if not _write_json_atomic(path, data, indent=2):
                return False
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
            f.flush()
            os.fsync(f.fileno())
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
            f.flush()
            os.fsync(f.fileno())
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


def agent_checkpoint_status(sid, session=None):
    """返回进程/关机中断后遗留的 checkpoint 摘要；旧前缀/正常结束返回 None。"""
    checkpoint = load_agent_checkpoint(sid or "")
    if not checkpoint:
        return None
    messages = checkpoint.get("messages")
    if not isinstance(messages, list) or not messages:
        return None
    stored = (session or {}).get("model_history")
    if isinstance(stored, list) and stored and _messages_are_prefix(
            messages, stored):
        return None
    started = checkpoint.get("started_tool_calls")
    return {
        "saved_at": checkpoint.get("saved_at") or 0,
        "messages": len(messages),
        "started_tool_calls": len(started) if isinstance(started, list) else 0,
    }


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
        data["title"] = str(title or "").strip()[:10] or "新会话"
        data["updated_at"] = time.time()
        try:
            if not _write_json_atomic(path, data, indent=2):
                return None
        except OSError:
            return None
    return data


def move_session(sid, workspace_id):
    """把 Agent 会话移动到另一个工作区；下一次 tools/call 自动使用新路径。"""
    data = load_session(sid)
    if not data or (data.get("kind") or "chat") != "agent":
        return None
    if any(str(w).startswith("qq-") for w in (workspace_id, data.get("workspace_id"))):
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
            if not _write_json_atomic(path, data, indent=2):
                return None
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
__all__ = [name for name in globals() if not name.startswith("__")]
