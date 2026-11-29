# -*- coding: utf-8 -*-
r"""把 DeepSeek Harness（DSH）v4 会话 ZIP 解析成 WebUI 可用的历史。

只接受 DSH 当前导出的 ``session.v4.jsonl``（ZIP 内可带 ``media/``）。
解析结果分两套：

* ``history``：按原始 append 事件逐条保留，供 WebUI 展示；不合并、不去重。
* ``model_history``：按 DSH surface 的 append/replace 规则折叠后的模型消息，
  图片使用 ``dlqq-media://<文件名>`` 占位，由 WebUI 后端在发请求前换成 DataURL。

这里只做纯解析，不写会话 JSON、不决定工作区；持久化由 ``webui.py`` 负责。
"""
import datetime
import io
import json
import os
import re
import zipfile

MEDIA_MARKER_PREFIX = "dlqq-media://"
SURFACE_TYPES = {
    "system/message", "developer/message", "user/message",
    "assistant/message", "tool/result",
}
SOURCE_LABELS = {
    "agent-instructions": "AGENTS.md / CLAUDE.md",
    "runtime-context": "Workspace / CWD",
    "time-context": "Time / 时钟快照",
    "skill-catalog": "Skills / 技能目录",
    "compact-checkpoint": "Compaction checkpoint",
    "user-approval": "User approval",
    "tool-jobs": "Tool jobs",
    "goal": "Goal",
    "tool-goal": "Tool goal",
}
_MEDIA_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_media_name(attachment_id, media_type=""):
    """把 DSH 的 sha256:<digest> 转成跨平台安全文件名。"""
    raw = str(attachment_id or "").strip()
    if ":" in raw:
        raw = raw.split(":", 1)[1]
    raw = _SAFE_NAME.sub("_", raw) or "image"
    if raw.startswith("sha256_"):
        raw = raw[len("sha256_"):]
    ext = _MEDIA_EXT.get(str(media_type or "").lower(), "")
    if not ext:
        ext = ".png"
    return "sha256_" + raw + ext


def _safe_media_stem(stem, ext):
    """ZIP 里的 media 文件名 <attachmentId>.<ext> 已经带过 sha256: 前缀。"""
    raw = str(stem or "").strip()
    if ":" in raw:
        raw = raw.split(":", 1)[1]
    raw = _SAFE_NAME.sub("_", raw) or "image"
    if raw.startswith("sha256_"):
        raw = raw[len("sha256_"):]
    return "sha256_" + raw + (ext or ".png")


def _event_time(ms):
    try:
        dt = datetime.datetime.fromtimestamp(float(ms) / 1000.0).astimezone()
    except (TypeError, ValueError, OSError, OverflowError):
        return ""
    return dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"


def _text_from_blocks(blocks):
    parts = []
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            text = str(block.get("text") or "")
            if text:
                parts.append(text)
        elif block.get("type") == "file":
            ref = block.get("attachment") or {}
            name = str(ref.get("name") or ref.get("attachmentId") or "文件")
            parts.append("[文件] " + name)
    return "\n\n".join(parts)


def _json_arguments(raw):
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(str(raw or ""))
        if isinstance(value, dict):
            return value
        return {"raw": value}
    except (TypeError, ValueError):
        return {"raw": str(raw or "")}


def _display_parts(blocks, session_id, media_lookup, warnings, refs):
    """返回 WebUI content；图片使用可由浏览器直接加载的 /session-media URL。"""
    texts = []
    images = []
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = str(block.get("text") or "")
            if text:
                texts.append(text)
        elif kind == "image":
            ref = block.get("attachment") or {}
            attachment_id = str(ref.get("attachmentId") or "")
            safe = media_lookup.get(attachment_id)
            if not safe:
                safe = _safe_media_name(attachment_id, ref.get("mediaType"))
                warnings.append(f"图片引用没有对应 media：{attachment_id}")
            refs.add(attachment_id)
            images.append({
                "type": "image_url",
                "image_url": {"url": f"/session-media/{session_id}/{safe}"},
            })
        elif kind == "file":
            ref = block.get("attachment") or {}
            name = str(ref.get("name") or ref.get("attachmentId") or "文件")
            texts.append("[文件] " + name)
    text = "\n\n".join(texts)
    if images:
        content = []
        if text:
            content.append({"type": "text", "text": text})
        content.extend(images)
        return content
    return text


def _model_parts(blocks, media_lookup, warnings, refs):
    """模型消息只保留文本和图片；图片用后端可替换的占位 URL。"""
    texts = []
    images = []
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = str(block.get("text") or "")
            if text:
                texts.append(text)
        elif kind == "image":
            ref = block.get("attachment") or {}
            attachment_id = str(ref.get("attachmentId") or "")
            safe = media_lookup.get(attachment_id)
            if not safe:
                safe = _safe_media_name(attachment_id, ref.get("mediaType"))
                warnings.append(f"图片引用没有对应 media：{attachment_id}")
            refs.add(attachment_id)
            images.append({
                "type": "image_url",
                "image_url": {"url": MEDIA_MARKER_PREFIX + safe},
            })
        elif kind == "file":
            ref = block.get("attachment") or {}
            name = str(ref.get("name") or ref.get("attachmentId") or "文件")
            texts.append("[文件] " + name)
    text = "\n\n".join(texts)
    if images:
        content = []
        if text:
            content.append({"type": "text", "text": text})
        content.extend(images)
        return content
    return text


def _make_tool_step(name, arguments, ts):
    return {
        "type": "tool",
        "name": str(name or "工具"),
        "args": _json_arguments(arguments),
        "text": "",
        "isError": False,
        "status": "执行中…",
        "ts": ts,
    }


def _duration_text(start_ms, end_ms):
    try:
        start = float(start_ms) / 1000.0
        end = float(end_ms) / 1000.0
    except (TypeError, ValueError):
        return ""
    seconds = max(0, int(end - start))
    if seconds < 60:
        return f"{seconds} 秒"
    return f"{seconds // 60} 分 {seconds % 60} 秒"


def _root_log_name(zf):
    names = zf.namelist()
    roots = []
    for name in names:
        base = os.path.basename(name)
        if base not in ("session.v4.jsonl", "session.jsonl"):
            continue
        if name.startswith("subagents/"):
            continue
        roots.append(name)
    if not roots:
        raise ValueError("ZIP 内没有 DSH 会话文件 session.v4.jsonl")
    for name in roots:
        try:
            with zf.open(name) as f:
                first = f.readline()
            obj = json.loads(first.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(obj, dict) and str(obj.get("version") or "") == "4":
            return name, obj
    raise ValueError("只支持 DSH v4 会话；请用当前版本 DSH 重新导出")


def import_dsh_zip(zip_bytes, session_id, media_dir=None):
    """解析 DSH v4 导出的 ZIP。

    ``session_id`` 用于生成前端图片 URL；``media_dir`` 不为空时把被引用的
    media 文件复制到该目录。返回 dict，不修改磁盘上的会话注册表。
    """
    if not isinstance(zip_bytes, (bytes, bytearray)) or not zip_bytes:
        raise ValueError("ZIP 数据为空")
    if not session_id:
        raise ValueError("缺少导入会话 ID")
    warnings = []
    stats = {
        "user_messages": 0, "user_images": 0, "assistant_text_messages": 0,
        "final_answers": 0, "images_total": 0, "tool_calls": 0,
        "tool_results": 0, "reasoning_blocks": 0, "injections": 0,
        "turns": 0, "no_final_turns": 0, "media_files": 0,
        "model_messages": 0,
    }
    try:
        zf = zipfile.ZipFile(io.BytesIO(bytes(zip_bytes)))
    except (OSError, zipfile.BadZipFile):
        raise ValueError("不是有效的 ZIP 文件")

    with zf:
        # 防止异常大或带路径穿越的导出包。只读取，不按 ZIP 路径解压。
        total_size = sum(info.file_size for info in zf.infolist())
        if total_size > 1024 * 1024 * 1024:
            raise ValueError("ZIP 解压后超过 1GB，拒绝导入")
        root_name, header = _root_log_name(zf)
        if str(header.get("version") or "") != "4":
            raise ValueError("只支持 DSH v4 会话")

        media_entries = {}
        for info in zf.infolist():
            name = info.filename
            if not name.startswith("media/") or name.endswith("/"):
                continue
            base = os.path.basename(name)
            stem, ext = os.path.splitext(base)
            safe = _safe_media_stem(stem, ext)
            media_entries[stem] = (name, safe)

        media_lookup = {aid: value[1] for aid, value in media_entries.items()}
        refs = set()
        turns = {}
        turn_order = []
        current = None
        title = ""
        surface_events = []
        root_events = 0

        with zf.open(root_name) as f:
            for raw in f:
                root_events += 1
                try:
                    event = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                event_type = str(event.get("type") or "")
                data = event.get("data") if isinstance(event.get("data"), dict) else {}
                ts = _event_time(event.get("time"))
                if event.get("surfaceOp") is not None:
                    surface_events.append(event)
                if event_type == "session/title":
                    value = str(data.get("title") or "").strip()
                    if value:
                        title = value
                elif event_type == "turn/start":
                    try:
                        turn_id = int(data.get("turn"))
                    except (TypeError, ValueError):
                        turn_id = len(turn_order)
                    record = {
                        "turn": turn_id, "start_ms": event.get("time"),
                        "end_ms": None, "reason": None, "ts": ts,
                        "users": [], "steps": [], "tool_steps": {},
                        "last_text": "", "last_text_only": "",
                        "has_text": False,
                    }
                    turns[turn_id] = record
                    turn_order.append(turn_id)
                    current = record
                    stats["turns"] += 1
                elif event_type == "turn/end":
                    if current is not None:
                        current["end_ms"] = event.get("time")
                        current["reason"] = data.get("reason")
                    current = None
                elif event_type == "user/message" and current is not None:
                    source = data.get("source") if isinstance(data.get("source"), dict) else {}
                    source_kind = str(source.get("kind") or "")
                    blocks = data.get("content") or []
                    content = _display_parts(blocks, session_id, media_lookup,
                                             warnings, refs)
                    if source_kind == "user":
                        stats["user_messages"] += 1
                        for block in blocks:
                            if isinstance(block, dict) and block.get("type") == "image":
                                stats["user_images"] += 1
                        current["users"].append({"content": content, "ts": ts})
                    else:
                        stats["injections"] += 1
                        text = _text_from_blocks(blocks)
                        label = SOURCE_LABELS.get(source_kind, source_kind or "上下文")
                        current["steps"].append({
                            "type": "inject",
                            "item": {
                                "kind": "dsh_" + (source_kind or "context"),
                                "label": label,
                                "content": text or "（DSH 上下文消息，无文本）",
                                "added": True,
                                "tag": "导入",
                                "note": "来自 DSH 会话的上下文消息",
                            },
                            "ts": ts,
                        })
                elif event_type == "assistant/message" and current is not None:
                    message = data.get("message") if isinstance(data.get("message"), dict) else {}
                    blocks = message.get("content") or []
                    has_tool = any(isinstance(b, dict) and b.get("type") == "tool-call"
                                   for b in blocks)
                    has_text = False
                    text_parts = []
                    for block in blocks:
                        if not isinstance(block, dict):
                            continue
                        kind = block.get("type")
                        if kind == "reasoning":
                            text = str(block.get("text") or "")
                            if text:
                                stats["reasoning_blocks"] += 1
                                current["steps"].append({
                                    "type": "think", "text": text, "ts": ts,
                                })
                        elif kind == "text":
                            text = str(block.get("text") or "")
                            if not text.strip():
                                continue
                            has_text = True
                            text_parts.append(text)
                            current["steps"].append({
                                "type": "answer", "raw": text, "ts": ts,
                            })
                        elif kind == "tool-call":
                            call_id = str(block.get("id") or "")
                            name = str(block.get("name") or "工具")
                            step = _make_tool_step(name, block.get("arguments"), ts)
                            current["steps"].append(step)
                            if call_id:
                                current["tool_steps"][call_id] = step
                            stats["tool_calls"] += 1
                    if has_text:
                        stats["assistant_text_messages"] += 1
                        current["has_text"] = True
                        current["last_text"] = text_parts[-1]
                        if not has_tool:
                            current["last_text_only"] = text_parts[-1]
                elif event_type == "tool/call" and current is not None:
                    call_id = str(data.get("callId") or "")
                    if call_id not in current["tool_steps"]:
                        step = _make_tool_step(data.get("name"), data.get("arguments"), ts)
                        current["steps"].append(step)
                        if call_id:
                            current["tool_steps"][call_id] = step
                        stats["tool_calls"] += 1
                elif event_type == "tool/result" and current is not None:
                    stats["tool_results"] += 1
                    message = data.get("message") if isinstance(data.get("message"), dict) else {}
                    call_id = str(message.get("toolCallId")
                                  or (message.get("source") or {}).get("callId") or "")
                    text = _text_from_blocks(message.get("content") or [])
                    is_error = bool(message.get("isError"))
                    step = current["tool_steps"].get(call_id)
                    if step is None:
                        step = _make_tool_step("工具结果", {}, ts)
                        current["steps"].append(step)
                        if call_id:
                            current["tool_steps"][call_id] = step
                    step["text"] = text
                    step["isError"] = is_error
                    step["status"] = "失败" if is_error else "完成"
                    for block in message.get("content") or []:
                        if not isinstance(block, dict) or block.get("type") != "image":
                            continue
                        stats["images_total"] += 1
                        ref = block.get("attachment") or {}
                        attachment_id = str(ref.get("attachmentId") or "")
                        safe = media_lookup.get(attachment_id)
                        if not safe:
                            safe = _safe_media_name(attachment_id, ref.get("mediaType"))
                            warnings.append(f"工具结果图片没有对应 media：{attachment_id}")
                        refs.add(attachment_id)
                        current["steps"].append({
                            "type": "image",
                            "url": f"/session-media/{session_id}/{safe}",
                            "ts": ts,
                        })
        stats["images_total"] += stats["user_images"]

        # 先构建展示历史：用户消息逐条保留；每轮 AI 过程放在一个 assistant 条目里。
        history = []
        for turn_id in turn_order:
            turn = turns[turn_id]
            for user in turn["users"]:
                history.append({
                    "role": "user", "content": user["content"],
                    "ts": user["ts"],
                })
            final_text = turn.get("last_text_only") or ""
            if final_text:
                stats["final_answers"] += 1
            else:
                stats["no_final_turns"] += 1
            steps = turn.get("steps") or []
            if not steps and not final_text:
                continue
            reason = turn.get("reason") if isinstance(turn.get("reason"), dict) else {}
            reason_kind = str(reason.get("kind") or "")
            failed = False
            if reason_kind == "aborted":
                failed = "stopped"
            elif reason_kind == "error":
                failed = True
            entry = {
                "role": "assistant",
                "content": final_text,
                "ts": turn.get("ts") or "",
                "steps": steps,
            }
            duration = _duration_text(turn.get("start_ms"), turn.get("end_ms"))
            if duration:
                entry["duration"] = duration
            if failed:
                entry["failed"] = failed
            history.append(entry)

        # 模型历史：DSH surface 的 append/replace 折叠结果。
        nodes = []
        for event in surface_events:
            op = event.get("surfaceOp")
            if op == "append":
                nodes.append(event)
                continue
            if isinstance(op, dict) and op.get("op") == "replace":
                start = op.get("startSeq")
                end = op.get("endSeq")
                try:
                    start_idx = next(i for i, item in enumerate(nodes)
                                     if item.get("seq") == start)
                    end_idx = next(i for i, item in enumerate(nodes)
                                   if item.get("seq") == end)
                except StopIteration:
                    nodes.append(event)
                    continue
                if start_idx > end_idx:
                    start_idx, end_idx = end_idx, start_idx
                nodes[start_idx:end_idx + 1] = [event]
        model_history = []
        for event in nodes:
            event_type = str(event.get("type") or "")
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            if event_type == "system/message":
                text = _text_from_blocks((data.get("message") or {}).get("content") or [])
                if text:
                    model_history.append({"role": "system", "content": text})
            elif event_type == "user/message":
                content = _model_parts(data.get("content") or [], media_lookup,
                                       warnings, refs)
                if content:
                    model_history.append({"role": "user", "content": content})
            elif event_type == "assistant/message":
                message = data.get("message") if isinstance(data.get("message"), dict) else {}
                blocks = message.get("content") or []
                text_parts = []
                tool_calls = []
                for block in blocks:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text":
                        text = str(block.get("text") or "")
                        if text:
                            text_parts.append(text)
                    elif block.get("type") == "tool-call":
                        call_id = str(block.get("id") or "")
                        if not call_id:
                            continue
                        tool_calls.append({
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": str(block.get("name") or "工具"),
                                "arguments": str(block.get("arguments") or "{}"),
                            },
                        })
                text = "\n\n".join(text_parts)
                if not text and not tool_calls:
                    continue
                item = {"role": "assistant", "content": text}
                if tool_calls:
                    item["tool_calls"] = tool_calls
                model_history.append(item)
            elif event_type == "tool/result":
                message = data.get("message") if isinstance(data.get("message"), dict) else {}
                call_id = str(message.get("toolCallId")
                              or (message.get("source") or {}).get("callId") or "")
                text = _text_from_blocks(message.get("content") or [])
                if not call_id:
                    continue
                model_history.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": text,
                })
            elif event_type == "developer/message":
                continue
        stats["model_messages"] = len(model_history)

        # 复制被引用的图片；media_lookup 已经由 ZIP 文件名生成安全名。
        if media_dir:
            os.makedirs(media_dir, exist_ok=True)
            for attachment_id in sorted(refs):
                entry = media_entries.get(attachment_id)
                if not entry:
                    warnings.append(f"media 文件不存在：{attachment_id}")
                    continue
                zip_name, safe = entry
                try:
                    with zf.open(zip_name) as src:
                        data_bytes = src.read()
                    with open(os.path.join(media_dir, safe), "wb") as out:
                        out.write(data_bytes)
                    stats["media_files"] += 1
                except (OSError, KeyError) as exc:
                    warnings.append(f"media 写入失败：{attachment_id}: {exc}")

    if not title:
        for entry in history:
            if entry.get("role") == "user":
                text = entry.get("content")
                if isinstance(text, list):
                    text = " ".join(str(x.get("text") or "") for x in text
                                    if isinstance(x, dict))
                text = " ".join(str(text or "").split())
                if text:
                    title = text[:40]
                    break
    if not title:
        title = "DSH 导入会话"

    return {
        "title": title,
        "header": header,
        "history": history,
        "model_history": model_history,
        "media": media_lookup,
        "stats": stats,
        "warnings": warnings[:50],
        "root_events": root_events,
    }
