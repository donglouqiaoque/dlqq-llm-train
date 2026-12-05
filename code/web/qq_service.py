# -*- coding: utf-8 -*-
r"""QQ 机器人服务管理与 Agent 调用。

QQ 协议在 qq_client.py；本模块负责：
    - .cache/qq_bot.json 配置（只保存环境变量名，不保存 Secret）；
    - 启动/停止 QQBotClient；
    - 收集本机 Agent 工具（内置工具 + MCP 工具）；
    - 通过本机 /api/agent/chat 调用完整 Agent 循环，把最终回答发回 QQ；
    - 维护 QQ 运行/对话日志并通过 SSE qq-log 推给前端。
"""
import json
import os
from pathlib import Path
import threading
import time
import urllib.error
import urllib.request
import uuid

import agent_tools
import qq_client

from webui_mcp import ensure_mcp_client, load_mcp_servers
from qq_workspaces import QQ_SPACES
from webui_sessions import load_session, remove_session_files
from webui_state import CACHE_DIR, HUB, STATE, AGENT_INBOX, AGENT_INBOX_LOCK

QQ_CONFIG_FILE = os.path.join(CACHE_DIR, "qq_bot.json")
QQ_LOG_LIMIT = 500
SEND_FILE_NAME = "qq_send_file"
SEND_FILE_TOOL = {"type": "function", "function": {
    "name": SEND_FILE_NAME,
    "description": "将当前 QQ 工作区中已有的文件作为附件回复到本轮群聊或私聊。需要先生成文件时，先使用相应工具创建文件。",
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "当前 QQ 工作区内的文件路径，可以使用相对路径。"}},
        "required": ["path"], "additionalProperties": False},
}}


class QQTurn:
    """QQ 没有浏览器代写步骤，按 Agent 回放格式收集本轮 SSE。"""
    def __init__(self):
        self.steps = []
        self.tools = {}

    def record(self, event, data):
        if event in ("token", "reasoning"):
            kind = "answer" if event == "token" else "think"
            if not self.steps or self.steps[-1]["type"] != kind:
                self.steps.append({"type": kind, "chunks": [], "ts": time.strftime("%H:%M:%S")})
            self.steps[-1]["chunks"].append(data.get("text", ""))
        elif event == "inject":
            self.steps.extend({"type": "inject", "item": item} for item in data.get("items", []))
        elif event == "tool":
            tool = {"type": "tool", "name": data["name"], "args": data.get("arguments"),
                    "ts": time.strftime("%H:%M:%S"), "status": "调用中"}
            self.tools[data.get("index")] = tool
            self.steps.append(tool)
        elif event == "tool_result":
            tool = self.tools.pop(data.get("index"), None)
            if tool:
                failed = bool(data.get("is_error"))
                tool.update(text=data.get("text"), isError=failed, status="失败" if failed else "完成")

    def history(self):
        result = []
        for step in self.steps:
            item = dict(step)
            if "chunks" in item:
                key = "raw" if item["type"] == "answer" else "text"
                item[key] = "".join(item.pop("chunks"))
            result.append(item)
        return result

DEFAULT_CONFIG = {
    "app_id_env": "QQ_BOT_APP_ID",
    "app_secret_env": "QQ_BOT_APP_SECRET",
    "model": "",
    "require_mention": True,
}


def load_qq_config():
    try:
        with open(QQ_CONFIG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = {}
    return normalize_qq_config(raw)


def normalize_qq_config(data):
    data = data if isinstance(data, dict) else {}
    out = dict(DEFAULT_CONFIG)
    out.update({k: data[k] for k in out if k in data})
    out["app_id_env"] = str(out.get("app_id_env") or
                            DEFAULT_CONFIG["app_id_env"]).strip()
    out["app_secret_env"] = str(out.get("app_secret_env") or
                                DEFAULT_CONFIG["app_secret_env"]).strip()
    out["model"] = str(out.get("model") or "").strip()
    out["require_mention"] = bool(out.get("require_mention", True))
    return out


def save_qq_config(data):
    cfg = normalize_qq_config(data)
    # 旧配置的模型仅用于补齐历史和初始化；保存凭据不能改动任何会话的选择。
    cfg["model"] = load_qq_config().get("model") or ""
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = QQ_CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, QQ_CONFIG_FILE)
    return cfg


class QQService:
    def __init__(self):
        self.bot = None
        self.config = load_qq_config()
        self._lock = threading.RLock()
        self._logs = []
        self._next_id = 1
        self._servers = []
        self._tools = []
        self._local_tools = []
        self._active = 0
        self._reply_sessions = set()
        self._file_replies = {}
        self._model_menus = {}

    # ---- 日志 ----
    def log(self, level, text, data=None):
        with self._lock:
            item = {
                "id": self._next_id,
                "ts": time.time(),
                "level": str(level or "info"),
                "text": str(text or ""),
                "data": data if isinstance(data, dict) else {},
            }
            self._next_id += 1
            self._logs.append(item)
            if len(self._logs) > QQ_LOG_LIMIT:
                self._logs = self._logs[-QQ_LOG_LIMIT:]
        try:
            HUB.push("qq-log", item)
        except Exception:
            pass

    def logs(self, since=0):
        try:
            since = int(since)
        except (TypeError, ValueError):
            since = 0
        with self._lock:
            return [dict(x) for x in self._logs if x["id"] > since]

    def clear_logs(self):
        with self._lock:
            self._logs = []

    # ---- 状态 ----
    def status(self):
        with self._lock:
            running = bool(self.bot and self.bot.alive())
            return {
                "running": running,
                "app_id_env": self.config.get("app_id_env") or "",
                "app_secret_env": self.config.get("app_secret_env") or "",
                "env_ready": self._env_ready(),
                "tool_count": len(self._tools) + len(self._local_tools) + 1,
                "mcp_tool_count": len(self._tools),
                "local_tool_count": len(self._local_tools) + 1,
                "server_count": len(self._servers),
            }

    def _env_ready(self):
        app_id = str(self.config.get("app_id_env") or "").strip()
        secret = str(self.config.get("app_secret_env") or "").strip()
        return bool(app_id and secret and os.environ.get(app_id) and
                    os.environ.get(secret))

    # ---- 工具 ----
    def refresh_tools(self):
        servers = []
        tools = []
        for srv in load_mcp_servers():
            sid = str(srv.get("id") or "")
            if not sid:
                continue
            try:
                client = ensure_mcp_client(srv)
                raw_tools = client.list_tools()
            except Exception as e:
                self.log("warn", f"MCP {srv.get('name') or sid} 工具加载失败：{e}")
                continue
            for tool in raw_tools:
                if not isinstance(tool, dict):
                    continue
                raw_name = str(tool.get("name") or "").strip()
                if raw_name:
                    # 与 Agent 页的 tools 请求字段一致。对模型公开的名字由 Agent 路由层生成。
                    tools.append(raw_name)
            servers.append(sid)
        tools.sort()
        local_tools = sorted(item["name"] for item in agent_tools.metadata() if item.get("name"))
        with self._lock:
            changed = (servers, tools, local_tools) != (self._servers, self._tools, self._local_tools)
            self._servers = servers
            self._tools = tools
            self._local_tools = local_tools
        if changed:
            self.log("info", f"QQ 工具已加载：MCP {len(tools)} 个，内置 {len(local_tools) + 1} 个")

    # ---- 启动/停止 ----
    def start(self, data=None):
        with self._lock:
            if self.bot and self.bot.alive():
                raise ValueError("QQ 服务已在运行")
            if self._active:
                raise ValueError("上一次 QQ 请求尚未结束")
        cfg = normalize_qq_config(data if data is not None else self.config)
        app_id = os.environ.get(cfg["app_id_env"] or "")
        app_secret = os.environ.get(cfg["app_secret_env"] or "")
        if not app_id or not app_secret:
            raise ValueError(
                "QQ 环境变量未设置：请设置 "
                f"{cfg['app_id_env']} / {cfg['app_secret_env']} 后重启 WebUI")
        prepare_qq_models()
        QQ_SPACES.prepare()
        self.cleanup_deleted_sessions()
        save_qq_config(cfg)
        self.config = cfg
        self.refresh_tools()
        try:
            check_api = qq_client.QQApi(app_id, app_secret)
            check_api.token(force=True)
            check_api.gateway()
        except Exception as e:
            raise ValueError(f"QQ 凭据/网关校验失败：{e}") from e
        self.log("info", "正在启动 QQ 服务…")
        bot = qq_client.QQBotClient(
            app_id, app_secret,
            agent_reply=self._agent_reply,
            log=self.log,
            require_mention=cfg["require_mention"],
            observe_name=self.observe_name,
        )
        self.bot = bot
        bot.start()
        self.refresh_workspace_names()
        self.log("info", "QQ 服务启动请求已发出")

    def stop(self):
        with self._lock:
            bot, self.bot = self.bot, None
            self._file_replies.clear()
        if bot:
            bot.stop()
            self.log("info", "QQ 服务已停止")

    # ---- Agent ----
    def observe_name(self, kind, target, name, create):
        known, peer = QQ_SPACES.observe_name(kind, target, name, create)
        if peer:
            HUB.push("qq-workspace-name", peer)
        return known

    def refresh_workspace_names(self):
        bot = self.bot
        if bot and bot.alive():
            for peer in QQ_SPACES.snapshot()["workspaces"]:
                bot.refresh_profile(peer["kind"], peer["target"])

    def cleanup_deleted_sessions(self):
        with self._lock:
            for sid in QQ_SPACES.pending_deletes():
                if remove_session_files(sid):
                    QQ_SPACES.finish_delete(sid)
                else:
                    self.log("warn", "QQ 会话已移除，历史文件将在下次启动时重试清理")

    def edit_session(self, wid, sid, action, body):
        with self._lock:
            if action == "model":
                item = next((m for m in qq_models() if m["name"] == body.get("model")), None)
                if not item:
                    raise ValueError("所选 Agent 模型已不可用，请刷新模型列表")
                levels = qq_thinking_levels(item)
                _, old_level = QQ_SPACES.session_settings(wid, sid)
                level = body.get("thinking", old_level if old_level in levels else "default")
                if level not in levels:
                    raise ValueError("此模型不支持所选思考等级")
                body = dict(body, thinking=level)
            if action == "delete":
                with AGENT_INBOX_LOCK:
                    busy = sid in AGENT_INBOX
                if busy or sid in self._reply_sessions:
                    raise ValueError("该会话仍在生成回答，请在结束后删除")
            QQ_SPACES.edit_session(wid, sid, action, body)
            if action == "delete":
                self._model_menus.pop(sid, None)
                self.cleanup_deleted_sessions()
            self.log("workspace", "QQ 会话已更新", {"workspace_id": wid})

    def move_root(self, path):
        with self._lock:
            sessions = {s["id"] for w in QQ_SPACES.snapshot()["workspaces"]
                        for s in w["sessions"]}
            with AGENT_INBOX_LOCK:
                busy = bool(sessions.intersection(AGENT_INBOX))
            if self._active or busy:
                raise ValueError("请等待当前 QQ 回答结束，再移动根工作区")
            QQ_SPACES.move_root(path)

    def _model_command(self, wid, sid, choice):
        models = {m["name"]: m for m in qq_models()}
        current, thinking = QQ_SPACES.session_settings(wid, sid)
        if not models:
            return "暂无可用的 Agent 模型，请在 WebUI 的 API 或 CLI 页检测模型后再发 /model"
        command = choice.split(maxsplit=1)
        if command and command[0] == "thinking":
            if current not in models:
                return "请先使用 /model 选择可用模型"
            levels = qq_thinking_levels(models[current])
            if len(levels) == 1:
                return "该模型使用默认思考设置，没有可选档位"
            if len(command) == 1 or command[1] not in levels:
                return f"当前思考等级：{thinking}\n/model thinking 可选等级：" + "、".join(levels)
            self.edit_session(wid, sid, "model", {"model": current, "thinking": command[1]})
            return "本会话思考等级：" + command[1]
        if not choice or choice == "list":
            # 记住实际发给此会话的编号，防止目录更新后同一编号选中别的模型。
            self._model_menus[sid] = tuple(models)
            rows = [f"当前模型：{(models.get(current) or {}).get('label') or current or '未选择'}"]
            for i, (key, m) in enumerate(models.items(), 1):
                label = m.get("label") or key
                rows.append(f"{i}. {label}" + ("（当前）" if key == current else ""))
            rows.append("发送 /model 编号 或 /model 完整模型名 切换本会话。")
            rows.append("发送 /model thinking 查看当前模型的思考等级。")
            return "\n".join(rows)
        if choice.isascii() and choice.isdigit():
            order = self._model_menus.get(sid, tuple(models))
            key = next((k for i, k in enumerate(order, 1) if str(i) == choice), None)
            if key not in models:
                return "该编号无效或模型已下线，发送 /model 查看最新列表"
        elif choice in models:
            key = choice
        else:
            matches = [k for k, m in models.items() if choice in (m.get("label"), m.get("model"))]
            if len(matches) != 1:
                return "未找到唯一匹配的模型，请发送 /model 并按编号选择"
            key = matches[0]
        self.edit_session(wid, sid, "model", {"model": key})
        return "本会话当前模型：" + (models[key].get("label") or key)

    def file_sender(self, key, wid, sid):
        with self._lock:
            return self._file_replies.get((key, wid, sid))

    def send_workspace_file(self, key, wid, sid, args):
        send = self.file_sender(key, wid, sid)
        if not send:
            return "该 QQ 消息的回复已结束", True
        try:
            raw = args.get("path")
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("请指定工作区中的文件")
            workspace = QQ_SPACES.workspace(wid)
            if not workspace:
                raise ValueError("此 QQ 工作区已不可用")
            root = Path(workspace["path"])
            candidate = Path(os.path.abspath(root / raw))
            if not candidate.is_relative_to(root):
                raise ValueError("文件必须位于当前 QQ 工作区")
            relative = candidate.relative_to(root)
            if os.name == "nt" and any(":" in p or Path(p).is_reserved() for p in relative.parts):
                raise ValueError("请选择普通工作区文件")
            path = candidate.resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("请选择当前 QQ 工作区内的普通文件")
            receipt = send(path)
            return f"已发送文件 {path.name}（消息 ID：{receipt}）", False
        except (OSError, ValueError, RuntimeError, qq_client.QQError) as exc:
            return f"发送文件失败：{exc}", True

    def _agent_reply(self, kind, target, sender, text, display_name=None, send_file=None):
        reply_sid = None
        reply_key = uuid.uuid4().hex if send_file else ""
        wid = ""
        with self._lock:
            self._active += 1
        try:
            parts = text.strip().split(maxsplit=1)
            command = None
            if parts and parts[0] == "/session":
                command = parts[1] if len(parts) > 1 else ""
            with self._lock:
                wid, sid, answer = QQ_SPACES.route(kind, target, command, display_name)
                if parts and parts[0] == "/model":
                    return self._model_command(wid, sid, parts[1] if len(parts) > 1 else "")
                if command is None:
                    model, thinking = QQ_SPACES.session_settings(wid, sid)
                    reply_sid = sid
                    self._reply_sessions.add(sid)
                    if send_file:
                        self._file_replies[reply_key, wid, sid] = send_file
            meta = {"kind": kind, "target": target, "workspace_id": wid, "session_id": sid}
            if command is not None:
                self.log("session", answer, meta)
                return answer
            self.log("chat", text, dict(meta, direction="in", sender=sender))
            if not model:
                return "请发送 /model 或在 QQ 页为本会话选择模型"
            self.refresh_tools()
            answer = self._call_agent(wid, sid, text, model, thinking, reply_key)
            self.log("chat", answer, dict(meta, direction="out"))
            return answer
        finally:
            with self._lock:
                self._reply_sessions.discard(reply_sid)
                self._file_replies.pop((reply_key, wid, reply_sid), None)
                self._active -= 1

    def _call_agent(self, wid, sid, text, model, thinking, reply_key):
        port = int(STATE.get("port") or 0)
        token = str(STATE.get("token") or "")
        if not port or not token:
            raise RuntimeError("WebUI 内部地址未就绪")
        with self._lock:
            servers = list(self._servers)
            tools = list(self._tools)
            local_tools = list(self._local_tools)
        body = {
            "model": model,
            "workspace_id": wid,
            "session_id": sid,
            "qq_reply_key": reply_key,
            "messages": [{"role": "user", "content": text}],
            "mcp_enabled": bool(servers and tools),
            "servers": servers if tools else [],
            "tools": tools,
            "local_tools": local_tools,
            "thinking": thinking,
        }
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/agent/chat?t={token}",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        answer = ""
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                event = ""
                for raw_line in resp:
                    line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        try:
                            data = json.loads(line[5:].strip())
                        except ValueError:
                            continue
                        if event == "token":
                            answer += str(data.get("text") or "")
                        elif event == "tool":
                            name = str(data.get("name") or "")
                            if name:
                                self.log("tool", f"调用工具：{name}")
                        elif event == "tool_result":
                            name = str(data.get("name") or "")
                            if name:
                                if data.get("is_error"):
                                    self.log("warn", f"工具失败：{name} · {str(data.get('text') or '')[:400]}")
                                else:
                                    self.log("tool", f"工具完成：{name}")
                        elif event == "error":
                            raise RuntimeError(
                                str(data.get("error") or "Agent 返回错误"))
                        elif event == "done":
                            answer = str(data.get("text") or answer)
                            return answer.strip() or "（Agent 没有返回内容）"
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            raise RuntimeError(f"Agent HTTP {e.code}: {raw[:300]}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RuntimeError(f"调用本机 Agent 失败：{e}") from e
        return answer.strip() or "（Agent 没有返回内容）"


QQ = QQService()


def qq_thinking_levels(model):
    info = model.get("thinking") or {}
    if info.get("supported") is False:
        return ["default"]
    values = model.get("reasoning_efforts") or info.get("values")
    if not values and info.get("supported") is True:
        values = ["off", "low", "medium", "high"]
    return list(dict.fromkeys(["default", *(values or [])]))


def qq_models():
    """给 QQ 页下拉使用的 Agent 可用模型。"""
    try:
        from webui_agent import agent_models
        return agent_models()
    except Exception:
        return []


def prepare_qq_models():
    models = qq_models()
    legacy = load_qq_config().get("model")
    first = models[0]["name"] if models else ""
    initial = legacy if any(m["name"] == legacy for m in models) else first
    QQ_SPACES.initialise_models(initial, legacy, load_session)
    return models
