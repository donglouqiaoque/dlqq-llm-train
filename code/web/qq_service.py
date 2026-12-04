# -*- coding: utf-8 -*-
r"""QQ 机器人服务管理与 Agent 调用。

QQ 协议在 qq_client.py；本模块负责：
    - .cache/qq_bot.json 配置（只保存环境变量名，不保存 Secret）；
    - 启动/停止 QQBotClient；
    - 收集本机 Agent 工具（内置工具 + MCP 工具）；
    - 通过本机 /api/agent/chat 调用完整 Agent 循环，把最终回答发回 QQ；
    - 维护 QQ 运行/对话日志并通过 SSE qq-log 推给前端。
"""
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request

import agent_tools
import mcp_client
import qq_client

from webui_mcp import ensure_mcp_client, load_mcp_servers
from webui_state import CACHE_DIR, HUB, STATE

QQ_CONFIG_FILE = os.path.join(CACHE_DIR, "qq_bot.json")
QQ_LOG_LIMIT = 500

DEFAULT_CONFIG = {
    "app_id_env": "QQ_BOT_APP_ID",
    "app_secret_env": "QQ_BOT_APP_SECRET",
    "model": "",
    "workspace_id": "",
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
    out["workspace_id"] = str(out.get("workspace_id") or "").strip()
    out["require_mention"] = bool(out.get("require_mention", True))
    return out


def save_qq_config(data):
    cfg = normalize_qq_config(data)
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
                "model": self.config.get("model") or "",
                "app_id_env": self.config.get("app_id_env") or "",
                "app_secret_env": self.config.get("app_secret_env") or "",
                "env_ready": self._env_ready(),
                "tool_count": len(self._tools) + len(self._local_tools),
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
            server_name = str(srv.get("name") or sid)
            for tool in raw_tools:
                if not isinstance(tool, dict):
                    continue
                raw_name = str(tool.get("name") or "").strip()
                if raw_name:
                    tools.append(mcp_client.public_tool_name(server_name, raw_name))
            servers.append(sid)
        local_tools = [str(item.get("name") or "")
                       for item in agent_tools.metadata()
                       if str(item.get("name") or "").strip()]
        with self._lock:
            self._servers = servers
            self._tools = sorted(set(tools))
            self._local_tools = sorted(set(local_tools))
        self.log("info", f"Agent 工具已加载：MCP {len(self._tools)} 个，"
                         f"内置 {len(self._local_tools)} 个")

    # ---- 启动/停止 ----
    def start(self, data=None):
        with self._lock:
            if self.bot and self.bot.alive():
                raise ValueError("QQ 服务已在运行")
        cfg = normalize_qq_config(data if data is not None else self.config)
        app_id = os.environ.get(cfg["app_id_env"] or "")
        app_secret = os.environ.get(cfg["app_secret_env"] or "")
        if not app_id or not app_secret:
            raise ValueError(
                "QQ 环境变量未设置：请设置 "
                f"{cfg['app_id_env']} / {cfg['app_secret_env']} 后重启 WebUI")
        if not cfg["model"]:
            raise ValueError("请选择 QQ 使用的 Agent 模型")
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
        )
        self.bot = bot
        bot.start()
        self.log("info", "QQ 服务启动请求已发出")

    def stop(self):
        with self._lock:
            bot, self.bot = self.bot, None
        if bot:
            bot.stop()
            self.log("info", "QQ 服务已停止")

    # ---- Agent ----
    @staticmethod
    def _session_id(kind, target):
        key = f"qq:{kind}:{target}".encode("utf-8", "replace")
        return hashlib.md5(key).hexdigest()

    def _agent_reply(self, kind, target, sender, text):
        self.log("chat", str(text or ""), {
            "direction": "in", "kind": kind, "target": target,
            "sender": sender,
        })
        answer = self._call_agent(kind, target, text)
        self.log("chat", answer, {
            "direction": "out", "kind": kind, "target": target,
        })
        return answer

    def _call_agent(self, kind, target, text):
        port = int(STATE.get("port") or 0)
        token = str(STATE.get("token") or "")
        if not port or not token:
            raise RuntimeError("WebUI 内部地址未就绪")
        with self._lock:
            servers = list(self._servers)
            tools = list(self._tools)
            local_tools = list(self._local_tools)
        body = {
            "model": self.config.get("model") or "",
            "session_id": self._session_id(kind, target),
            "messages": [{"role": "user", "content": text}],
            "mcp_enabled": bool(servers and tools),
            "servers": servers if tools else [],
            "tools": tools,
            "local_tools": local_tools,
            "thinking": "default",
        }
        if self.config.get("workspace_id"):
            body["workspace_id"] = self.config["workspace_id"]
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


def qq_models():
    """给 QQ 页下拉使用的 Agent 可用模型。"""
    try:
        from webui_agent import agent_models
        return agent_models()
    except Exception:
        return []
