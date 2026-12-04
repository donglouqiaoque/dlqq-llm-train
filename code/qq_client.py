# -*- coding: utf-8 -*-
r"""QQ 官方机器人协议的最小标准库实现。

只实现本项目需要的能力：
    - AppID / AppSecret 获取 access_token；
    - 获取 WebSocket gateway；
    - 接收 C2C / 群聊 @ 消息；
    - 调用 HTTP API 回复文本；
    - 心跳、断线重连。

QQ 平台只提供 WebSocket/Webhook 接入；本项目使用 WebSocket，避免额外
安装 Node 或第三方 WebSocket 库。协议细节参考腾讯 QQ 开放平台文档和
dlqq-qq-bot 中 @tencent-connect/qqbot-nodejs 的行为。
"""
import base64
import hashlib
import json
import os
import queue
import random
import re
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"
INTENTS_C2C_GROUP = 1 << 25
TEXT_LIMIT = 4500
USER_AGENT = "dlqq-llm-qqbot/1.0"


class QQError(Exception):
    """QQ 开放平台或 gateway 错误。"""


def _post_json(url, payload, timeout=20):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=raw,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise QQError(f"QQ HTTP {e.code}: {body[:300]}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise QQError(f"无法连接 QQ 开放平台：{getattr(e, 'reason', e)}") from e
    try:
        return json.loads(body)
    except ValueError as e:
        raise QQError(f"QQ 返回内容无法解析：{body[:300]}") from e


class QQApi:
    """QQ Open Platform REST API 与 access_token 缓存。"""

    def __init__(self, app_id, app_secret):
        self.app_id = str(app_id or "").strip()
        self.app_secret = str(app_secret or "").strip()
        self._token = ""
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def token(self, force=False):
        if not force:
            with self._lock:
                if self._token and time.time() < self._expires_at - 60:
                    return self._token
        data = _post_json(TOKEN_URL, {
            "appId": self.app_id,
            "clientSecret": self.app_secret,
        })
        token = str(data.get("access_token") or "")
        if not token:
            raise QQError(f"获取 access_token 失败：{data}")
        try:
            expires_in = int(data.get("expires_in") or 7200)
        except (TypeError, ValueError):
            expires_in = 7200
        with self._lock:
            self._token = token
            self._expires_at = time.time() + max(60, expires_in)
        return token

    def request(self, method, path, payload=None, timeout=30):
        token = self.token()
        raw = None
        headers = {
            "Authorization": f"QQBot {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        if payload is not None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            API_BASE + path, data=raw, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            raise QQError(f"QQ API {e.code} {path}: {body[:300]}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise QQError(
                f"QQ API 连接失败 {path}: {getattr(e, 'reason', e)}") from e
        if not body:
            return {}
        try:
            return json.loads(body)
        except ValueError as e:
            raise QQError(f"QQ API 返回非 JSON {path}: {body[:300]}") from e

    def gateway(self):
        data = self.request("GET", "/gateway")
        url = str(data.get("url") or "")
        if not url:
            raise QQError(f"获取 QQ gateway 失败：{data}")
        return url

    def send_text(self, scope, target, msg_id, content):
        """发送文本；长文本按 QQ 单条上限拆分。"""
        content = str(content or "").strip()
        if not content:
            return
        chunks = [content[i:i + TEXT_LIMIT]
                  for i in range(0, len(content), TEXT_LIMIT)]
        for chunk in chunks:
            body = {"content": chunk, "msg_type": 0,
                    "msg_seq": random.randint(1, 65535)}
            if scope == "group":
                path = f"/v2/groups/{target}/messages"
            elif scope == "channel":
                path = f"/channels/{target}/messages"
                body = {"content": chunk}
            else:
                path = f"/v2/users/{target}/messages"
            if msg_id and scope != "channel":
                body["msg_id"] = msg_id
            self.request("POST", path, body)


class _WebSocket:
    """RFC 6455 客户端；只处理 QQ gateway 使用的文本/控制帧。"""

    def __init__(self, url, timeout=30):
        parts = urlsplit(url)
        if parts.scheme not in ("ws", "wss") or not parts.hostname:
            raise QQError(f"QQ gateway 地址不合法：{url}")
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "wss" else 80)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        sock = socket.create_connection((host, port), timeout=timeout)
        if parts.scheme == "wss":
            sock = ssl.create_default_context().wrap_socket(
                sock, server_hostname=host)
        self.sock = sock
        self.sock.settimeout(timeout)
        self._recv_buf = b""
        self._send_lock = threading.Lock()
        self._closed = False
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            f"User-Agent: {USER_AGENT}\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        head = b""
        while b"\r\n\r\n" not in head:
            piece = sock.recv(4096)
            if not piece:
                raise QQError("QQ gateway 在握手时断开")
            head += piece
            if len(head) > 65536:
                raise QQError("QQ gateway 握手响应过长")
        header, self._recv_buf = head.split(b"\r\n\r\n", 1)
        first = header.split(b"\r\n", 1)[0]
        if b" 101 " not in first:
            raise QQError(
                f"QQ gateway 握手失败：{first.decode('utf-8', 'replace')}")

    def send_text(self, text):
        self._send_frame(0x1, str(text).encode("utf-8"))

    def _send_frame(self, opcode, payload):
        with self._send_lock:
            if self._closed:
                raise QQError("WebSocket 已关闭")
            mask = os.urandom(4)
            first = 0x80 | (opcode & 0x0F)
            length = len(payload)
            header = bytearray([first])
            if length < 126:
                header.append(0x80 | length)
            elif length < 65536:
                header.append(0x80 | 126)
                header.extend(struct.pack("!H", length))
            else:
                header.append(0x80 | 127)
                header.extend(struct.pack("!Q", length))
            header.extend(mask)
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            self.sock.sendall(bytes(header) + masked)

    def _read_exact(self, n):
        while len(self._recv_buf) < n:
            piece = self.sock.recv(max(4096, n - len(self._recv_buf)))
            if not piece:
                raise QQError("QQ gateway 连接已关闭")
            self._recv_buf += piece
        out, self._recv_buf = self._recv_buf[:n], self._recv_buf[n:]
        return out

    def recv_text(self):
        """读取下一条文本消息；控制帧在内部处理。"""
        fragments = []
        while True:
            head = self._read_exact(2)
            b1, b2 = head[0], head[1]
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length else b""
            if masked:
                payload = bytes(b ^ mask[i % 4]
                                for i, b in enumerate(payload))
            if opcode == 0x8:
                self.close()
                raise QQError("QQ gateway 发送了 close 帧")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2, 0x0):
                fragments.append(payload)
                if b1 & 0x80:
                    return b"".join(fragments).decode("utf-8", "replace")

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class QQBotClient:
    """QQ gateway 连接、消息分发和重连。

    agent_reply(kind, target_id, sender, text) 由 WebUI 注入，用于调用
    本机 Agent 并返回回答文本。运行日志通过 log(level, text, data) 输出。
    """

    def __init__(self, app_id, app_secret, agent_reply, log,
                 require_mention=True):
        self.api = QQApi(app_id, app_secret)
        self.agent_reply = agent_reply
        self.log = log or (lambda *args: None)
        self.require_mention = bool(require_mention)
        self._stop = threading.Event()
        self._ws = None
        self._thread = None
        self._queue = queue.Queue()
        self._worker = None
        self._seen = set()
        self._seen_lock = threading.Lock()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="qq-gateway", daemon=True)
        self._worker = threading.Thread(
            target=self._work, name="qq-agent", daemon=True)
        self._thread.start()
        self._worker.start()

    def stop(self):
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        ws = self._ws
        if ws:
            try:
                ws.close()
            except Exception:
                pass
        for thread in (self._thread, self._worker):
            if thread and thread.is_alive():
                thread.join(timeout=4)

    def alive(self):
        return bool(self._thread and self._thread.is_alive())

    def _log(self, level, text, data=None):
        try:
            self.log(level, text, data or {})
        except Exception:
            pass

    def _run(self):
        backoff = 1
        while not self._stop.is_set():
            try:
                self.api.token(force=True)
                url = self.api.gateway()
                self._log("info", "正在连接 QQ gateway")
                ws = _WebSocket(url, timeout=60)
                self._ws = ws
                self._gateway_loop(ws)
                backoff = 1
            except Exception as e:
                if self._stop.is_set():
                    break
                self._log("error", f"QQ gateway 连接失败：{e}")
                self._stop.wait(backoff)
                backoff = min(30, backoff * 2)
            finally:
                hb = getattr(self, "_hb_stop", None)
                if hb is not None:
                    hb.set()
                ws, self._ws = self._ws, None
                if ws:
                    try:
                        ws.close()
                    except Exception:
                        pass
            if self._stop.is_set():
                break
        self._log("info", "QQ gateway 已停止")

    def _gateway_loop(self, ws):
        seq = 0
        heartbeat = None
        hb_stop = threading.Event()
        self._hb_stop = hb_stop

        def send_heartbeat():
            while not hb_stop.wait(interval):
                if self._stop.is_set():
                    return
                try:
                    ws.send_text(json.dumps({"op": 1, "d": seq}))
                except Exception:
                    return

        interval = 30
        hello = False
        while not self._stop.is_set():
            try:
                text = ws.recv_text()
            except Exception:
                if self._stop.is_set():
                    return
                raise
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            op = payload.get("op")
            data = payload.get("d")
            if payload.get("s") is not None:
                seq = payload["s"]
            if op == 10:
                try:
                    interval = max(5, int(data.get("heartbeat_interval") or 30000) / 1000.0)
                except (TypeError, ValueError, AttributeError):
                    interval = 30.0
                ws.send_text(json.dumps({
                    "op": 2,
                    "d": {
                        "token": "QQBot " + self.api.token(),
                        "intents": INTENTS_C2C_GROUP,
                        "shard": [0, 1],
                        "properties": {
                            "$os": "Windows", "$browser": "dlqq-llm",
                            "$device": "dlqq-llm",
                        },
                    },
                }, ensure_ascii=False))
                if heartbeat is None:
                    heartbeat = threading.Thread(
                        target=send_heartbeat, name="qq-heartbeat",
                        daemon=True)
                    heartbeat.start()
                hello = True
            elif op == 11:
                pass
            elif op == 7:
                self._log("warn", "QQ gateway 要求重连")
                return
            elif op == 9:
                self._log("warn", "QQ gateway session 失效，重新连接")
                self.api.token(force=True)
                return
            elif op == 0:
                if not hello:
                    continue
                self._dispatch(payload)
        hb_stop.set()

    def _dispatch(self, payload):
        event = str(payload.get("t") or "")
        data = payload.get("d") if isinstance(payload.get("d"), dict) else {}
        if event == "READY":
            self._log("info", "QQ 机器人已连接")
            return
        if event in ("C2C_MESSAGE_CREATE", "GROUP_AT_MESSAGE_CREATE",
                     "GROUP_MESSAGE_CREATE", "AT_MESSAGE_CREATE"):
            self._handle_message(event, data)

    def _handle_message(self, event, data):
        content = str(data.get("content") or "").strip()
        if not content:
            return
        msg_id = str(data.get("id") or "")
        if msg_id:
            with self._seen_lock:
                if msg_id in self._seen:
                    return
                self._seen.add(msg_id)
                if len(self._seen) > 1000:
                    self._seen = set(list(self._seen)[-500:])
        author = data.get("author") if isinstance(data.get("author"), dict) else {}
        if author.get("bot"):
            return
        if event == "C2C_MESSAGE_CREATE":
            kind, target = "c2c", str(author.get("user_openid") or "")
            sender = str(author.get("user_openid") or "")
        elif event == "GROUP_AT_MESSAGE_CREATE":
            kind, target = "group", str(data.get("group_openid") or "")
            sender = str(author.get("member_openid") or "")
        elif event == "GROUP_MESSAGE_CREATE":
            if self.require_mention and "<@" not in content:
                return
            kind, target = "group", str(data.get("group_openid") or "")
            sender = str(author.get("member_openid") or "")
        else:
            kind, target = "channel", str(data.get("channel_id") or "")
            sender = str(author.get("id") or "")
        content = re_strip_mention(content)
        if not target or not content:
            return
        if self._stop.is_set():
            return
        try:
            self._queue.put_nowait({
                "kind": kind, "target": target, "sender": sender,
                "msg_id": msg_id, "content": content,
                "raw": data,
            })
        except Exception:
            pass

    def _work(self):
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except Exception:
                continue
            if item is None:
                break
            if self._stop.is_set():
                break
            try:
                answer = self.agent_reply(
                    item["kind"], item["target"], item["sender"],
                    item["content"])
                if answer:
                    self.api.send_text(
                        item["kind"], item["target"], item["msg_id"], answer)
                    self._log("info", "已回复 QQ 消息", {
                        "kind": item["kind"], "target": item["target"],
                        "content": answer,
                    })
            except Exception as e:
                self._log("error", f"处理 QQ 消息失败：{e}")
                try:
                    self.api.send_text(
                        item["kind"], item["target"], item["msg_id"],
                        "抱歉，Agent 处理失败，请稍后再试。")
                except Exception:
                    pass


def re_strip_mention(text):
    return re.sub(r"<@!?[0-9A-Za-z]+>\s*", "", str(text or "")).strip()
