# -*- coding: utf-8 -*-
r"""本地 WebUI 启动入口。

拆分后 webui.py 只负责设置模块搜索路径和调用 main()；端口绑定、
HTTP 服务、局域网页面和信号清理集中在这里。
"""
import argparse
import os
import secrets
import sys
import threading
import webbrowser
from http.server import ThreadingHTTPServer

import common
from webui_state import *
from webui_runtime import local_ip, stop_all
from webui_mcp import (load_ollama_url, mcp_monitor_start, mcp_start_all)
from webui_server import Handler, LANHandler
import qq_service
import webui_runtime


class WebUIServer(ThreadingHTTPServer):
    """WebUI 主端口独占：端口被占用时不要静默复用。"""

    allow_reuse_address = False


def bind_port(host, want):
    """绑定 WebUI 端口；被占用时询问新端口，直接回车退出。"""
    while True:
        try:
            return WebUIServer((host, want), Handler), want
        except OSError as e:
            print(f"[错误] 端口 {want} 被占用：{e}")
            if not sys.stdin or not sys.stdin.isatty():
                print("[错误] 当前不是交互终端，无法询问新端口；"
                      "请用 --port 指定空闲端口，或关掉占用该端口的程序。")
                sys.exit(1)
            try:
                ans = input("       直接回车退出；或输入新的端口号：").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[退出] 已取消启动。")
                sys.exit(1)
            if not ans:
                print("[退出] 已取消启动。")
                sys.exit(0)
            try:
                n = int(ans)
                if not (1 <= n <= 65535):
                    raise ValueError
            except ValueError:
                print(f"[错误] 端口号不合法：{ans}（应为 1–65535）")
                continue
            want = n


def main():
    ap = argparse.ArgumentParser(description="dlqq-llm 本地 WebUI")
    ap.add_argument("--port", type=int, default=0,
                    help="端口，默认 49134；被占用时会询问新端口")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址，默认只绑本机")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--lan-port", type=int, default=49135,
                    help="局域网对话页端口，默认 49135")
    ap.add_argument("--lan-host", default="0.0.0.0",
                    help="局域网对话页监听地址，默认所有网卡")
    ap.add_argument("--no-lan", action="store_true", help="不启动局域网对话页")
    a = ap.parse_args()

    # JOB_HANDLE 属于 webui_runtime；通过模块赋值让 _join_job 读到新句柄。
    webui_runtime.JOB_HANDLE = webui_runtime._make_job_object()
    load_ollama_url()
    STATE["token"] = secrets.token_urlsafe(12)
    want = a.port or 49134
    common.hide_dir(os.path.join(ROOT, ".ai_res"))
    ensure_cache_dir()
    os.makedirs(LOG_DIR, exist_ok=True)
    webui_runtime.migrate_log_layout()
    mcp_start_all()
    mcp_monitor_start()

    httpd, port = bind_port(a.host, want)
    STATE["port"] = port
    url = f"http://{a.host}:{port}/?t={STATE['token']}"
    print("=" * 66)
    print("  dlqq-llm WebUI")
    print("=" * 66)
    print(f"[地址] {url}")

    lan = None
    if not a.no_lan:
        try:
            lan = ThreadingHTTPServer((a.lan_host, a.lan_port), LANHandler)
        except OSError as e:
            print(f"[警告] 局域网对话页没起来（{a.lan_host}:{a.lan_port}）：{e}")
        else:
            lan.daemon_threads = True
            threading.Thread(target=lan.serve_forever, daemon=True,
                             name="lan-chat").start()
            print(f"[内网] http://{local_ip()}:{a.lan_port}/   （只有对话页）")
            print("[提示] 首次可能需要在 Windows 防火墙里允许 Python 访问专用网络")

    if os.environ.get("DLQQ_LAUNCHER") == "tray":
        print("[注意] 右键托盘图标退出，所有子进程（训练/服务）一起结束")
    else:
        print("[注意] 关掉本窗口 = 退出，所有子进程（训练/服务）一起结束")
    print("[提示] 关浏览器不影响运行，重新访问上面的地址即可")
    print("=" * 66, flush=True)

    httpd.daemon_threads = True
    if not a.no_browser:
        try:
            webbrowser.open(url)   # 先监听成功再开浏览器，避免打开时页面还没起来
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[退出] 收到 Ctrl+C")
    finally:
        try:
            qq_service.QQ.stop()
        except Exception:
            pass
        stop_all()
        if lan:
            try:
                lan.server_close()
            except OSError:
                pass
        print("[退出] 子进程已清理")


__all__ = ["main", "bind_port", "WebUIServer"]
