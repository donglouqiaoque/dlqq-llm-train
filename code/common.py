# -*- coding: utf-8 -*-
r"""工程级公共工具
================================================================
给 code\ 下的各个入口共用：定位工程根、properties 读写、路径解析、
父进程看门狗（WebUI 关闭时子进程自杀）、隐藏目录。

约定：
    · 只依赖标准库；
    · 不在这里 import torch（谁用谁 import，避免 WebUI 起得慢）。
"""
import ctypes
import os
import subprocess
import sys
import threading
import time
import traceback

ROOT_MARKER = os.path.join("code", "train.py")


def find_root(start=None):
    """向上找到含 code\train.py 的那一级，作为工程根。"""
    cur = os.path.abspath(start or os.path.dirname(os.path.abspath(__file__)))
    for _ in range(8):
        if os.path.isfile(os.path.join(cur, ROOT_MARKER)):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return os.path.dirname(os.path.abspath(__file__))


def load_properties(path):
    """读 .properties：UTF-8，支持 # 注释与空行，value 按 split("=", 1)。"""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError as e:
        print(f"[错误] 读不了配置文件 {path}：{e}")
        return {}
    return out


def save_properties(path, updates):
    """只改给定键的 value，注释、空行、键顺序全部保留；新键追加到末尾。

    返回 (changed, added) 两个列表，供界面提示用。
    """
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    changed, added = [], []
    pending = dict(updates)
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, old = s.split("=", 1)
        k = k.strip()
        if k in pending:
            new = str(pending.pop(k))
            if new != old.strip():
                lines[i] = f"{k}={new}"
                changed.append(k)
    for k, v in pending.items():
        lines.append(f"{k}={v}")
        added.append(k)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return changed, added


def coerce_like(value, old):
    """按 CONFIG 里现有值的类型把字符串转过去（bool 要单独识别）。"""
    if isinstance(old, bool):
        return str(value).strip().lower() in ("1", "true", "yes", "y", "on")
    if isinstance(old, int):
        return int(float(value))
    if isinstance(old, float):
        return float(value)
    return str(value)


# properties 里有、但当前 CONFIG 已不使用的键：
#   python 是旧版解释器配置；save_optimizer 已取消，checkpoint 始终保留优化器；
#   max_checkpoints 已拆成 keep_best_checkpoints / keep_forced_checkpoints。
IGNORED_KEYS = ("python", "save_optimizer", "max_checkpoints")


def apply_properties(config, props, root=None):
    """把 properties 的键值套到 CONFIG 上，返回被忽略的键列表。

    特例：model=dlqq_llm → out_path=model/dlqq_llm（标准 HF 目录）。
    """
    root = root or find_root()
    ignored = []
    for k, v in props.items():
        if k == "model":
            name = (v or "").strip()
            if not name:
                continue
            # 兼容旧配置里写成 xxx.pt 的情况；标准输出是目录
            if name.lower().endswith((".pt", ".pth")):
                name = os.path.splitext(name)[0]
            config["out_path"] = os.path.join("model", name)
            continue
        if k in config:
            try:
                config[k] = coerce_like(v, config[k])
            except (TypeError, ValueError):
                print(f"[警告] 配置项 {k}={v!r} 类型不对，已忽略")
                ignored.append(k)
        elif k not in IGNORED_KEYS:
            ignored.append(k)
    return ignored


def resolve_path(root, p):
    """相对路径按工程根解析；空值原样返回。"""
    if not p:
        return p
    return p if os.path.isabs(p) else os.path.normpath(os.path.join(root, p))


def config_stem(name):
    """配置名统一成不带 .properties 的形式。

    界面下拉给的是文件名（chat_demo.properties），内部一律用 chat_demo。
    """
    name = (name or "").strip()
    if name.lower().endswith(".properties"):
        name = name[:-len(".properties")]
    return name


def config_model(root, name):
    """配置名 → (HF 模型目录绝对路径 | None, props)。

    标准目录是 model/<名字>/，里面要有 config.json + model.safetensors
    （或 pytorch_model.bin）；旧版 .pt 文件不再视为可用权重。
    """
    name = config_stem(name)
    props = load_properties(os.path.join(root, "properties", name + ".properties"))
    m = (props.get("model") or "").strip()
    if not m:
        return None, props
    if m.lower().endswith((".pt", ".pth")):
        m = os.path.splitext(m)[0]
    path = os.path.join(root, "model", m)
    ok = (os.path.isdir(path)
          and os.path.isfile(os.path.join(path, "config.json"))
          and any(os.path.isfile(os.path.join(path, w))
                  for w in ("model.safetensors", "pytorch_model.bin")))
    return (path if ok else None), props


def chat_configs(root):
    """所有能对应到现成权重的配置：[{name, model, path}]，按名字排序。"""
    out = []
    d = os.path.join(root, "properties")
    try:
        names = sorted(f[:-len(".properties")] for f in os.listdir(d)
                       if f.endswith(".properties"))
    except OSError:
        return out
    for name in names:
        path, props = config_model(root, name)
        if path:
            out.append({"name": name,
                        "model": (props.get("model") or name).strip(),
                        "path": path})
    return out


def resolve_python(root, config_name=""):
    """所有训练 / 对话 / 服务进程统一使用项目内置 Python。

    解释器固定为 <root>\\.runtime\\python\\python.exe，不再读取
    properties 的 python=，也不回退到 PATH；缺失时由 WebUI 提示用户
    运行 script\\make_runtime\\make_runtime_env.ps1 重建。
    """
    exe = os.path.join(root, ".runtime", "python", "python.exe")
    if os.path.isfile(exe):
        return exe, "project"
    return None, ("找不到项目内置 Python："
                  f"{exe}；请先运行 script\\make_runtime\\make_runtime_env.ps1 重建")


def hide_dir(path):
    """把目录设为隐藏（Windows 资源管理器默认不显示）；失败不影响功能。"""
    if os.name != "nt" or not os.path.isdir(path):
        return False
    try:
        subprocess.run(["attrib", "+h", path], shell=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=5, check=False)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _parent_alive_by_handle(pid):
    """用父进程句柄判断存活：句柄一有信号说明父进程已退出。"""
    SYNCHRONIZE = 0x00100000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x102   # WAIT_TIMEOUT = 还活着
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive_fallback(pid):
    """非 Windows 或拿不到句柄时的兜底：能 os.kill(pid, 0) 就算活。"""
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def start_parent_watchdog(parent_pid, interval=3.0, on_exit=None):
    """父进程（WebUI）一退出就让当前进程跟着退出。

    参数：
        parent_pid  父进程 pid，来自 --parent-pid；0/None 表示不启用
        interval    轮询间隔（秒）
        on_exit     退出前回调（例如保存检查点），异常会被吞掉并打印
    """
    if not parent_pid:
        return None
    pid = int(parent_pid)
    if pid <= 0:
        return None

    def loop():
        while True:
            alive = (_parent_alive_by_handle(pid) if os.name == "nt"
                     else _pid_alive_fallback(pid))
            if not alive:
                print(f"[退出] 父进程 {pid} 已结束，本进程跟着退出", flush=True)
                if on_exit:
                    try:
                        on_exit()
                    except Exception:
                        traceback.print_exc()
                sys.stdout.flush()
                os._exit(1)
            time.sleep(interval)

    t = threading.Thread(target=loop, name="parent-watchdog", daemon=True)
    t.start()
    return t


def setup_stdio():
    """所有 .py 入口统一调用：UTF-8 输出 + 逐行刷新。"""
    for s in ("stdout", "stderr"):
        try:
            getattr(sys, s).reconfigure(encoding="utf-8", errors="replace",
                                        line_buffering=True, write_through=True)
        except (AttributeError, ValueError):
            pass
