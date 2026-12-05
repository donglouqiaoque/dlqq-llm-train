# -*- coding: utf-8 -*-
r"""WebUI HTTP 与局域网只读对话页的 Handler。"""
import base64
import datetime
import hashlib
import json
import mimetypes
import os
import queue
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote, urlsplit

import common
import cli_client
import cli_logs
import agent_tools
import dsh_session_import
import ollama_client as ollama
import mcp_client
import openai_client
import ragflow_client
import qq_service

from webui_state import *  # noqa: F401,F403
from webui_sessions import *  # noqa: F401,F403
from webui_mcp import *  # noqa: F401,F403
from webui_agent import *  # noqa: F401,F403
from webui_runtime import *  # noqa: F401,F403
from webui_dsh import *  # noqa: F401,F403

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
        qq_turn = getattr(self, "_qq_turn", None)
        if qq_turn is not None:
            qq_turn.record(event, data)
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
        if rel == "logo.ico":                      # 旧页面兼容
            fp = LOGO_PATH
        elif rel == "logo.png":                    # 高分辨率站点图标
            fp = LOGO_PNG_PATH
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
        elif path == "/api/cli":
            self._json({"ok": True, "tools": cli_client.status(refresh=True)})
        elif path == "/api/cli/logs":
            try:
                cursor = int(qs.get("cursor", ["0"])[0])
            except ValueError:
                return self._err(400, "日志游标无效")
            self._json({"ok": True, **cli_logs.snapshot(qs.get("call", [""])[0],
                                                       qs.get("previous", [""])[0], cursor)})
        elif path == "/api/sessions":
            reg = load_workspace_registry()
            sid = (qs.get("id") or [""])[0]
            if sid:
                data = load_session(sid)
                if not data:
                    return self._err(404, "会话不存在")
                interrupted = None
                if (data.get("kind") or "") == "agent":
                    interrupted = agent_checkpoint_status(sid, data)
                # 完整模型历史只给后端续聊用，不回传浏览器；导入会话可能很大。
                data = dict(data)
                data.pop("model_history", None)
                # 工具声明快照只给后端复用缓存前缀，不把完整 schema 回传浏览器。
                data.pop("tool_snapshot", None)
                data["running"] = _agent_session_running(sid)
                data["interrupted"] = interrupted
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
            chip = detect_system_chip(gpu)
            recommend = recommend_torch(gpu, info)
            # RAGFlow 只在 WebUI 启动探测或 RAG 页手动探测；环境页的
            # 「检测环境」不重复访问外部 RAGFlow 服务，这里只回读最近状态。
            ragflow_status = STATE.get("ragflow_status") or {
                "ok": False, "status": "unknown", "reachable": False,
                "dataset_count": 0, "datasets": [], "error": "",
            }
            return self._json({
                "ok": bool(info and info.get("ok") and not missing),
                "python": py,
                "source": source,
                "verified": bool(info and info.get("ok")),
                "info": info,
                "missing": missing,
                "installing": installing,
                "webui_python": sys.executable,
                "system": {"gpu": gpu, "chip": chip,
                           "devices": (info or {}).get("devices") or [],
                           "ragflow": ragflow_status,
                           "torch_recommend": recommend},
            })
        elif path == "/api/env/log":
            c = STATE.get("env_install")
            self._json({
                "ok": True,
                "raw": tail_env_log_raw(),
                "running": bool(c and c.alive()),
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
        elif path == "/api/rag/config":
            try:
                cfg = ragflow_client.load_config()
            except ragflow_client.RAGFlowError as e:
                return self._err(400, str(e))
            self._json({"ok": True, "config": ragflow_client.public_config(cfg)})
        elif path == "/api/rag/probe":
            status = ragflow_client.probe(timeout=4)
            STATE["ragflow_status"] = status
            self._json({"ok": True, "ragflow": status})
        elif path == "/api/rag/models":
            # RAG 页的“大模型检索”只列 API 对话模型，本地字符级模型不适合
            # 做检索词改写；这里不返回任何 Key。
            models = []
            for item in list_chat_configs():
                if item.get("backend") != "openai":
                    continue
                models.append({
                    "name": item.get("name") or "",
                    "label": item.get("label") or item.get("name") or "",
                    "model": item.get("model") or "",
                    "api_id": item.get("api_id") or "",
                    "tool_use": item.get("tool_use") or "unknown",
                })
            self._json({"ok": True, "models": models})
        elif path == "/api/rag/logs":
            limit = (qs.get("limit") or ["50"])[0]
            self._json({"ok": True,
                        "logs": ragflow_client.load_traces(limit)})
        elif path == "/api/openai/configs":
            self._json({"ok": True,
                        "apis": [public_openai_api(a) for a in load_openai_apis()],
                        "status": load_openai_status()})
        elif path == "/api/agent/configs":
            self._json({"ok": True, "models": agent_models(),
                        "servers": load_mcp_servers(),
                        "local_tools": agent_tools.metadata(),
                        "status": load_mcp_status()})
        elif path == "/api/qq/config":
            qq_service.QQ.refresh_workspace_names()
            self._json({
                "ok": True,
                "config": qq_service.load_qq_config(),
                "status": qq_service.QQ.status(),
                "models": qq_service.prepare_qq_models(),
                **QQ_SPACES.snapshot(),
            })
        elif path == "/api/qq/workspaces":
            self._json({"ok": True, **QQ_SPACES.snapshot()})
        elif path == "/api/qq/history":
            wid = (qs.get("workspace") or [""])[0]
            sid = (qs.get("session") or [""])[0]
            if not QQ_SPACES.owns(wid, sid):
                return self._err(404, "此 QQ 工作区没有该会话")
            self._json({"ok": True, "history": (load_session(sid) or {}).get("history") or []})
        elif path == "/api/qq/logs":
            since = (qs.get("since") or ["0"])[0]
            self._json({"ok": True, "status": qq_service.QQ.status(),
                        "logs": qq_service.QQ.logs(since)})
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
            elif path == "/api/env/stop":
                self._env_stop()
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
            elif path == "/api/rag/config":
                try:
                    cfg = ragflow_client.save_config(body)
                except ragflow_client.RAGFlowError as e:
                    return self._err(400, str(e))
                self._json({"ok": True,
                            "config": ragflow_client.public_config(cfg)})
            elif path == "/api/rag/test":
                self._rag_test(body)
            elif path == "/api/rag/retrieve":
                self._rag_retrieve(body)
            elif path == "/api/rag/llm_retrieve":
                self._rag_llm_retrieve(body)
            elif path == "/api/rag/logs/clear":
                ragflow_client.clear_traces()
                self._json({"ok": True})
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
            elif path == "/api/attachments/check":
                # 草稿跨刷新恢复时校验附件是否仍在 .cache/attachments 下。
                raw_paths = body.get("paths")
                if not isinstance(raw_paths, list):
                    raw_paths = []
                root = os.path.realpath(ATTACHMENT_DIR)
                items = []
                for raw_path in raw_paths[:100]:
                    value = str(raw_path or "").strip()
                    if not value:
                        continue
                    try:
                        real = os.path.realpath(os.path.abspath(value))
                        ok = ((real == root or real.startswith(root + os.sep))
                              and os.path.isfile(real))
                    except OSError:
                        ok = False
                    items.append({"path": value, "ok": bool(ok)})
                self._json({"ok": True, "items": items})
            elif path == "/api/workspaces/pick":
                try:
                    initial = QQ_SPACES.snapshot()["root"] if body.get("scope") == "qq" else ""
                    picked = pick_workspace_folder(initial)
                except Exception as e:
                    return self._err(500, f"{type(e).__name__}: {e}")
                self._json({"ok": True, "path": picked or ""})
            elif path == "/api/workspaces":
                action = str(body.get("action") or "add").lower()
                if action == "rename":
                    wid = str(body.get("id") or "")
                    default_ws = default_workspace()
                    if default_ws and wid == default_ws.get("id"):
                        return self._err(400, "默认工作区不允许改名")
                    w = rename_workspace(wid, body.get("title") or "")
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
                accepted = _agent_steer(sid, content, body.get("ts") or "",
                                        body.get("request_id") or "")
                self._json({"ok": True, "accepted": bool(accepted),
                            "id": (accepted or {}).get("id") or "",
                            "placement": "steering" if accepted else "queue"})
            elif path == "/api/agent/stop":
                sid = _session_id(body.get("session_id") or body.get("id"))
                if not sid:
                    return self._err(400, "缺少会话 ID")
                result = _agent_cancel(sid)
                self._json({"ok": True,
                            "stopped": bool(result.get("stopped")),
                            "pending_steering": result.get("pending_steering") or []})
            elif path == "/api/agent/chat":
                self._agent_chat(body)
            elif path == "/api/qq/config":
                try:
                    cfg = qq_service.save_qq_config(body)
                except (OSError, ValueError) as e:
                    return self._err(400, f"{type(e).__name__}: {e}")
                self._json({"ok": True, "config": cfg,
                            "status": qq_service.QQ.status()})
            elif path == "/api/qq/root":
                try:
                    qq_service.QQ.move_root(body.get("path"))
                except (OSError, ValueError) as e:
                    return self._err(400, str(e))
                self._json({"ok": True, **QQ_SPACES.snapshot()})
            elif path == "/api/qq/workspace/name":
                try:
                    QQ_SPACES.rename(body.get("workspace_id"), body.get("name"))
                except ValueError as exc:
                    return self._err(400, str(exc))
                self._json({"ok": True})
            elif path in ("/api/qq/session/rename", "/api/qq/session/delete", "/api/qq/session/model"):
                try:
                    qq_service.QQ.edit_session(str(body.get("workspace_id") or ""),
                                               str(body.get("session_id") or ""),
                                               path.rsplit("/", 1)[1], body)
                except (ValueError, OSError) as exc:
                    return self._err(400, str(exc))
                self._json({"ok": True})
            elif path == "/api/qq/session":
                wid = str(body.get("workspace_id") or "")
                peer = next((w for w in QQ_SPACES.snapshot()["workspaces"] if w["id"] == wid), None)
                if not peer:
                    return self._err(404, "QQ 工作区不存在")
                _, sid, reply = QQ_SPACES.route(peer["kind"], peer["target"], str(body.get("command") or ""))
                qq_service.QQ.log("session", reply, {"workspace_id": wid, "session_id": sid})
                self._json({"ok": True, "reply": reply, **QQ_SPACES.snapshot()})
            elif path == "/api/qq/start":
                try:
                    qq_service.QQ.start(body.get("config") or body)
                except (ValueError, OSError) as e:
                    return self._err(400, str(e))
                self._json({"ok": True, "status": qq_service.QQ.status()})
            elif path == "/api/qq/stop":
                qq_service.QQ.stop()
                self._json({"ok": True, "status": qq_service.QQ.status()})
            elif path == "/api/qq/logs/clear":
                qq_service.QQ.clear_logs()
                self._json({"ok": True})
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

    def _env_stop(self):
        """停止正在运行的依赖安装；必须连同 pip 子进程一起结束。"""
        c = STATE.get("env_install")
        if not c or not c.alive():
            STATE["env_install"] = None
            return self._json({"ok": True, "stopped": False})
        c.stop(tree=True)
        STATE["env_install"] = None
        HUB.push("env-raw", {"data": "\r\n[环境] 安装已停止\r\n"})
        self._json({"ok": True, "stopped": True})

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
        raw_index = body.get("torch_index")
        index = "auto" if raw_index is None else str(raw_index).strip()
        torch_type = (body.get("torch_type") or "").strip().lower()
        category = (body.get("torch_category") or "").strip().lower()
        spec = (body.get("torch_version") or "").strip()
        torch_version = spec
        suffix = ""
        if spec:
            m = re.fullmatch(
                r"([0-9][0-9A-Za-z.!_-]*)(?:\+(cpu|cu\d+|xpu|rocm[0-9.]+))?",
                spec)
            if not m:
                return self._err(400, "torch_version 不合法，示例：2.14.1 或 2.14.1+cu126")
            torch_version = m.group(1)
            suffix = m.group(2) or ""
        if suffix:
            index = suffix
        elif torch_type in ("cpu", "xpu"):
            index = torch_type
        elif torch_type == "gpu" and not re.fullmatch(r"cu\d+", index):
            index = recommend_torch(detect_nvidia())["index"]
        if not (index in ("auto", "cpu", "xpu")
                or re.fullmatch(r"cu\d+", index or "")
                or re.fullmatch(r"rocm[0-9.]+", index or "")
                or (category == "apple" and not index)
                or index.startswith(("https://", "http://"))):
            return self._err(400, "torch_index 不合法")
        if index == "auto":
            index = recommend_torch(detect_nvidia())["index"]
        if not index and category != "apple":
            return self._err(400, "未找到可用的 PyTorch 版本")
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
        m = re.search(r"\+(cpu|cu\d+|xpu|rocm[0-9.]+)", installed_torch)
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
        name = f"env/install-{time.strftime('%Y%m%d-%H%M%S')}.log"
        PROBE_CACHE.clear()
        VERIFIED.clear()
        STATE["env_install"] = spawn(
            args, name, raw=True,
            on_raw=lambda data: HUB.push("env-raw", {"data": data}))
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
        log_name = f"train/{name}-{time.strftime('%Y%m%d-%H%M%S')}.log"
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
        if raw_cfg.startswith("cli:"):
            if lan:
                return self._err(403, "CLI 仅限本地控制台")
            return self._chat_cli(raw_cfg, body)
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

    def _chat_cli(self, name, body):
        msgs = body.get("messages") or []
        if not msgs and body.get("text"):
            msgs = [{"role": "user", "content": body["text"]}]
        if not isinstance(msgs, list) or not msgs:
            return self._err(400, "消息为空")
        msgs = merge_session_history(_session_id(body.get("session_id")), msgs,
                                     body.get("history_start"))
        self._sse_start()
        try:
            self._sse("meta", {"model": name, "config": name, "info": {"backend": "cli"}})

            def heartbeat():
                # fetch 中止后，下一次心跳触发断线清理并结束 CLI 子进程。
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                return False

            answer = cli_client.reply(name, msgs, [], heartbeat, body.get("thinking"))["content"]
            self._sse("token", {"text": answer})
            self._sse("done", {"text": answer})
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, RuntimeError, ValueError) as exc:
            self._sse("error", {"error": str(exc)})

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
                    _session_id(body.get("session_id")), usage_total, "chat",
                    model=model)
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

        STATE["server"] = spawn(args, f"server/{port}.log", on_line=on_line)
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

    def _rag_config_from_body(self, body):
        """测试/检索时允许使用表单里的草稿配置；空 API Key 沿用已保存值。"""
        data = body.get("config") if isinstance(body.get("config"), dict) else body
        existing = ragflow_client.load_config()
        return ragflow_client.normalize_config(data, existing)

    def _rag_test(self, body):
        try:
            cfg = self._rag_config_from_body(body)
        except ragflow_client.RAGFlowError as e:
            return self._err(400, str(e))
        try:
            datasets = ragflow_client.list_datasets(cfg)
        except ragflow_client.RAGFlowError as e:
            public = ragflow_client.public_config(cfg)
            STATE["ragflow_status"] = {
                "ok": False, "status": "error", "reachable": False,
                "dataset_count": 0, "datasets": [], "error": str(e),
                "base_url": public.get("base_url"),
                "port": public.get("port"),
                "api_key_env": public.get("api_key_env"),
                "env_ready": bool(public.get("env_ready")),
            }
            return self._err(502, str(e))
        public = ragflow_client.public_config(cfg)
        STATE["ragflow_status"] = {
            "ok": True, "status": "ok", "reachable": True,
            "dataset_count": len(datasets), "datasets": [
                {"id": str(item.get("id") or ""),
                 "name": str(item.get("name") or item.get("id") or "")}
                for item in datasets
                if isinstance(item, dict) and item.get("id")
            ], "error": "",
            "base_url": public.get("base_url"),
            "port": public.get("port"),
            "api_key_env": public.get("api_key_env"),
            "env_ready": bool(public.get("env_ready")),
        }
        STATE["ragflow_status"]["dataset_count"] = len(
            STATE["ragflow_status"]["datasets"])
        self._json({"ok": True, "datasets": datasets, "count": len(datasets),
                    "config": public})

    def _rag_retrieve(self, body):
        question = str(body.get("question") or "").strip()
        if not question:
            return self._err(400, "检索问题不能为空")
        try:
            cfg = self._rag_config_from_body(body)
        except ragflow_client.RAGFlowError as e:
            return self._err(400, str(e))
        dataset_ids = body.get("dataset_ids")
        if not isinstance(dataset_ids, list) or not dataset_ids:
            dataset_ids = cfg.get("dataset_ids") or []
        if not dataset_ids:
            return self._err(400, "请至少选择一个知识库")
        try:
            chunks = ragflow_client.retrieve(
                cfg, question, dataset_ids, body.get("top_k"))
        except ragflow_client.RAGFlowError as e:
            return self._err(502, str(e))
        self._json({"ok": True, "chunks": chunks, "count": len(chunks),
                    "config": ragflow_client.public_config(cfg)})

    def _rag_llm_retrieve(self, body):
        question = str(body.get("question") or "").strip()
        if not question:
            return self._err(400, "检索问题不能为空")
        try:
            cfg = self._rag_config_from_body(body)
        except ragflow_client.RAGFlowError as e:
            return self._err(400, str(e))
        dataset_ids = body.get("dataset_ids")
        if not isinstance(dataset_ids, list) or not dataset_ids:
            dataset_ids = cfg.get("dataset_ids") or []
        if not dataset_ids:
            return self._err(400, "请至少选择一个知识库")
        model = str(body.get("model") or "").strip() or None
        try:
            result = agent_tools.llm_retrieve(
                question, dataset_ids=dataset_ids,
                top_k=body.get("top_k"), model=model, cfg=cfg,
                source="rag")
        except ValueError as e:
            return self._err(400, str(e))
        except ragflow_client.RAGFlowError as e:
            return self._err(502, str(e))
        except openai_client.OpenAIError as e:
            return self._err(502, f"大模型检索失败：{e}")
        except (OSError, urllib.error.URLError) as e:
            return self._err(502, f"大模型检索失败：{type(e).__name__}: {e}")
        self._json({
            "ok": True,
            **result,
            # 兼容旧前端字段名；新字段是 rewritten_query。
            "query": result.get("rewritten_query") or question,
            "original_question": question,
            "config": ragflow_client.public_config(cfg),
        })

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
        elif model.startswith("cli:"):
            try:
                cli_info = cli_client.model_info(model)
            except ValueError as exc:
                return self._err(400, str(exc))
            backend = "cli"
            tag = model
            model_label = cli_info["label"]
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
        requested_level = body.get("thinking")
        if isinstance(requested_level, str) and requested_level in (thinking_info.get("reasoning_efforts") or {}):
            thinking = requested_level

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
            # local_tools 缺省表示兼容旧前端：默认挂载全部内置工具；
            # 显式传 [] 表示用户在工具列表里关掉了全部内置工具。
            local_requested = body.get("local_tools")
            if not isinstance(local_requested, list):
                local_requested = None
            local_defs = agent_tools.definitions_for(local_requested)
            qq_key = str(body.get("qq_reply_key") or "")
            qq_wid = str(body.get("workspace_id") or "")
            qq_sid = _session_id(body.get("session_id"))
            if qq_key and qq_service.QQ.file_sender(qq_key, qq_wid, qq_sid):
                local_defs = [*local_defs, qq_service.SEND_FILE_TOOL]
            current_catalog_names = []
            # 本轮运行期间的 MCP 工具目录基线：下一 step 发现新增/删除时，
            # 立即把更新注入当前 messages，而不是等下一轮会话。
            server_tool_names = {}
            if server_entries:
                for srv in server_entries:
                    try:
                        client = ensure_mcp_client(srv)
                        all_tools = client.list_tools()
                    except Exception as e:
                        tool_errors.append(
                            f"{srv.get('name') or srv.get('id')}: {e}")
                        continue
                    server_clients[srv["id"]] = client
                    server_tool_names[srv["id"]] = {
                        str(t.get("name")) for t in all_tools
                        if isinstance(t, dict) and str(t.get("name") or "").strip()}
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
            # Agent 内置工具不经过 MCP；只挂载用户在工具列表里勾选的项。
            # 工具名与 MCP 工具冲突时保留 MCP，避免同一名字出现两条路由。
            for tool in local_defs:
                fn = tool.get("function") if isinstance(tool, dict) else None
                local_name = str((fn or {}).get("name") or "").strip()
                if not local_name or local_name in allowed_tool_server:
                    continue
                allowed_tool_server[local_name] = {
                    "server_id": agent_tools.LOCAL_SERVER_ID,
                    "raw_name": local_name,
                }
                tools.append(tool)
                current_catalog_names.append(local_name)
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
                    # 内置工具的可用性独立于 MCP，尤其是仅在有效 QQ 回复中挂载的发送文件。
                    return {n for n, r in snap_routes.items() if isinstance(r, dict)
                            and r.get("server_id") == agent_tools.LOCAL_SERVER_ID} == {
                                n for n, r in allowed_tool_server.items()
                                if r.get("server_id") == agent_tools.LOCAL_SERVER_ID}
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

            def open_agent_stream_with_retry(request_payload):
                """模型请求失败时按 DSH 默认策略重试 5 次。

                只重试建立连接/首包阶段的瞬时错误；已经输出的 token 和已经
                执行的工具调用不会重放。用户停止可在等待期间中断。
                """
                max_retries = 5
                for attempt in range(max_retries + 1):
                    if agent_cancelled():
                        return None
                    try:
                        conn, resp = _open_chat_stream(
                            api, request_payload,
                            timeout=openai_client.chat_timeout(api))
                        # _open_chat_stream 正常返回时也可能带着 429/5xx；
                        # 这里统一转成可重试异常，避免外层只显示一次错误。
                        if resp.status == 429 or resp.status >= 500:
                            try:
                                err_body = resp.read().decode(
                                    "utf-8", errors="replace")
                            finally:
                                conn.close()
                            raise ChatStreamError(resp.status, err_body)
                        return conn, resp
                    except ChatStreamError as e:
                        status = int(getattr(e, "status", 0) or 0)
                        if status == 429:
                            code = "RATE_LIMIT"
                        elif status >= 500:
                            code = "SERVER"
                        else:
                            raise
                        retryable = True
                        err_text = str(getattr(e, "body", "") or e)[:300]
                    except (OSError, urllib.error.URLError) as e:
                        code = "TRANSPORT"
                        retryable = True
                        err_text = f"{type(e).__name__}: {e}"[:300]
                    if not retryable or attempt >= max_retries:
                        raise
                    delay = min(0.5 * (2 ** attempt), 10.0)
                    delay *= 0.9 + random.random() * 0.2
                    self._sse("retry", {
                        "attempt": attempt + 1,
                        "max_retries": max_retries,
                        "delay_ms": int(delay * 1000),
                        "code": code,
                        "error": err_text,
                    })
                    deadline = time.time() + delay
                    while time.time() < deadline:
                        if agent_cancelled():
                            return None
                        time.sleep(0.1)
                return None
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
                # QQ 回复工具和 MCP 按本轮重建，不能从中断前的旧目录恢复收发能力。
                if (isinstance(cp_tool_snapshot, dict) and
                        not qq_key and
                        qq_service.SEND_FILE_NAME not in (cp_tool_snapshot.get("routes") or {}) and
                        _json_signature(cp_tool_snapshot) !=
                        _json_signature(tool_snapshot)):
                    tool_snapshot = cp_tool_snapshot
                    tools = list(tool_snapshot.get("tools") or [])
                    allowed_tool_server = dict(
                        tool_snapshot.get("routes") or {})
                    allowed_names = set(allowed_tool_server)
            stored_history = (session.get("model_history")
                              if isinstance(session, dict) else None)
            first_request = not (isinstance(stored_history, list) and stored_history)
            # DSH 的 model-selection notice：只有实际请求模型变化才补一条 user
            # notice；thinking 档位变化、首轮和同一模型都不补。
            previous_request_model = (
                str(session.get("last_request_model") or "")
                if isinstance(session, dict) else "")
            previous_request_model_label = (
                str(session.get("last_request_model_label") or
                    previous_request_model)
                if isinstance(session, dict) else "")
            model_switch_message = None
            if (not first_request and previous_request_model and
                    previous_request_model != model):
                model_switch_message = _render_model_switch_message(
                    previous_request_model_label, model_label)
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
            requested = str(body.get("workspace_id") or "")
            if requested.startswith("qq-") and QQ_SPACES.owns(requested, session_id):
                # 旧版 QQ 的首个会话仍记录着手选的 Agent 工作区。
                wid = requested
            if wid.startswith("qq-") and not QQ_SPACES.owns(wid, session_id):
                raise ValueError("QQ 会话与工作区不匹配")
            workspace = find_workspace(wid) or default_workspace(reg)
            if wid.startswith("qq-"):
                self._qq_turn = qq_service.QQTurn()
                history = list((session or {}).get("history") or [])
                history.append({"role": "user", "content": msgs[-1]["content"],
                                "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
                save_session({"id": session_id, "kind": "agent", "workspace_id": wid,
                              "history": history, "model": model_label})
            # 新会话的第一条消息在进入模型前先落一次 session：即使前端首轮保存
            # 失败、生成中被刷新或进程重启，会话也已经带上工作区和用户消息。
            if session_id and not wid.startswith("qq-") and (not isinstance(session, dict)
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
            # 首轮没有历史工具目录基线，不能把预保存的 session.tools 当成
            # “变化前”快照，否则第一次对话就会误报“工具变更”。
            if first_request:
                previous_tool_names = None
            else:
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
            # 手动压缩和正常请求共用同一个 token_scale；必须在 compact 分支前
            # 初始化，否则手动压缩会在调用 compact_for_context() 前抛
            # UnboundLocalError: token_scale。
            try:
                token_scale = float((session or {}).get("token_scale") or 1.0)
            except (TypeError, ValueError):
                token_scale = 1.0
            token_scale = max(0.5, min(3.0, token_scale))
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
                mode = str(compact_meta.get("mode") or "")
                manual_files = []
                manual_paths = []
                manual_sections = []
                manual_digest = None
                manual_items = []
                if mode != "prune":
                    # summary/trim 可能已经移除了旧 AGENTS / runtime 快照；
                    # 必须在本轮压缩结果中立刻补回，不能等用户再发一条消息。
                    manual_workspace = (workspace.get("path") or
                                        _default_workspace_dir())
                    manual_files = _workspace_instruction_files(
                        manual_workspace, recursive=True)
                    manual_digest = _instruction_digest(manual_files)
                    manual_paths = [str(item.get("path") or "").strip()
                                    for item in manual_files
                                    if str(item.get("path") or "").strip()]
                    manual_sections = _runtime_context_sections(
                        manual_workspace, (workspace or {}).get("title") or "")
                    manual_time = _agent_time_message(manual_workspace)
                    manual_time_snapshot = str(
                        manual_time.get("content") or "")
                    additions = []
                    if manual_files:
                        additions.append(_render_instruction_message(
                            manual_files, update=True))
                    additions.append(_render_runtime_context_message(
                        manual_sections, update=True))
                    additions.append(manual_time)
                    insert_at = compact_meta.get("insert_at")
                    if not isinstance(insert_at, int):
                        insert_at = 1 if (compacted and
                                          isinstance(compacted[0], dict) and
                                          compacted[0].get("role") == "system") else 0
                    insert_at = max(0, min(len(compacted), insert_at))
                    compacted = list(compacted)
                    compacted[insert_at:insert_at] = [
                        item for item in additions if item is not None]
                    after = context_tokens(compacted, tools, token_scale)
                    manual_items = _agent_injection_items(
                        workspace=workspace, workspace_path=manual_workspace,
                        instruction_files=manual_files,
                        instruction_added=bool(manual_files),
                        runtime_sections=manual_sections,
                        runtime_added=True,
                        time_snapshot=manual_time_snapshot,
                        first_request=False) or []
                else:
                    after = context_tokens(compacted, tools, token_scale)
                last_context_data = {"used": after, "total": ctx,
                                     "output": out_budget, "model": model}
                saved = save_session_model_history(
                    session_id, compacted,
                    {"last_time_context": (session or {}).get(
                        "last_time_context"),
                     # prune 只裁剪工具结果，快照仍有效；summary/trim 已补回
                     # 当前基线，所以保存当前快照而不是清空。
                     "context_snapshot": (None if mode == "prune"
                                          else manual_sections),
                     "instruction_snapshot": (None if mode == "prune"
                                              else manual_digest),
                     "instruction_paths": ([] if mode == "prune"
                                           else manual_paths),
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
                inject_items = [_compaction_injection_item(
                    summary, auto=False,
                    items=compact_meta.get("items"),
                    tokens=compact_meta.get("tokens"),
                    mode=mode,
                    pruned_items=compact_meta.get("pruned_items"),
                    pruned_chars=compact_meta.get("pruned_chars"))]
                inject_items.extend(manual_items)
                self._sse("inject", {"items": inject_items})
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
            try:
                last_tc = float(session.get("last_time_context") or 0) \
                    if isinstance(session, dict) else 0.0
            except (TypeError, ValueError):
                last_tc = 0.0

            # 工作区指令：首轮/压缩后/旧会话首次发现时注入完整递归基线；
            # 普通请求只按 path 比较并注入新增、修改、删除的文件，避免改一个
            # AGENTS 就把全部指令重新发给模型。
            previous_instructions = (session.get("instruction_snapshot")
                                     if isinstance(session, dict) else None)
            instruction_baseline = (first_request or
                                     not isinstance(previous_instructions, list))
            known_instruction_paths = []
            if isinstance(session, dict) and isinstance(
                    session.get("instruction_paths"), list):
                for item in session["instruction_paths"]:
                    value = str(item or "").strip()
                    if value and value not in known_instruction_paths:
                        known_instruction_paths.append(value)
            known_instruction_paths = known_instruction_paths[-200:]
            instruction_files = _workspace_instruction_files(
                workspace_path, known_instruction_paths,
                recursive=instruction_baseline)
            instruction_digest = _instruction_digest(instruction_files)
            for item in instruction_files:
                path = str(item.get("path") or "").strip()
                if path and path not in known_instruction_paths:
                    known_instruction_paths.append(path)
            known_instruction_paths = known_instruction_paths[-200:]
            if instruction_baseline:
                instruction_changed_files = instruction_files
                instruction_removed = []
                instruction_added = bool(instruction_files)
            else:
                changes = _instruction_changes(
                    instruction_files, previous_instructions)
                instruction_changed_files = changes["files"]
                instruction_removed = changes["removed"]
                instruction_added = bool(
                    instruction_changed_files or instruction_removed)
            instruction_message = (_render_instruction_message(
                instruction_changed_files, update=not instruction_baseline,
                removed=instruction_removed)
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
                if model_switch_message is not None:
                    messages.append(model_switch_message)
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
                # DSH 的顺序是：用户消息在前，随后是模型切换 notice、工作区指令、
                # runtime-context、时钟。
                if model_switch_message is not None:
                    messages.append(model_switch_message)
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
            # 进程/关机中断前已 accepted 但未注入的插话：从 sidecar 恢复，
            # 放在本轮当前 user 消息之前，保证下一轮先处理这些插话。
            pending_steering = (load_agent_pending_steering(session_id)
                                if session_id else [])
            if pending_steering:
                recovered = [{"role": "user", "content": item.get("content")}
                             for item in pending_steering
                             if item.get("content") not in (None, "", [])]
                if recovered:
                    insert_at = len(messages)
                    for idx in range(len(messages) - 1, -1, -1):
                        if (isinstance(messages[idx], dict) and
                                messages[idx].get("role") == "user"):
                            insert_at = idx
                            break
                    messages[insert_at:insert_at] = recovered
                clear_agent_pending_steering(session_id)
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
                    instruction_files=instruction_changed_files,
                    instruction_added=instruction_added,
                    instruction_removed=instruction_removed,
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
                if model_switch_message is not None:
                    injection_items = list(injection_items or [])
                    injection_items.append({
                        "kind": "model_switch",
                        "label": "模型切换",
                        "content": model_switch_message.get("content") or "",
                        "added": True,
                        "tag": "模型切换",
                        "note": "实际请求模型变化，已追加模型切换上下文。",
                    })
                if injection_items:
                    self._sse("inject", {"items": injection_items})
            except (OSError, TypeError, ValueError):
                pass

            def refresh_agent_tool_catalog():
                """运行中刷新 MCP 工具目录，变更时立即注入当前 messages。

                不能等到下一轮会话：工具调用循环里服务器可能刚好新增/删除了
                工具，下一步模型请求前必须看到新的工具声明和变化上下文。
                服务器暂时报错时保留旧声明，避免把临时断连误判为删除。
                """
                nonlocal tools, allowed_tool_server, allowed_names
                nonlocal tool_snapshot, tool_catalog_names, current_selection
                nonlocal selected_names, tools_definition_text, tools_schema_hash
                if not server_clients:
                    return False
                old_tools = list(tools)
                old_routes = dict(allowed_tool_server)
                old_by_name = {}
                for tool in old_tools:
                    fn = tool.get("function") if isinstance(tool, dict) else None
                    name = fn.get("name") if isinstance(fn, dict) else None
                    if name:
                        old_by_name[name] = tool
                old_names = set(old_by_name)
                selected_by_sid = {}
                for public_name, route in old_routes.items():
                    if not isinstance(route, dict):
                        continue
                    sid = str(route.get("server_id") or "")
                    raw_name = str(route.get("raw_name") or "")
                    # Agent 内置工具没有 MCP server_id，不能塞进 MCP 选择集合。
                    if sid and sid != agent_tools.LOCAL_SERVER_ID and raw_name:
                        selected_by_sid.setdefault(sid, set()).add(raw_name)

                all_tools_by_sid = {}
                failed_sids = set()
                for srv in server_entries:
                    sid = srv["id"]
                    client = server_clients.get(sid)
                    if not client:
                        continue
                    try:
                        all_tools = client.list_tools()
                    except Exception as e:
                        failed_sids.add(sid)
                        tool_errors.append(
                            f"{srv.get('name') or sid}: 工具目录刷新失败：{e}")
                        continue
                    all_tools_by_sid[sid] = list(all_tools)
                    current_names = {
                        str(t.get("name")) for t in all_tools
                        if isinstance(t, dict) and
                        str(t.get("name") or "").strip()}
                    selection = selected_by_sid.setdefault(sid, set())
                    previous_names = server_tool_names.get(sid)
                    if previous_names is not None:
                        # 和前端一致：运行中新出现的工具自动纳入选择。
                        selection.update(current_names - previous_names)
                    # 已被服务器移除的工具不再声明；失败服务器在上面跳过。
                    selection.intersection_update(current_names)
                    if previous_names is not None and current_names != previous_names:
                        try:
                            mcp_update_status(
                                sid, ok=True, state="connected", error="",
                                tools=_mcp_public_tools(srv, all_tools))
                        except (OSError, TypeError, ValueError):
                            pass
                    server_tool_names[sid] = current_names

                final_by_name = {}
                final_routes = {}
                used_names = set()
                for srv in server_entries:
                    sid = srv["id"]
                    if sid in all_tools_by_sid:
                        current = all_tools_by_sid[sid]
                        selected_raw = selected_by_sid.get(sid, set())
                        chosen = [t for t in current
                                  if isinstance(t, dict) and
                                  str(t.get("name") or "") in selected_raw]
                        chosen.sort(key=lambda t: str(t.get("name") or ""))
                        server_name = str(srv.get("name") or sid)
                        projected = mcp_client.openai_tools(
                            chosen,
                            name_fn=lambda raw, sn=server_name:
                            mcp_client.public_tool_name(sn, raw))
                        for raw_tool, tool in zip(chosen, projected):
                            fn = tool.get("function") if isinstance(tool, dict) else None
                            public_name = fn.get("name") if isinstance(fn, dict) else None
                            raw_name = str(raw_tool.get("name") or "").strip()
                            if (not public_name or not raw_name or
                                    public_name in used_names):
                                continue
                            final_by_name[public_name] = tool
                            final_routes[public_name] = {
                                "server_id": sid, "raw_name": raw_name}
                            used_names.add(public_name)
                    else:
                        # 刷新失败或没有可用 client：保留旧服务器声明。
                        for public_name, route in old_routes.items():
                            if not isinstance(route, dict):
                                continue
                            if (str(route.get("server_id") or "") == sid and
                                    public_name in old_by_name and
                                    public_name not in used_names):
                                final_by_name[public_name] = old_by_name[public_name]
                                final_routes[public_name] = route
                                used_names.add(public_name)

                # 内置工具不属于任何 MCP 服务器；实时刷新只能重建 MCP 部分，
                # 必须把当前勾选的内置工具重新接回去，否则模型会在下一步
                # 收到“工具被移除”。
                for tool in local_defs:
                    fn = tool.get("function") if isinstance(tool, dict) else None
                    local_name = str((fn or {}).get("name") or "").strip()
                    if not local_name or local_name in final_by_name:
                        continue
                    final_by_name[local_name] = tool
                    final_routes[local_name] = {
                        "server_id": agent_tools.LOCAL_SERVER_ID,
                        "raw_name": local_name,
                    }
                    used_names.add(local_name)

                new_names = set(final_by_name)
                added = sorted(new_names - old_names)
                removed = sorted(old_names - new_names)
                updated = [
                    name for name in sorted(new_names & old_names)
                    if (_json_signature(final_by_name[name]) !=
                        _json_signature(old_by_name[name]))]
                if not (added or removed or updated):
                    return False

                # 旧声明顺序优先，新增工具按名称追加到尾部，尽量保留前缀。
                merged_tools = []
                remaining = dict(final_by_name)
                for public_name in old_by_name:
                    if public_name in remaining:
                        merged_tools.append(remaining.pop(public_name))
                for public_name in sorted(remaining):
                    merged_tools.append(remaining[public_name])
                tools = merged_tools
                allowed_tool_server = final_routes
                allowed_names = set(final_routes)
                tool_catalog_names = sorted(new_names)
                live_selection = set()
                for values in selected_by_sid.values():
                    live_selection.update(values)
                selected_names = set(live_selection)
                current_selection = sorted(live_selection)
                tool_snapshot = {
                    "selection": current_selection,
                    "tools": list(tools),
                    "routes": dict(allowed_tool_server),
                }
                if isinstance(session, dict):
                    session["tool_snapshot"] = tool_snapshot
                tools_definition_text = json.dumps(
                    sorted(tools, key=lambda t: str(
                        ((t.get("function") or {}).get("name") or "")
                        if isinstance(t, dict) else "")),
                    ensure_ascii=False, indent=2)
                tools_schema_hash = hashlib.sha256(
                    tools_definition_text.encode("utf-8")).hexdigest()

                if added or removed:
                    catalog_message = _render_tool_catalog_message(
                        added, removed, tool_catalog_names)
                    messages.append(catalog_message)
                    try:
                        self._sse("inject", {"items": [{
                            "kind": "tools",
                            "label": "Tool catalog",
                            "content": catalog_message["content"],
                            "added": True,
                            "tag": "工具更新",
                            "note": "Agent 运行中检测到 MCP 工具目录变化，"
                                    "已在当前步骤立即注入；新增工具自动启用，"
                                    "移除工具不再声明。",
                        }]})
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        raise
                return True

            turn_usage = None
            turn_usage_missing = False
            overflow_retries = 0
            stream_retries = 0
            context_compacted = False
            model_history_saved = False
            last_compaction_summary = ""
            started_tool_calls = set()
            last_checkpoint_signature = None
            last_context_data = (
                session.get("last_context")
                if isinstance(session, dict) and
                isinstance(session.get("last_context"), dict) else None)

            def persist_agent_model_history(extra_text="", extra_reasoning=""):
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
                if extra_text or extra_reasoning:
                    item = {"role": "assistant", "content": extra_text}
                    if extra_reasoning:
                        item["reasoning_content"] = extra_reasoning
                    history_messages.append(item)
                # 浏览器刷新/关闭时前端不会再执行 UI 落盘；后端把最终回答
                # 同步写进 history，刷新后仍能看到结果（正常在线时前端随后
                # 会用带 steps 的完整时间线覆盖它）。
                ui_updates = {}
                if extra_text and (wid.startswith("qq-") or getattr(self, "_sse_client_gone", False)):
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
                        if wid.startswith("qq-"):
                            ui_history[-1]["steps"] = self._qq_turn.history()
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
                         "context_snapshot": runtime_sections,
                         "instruction_snapshot": instruction_digest,
                         "instruction_paths": known_instruction_paths,
                         "tool_catalog_snapshot": tool_catalog_names,
                         "tool_snapshot": tool_snapshot,
                         "last_context": last_context_data,
                         "last_request_model": model,
                         "last_request_model_label": model_label,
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
                     "context_snapshot": runtime_sections,
                     "instruction_snapshot": instruction_digest,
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
                                            "ts": item.get("ts") or "",
                                            "id": item.get("id") or ""})
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        raise
                return inserted

            def apply_context_compaction(compacted, compact_meta):
                """压缩后同轮补回 AGENTS/runtime，并更新快照与时间线。"""
                nonlocal messages, context_compacted, last_compaction_summary
                nonlocal instruction_digest, runtime_sections
                nonlocal known_instruction_paths
                nonlocal last_tc, time_snapshot, time_context_at
                if compacted is messages:
                    return messages
                context_compacted = True
                reinjected = reinject_context_after_compaction(
                    compacted, compact_meta, workspace, workspace_path)
                if reinjected.get("changed"):
                    instruction_digest = reinjected["instruction_snapshot"]
                    runtime_sections = reinjected["context_snapshot"]
                    known_instruction_paths = reinjected["instruction_paths"]
                    if reinjected.get("time_snapshot"):
                        time_snapshot = reinjected["time_snapshot"]
                        last_tc = time.time()
                        time_context_at = last_tc
                summary = str(compact_meta.get("summary") or "")
                mode = str(compact_meta.get("mode") or "")
                marker = summary or ("trim:" + mode)
                if marker != last_compaction_summary:
                    last_compaction_summary = marker
                    compact_item = _compaction_injection_item(
                        summary, auto=True,
                        items=compact_meta.get("items"),
                        tokens=compact_meta.get("tokens"),
                        mode=mode,
                        pruned_items=compact_meta.get("pruned_items"),
                        pruned_chars=compact_meta.get("pruned_chars"))
                    if compact_meta.get("compaction_id"):
                        compact_item["id"] = compact_meta["compaction_id"]
                        compact_item["status"] = "done"
                    items = [compact_item]
                    items.extend(reinjected.get("items") or [])
                    self._sse("inject", {"items": items})
                elif compact_meta.get("compaction_id"):
                    # 同一摘要重复出现时 marker 去重会跳过发送，但自动压缩
                    # 的 running 卡片仍需要终态；只补终态，不重复追加摘要正文。
                    compact_item = _compaction_injection_item(
                        summary, auto=True,
                        items=compact_meta.get("items"),
                        tokens=compact_meta.get("tokens"),
                        mode=mode,
                        pruned_items=compact_meta.get("pruned_items"),
                        pruned_chars=compact_meta.get("pruned_chars"))
                    compact_item["id"] = compact_meta["compaction_id"]
                    compact_item["status"] = "done"
                    self._sse("inject", {"items": [compact_item]})
                messages = reinjected["messages"]
                return messages

            def compact_with_progress(current_messages, context_total,
                                      output_total, tool_list=None,
                                      force=False):
                """自动压缩时先推送 running 卡片，再发送最终摘要/裁剪结果。"""
                compact_id = "compaction-" + uuid.uuid4().hex[:12]
                compact_meta = {}

                def started():
                    self._sse("compaction", {
                        "id": compact_id,
                        "status": "running",
                        "mode": "summary",
                    })

                try:
                    compacted = compact_for_context(
                        api, upstream, current_messages, context_total,
                        output_total, tool_list, force=force,
                        meta=compact_meta, scale=token_scale,
                        on_start=started)
                except Exception:
                    self._sse("compaction", {
                        "id": compact_id, "status": "error",
                        "mode": "summary",
                    })
                    raise
                if compacted is current_messages:
                    self._sse("compaction", {
                        "id": compact_id, "status": "none",
                        "mode": "summary",
                    })
                    return compacted
                compact_meta["compaction_id"] = compact_id
                return apply_context_compaction(compacted, compact_meta)

            # 初始 user/上下文在进入第一个 step 前也先落 checkpoint。
            checkpoint_agent_runtime()
            while True:
                if agent_cancelled():
                    persist_agent_model_history()
                    self._sse("done", {"text": "", "stopped": True,
                                       "end_reason": "user_stopped"})
                    return
                # DSH 的 steering 在最近步骤边界注入，不会打断正在流式输出的 token。
                drain_agent_steering()
                # 运行中 MCP 工具目录变化：在下一个模型步骤前立即注入，
                # 不把更新拖到下一轮会话。
                try:
                    refresh_agent_tool_catalog()
                except (OSError, TypeError, ValueError):
                    pass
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
                context_total = 1000000
                if backend == "openai":
                    context_total = openai_model_context(api, upstream)
                elif backend == "ollama":
                    context_total = ollama.model_context(tag) or context_total
                elif cli_info.get("context"):
                    context_total = cli_info["context"]
                    output_budget = min(output_budget, context_total // 4)
                    payload["max_tokens"] = output_budget
                if backend == "openai":
                    compacted = compact_with_progress(
                        messages, context_total, base_output_budget,
                        payload.get("tools"))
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
                        compacted = compact_with_progress(
                            messages, context_total, output_budget,
                            payload.get("tools"), force=True)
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
                    "model": model,
                }
                self._sse("context", last_context_data)
                if backend == "openai":
                    payload.update(openai_thinking_payload(
                        thinking_info, thinking, api=api))
                    payload["messages"] = _resolve_dsh_media_messages(
                        payload.get("messages"), session_id)
                    try:
                        stream_pair = open_agent_stream_with_retry(payload)
                        if stream_pair is None:
                            persist_agent_model_history()
                            self._sse("done", {"text": "", "stopped": True,
                                               "end_reason": "user_stopped"})
                            return
                        conn, resp = stream_pair
                    except ChatStreamError as e:
                        if (overflow_retries < 1 and
                                _is_context_overflow_text(e.body)):
                            overflow_retries += 1
                            before = context_tokens(messages, tools, token_scale)
                            compacted = compact_with_progress(
                                messages, openai_model_context(api, upstream),
                                output_budget, tools, force=True)
                            messages = compacted
                            if context_tokens(messages, tools, token_scale) < before:
                                continue
                        persist_agent_model_history()
                        self._sse("error", {"error": f"API 返回错误：{e.body[:500]}"})
                        return
                elif backend == "cli":
                    delta = cli_client.reply(model, messages, tools, agent_cancelled,
                                             body.get("thinking"), source="QQ" if wid.startswith("qq-") else "Agent")
                    finish = "tool_calls" if delta.get("tool_calls") else "stop"
                    events = [{"choices": [{"delta": delta, "finish_reason": finish}]}]
                    conn = None
                else:
                    payload.update(ollama_thinking_payload(
                        ollama.model_thinking(tag), thinking))
                    payload["messages"] = _resolve_dsh_media_messages(
                        payload.get("messages"), session_id)
                    conn, resp = ollama.open_chat(payload, timeout=600)
                if conn is not None and not 200 <= resp.status < 300:
                    raw = resp.read().decode("utf-8", errors="replace")
                    conn.close()
                    if (backend == "openai" and overflow_retries < 1 and
                            _is_context_overflow_text(raw)):
                        overflow_retries += 1
                        before = context_tokens(messages, tools, token_scale)
                        compacted = compact_with_progress(
                            messages, openai_model_context(api, upstream),
                            output_budget, tools, force=True)
                        messages = compacted
                        if context_tokens(messages, tools, token_scale) < before:
                            continue
                    persist_agent_model_history()
                    self._sse("error", {"error": f"{backend} {resp.status}：{raw[:500]}"})
                    return
                parts = []
                reasoning_parts = []
                calls = {}
                finish_reason = ""
                call_usage = None
                stream_error = ""
                try:
                    if conn is not None:
                        events = ollama.iter_sse(resp)
                    for obj in events:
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
                            reasoning_parts.append(reason)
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
                except (OSError, urllib.error.URLError) as e:
                    # 流式读取中途断开时，只有在本步还没有输出 token、思考或
                    # 工具调用参数的情况下才能安全重试；已输出内容不能重复。
                    if (not parts and not reasoning_parts and not calls and
                            stream_retries < 5 and not agent_cancelled()):
                        stream_retries += 1
                        self._sse("retry", {
                            "attempt": stream_retries,
                            "max_retries": 5,
                            "delay_ms": 0,
                            "code": "TRANSPORT",
                            "error": f"{type(e).__name__}: {e}"[:300],
                        })
                        continue
                    raise
                finally:
                    if conn is not None:
                        conn.close()
                if agent_cancelled():
                    persist_agent_model_history()
                    self._sse("done", {"text": "".join(parts), "stopped": True,
                                       "end_reason": "user_stopped"})
                    return
                if stream_error:
                    if (backend == "openai" and overflow_retries < 1 and
                            _is_context_overflow_text(stream_error)):
                        overflow_retries += 1
                        before = context_tokens(messages, tools, token_scale)
                        compacted = compact_with_progress(
                            messages, openai_model_context(api, upstream),
                            output_budget, tools, force=True)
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
                    # 思考模式的 assistant 消息必须把 reasoning_content 原样
                    # 带回下一次请求，否则 DeepSeek 会报
                    # “reasoning_content ... must be passed back”。
                    assistant_msg = {
                        "role": "assistant",
                        "content": "".join(parts),
                        "tool_calls": call_list,
                    }
                    if reasoning_parts:
                        assistant_msg["reasoning_content"] = "".join(
                            reasoning_parts)
                    messages.append(assistant_msg)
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
                        raw_name = name
                        tool_server_id = ""
                        tool_server = None
                        self._sse("tool", {"name": name, "arguments": args,
                                           "index": indexes[i]})
                        if name not in allowed_names or name not in allowed_tool_server:
                            text = f"工具不存在：{name}"
                            is_error = True
                        else:
                            route = allowed_tool_server.get(name) or {}
                            tool_server_id = route.get("server_id")
                            raw_name = route.get("raw_name") or name
                            if tool_server_id == agent_tools.LOCAL_SERVER_ID:
                                # Agent 内置工具（RAGFlow）直接在当前 WebUI
                                # 进程执行，不经过 MCP 进程。
                                started_tool_calls.add(str(call.get("id") or ""))
                                save_agent_started_calls(
                                    session_id, started_tool_calls)
                                if name == qq_service.SEND_FILE_NAME:
                                    text, is_error = qq_service.QQ.send_workspace_file(
                                        qq_key, qq_wid, qq_sid, args)
                                else:
                                    text, is_error = agent_tools.execute(name, args)
                            else:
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
                        # 构建/下载类工具可能触发 MCP 服务重启；下一步模型请求
                        # 前先等 ping 恢复，避免立刻调用工具时报“连接失败”。
                        if (tool_server is not None and tool_server_id and
                                (raw_name.startswith("dlqq_build_") or
                                 raw_name.startswith("dlqq_rebuild_") or
                                 raw_name in ("dlqq_erase_download",
                                              "dlqq_chip_download",
                                              "dlqq_chip_erase"))):
                            time.sleep(2)
                            deadline = time.time() + 10
                            while (time.time() < deadline and
                                   not agent_cancelled()):
                                try:
                                    current = ensure_mcp_client(tool_server)
                                    current.ping(timeout=3)
                                    server_clients[tool_server_id] = current
                                    break
                                except Exception:
                                    time.sleep(2)
                    # DSH/OpenAI 兼容请求在 tool 结果后直接继续下一步请求，
                    # 不额外追加一条重复所有工具结果的 user 消息；那会把
                    # 每轮工具结果再写一遍，既膨胀上下文又拉低 prompt cache。
                    # 只有本地 Ollama/Qwen 的续跑兼容逻辑需要这条提示。
                    if backend == "ollama":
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
                        changes = _instruction_changes(
                            refreshed_files, instruction_digest)
                        if changes["files"] or changes["removed"]:
                            instruction_files = refreshed_files
                            instruction_digest = _instruction_digest(
                                refreshed_files)
                            for item in refreshed_files:
                                path = str(item.get("path") or "").strip()
                                if path and path not in known_instruction_paths:
                                    known_instruction_paths.append(path)
                            known_instruction_paths = known_instruction_paths[-200:]
                            update_message = _render_instruction_message(
                                changes["files"], update=True,
                                removed=changes["removed"])
                            if update_message is not None:
                                messages.append(update_message)
                                try:
                                    late_items = _agent_injection_items(
                                        workspace=workspace,
                                        workspace_path=workspace_path,
                                        instruction_files=changes["files"],
                                        instruction_added=True,
                                        instruction_removed=changes["removed"],
                                        first_request=False)
                                    if late_items:
                                        self._sse("inject", {"items": late_items})
                                except (OSError, TypeError, ValueError):
                                    pass
                    if agent_cancelled():
                        persist_agent_model_history()
                        self._sse("done", {"text": "", "stopped": True,
                                           "end_reason": "user_stopped"})
                        return
                    continue
                text = "".join(parts)
                # 轮次即将结束：先关闭插话接收，再领取最后一次到达的插话，
                # 避免“已接受但轮次立刻结束”导致消息丢失。
                if session_id:
                    _agent_runtime_deactivate(session_id, agent_runtime)
                if drain_agent_steering():
                    if text or reasoning_parts:
                        assistant_msg = {"role": "assistant",
                                         "content": text}
                        if reasoning_parts:
                            assistant_msg["reasoning_content"] = "".join(
                                reasoning_parts)
                        messages.append(assistant_msg)
                    continue
                done = {"text": text, "end_reason": "completed"}
                usage = _usage_event(turn_usage) if backend == "openai" else None
                if usage:
                    if turn_usage_missing:
                        usage["cache_hit"] = None
                    done["usage"] = usage
                    totals = update_session_usage(
                        session_id, turn_usage, "agent", model=model)
                    if totals:
                        done["session_usage"] = totals
                if session_id:
                    # 先发一个无副作用事件探测 SSE 是否还活着；客户端已刷新/
                    # 关闭时这里会把 _sse_client_gone 置位，随后把最终回答补进
                    # UI history，保证下次打开还能看到结果。
                    self._sse("keepalive", {})
                    persist_agent_model_history(
                        text, "".join(reasoning_parts))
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
                self._qq_turn = None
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
    GET_WHITELIST = ("/", "/chat.html", "/logo.ico", "/logo.png",
                     "/api/models", "/api/chat/configs")
    POST_WHITELIST = ("/api/chat",)

    def _auth(self, qs):
        return True                              # 内网对话页不带 token

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/libs/") or path.startswith("/assert/"):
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
        elif path == "/logo.png":
            self._send_file(LOGO_PNG_PATH,
                            "image/png")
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

__all__ = ["Handler", "LANHandler"]
