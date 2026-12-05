# -*- coding: utf-8 -*-
"""本地控制台的 CLI 调用记录。每次调用独占终端输出和读取游标。"""
from collections import deque
from contextlib import contextmanager
import threading
import time
import uuid


_lock = threading.Lock()
_calls = {}
_finished = deque()
_HISTORY = 24
_MAX_CHARS = 1024 * 1024
_PAGE = 64 * 1024


class _Call:
    def __init__(self, title):
        self.id = uuid.uuid4().hex
        self.title = title
        self.started = time.strftime("%Y-%m-%d %H:%M:%S")
        self.status = "运行中"
        self.outcome = "已完成"
        self.chunks = deque()
        self.start = self.end = 0

    def write(self, text):
        if not text:
            return
        with _lock:
            self.end += len(text)
            if self.chunks and len(self.chunks[-1]) + len(text) <= 4096:
                text = self.chunks.pop() + text
            self.chunks.append(text)
            while self.end - self.start > _MAX_CHARS:
                first = self.chunks.popleft()
                drop = min(len(first), self.end - self.start - _MAX_CHARS)
                if drop < len(first):
                    self.chunks.appendleft(first[drop:])
                self.start += drop

    def read(self, cursor):
        start = cursor if self.start <= cursor <= self.end else self.start
        end = min(start + _PAGE, self.end)
        offset = self.start
        parts = []
        for chunk in self.chunks:
            if offset >= end:
                break
            if offset + len(chunk) > start:
                parts.append(chunk[max(0, start - offset):end - offset])
            offset += len(chunk)
        return {"start": start, "next": end, "more": end < self.end, "text": "".join(parts)}


@contextmanager
def call(title):
    entry = _Call(title)
    with _lock:
        _calls[entry.id] = entry
    try:
        yield entry
    except (BrokenPipeError, ConnectionResetError):
        entry.outcome = "连接已断开"
        raise
    except Exception as exc:
        entry.outcome = "失败"
        entry.write(f"\r\n{exc}\r\n")
        raise
    finally:
        with _lock:
            entry.status = entry.outcome
            _finished.append(entry.id)
            while len(_finished) > _HISTORY:
                del _calls[_finished.popleft()]


def snapshot(selected, previous, cursor):
    with _lock:
        calls = [{"id": c.id, "title": c.title, "started": c.started, "status": c.status}
                 for c in reversed(_calls.values())]
        entry = _calls.get(selected) or next(reversed(_calls.values()), None)
        result = {"calls": calls, "id": entry.id if entry else ""}
        if entry:
            result.update(entry.read(cursor if previous == entry.id else 0))
        return result
