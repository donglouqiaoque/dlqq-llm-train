# -*- coding: utf-8 -*-
r"""WebUI 子进程、日志和环境探测辅助。"""
import codecs
import concurrent.futures
import ctypes
import json
import os
import platform
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from urllib.parse import unquote

import common
import mcp_client

from webui_state import *  # noqa: F401,F403

_VIDEO_NAMES_CACHE = None
_PNP_NAMES_CACHE = None


def _log_paths(log_dir):
    """返回某个页面日志目录下的 .log 文件，按修改时间排序。"""
    try:
        names = [f for f in os.listdir(log_dir) if f.endswith(".log")]
    except OSError:
        return []
    return sorted((os.path.join(log_dir, f) for f in names),
                  key=os.path.getmtime)


def migrate_log_layout():
    """把旧版平铺在 train-logs\\ 下的日志迁到各页面自己的子目录。

    旧版把训练、环境、服务、对话日志都放在 train-logs\\ 根目录，只能靠
    文件名再筛选；这里一次性迁移，之后每个页面只读自己的目录。
    """
    for d in LOG_SUBDIRS:
        os.makedirs(d, exist_ok=True)
    try:
        names = [f for f in os.listdir(LOG_DIR)
                 if os.path.isfile(os.path.join(LOG_DIR, f))
                 and f.endswith(".log")]
    except OSError:
        return
    targets = (
        ("env-install-", ENV_LOG_DIR),
        ("server-", SERVER_LOG_DIR),
        ("chat-", CHAT_LOG_DIR),
        ("sign-", SIGN_LOG_DIR),
    )
    for name in names:
        target = None
        for prefix, folder in targets:
            if name.startswith(prefix):
                target = folder
                break
        if target is None and re.search(r"-\d{8}-\d{6}\.log$", name):
            target = TRAIN_LOG_DIR
        if target is None:
            continue
        src = os.path.join(LOG_DIR, name)
        dst = os.path.join(target, name)
        if os.path.exists(dst):
            continue
        try:
            os.replace(src, dst)
        except OSError:
            pass


def _train_log_paths():
    """只返回训练日志文件，按修改时间排序。"""
    return _log_paths(TRAIN_LOG_DIR)


def tail_train_log(n=400):
    """取最新一份训练日志的末尾 n 行。

    内存队列被读过就出队了，刷新页面只能补一次；日志同时落盘在
    train-logs\\train\\，这里直接读文件，刷新多少次都能补回历史。
    """
    paths = _train_log_paths()
    if not paths:
        return []
    try:
        with open(paths[-1], encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    return lines[-n:]


def tail_train_raw(max_bytes=200000):
    """取最新训练日志尾部的原始文本（保留 CR / ANSI），给 xterm 回填。"""
    paths = _train_log_paths()
    if not paths:
        return ""
    try:
        with open(paths[-1], "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return ""
    return data.decode("utf-8", "replace")


_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_PROGRESS_BAR_RE = re.compile(
    r"^\s*[-=─━╺╸║ ]+\s*\d+(?:\.\d+)?/\d+(?:\.\d+)?\s+(?:\[[^\]]+\])?")


def clean_env_log(text):
    """把历史日志里的 \\r 刷新还原成每条逻辑日志的最终可见行。

    日志文件确实保留了 pip 的 \\r；但历史上如果直接重放所有中间帧，窄窗口换行后
    会形成大片残影。这里按 \\r 取每一行最后一次刷新的内容，进度条会保留最终状态，
    不会被删掉；warning 与进度条粘在同一帧时拆成独立两行，方便阅读。
    """
    text = (text or "").replace("\r\n", "\n")
    out = []
    for record in text.split("\n"):
        frames = [f for f in record.split("\r") if f.strip()]
        if not frames:
            if out and out[-1] != "":
                out.append("")
            continue
        raw = _ANSI_RE.sub("", frames[-1]).rstrip()
        if not raw:
            continue
        # 进度条和 warning 共行时拆开：保留进度条的最终状态，同时保留 warning。
        if _PROGRESS_BAR_RE.match(raw):
            m = re.search(r"\b(?:WARNING|ERROR|note):", raw)
            if m and m.start() > 0:
                bar = raw[:m.start()].rstrip()
                if bar:
                    out.append(bar)
                raw = raw[m.start():]
        out.append(raw)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def tail_env_log_raw(max_bytes=200000):
    """取最新一份依赖安装日志的可读尾部，给环境页 xterm 回填。"""
    paths = _log_paths(ENV_LOG_DIR)
    if not paths:
        return ""
    try:
        with open(paths[-1], "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return ""
    text = data.decode("utf-8", "replace")
    if size > max_bytes:
        text = text.split("\n", 1)[-1]
    return clean_env_log(text)


JOB_HANDLE = None


def _make_job_object():
    """建一个“句柄关掉就杀光里面进程”的 Job；失败返回 None（只靠看门狗）。"""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        class _Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _Io(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _Extended(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _Basic),
                ("IoInfo", _Io),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000    # KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info),
                                                ctypes.sizeof(info)):
            kernel32.CloseHandle(job)
            return None
        return job
    except (AttributeError, OSError):
        return None


def _join_job(proc):
    """把刚起的子进程放进 JOB_HANDLE；失败不影响功能（看门狗仍然有效）。"""
    if not JOB_HANDLE:
        return
    try:
        ctypes.windll.kernel32.AssignProcessToJobObject(JOB_HANDLE, int(proc._handle))
    except (AttributeError, OSError):
        pass


mcp_client.set_process_hook(_join_job)


# ==================================================================
# 子进程管理
# ==================================================================
class Child:
    """一个子进程 + 读线程；退出时统一清理。"""

    def __init__(self, args, cwd=None, log_path=None, on_line=None,
                 stdin_pipe=False, raw=False, on_raw=None):
        self.args = args
        self.raw = raw
        self.on_raw = on_raw
        self.log = None
        if log_path:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            common.hide_dir(CACHE_DIR)
            # raw 模式必须原样保留 \r，不能做 Windows 的 \n -> \r\n 转换
            self.log = open(log_path, "a", encoding="utf-8", buffering=1,
                            newline="" if raw else None)
        env = os.environ.copy()
        # 所有子进程都固定在项目 Python：不加载用户 site-packages，
        # 也不把当前目录/用户 PYTHONPATH 混进 import 搜索路径。
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONSAFEPATH"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        kwargs = dict(
            cwd=cwd or ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if (stdin_pipe and not raw) else subprocess.DEVNULL,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if raw:
            # 训练日志必须保留原始 \r / ANSI；不能让文本模式做 universal-newline。
            kwargs.update(text=False, bufsize=0)
        else:
            kwargs.update(text=True, encoding="utf-8", errors="replace", bufsize=1)
        self.proc = subprocess.Popen(args, **kwargs)
        _join_job(self.proc)
        self.lines = queue.Queue(maxsize=20000)
        self.on_line = on_line
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        if self.raw:
            return self._read_raw()
        try:
            for line in self.proc.stdout:
                line = line.rstrip("\n")
                if self.log:
                    try:
                        self.log.write(line + "\n")
                    except OSError:
                        pass
                if self.on_line:
                    try:
                        self.on_line(line)
                    except Exception:
                        traceback.print_exc()
                try:
                    self.lines.put_nowait(line)
                except queue.Full:
                    pass
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.proc.stdout.close()
            except (OSError, ValueError):
                pass

    def _read_raw(self):
        """二进制读取并保留 CR；xterm.js 自己解释回车和 ANSI。"""
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            fd = self.proc.stdout.fileno()
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                text = dec.decode(chunk)
                if not text:
                    continue
                if self.log:
                    try:
                        self.log.write(text)
                        self.log.flush()
                    except OSError:
                        pass
                if self.on_raw:
                    try:
                        self.on_raw(text)
                    except Exception:
                        traceback.print_exc()
            tail = dec.decode(b"", final=True)
            if tail:
                if self.log:
                    self.log.write(tail)
                    self.log.flush()
                if self.on_raw:
                    self.on_raw(tail)
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.proc.stdout.close()
            except (OSError, ValueError):
                pass

    def send(self, obj):
        """给子进程发一行 JSON（只对 stdin_pipe=True 的进程有效）。"""
        if not self.proc.stdin:
            return False
        try:
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def alive(self):
        return self.proc.poll() is None

    def stop(self, timeout=5, tree=False):
        if not self.alive():
            return
        try:
            if tree:
                # 停止安装时要杀掉 env_install.py 下面正在下载的 pip 进程树。
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                               capture_output=True)
                self.proc.wait(timeout)
            else:
                self.proc.terminate()
                self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                           capture_output=True)
        except OSError:
            pass
        if self.log:
            try:
                self.log.close()
            except OSError:
                pass


CHILDREN = []


def stop_all():
    for c in list(CHILDREN):
        try:
            c.stop()
        except Exception:
            traceback.print_exc()
    CHILDREN.clear()


def spawn(args, log_name=None, on_line=None, stdin_pipe=False,
          raw=False, on_raw=None):
    log_path = os.path.join(LOG_DIR, log_name) if log_name else None
    c = Child(args, ROOT, log_path, on_line, stdin_pipe, raw=raw, on_raw=on_raw)
    CHILDREN.append(c)
    return c
CHAT_LOCK = threading.RLock()
CHAT_TIMEOUT = 600
CHAT_WORKER = {"key": "", "child": None, "queue": None}


def _stop_worker():
    """停掉对话子进程（换配置、进程死掉、退出时都走这里）。"""
    w = CHAT_WORKER
    child = w.get("child")
    if child:
        child.send({"op": "quit"})
        child.stop()
    w.update(key="", child=None, queue=None)


def ensure_worker(key, py, config_name):
    """按配置保证有一个可用的对话子进程；调用方必须持有 CHAT_LOCK。"""
    w = CHAT_WORKER
    if w["child"] and w["child"].alive() and w["key"] == key:
        return w
    _stop_worker()
    q = queue.Queue()

    def on_line(line):
        try:
            q.put(json.loads(line))
        except ValueError:
            pass

    child = spawn([py, os.path.join(ROOT, "code", "chat_worker.py"),
                   "--config", config_name, "--parent-pid", str(os.getpid())],
                  f"chat/{config_name}.log", on_line=on_line, stdin_pipe=True)
    try:
        msg = q.get(timeout=120)
    except queue.Empty:
        child.stop()
        raise RuntimeError("对话进程启动超时（看 chat-*.log）")
    if msg.get("event") == "error":
        child.stop()
        raise RuntimeError(msg.get("error") or "对话进程启动失败")
    w.update(key=key, child=child, queue=q)
    return w


def detect_nvidia():
    """查询本机 NVIDIA 显卡、驱动和 CUDA 版本；没有 nvidia-smi 时不支持。"""
    exe = "nvidia-smi"
    cmd = [exe, "--query-gpu=name,driver_version", "--format=csv,noheader"]
    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        line = (r.stdout or "").strip().splitlines()
        line = line[0].strip() if line else ""
        if not line:
            return {"nvidia": False, "name": "", "driver": "", "cuda": "",
                    "error": (r.stderr or "nvidia-smi 无输出").strip()[-300:]}
        name, _, driver = line.rpartition(",")
        cuda = ""
        # nvidia-smi 的 --query-gpu 不接受 cuda_version 字段；从完整头部
        # 解析 “CUDA Version: 12.8” / “CUDA UMD Version: 13.4”。
        try:
            full = subprocess.run(
                [exe], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            text = (full.stdout or "") + "\n" + (full.stderr or "")
            m = re.search(r"CUDA(?: UMD)? Version:\s*([0-9]+(?:\.[0-9]+)?)", text)
            if m:
                cuda = m.group(1)
        except (OSError, subprocess.SubprocessError):
            pass
        return {"nvidia": True, "name": name.strip(), "driver": driver.strip(),
                "cuda": cuda, "error": ""}
    except (OSError, subprocess.SubprocessError) as e:
        return {"nvidia": False, "name": "", "driver": "", "cuda": "",
                "error": f"{type(e).__name__}: {e}"}


def _cuda_num(cuda):
    """把 12.8 / 13.4 转成可比较的 1208 / 1304。"""
    m = re.match(r"(\d+)(?:\.(\d+))?", (cuda or "").strip())
    if not m:
        return 0
    return int(m.group(1)) * 100 + int(m.group(2) or 0)


def _run_short(exe, args, timeout=8):
    """运行一个只读探测命令，返回 stdout；失败返回空字符串。"""
    try:
        r = subprocess.run(
            [exe] + list(args), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _windows_video_names():
    """读取 Windows 显卡名称，用于识别 NVIDIA/AMD/Intel；失败返回空列表。"""
    global _VIDEO_NAMES_CACHE
    if _VIDEO_NAMES_CACHE is not None:
        return _VIDEO_NAMES_CACHE
    if os.name != "nt":
        _VIDEO_NAMES_CACHE = []
        return _VIDEO_NAMES_CACHE
    text = _run_short(
        "powershell.exe",
        ["-NoProfile", "-NonInteractive", "-Command",
         "Get-CimInstance Win32_VideoController | ForEach-Object Name"],
        10,
    )
    names = [line.strip() for line in text.splitlines() if line.strip()]
    _VIDEO_NAMES_CACHE = [n for n in names
                          if "Microsoft" not in n and "Basic Display" not in n]
    return _VIDEO_NAMES_CACHE


def _windows_pnp_names():
    """读取 Windows 计算加速器名称，用于识别独立 NPU（如 Intel AI Boost）。"""
    global _PNP_NAMES_CACHE
    if _PNP_NAMES_CACHE is not None:
        return _PNP_NAMES_CACHE
    if os.name != "nt":
        _PNP_NAMES_CACHE = []
        return _PNP_NAMES_CACHE
    text = _run_short(
        "powershell.exe",
        ["-NoProfile", "-NonInteractive", "-Command",
         "Get-CimInstance Win32_PnPEntity | Where-Object { "
         "$_.Name -match 'NPU|Neural|AI Boost' } | ForEach-Object Name"],
        10,
    )
    _PNP_NAMES_CACHE = [line.strip() for line in text.splitlines()
                        if line.strip()]
    return _PNP_NAMES_CACHE


def _linux_video_names():
    """Linux 下用 lspci 读取显卡名称；没有 lspci 时返回空列表。"""
    if os.name == "nt":
        return []
    text = _run_short("lspci", [])
    names = []
    for line in text.splitlines():
        if re.search(r"VGA compatible controller|3D controller|Display controller",
                     line, re.I):
            names.append(line.strip())
    return names


def _rocm_version():
    """读取 AMD ROCm 版本；Windows 通常没有 rocm-smi。"""
    for exe, args in (("hipconfig", ["--version"]),
                      ("rocm-smi", ["--version"])):
        text = _run_short(exe, args)
        if text:
            m = re.search(r"(?:HIP|ROCm)[^0-9]*([0-9]+\.[0-9]+)", text, re.I)
            if m:
                return m.group(1)
    return ""


def detect_amd():
    """识别 AMD GPU；ROCm 版本有则返回，不要求已安装 torch。"""
    names = _windows_video_names()
    amd_names = [n for n in names
                 if re.search(r"\bAMD\b|Radeon", n, re.I)]
    rocm = _rocm_version()
    if not amd_names and os.name != "nt":
        # Linux 没有 Win32_VideoController；有 ROCm 时优先认 rocm-smi。
        out = _run_short("rocm-smi", ["--showproductname"])
        for line in out.splitlines():
            if re.search(r"Radeon|\bAMD\b|GPU", line, re.I):
                amd_names.append(line.strip())
                break
        if not amd_names and rocm:
            amd_names.append("AMD ROCm GPU")
    if not amd_names:
        return {"amd": False, "name": "", "rocm": "", "error": ""}
    return {"amd": True, "name": amd_names[0], "rocm": rocm, "error": ""}


def detect_system_chip(gpu=None):
    """返回不依赖 torch 的芯片推断，用于装 torch 之前的自动检测。

    优先级：NVIDIA > AMD > Apple > Intel > CPU。NPU/HPU/XLA/MTIA 没有
    通用系统命令，只有装了对应 torch 后端时才会在 probe_python 里出现。
    """
    gpu = gpu if isinstance(gpu, dict) else detect_nvidia()
    if gpu.get("nvidia"):
        return {"type": "nvidia", "backend": "nvidia",
                "name": gpu.get("name") or "NVIDIA GPU",
                "version": gpu.get("cuda") or "",
                "driver": gpu.get("driver") or ""}
    amd = detect_amd()
    if amd.get("amd"):
        return {"type": "amd", "backend": "amd",
                "name": amd.get("name") or "AMD GPU",
                "version": amd.get("rocm") or "",
                "driver": ""}
    if platform.system() == "Darwin":
        return {"type": "apple", "backend": "apple",
                "name": "Apple GPU (MPS)", "version": "", "driver": ""}
    names = _windows_video_names() or _linux_video_names()
    intel = [n for n in names if re.search(r"\bIntel\b|Intel Corporation", n, re.I)]
    if intel:
        return {"type": "xpu", "backend": "intel",
                "name": intel[0], "version": "", "driver": ""}
    npu = _windows_pnp_names()
    if npu:
        return {"type": "npu", "backend": "npu",
                "name": npu[0], "version": "", "driver": ""}
    return {"type": "cpu", "backend": "cpu", "name": "CPU",
            "version": "", "driver": ""}


def _cuda_index(cuda):
    """把 12.8 / 13.4 这样的 CUDA 版本转成 cu128 / cu134。"""
    m = re.match(r"(\d+)(?:\.(\d+))?", (cuda or "").strip())
    if not m:
        return ""
    return "cu%d%d" % (int(m.group(1)), int(m.group(2) or 0))


def recommend_torch(gpu, info=None):
    """按显卡实际 CUDA 版本给出 torch 安装建议；版本可被 UI 文本框覆盖。"""
    info = info or {}
    installed = (info.get("torch_version") or "").split("+", 1)[0]
    base_version = installed or "2.14.1"
    installed_tag = ""
    tm = re.search(r"\+(cu\d+)", info.get("torch_version") or "")
    if tm:
        installed_tag = tm.group(1)

    def rec(index, reason, unsupported=False):
        return {"index": index,
                "version": base_version,
                "install": (f"{base_version}+{index}" if index else ""),
                "reason": reason,
                "unsupported": unsupported}

    # 已安装 torch 的其它后端优先按实际设备处理，不能全部落到 CUDA 分支。
    devices = info.get("devices") if isinstance(info.get("devices"), list) else []
    first = next((d for d in devices if (d or {}).get("type") != "cpu"), None)
    if first:
        dev_type = str(first.get("type") or "").lower()
        backend = str(first.get("backend") or "").lower()
        dev_name = first.get("name") or dev_type.upper()
        if dev_type == "cuda" and backend == "amd":
            ver = str(first.get("version") or "").strip()
            rocm = ("rocm" + ver) if ver else (installed_tag or "rocm")
            return rec(rocm, f"已安装 torch，检测到 AMD ROCm 设备：{dev_name}")
        if dev_type == "xpu":
            return rec("xpu", f"已安装 torch，检测到 Intel XPU：{dev_name}")
        if dev_type == "mps":
            return rec("", f"已安装 torch，检测到 Apple MPS：{dev_name}")
        if dev_type in ("npu", "hpu", "xla", "mtia"):
            return rec(dev_type, f"已安装 torch，检测到 {dev_type.upper()}：{dev_name}")

    if not gpu.get("nvidia") and not info.get("cuda"):
        return rec("cpu", "未检测到 NVIDIA CUDA 显卡，推荐 CPU 版 torch")
    if info.get("cuda") and not gpu.get("nvidia"):
        if installed_tag:
            return rec(installed_tag,
                       f"当前 torch 使用 {installed_tag}，推荐沿用该 CUDA 版本")
        return rec("cu126", "当前 torch 已检测到 CUDA，推荐 CUDA 12.6 版 torch")

    gpu_name = gpu.get("name") or info.get("gpu") or "NVIDIA GPU"
    driver = (gpu.get("driver") or "").strip()
    cuda = (gpu.get("cuda") or "").strip()
    cuda_num = _cuda_num(cuda)
    # 已安装 torch 时以安装包自带的 +cuXXX 为准，不再用驱动 CUDA 覆盖；
    # 环境页要填的是“现在实际安装的版本”。
    if installed_tag:
        return rec(installed_tag,
                   f"已安装 torch {info.get('torch_version') or installed_tag}，"
                   f"沿用安装版本 {installed_tag}")
    if cuda_num and cuda_num < 1206:
        return rec("", f"检测到 {gpu_name}（驱动 {driver}，CUDA {cuda}）；"
                       "低于最低支持 CUDA 12.6，未找到可用的 PyTorch 版本",
                   unsupported=True)
    if cuda_num > 1304:
        return rec("cu134",
                   f"检测到 {gpu_name}（驱动 {driver}，CUDA {cuda}）；"
                   "高于最高支持 CUDA 13.4，按 cu134 安装")
    index = _cuda_index(cuda)
    if index:
        return rec(index,
                   f"检测到 {gpu_name}（驱动 {driver}，CUDA {cuda}），"
                   f"推荐 CUDA {cuda} 版 torch")
    if installed_tag:
        return rec(installed_tag,
                   f"未读到 nvidia-smi CUDA 版本，沿用已安装 torch 的 {installed_tag}")

    # nvidia-smi 头部没有 CUDA 字段时只能按驱动主版本估算，并明确提示。
    m = re.match(r"(\d+)", driver)
    major = int(m.group(1)) if m else 0
    if major >= 570:
        return rec("cu128", f"检测到 {gpu_name}（驱动 {driver}），但未读到 CUDA 版本；"
                            "暂按 CUDA 12.8 估算，请手动确认")
    if major >= 525:
        return rec("cu126", f"检测到 {gpu_name}（驱动 {driver}），但未读到 CUDA 版本；"
                            "暂按 CUDA 12.6 估算，请手动确认")
    return rec("cpu", f"检测到 {gpu_name}，但驱动 {driver or '未知'} 较旧；"
                      "建议更新驱动，或手动填写 CUDA 版本")


def latest_versions(info=None, gpu=None):
    """查询 PyPI / PyTorch 源，返回实际可选的 PyTorch 变体和最新版本。

    变体不是写死的 UI 分类：只有在该 PyTorch 源里确实查到 wheel 的变体才会返回。
    """
    info = info or {}
    gpu = gpu or {}
    cache = LATEST_CACHE.get("all")
    now = time.time()
    if cache and now - cache[0] < 1800:
        return cache[1]

    def get_json(url):
        req = urllib.request.Request(url, headers={"User-Agent": "dlqq-llm-webui/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def get_text(url):
        req = urllib.request.Request(url, headers={"User-Agent": "dlqq-llm-webui/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.read().decode("utf-8", errors="replace")

    def pypi(name):
        data = get_json(f"https://pypi.org/pypi/{name}/json")
        return str((data.get("info") or {}).get("version") or "")

    def channel_label(channel):
        if channel == "cpu":
            return "CPU"
        if channel == "xpu":
            return "XPU"
        if re.fullmatch(r"cu\d+", channel):
            digits = channel[2:]
            return f"GPU / CUDA {digits[:-1]}.{digits[-1]}"
        return channel

    def channel_cuda(channel):
        if re.fullmatch(r"cu\d+", channel):
            digits = channel[2:]
            return f"{digits[:-1]}.{digits[-1]}"
        return ""

    def torch_channel(channel):
        html = unquote(get_text(f"https://download.pytorch.org/whl/{channel}/torch/"))
        versions = {}
        for mm in re.finditer(r"torch-([0-9][0-9A-Za-z.]*)(?:\+([0-9A-Za-z]+))?-", html):
            base, tag = mm.group(1), mm.group(2) or channel
            versions[f"{base}+{tag}"] = (base, tuple(int(x) for x in re.findall(r"\d+", base)))
        if not versions:
            return "", ""
        full = max(versions, key=lambda v: versions[v][1])
        return versions[full][0], full

    result = {"ok": False, "torch": "", "torch_base": "", "torch_variant": "",
              "torch_cuda": "", "torch_variants": [], "numpy": "", "transformers": "",
              "source": "network", "error": ""}
    errors = []

    # 已知 PyTorch wheel 源；只有真正返回 wheel 的源才会进入下拉框。
    channels = ["cpu", "cu126", "cu128", "cu130", "xpu"]
    detected_channel = recommend_torch(gpu, info).get("index") or ""
    if re.fullmatch(r"cu\d+", detected_channel) and detected_channel not in channels:
        channels.append(detected_channel)
    torch_results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futures = {
            "numpy": pool.submit(pypi, "numpy"),
            "transformers": pool.submit(pypi, "transformers"),
        }
        for ch in channels:
            futures["torch:" + ch] = pool.submit(torch_channel, ch)
        for key, fut in futures.items():
            try:
                value = fut.result()
            except (OSError, ValueError, urllib.error.URLError) as e:
                errors.append(f"{key}: {type(e).__name__}")
                continue
            if key == "numpy":
                result["numpy"] = value
            elif key == "transformers":
                result["transformers"] = value
            else:
                channel = key.split(":", 1)[1]
                base, full = value
                if full:
                    torch_results[channel] = {"id": channel,
                                              "label": channel_label(channel),
                                              "cuda": channel_cuda(channel),
                                              "torch": base, "full": full}

    for ch in channels:
        if ch in torch_results:
            result["torch_variants"].append({k: v for k, v in torch_results[ch].items()
                                             if k != "full"})

    installed = (info.get("torch_version") or "").strip()
    m = re.search(r"\+(cpu|cu\d+|xpu)", installed)
    rec = recommend_torch(gpu, info)
    selected = m.group(1) if m else rec.get("index") or "cpu"
    if selected not in torch_results and torch_results:
        selected = next(iter(torch_results))
    if selected in torch_results:
        result["torch"] = torch_results[selected]["full"]
        result["torch_base"] = torch_results[selected]["torch"]
        result["torch_variant"] = selected
        result["torch_cuda"] = torch_results[selected]["cuda"]
    else:
        full = rec.get("install") or ""
        base = full.split("+", 1)[0] if full else ""
        result["torch"] = full
        result["torch_base"] = base
        result["torch_variant"] = selected
        result["torch_cuda"] = channel_cuda(selected)
        result["torch_variants"] = [{"id": selected,
                                     "label": channel_label(selected),
                                     "cuda": channel_cuda(selected),
                                     "torch": base}]
        result["source"] = "fallback"
    if not result["numpy"]:
        result["numpy"] = info.get("numpy_version") or ""
    if not result["transformers"]:
        result["transformers"] = info.get("transformers_version") or ""
    result["error"] = "；".join(errors)
    result["ok"] = bool(result["torch"] or result["numpy"] or result["transformers"])
    if result["ok"]:
        LATEST_CACHE["all"] = (now, result)
    return result


LATEST_CACHE = {}
PROBE_CACHE = {}


def probe_python(py, use_cache=True):
    """探测解释器：版本 / 位数 / torch / numpy / transformers / CUDA。

    结果按 (exe, mtime) 缓存 10 分钟；点“测试环境”时传 use_cache=False 拿实时结果。
    """
    try:
        key = (os.path.abspath(py), os.path.getmtime(py))
    except OSError:
        key = (py, 0)
    now = time.time()
    if use_cache:
        hit = PROBE_CACHE.get(key)
        if hit and now - hit[0] < 600:
            return hit[1]

    code = ("import json,sys,platform;"
            "import importlib.util;"
            "d={'version':sys.version.split()[0],'arch':platform.architecture()[0],"
            "'exe':sys.executable,"
            "'torch':importlib.util.find_spec('torch') is not None,"
            "'numpy':importlib.util.find_spec('numpy') is not None,"
            "'transformers':importlib.util.find_spec('transformers') is not None,"
            "'pip':importlib.util.find_spec('pip') is not None,"
            "'ensurepip':importlib.util.find_spec('ensurepip') is not None};"
            "print(json.dumps(d))")
    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONSAFEPATH"] = "1"
    env.pop("PYTHONPATH", None)
    try:
        r = subprocess.run([py, "-s", "-P", "-c", code], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "tried": [py]}
    lines = (r.stdout or "").strip().splitlines()
    if not lines:
        return {"ok": False, "error": (r.stderr or "探测没有输出").strip()[-500:],
                "tried": [py]}
    try:
        info = json.loads(lines[-1])
    except ValueError:
        return {"ok": False, "error": "解析探测输出失败", "tried": [py]}
    info["ok"] = True
    if info.get("torch"):
        try:
            code_dir = os.path.join(ROOT, "code")
            probe_code = (
                "import json,sys\n"
                f"sys.path.insert(0, {code_dir!r})\n"
                "import torch\n"
                "import device_utils\n"
                "devices = device_utils.detect_devices()\n"
                "first = next((d for d in devices if d['type'] != 'cpu'), "
                "devices[-1])\n"
                "print(json.dumps({'torch_version': torch.__version__, "
                "'devices': devices, 'device': first['type'], "
                "'device_name': first['name'], "
                "'backend': first.get('backend', '')}))"
            )
            r2 = subprocess.run(
                [py, "-s", "-P", "-c", probe_code],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=120, env=env)
            lines2 = (r2.stdout or "").strip().splitlines()
            if not lines2:
                raise ValueError((r2.stderr or "设备探测没有输出").strip()[-300:])
            dev_info = json.loads(lines2[-1])
            info["torch_version"] = dev_info.get("torch_version") or ""
            info["devices"] = dev_info.get("devices") or []
            info["device"] = dev_info.get("device") or "cpu"
            info["device_name"] = dev_info.get("device_name") or ""
            info["backend"] = dev_info.get("backend") or ""
            info["cuda"] = any(d.get("type") == "cuda"
                              for d in info["devices"])
            info["gpu"] = next((d.get("name") or "" for d in info["devices"]
                                if d.get("type") == "cuda"), "")
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            info["torch_version"] = ""
            info["cuda"], info["gpu"] = False, ""
            info["devices"] = [{"type": "cpu", "backend": "cpu",
                                "name": "CPU", "version": ""}]
            info["device"], info["device_name"], info["backend"] = "cpu", "CPU", "cpu"
    else:
        info["torch_version"] = ""
        info["cuda"], info["gpu"] = False, ""
        info["devices"] = [{"type": "cpu", "backend": "cpu",
                            "name": "CPU", "version": ""}]
        info["device"], info["device_name"], info["backend"] = "cpu", "CPU", "cpu"
    info["numpy_version"] = ""
    info["transformers_version"] = ""
    try:
        r3 = subprocess.run(
            [py, "-s", "-P", "-c",
             "import importlib.metadata as m\n"
             "for n in ('numpy','transformers'):\n"
             "    try: print(n + '=' + m.version(n))\n"
             "    except Exception: print(n + '=')"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, env=env)
        for line in (r3.stdout or "").splitlines():
            if line.startswith("numpy="):
                info["numpy_version"] = line.split("=", 1)[1].strip()
            elif line.startswith("transformers="):
                info["transformers_version"] = line.split("=", 1)[1].strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    if use_cache:
        PROBE_CACHE[key] = (now, info)
    return info


VERIFIED = {}


def _py_key(exe):
    return os.path.normcase(os.path.abspath(exe))


def verified_info(exe):
    return VERIFIED.get(_py_key(exe))


def remember_verified(exe, info):
    VERIFIED[_py_key(exe)] = {"exe": exe, "info": info, "ts": time.time()}


def port_in_use(port, host="127.0.0.1", timeout=0.3):
    """端口上已经有人在听？用来在启动服务前挡住重复实例。"""
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()





def _lan_ipv4_from_adapters():
    """用 GetAdaptersInfo 找“像样的”局域网 IPv4：192.168.x.x、有网关、非虚拟网卡。"""
    if os.name != "nt":
        return ""
    from ctypes import wintypes

    class IP_ADDR_STRING(ctypes.Structure):
        pass

    IP_ADDR_STRING._fields_ = [
        ("Next", ctypes.POINTER(IP_ADDR_STRING)),
        ("IpAddress", ctypes.c_char * 16),
        ("IpMask", ctypes.c_char * 16),
        ("Context", wintypes.DWORD),
    ]

    class IP_ADAPTER_INFO(ctypes.Structure):
        pass

    IP_ADAPTER_INFO._fields_ = [
        ("Next", ctypes.POINTER(IP_ADAPTER_INFO)),
        ("ComboIndex", wintypes.DWORD),
        ("AdapterName", ctypes.c_char * 260),
        ("Description", ctypes.c_char * 132),
        ("AddressLength", wintypes.UINT),
        ("Address", ctypes.c_ubyte * 8),
        ("Index", wintypes.DWORD),
        ("Type", wintypes.UINT),
        ("DhcpEnabled", wintypes.UINT),
        ("CurrentIpAddress", ctypes.POINTER(IP_ADDR_STRING)),
        ("IpAddressList", IP_ADDR_STRING),
        ("GatewayList", IP_ADDR_STRING),
        ("DhcpServer", IP_ADDR_STRING),
        ("HaveWins", wintypes.BOOL),
        ("PrimaryWinsServer", IP_ADDR_STRING),
        ("SecondaryWinsServer", IP_ADDR_STRING),
        ("LeaseObtained", wintypes.DWORD),
        ("LeaseExpires", wintypes.DWORD),
    ]

    iphlpapi = ctypes.windll.iphlpapi
    size = wintypes.ULONG(0)
    iphlpapi.GetAdaptersInfo(None, ctypes.byref(size))      # 先问需要多大
    buf = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetAdaptersInfo(buf, ctypes.byref(size)) != 0:
        return ""

    skip = ("vmware", "virtual", "hyper-v", "wsl", "loopback", "tap", "npcap", "vpn", "ppp")
    found = []
    node = ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_INFO))
    while node:
        a = node.contents
        desc = a.Description.decode("mbcs", "replace").lower()
        ip = a.IpAddressList.IpAddress.decode("ascii", "replace").rstrip("\x00")
        gw = a.GatewayList.IpAddress.decode("ascii", "replace").rstrip("\x00")
        if (ip.startswith("192.168.") and gw not in ("", "0.0.0.0")
                and not any(k in desc for k in skip)):
            found.append(ip)
        node = a.Next
    return found[0] if found else ""


def local_ip():
    """本机在局域网里的 IPv4。

    优先物理网卡的 192.168.x.x（虚拟网卡、VPN 会被跳过）；实在找不到
    才退回默认路由的出口地址。拿不到就返回 127.0.0.1。
    """
    try:
        ip = _lan_ipv4_from_adapters()
        if ip:
            return ip
    except (AttributeError, OSError, ValueError):
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))          # UDP connect 不发包，只为让系统选出口网卡
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()
__all__ = [name for name in globals() if not name.startswith("__")]
