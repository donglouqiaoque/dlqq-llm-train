# -*- coding: utf-8 -*-
r"""本地 WebUI 服务入口
================================================================
一个进程同时提供：静态页面（web\）、JSON API、SSE 事件流，并管理所有子进程。

启动（一般由 .runtime\start.exe 调用）：
    .runtime\python\python.exe code\webui.py              # 默认 49134，端口被占用会提示输入
    .runtime\python\python.exe code\webui.py --port 8080  # 指定端口
    .runtime\python\python.exe code\webui.py --no-browser # 不开浏览器

具体实现已拆分到 web/ 子目录：
    web/webui_state.py / webui_sessions.py / webui_mcp.py / webui_agent.py \
    / webui_dsh.py / webui_runtime.py / webui_server.py / webui_main.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_IMPL_DIR = os.path.join(HERE, "web")
for _path in (HERE, WEB_IMPL_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import common                                                     # noqa: E402
import webui_main                                                 # noqa: E402

common.setup_stdio()

if __name__ == "__main__":
    webui_main.main()
