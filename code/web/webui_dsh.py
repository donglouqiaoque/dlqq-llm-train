# -*- coding: utf-8 -*-
r"""DSH v4 会话 ZIP 导入。"""
import json
import os
import time
import uuid

import dsh_session_import

from webui_state import *  # noqa: F401,F403
from webui_sessions import *  # noqa: F401,F403
from webui_agent import *  # noqa: F401,F403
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
__all__ = [name for name in globals() if not name.startswith("__")]
