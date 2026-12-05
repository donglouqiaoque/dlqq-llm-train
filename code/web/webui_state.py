# -*- coding: utf-8 -*-
r"""WebUI 共享路径、锁和运行时状态。

拆分子模块后，路径、锁、SSE Hub 和少量跨模块状态集中在
这里，避免各模块各自复制常量造成不一致。
"""
import os
import queue
import threading
import time

import common
import openai_client

ROOT = common.find_root()
WEB_DIR = os.path.join(ROOT, "web")
LOGO_PATH = os.path.join(ROOT, ".runtime", "logo.ico")
LOGO_PNG_PATH = os.path.join(ROOT, ".runtime", "logo.png")
CACHE_DIR = os.path.join(ROOT, ".cache")
DEFAULT_WORKSPACE_DIR = os.path.join(ROOT, ".runtime", "default_workspace")
LOG_DIR = os.path.join(CACHE_DIR, "train-logs")
# 每个页面一个独立日志环境，禁止把所有页面的日志平铺在一个目录里再按名字猜。
TRAIN_LOG_DIR = os.path.join(LOG_DIR, "train")
ENV_LOG_DIR = os.path.join(LOG_DIR, "env")
SERVER_LOG_DIR = os.path.join(LOG_DIR, "server")
CHAT_LOG_DIR = os.path.join(LOG_DIR, "chat")
SIGN_LOG_DIR = os.path.join(LOG_DIR, "sign")
LOG_SUBDIRS = (TRAIN_LOG_DIR, ENV_LOG_DIR, SERVER_LOG_DIR, CHAT_LOG_DIR,
               SIGN_LOG_DIR)
OLLAMA_URL_FILE = os.path.join(CACHE_DIR, "ollama_url.txt")
MCP_CONFIG_FILE = os.path.join(CACHE_DIR, "mcp_servers.json")
MCP_STATUS_FILE = os.path.join(CACHE_DIR, "mcp_status.json")
MCP_LOCK = threading.Lock()
MCP_STATUS_LOCK = threading.RLock()
OPENAI_CONFIG_FILE = os.path.join(CACHE_DIR, "openai_apis.json")
OPENAI_STATUS_FILE = os.path.join(CACHE_DIR, "openai_status.json")
OPENAI_MODEL_OVERRIDES_FILE = os.path.join(CACHE_DIR,
                                           openai_client.MODEL_OVERRIDES_FILENAME)
WORKSPACE_FILE = os.path.join(CACHE_DIR, "workspaces.json")
LEGACY_WORKSPACE_FILE = os.path.join(CACHE_DIR, "workspace.json")
SESSIONS_DIR = CACHE_DIR
SESSION_LOCK = threading.RLock()

# 输入区粘贴/选择的文本文件先落到 .cache，再把绝对路径追加到用户消息末尾。
ATTACHMENT_DIR = os.path.join(CACHE_DIR, "attachments")
ATTACHMENT_EXTS = (".txt", ".md")
ATTACHMENT_MAX_BYTES = 1024 * 1024
ATTACHMENT_MAX_AGE = 7 * 24 * 3600
ATTACHMENT_PRUNE_AT = 0.0

# DSH 会话导入：媒体单独存放，会话 JSON 只保存 URL。
DSH_IMPORT_DIR = os.path.join(CACHE_DIR, "dsh_imports")
DSH_IMPORT_MAX_ZIP = 320 * 1024 * 1024
DSH_MEDIA_PREFIX = "/session-media/"

# Agent 运行时 sidecar：仿 DSH 的 checkpoint。
AGENT_RUNTIME_DIR = os.path.join(CACHE_DIR, "agent_runtime")
# 正在运行的 Agent 会话收件箱：插话在步骤边界注入。
AGENT_INBOX = {}
AGENT_INBOX_LOCK = threading.Lock()

STATE = {"token": "", "started": time.time(), "train": None, "server": None}


def ensure_cache_dir():
    os.makedirs(CACHE_DIR, exist_ok=True)
    common.hide_dir(CACHE_DIR)


def _canonical_path(path):
    return os.path.abspath(os.path.expanduser(str(path or ROOT)))


class Hub:
    """SSE 广播：每个客户端一个队列，往所有队列推同一条事件。"""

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
        with self.lock:
            clients = list(self.clients)
        for q in clients:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                pass


HUB = Hub()

__all__ = [name for name in globals() if not name.startswith("__")]
