# -*- coding: utf-8 -*-
r"""QQ 官方机器人协议的最小标准库实现。

只实现本项目需要的能力：
    - AppID / AppSecret 获取 access_token；
    - 获取 WebSocket gateway；
    - 接收 C2C / 群聊 @ 消息；
    - 调用 HTTP API 回复文本和文件；
    - 心跳、断线重连。

QQ 平台只提供 WebSocket/Webhook 接入；本项目使用 WebSocket，避免额外
安装 Node 或第三方 WebSocket 库。协议细节参考腾讯 QQ 开放平台文档和
dlqq-qq-bot 中 @tencent-connect/qqbot-nodejs 的行为。
"""
import base64
from functools import partial
import hashlib
from itertools import count
import json
import os
import queue
import random
import re
import socket
import ssl
import struct
import stat
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"
INTENTS_C2C_GROUP = 1 << 25
TEXT_LIMIT = 4500
FILE_CHUNK_THRESHOLD = 5 * 1024 * 1024
FILE_SIZE_LIMIT = 100 * 1024 * 1024
USER_AGENT = "dlqq-llm-qqbot/1.0"
# QQ 资料接口分别限制为群 30 QPM、用户 10 QPS，独立排队以免互相阻塞。
PROFILE_ENDPOINTS = {"group": ("groups", "group_name", 2.05),
                     "c2c": ("users", "username", 0.11)}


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
            result = json.loads(body)
        except ValueError as e:
            raise QQError(f"QQ API 返回非 JSON {path}: {body[:300]}") from e
        if not isinstance(result, dict):
            raise QQError(f"QQ API 返回格式无效：{path}")
        code = result.get("code") or result.get("err_code")
        if code not in (None, 0, "0"):
            raise QQError(f"QQ API {path} 错误 {code}：{str(result.get('message') or '')[:300]}")
        return result

    def gateway(self):
        data = self.request("GET", "/gateway")
        url = str(data.get("url") or "")
        if not url:
            raise QQError(f"获取 QQ gateway 失败：{data}")
        return url

    def send_text(self, scope, target, msg_id, content, sequences=None):
        """发送文本；长文本按 QQ 单条上限拆分。"""
        content = str(content or "").strip()
        if not content:
            return
        chunks = [content[i:i + TEXT_LIMIT]
                  for i in range(0, len(content), TEXT_LIMIT)]
        for chunk in chunks:
            body = {"content": chunk, "msg_type": 0,
                    "msg_seq": next(sequences) if sequences is not None else random.randint(1, 65535)}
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

    def send_file(self, scope, target, msg_id, sequences, path):
        """上传普通文件并回复触发消息。上传成功后才使用 file_info 发消息。"""
        if scope not in ("group", "c2c") or not msg_id:
            raise QQError("文件只能回复到当前群聊或私聊消息")
        base = "/v2/{}/{}".format("groups" if scope == "group" else "users", quote(target, safe=""))
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= FILE_SIZE_LIMIT:
                raise QQError("请选择非空的普通文件，最大 100 MiB")
            if info.st_size < FILE_CHUNK_THRESHOLD:
                data = stream.read(info.st_size + 1)
                if len(data) != info.st_size:
                    raise QQError("上传时文件大小已变化")
                uploaded = self.request("POST", base + "/files", {
                    "file_type": 4, "file_name": path.name, "srv_send_msg": False,
                    "file_data": base64.b64encode(data).decode("ascii")}, timeout=60)
            else:
                uploaded = self._upload_parts(base, path.name, stream, info.st_size)
        file_info = uploaded.get("file_info")
        if not file_info:
            raise QQError("QQ 上传未返回 file_info，文件没有发出")
        receipt = self.request("POST", base + "/messages", {
            "msg_type": 7, "media": {"file_info": file_info},
            "msg_id": msg_id, "msg_seq": next(sequences)})
        if not receipt.get("id"):
            raise QQError("QQ 未返回消息回执，文件送达状态未知")
        return receipt["id"]

    def _upload_parts(self, base, name, stream, size):
        md5, sha1, prefix = hashlib.md5(), hashlib.sha1(), hashlib.md5()
        # QQ 协议中 md5_10m 覆盖前 10,002,432 字节。
        remaining = 10_002_432
        while stream.tell() < size:
            block = stream.read(min(1024 * 1024, size - stream.tell()))
            if not block:
                raise QQError("上传时文件大小已变化")
            md5.update(block)
            sha1.update(block)
            if remaining:
                prefix.update(block[:remaining])
                remaining = max(0, remaining - len(block))
        if stream.read(1):
            raise QQError("上传时文件大小已变化")
        prepared = self.request("POST", base + "/upload_prepare", {
            "file_type": 4, "file_name": name, "file_size": size, "md5": md5.hexdigest(),
            "sha1": sha1.hexdigest(), "md5_10m": prefix.hexdigest()})
        upload_id = prepared.get("upload_id")
        block_size = prepared.get("block_size")
        if not upload_id or not isinstance(block_size, int) or block_size <= 0:
            raise QQError("QQ 没有返回有效的分片上传信息")
        parts = prepared.get("parts")
        if (not isinstance(parts, list) or len(parts) != (size + block_size - 1) // block_size
                or any(not isinstance(p, dict) or not isinstance(p.get("index"), int) for p in parts)):
            raise QQError("QQ 返回的上传分片数量不完整")
        stream.seek(0)
        for index, part in enumerate(sorted(parts, key=lambda p: p["index"]), 1):
            url = part.get("presigned_url") or ""
            if part.get("index") != index or urlsplit(url).scheme != "https":
                raise QQError("QQ 返回的上传分片无效")
            length = min(block_size, size - stream.tell())
            block = stream.read(length)
            if len(block) != length:
                raise QQError("上传时文件大小已变化")
            # 签名地址自带鉴权，不能附带 QQBot 的 Authorization。
            req = urllib.request.Request(url, data=block, method="PUT",
                                         headers={"Content-Type": "application/octet-stream"})
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    if not 200 <= resp.status < 300:
                        raise QQError(f"QQ 分片 {index} 上传失败（HTTP {resp.status}）")
            except (urllib.error.URLError, OSError) as exc:
                raise QQError(f"QQ 分片 {index} 上传失败（{type(exc).__name__}）") from exc
            self.request("POST", base + "/upload_part_finish", {
                "upload_id": upload_id, "part_index": index, "block_size": length,
                "md5": hashlib.md5(block).hexdigest()})
        return self.request("POST", base + "/files", {"upload_id": upload_id}, timeout=60)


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

    agent_reply(kind, target_id, sender, text, display_name, send_file) 由 WebUI 注入，用于调用
    本机 Agent 并返回回答文本。运行日志通过 log(level, text, data) 输出。
    """

    def __init__(self, app_id, app_secret, agent_reply, log,
                 require_mention=True, observe_name=None):
        self.api = QQApi(app_id, app_secret)
        self.agent_reply = agent_reply
        self.log = log or (lambda *args: None)
        self.require_mention = bool(require_mention)
        self.observe_name = observe_name
        self._profile_queues = {kind: queue.Queue() for kind in PROFILE_ENDPOINTS}
        self._profile_lock = threading.Lock()
        self._pending_profiles = {}
        self._profile_workers = []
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
        if self.observe_name:
            for kind in PROFILE_ENDPOINTS:
                worker = threading.Thread(target=self._refresh_profiles, args=(kind,),
                                          name=f"qq-{kind}-info", daemon=True)
                self._profile_workers.append(worker)
                worker.start()

    def stop(self):
        self._stop.set()
        for jobs in self._profile_queues.values():
            jobs.put(None)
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
        for thread in (self._thread, self._worker, *self._profile_workers):
            if thread and thread.is_alive():
                thread.join(timeout=4)

    def alive(self):
        return bool(self._thread and self._thread.is_alive())

    def refresh_profile(self, kind, target):
        if kind not in PROFILE_ENDPOINTS:
            return
        key = (kind, target)
        with self._profile_lock:
            if self._stop.is_set() or key in self._pending_profiles:
                return
            ticket = object()
            self._pending_profiles[key] = ticket
            self._profile_queues[kind].put((target, ticket))

    def _refresh_profiles(self, kind):
        resource, field, interval = PROFILE_ENDPOINTS[kind]
        next_request = 0
        while not self._stop.is_set():
            work = self._profile_queues[kind].get()
            if work is None:
                return
            target, ticket = work
            key = (kind, target)
            try:
                if self._stop.wait(max(0, next_request - time.monotonic())):
                    return
                with self._profile_lock:
                    if self._pending_profiles.get(key) is not ticket:
                        continue
                next_request = time.monotonic() + interval
                info = self.api.request("GET", f"/v2/{resource}/{quote(target, safe='')}/info", timeout=6)
                info = info.get("data", info) if isinstance(info, dict) else {}
                name = info.get(field) if isinstance(info, dict) else None
                with self._profile_lock:
                    if self._pending_profiles.get(key) is ticket and not self._stop.is_set():
                        if name:
                            self.observe_name(kind, target, name, False)
                        else:
                            self._log("warn", f"QQ 资料未返回 {field}：{target}")
            except (QQError, OSError, ValueError) as exc:
                self._log("warn", f"读取 QQ 名称失败：{exc}")
            finally:
                with self._profile_lock:
                    if self._pending_profiles.get(key) is ticket:
                        del self._pending_profiles[key]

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
            kind, target = "group", str(data.get("group_openid") or "")
            sender = str(author.get("member_openid") or "")
        else:
            kind, target = "channel", str(data.get("channel_id") or "")
            sender = str(author.get("id") or "")
        reply_allowed = is_self_mentioned(
            event, data, self.api.app_id, self.require_mention)
        content = re_strip_mention(content)
        if not target or self._stop.is_set():
            return
        if kind == "c2c":
            display_name = author.get("nickname") or author.get("username") or author.get("user_name")
        elif kind == "group":
            group = data.get("group") or {}
            display_name = data.get("group_name") or (group.get("name") if isinstance(group, dict) else "")
        else:
            display_name = data.get("channel_name")
        if self.observe_name:
            try:
                with self._profile_lock:
                    known = self.observe_name(kind, target, display_name, bool(content and reply_allowed))
                    if display_name:
                        self._pending_profiles.pop((kind, target), None)
                if known and not display_name:
                    self.refresh_profile(kind, target)
            except (OSError, ValueError) as exc:
                self._log("warn", f"更新 QQ 名称失败：{exc}")
        if not content or not reply_allowed:
            return
        try:
            self._queue.put_nowait({
                "kind": kind, "target": target, "sender": sender,
                "msg_id": msg_id, "content": content,
                "display_name": None if self.observe_name else display_name,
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
            kind, target, msg_id = item["kind"], item["target"], item["msg_id"]
            sequences = count(1)
            send_file = (partial(self.api.send_file, kind, target, msg_id, sequences)
                         if kind in ("c2c", "group") and msg_id else None)
            try:
                answer = self.agent_reply(
                    kind, target, item["sender"], item["content"], item.get("display_name"), send_file)
                if answer:
                    self.api.send_text(kind, target, msg_id, answer, sequences)
                    self._log("info", "已回复 QQ 消息", {
                        "kind": item["kind"], "target": item["target"],
                        "content": answer,
                    })
            except Exception as e:
                self._log("error", f"处理 QQ 消息失败：{e}")
                try:
                    self.api.send_text(
                        kind, target, msg_id, "抱歉，Agent 处理失败，请稍后再试。", sequences)
                except Exception:
                    pass


def is_self_mentioned(event, data, app_id, require_mention):
    """判断群消息是否 @ 了机器人；@ 其他成员不能触发回复。

    GROUP_AT_MESSAGE_CREATE 是 QQ 对“@ 机器人”的权威事件；
    GROUP_MESSAGE_CREATE 需要看结构化 mentions 的 is_you，或退回到
    内容里的 <@!appId> / <@appId> 标记。只有事件本身和 is_you 都不能
    作为“@ 了别人”的放行条件。
    """
    if not require_mention or event != "GROUP_MESSAGE_CREATE":
        return True
    data = data if isinstance(data, dict) else {}
    mentions = data.get("mentions")
    if isinstance(mentions, list):
        if any(isinstance(item, dict) and item.get("is_you") is True
               for item in mentions):
            return True
    app_id = str(app_id or "")
    content = str(data.get("content") or "")
    if app_id:
        return re.search(rf"<@!?{re.escape(app_id)}>", content) is not None
    return False


def re_strip_mention(text):
    return re.sub(r"<@!?[0-9A-Za-z]+>\s*", "", str(text or "")).strip()
