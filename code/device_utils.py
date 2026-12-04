# -*- coding: utf-8 -*-
r"""跨后端设备选择与检测。

训练、对话和桥接服务共用这里的设备判断，避免各处只写 torch.cuda：
    cuda  NVIDIA CUDA 或 AMD ROCm（PyTorch ROCm 也走 torch.cuda API）
    xpu   Intel XPU
    mps   Apple Metal (MPS)
    npu   Ascend / torch_npu
    hpu   Habana / habana_frameworks
    xla   torch_xla
    mtia  PyTorch MTIA
    cpu   兜底

注意：这里只做“运行设备选择”。没有安装对应 torch 后端时不会假装可用。
"""
import platform
from contextlib import nullcontext

ORDER = ("cuda", "xpu", "mps", "npu", "hpu", "xla", "mtia", "cpu")
LABELS = {
    "cuda": "CUDA",
    "xpu": "XPU",
    "mps": "Apple MPS",
    "npu": "NPU",
    "hpu": "HPU",
    "xla": "XLA / TPU",
    "mtia": "MTIA",
    "cpu": "CPU",
}


def _torch():
    import torch
    return torch


def _cuda_backend(torch):
    try:
        hip = getattr(torch.version, "hip", None)
        if hip:
            return "amd", str(hip)
        return "nvidia", str(getattr(torch.version, "cuda", "") or "")
    except Exception:
        return "nvidia", ""


def detect_devices():
    """返回当前解释器真正可用的设备列表；第一项是最优选择。"""
    try:
        torch = _torch()
    except Exception:
        return [{"type": "cpu", "backend": "cpu", "name": "CPU", "version": ""}]

    devices = []

    def add(dev_type, backend, name, version=""):
        devices.append({"type": dev_type, "backend": backend,
                        "name": name or LABELS.get(dev_type, dev_type),
                        "version": str(version or "")})

    # NVIDIA CUDA / AMD ROCm 都暴露在 torch.cuda 命名空间下。
    try:
        if torch.cuda.is_available():
            backend, version = _cuda_backend(torch)
            try:
                name = torch.cuda.get_device_name(0)
            except Exception:
                name = LABELS["cuda"]
            add("cuda", backend, name, version)
    except Exception:
        pass

    # Intel XPU。
    try:
        if hasattr(torch, "xpu") and torch.xpu.is_available():
            try:
                name = torch.xpu.get_device_name(0)
            except Exception:
                name = LABELS["xpu"]
            add("xpu", "intel", name, getattr(torch.version, "xpu", ""))
    except Exception:
        pass

    # Apple MPS。必须同时确认 torch 编译了 MPS 后端。
    try:
        if platform.system() == "Darwin":
            mps = getattr(torch.backends, "mps", None)
            if mps is not None and mps.is_available():
                add("mps", "apple", "Apple MPS", "")
    except Exception:
        pass

    # 华为 Ascend NPU（torch_npu 注册 torch.npu）。
    try:
        import torch_npu  # noqa: F401
        if hasattr(torch, "npu") and torch.npu.is_available():
            try:
                name = torch.npu.get_device_name(0)
            except Exception:
                name = LABELS["npu"]
            add("npu", "ascend", name, getattr(torch_npu, "__version__", ""))
    except Exception:
        pass

    # Habana HPU（habana_frameworks 注册 torch.hpu）。
    try:
        import habana_frameworks.torch  # noqa: F401
        if hasattr(torch, "hpu") and torch.hpu.is_available():
            add("hpu", "habana", LABELS["hpu"], "")
    except Exception:
        pass

    # XLA / TPU。
    try:
        import torch_xla  # noqa: F401
        import torch_xla.core.xla_model as xm
        device = xm.xla_device()
        if device is not None:
            add("xla", "xla", LABELS["xla"],
                getattr(torch_xla, "__version__", ""))
    except Exception:
        pass

    # PyTorch MTIA。
    try:
        if hasattr(torch, "mtia") and torch.mtia.is_available():
            add("mtia", "meta", LABELS["mtia"], "")
    except Exception:
        pass

    add("cpu", "cpu", "CPU", platform.machine())
    return devices


def select_device(preferred=None):
    """按 preferred 或自动优先级返回设备字符串。"""
    wanted = str(preferred or "").strip().lower()
    devices = detect_devices()
    available = [d["type"] for d in devices]
    if wanted and wanted not in ("auto", "gpu"):
        base = wanted.split(":", 1)[0]
        if base == "cpu" or base in available:
            return wanted
        raise RuntimeError(
            f"指定的设备 {preferred} 不可用；当前可用：{', '.join(available)}")
    if wanted == "gpu":
        for dev_type in ("cuda", "xpu", "mps", "npu", "hpu", "xla", "mtia"):
            if dev_type in available:
                return dev_type
        return "cpu"
    for dev_type in ORDER:
        if dev_type in available:
            return dev_type
    return "cpu"


def device_type(device):
    return str(device or "cpu").split(":", 1)[0].strip().lower()


def device_name(device):
    """返回可读的设备名；取不到时退回类型名。"""
    dev_type = device_type(device)
    for item in detect_devices():
        if item["type"] == dev_type:
            return item["name"]
    return LABELS.get(dev_type, dev_type)


def describe(device):
    dev_type = device_type(device)
    name = device_name(device)
    if name and name != LABELS.get(dev_type):
        return f"{dev_type} — {name}"
    return f"{dev_type}"


def supports_amp(device):
    """目前只对 CUDA / XPU 启用 bf16 autocast。

    MPS、NPU、HPU、XLA、MTIA 的 autocast 行为随后端版本差异较大，
    为了不把模型训练成不可复现的结果，这些后端统一走 fp32。
    """
    return device_type(device) in ("cuda", "xpu")


def autocast(device, enabled=True):
    """返回可 with 的 autocast 上下文；不适用的后端返回 nullcontext。"""
    if not enabled:
        return nullcontext()
    dev_type = device_type(device)
    if dev_type not in ("cuda", "xpu"):
        return nullcontext()
    try:
        return _torch().autocast(device_type=dev_type, dtype=_torch().bfloat16)
    except Exception:
        return nullcontext()


def empty_cache(device):
    """释放后端缓存；不支持的后端安静跳过。"""
    dev_type = device_type(device)
    try:
        torch = _torch()
        if dev_type == "cuda" and torch.cuda.is_available():
            torch.cuda.empty_cache()
        elif dev_type == "xpu" and hasattr(torch, "xpu"):
            torch.xpu.empty_cache()
        elif dev_type == "mps" and hasattr(torch, "mps"):
            torch.mps.empty_cache()
    except Exception:
        pass


def get_rng_state():
    """保存支持的设备随机状态；不支持的后端返回空字典。"""
    state = {}
    try:
        torch = _torch()
        if torch.cuda.is_available():
            state["cuda"] = torch.cuda.get_rng_state_all()
        if hasattr(torch, "xpu") and torch.xpu.is_available():
            state["xpu"] = torch.xpu.get_rng_state()
    except Exception:
        pass
    return state


def set_rng_state(state):
    """恢复 get_rng_state 保存的状态。"""
    if not state:
        return
    try:
        torch = _torch()
        if "cuda" in state and torch.cuda.is_available():
            torch.cuda.set_rng_state_all(state["cuda"])
        if "xpu" in state and hasattr(torch, "xpu") and torch.xpu.is_available():
            torch.xpu.set_rng_state(state["xpu"])
    except Exception:
        pass
