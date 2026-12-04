"""Detect this PC's hardware and recommend a local model + settings for it.

Detection is best-effort and never raises: anything unknown stays 0 / "".
The recommendation is a pure function of ``Hardware`` so it is unit-tested.

GPU memory sources:
- NVIDIA: ``nvidia-smi`` (exact dedicated VRAM).
- Windows, any vendor: the display-adapter registry key
  (``HardwareInformation.qwMemorySize``; 64-bit, unlike WMI's AdapterRAM).
- Apple Silicon: unified memory; Metal lets the GPU use roughly 2/3 of RAM.
Ollama runs on NVIDIA (CUDA), recent AMD Radeon (ROCm) and Apple Silicon (Metal);
other GPUs (e.g. Intel integrated) mean CPU inference.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

GB = 1024 ** 3

# Ollama library download sizes (ollama.com/library/qwen3-vl).
MODELS = {
    "qwen3-vl:2b": {"size_gb": 1.9, "label": "Qwen3-VL 2B (smallest, fastest)"},
    "qwen3-vl:4b": {"size_gb": 3.3, "label": "Qwen3-VL 4B (default)"},
    "qwen3-vl:8b": {"size_gb": 6.2, "label": "Qwen3-VL 8B (best quality here)"},
}


@dataclass
class Gpu:
    name: str
    vram_gb: float = 0.0  # dedicated memory; 0 = unknown / shared
    vendor: str = ""  # nvidia | amd | intel | apple | other
    integrated: bool = False

    @property
    def ollama_accelerated(self) -> bool:
        """Can Ollama run models on this GPU?"""
        if self.vendor == "apple":
            return True
        if self.integrated:
            return False
        return self.vendor in ("nvidia", "amd") and self.vram_gb >= 2


@dataclass
class Hardware:
    os: str = ""
    os_version: str = ""
    arch: str = ""
    cpu: str = ""
    cpu_cores: int = 0
    ram_gb: float = 0.0
    gpus: list[Gpu] = field(default_factory=list)
    disk_free_gb: float = 0.0  # where Ollama stores models
    apple_silicon: bool = False

    @property
    def best_gpu(self) -> Gpu | None:
        usable = [g for g in self.gpus if g.ollama_accelerated]
        return max(usable, key=lambda g: g.vram_gb, default=None)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        best = self.best_gpu
        d["best_gpu"] = asdict(best) if best else None
        return d


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #


def _run(cmd: list[str], timeout: float = 8.0) -> str:
    kw: dict[str, Any] = {}
    if sys.platform == "win32":
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def vendor_of(name: str) -> str:
    n = name.lower()
    if "nvidia" in n or "geforce" in n or "quadro" in n or "rtx" in n:
        return "nvidia"
    if "amd" in n or "radeon" in n:
        return "amd"
    if "intel" in n:
        return "intel"
    if "apple" in n:
        return "apple"
    return "other"


def looks_integrated(name: str, vram_gb: float) -> bool:
    n = name.lower()
    if "intel" in n and "arc" not in n:
        return True
    # AMD APUs report as "AMD Radeon(TM) Graphics" / "Radeon Vega" with small shared memory
    if vendor_of(name) == "amd" and ("(tm) graphics" in n or "vega" in n) and vram_gb < 2.5:
        return True
    return vram_gb < 1.0


def parse_nvidia_smi(out: str) -> list[Gpu]:
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2:
            try:
                gpus.append(Gpu(parts[0], round(float(parts[1]) / 1024, 1), "nvidia", False))
            except ValueError:
                continue
    return gpus


def _nvidia() -> list[Gpu]:
    exe = shutil.which("nvidia-smi") or (r"C:\Windows\System32\nvidia-smi.exe" if sys.platform == "win32" else "")
    if not exe or not os.path.exists(exe):
        return []
    return parse_nvidia_smi(_run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]))


def _windows_registry_gpus() -> list[Gpu]:
    import winreg  # type: ignore[import-not-found]

    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    gpus: list[Gpu] = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return gpus
    for i in range(64):
        try:
            sub = winreg.EnumKey(root, i)
        except OSError:
            break
        if not sub.isdigit():
            continue
        try:
            k = winreg.OpenKey(root, sub)
            name = str(winreg.QueryValueEx(k, "DriverDesc")[0])
        except OSError:
            continue
        mem = 0
        for value in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
            try:
                v = winreg.QueryValueEx(k, value)[0]
                mem = int.from_bytes(v, "little") if isinstance(v, (bytes, bytearray)) else int(v)
                if mem:
                    break
            except (OSError, ValueError, TypeError):
                continue
        if "basic display" in name.lower() or "remote" in name.lower():
            continue
        vram = round(mem / GB, 1)
        gpus.append(Gpu(name, vram, vendor_of(name), looks_integrated(name, vram)))
    return gpus


def _windows_ram_gb() -> float:
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))  # type: ignore[attr-defined]
    return round(st.ullTotalPhys / GB, 1)


def _windows_cpu() -> str:
    try:
        import winreg  # type: ignore[import-not-found]

        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
        return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except OSError:
        return platform.processor()


def _sysctl(key: str) -> str:
    return _run(["sysctl", "-n", key]).strip()


def ollama_models_dir() -> Path:
    env = os.environ.get("OLLAMA_MODELS")
    return Path(env) if env else Path.home() / ".ollama" / "models"


def _disk_free_gb() -> float:
    p = ollama_models_dir()
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return round(shutil.disk_usage(p).free / GB, 1)
    except OSError:
        return 0.0


def detect() -> Hardware:
    hw = Hardware(os=sys.platform, arch=platform.machine(), cpu_cores=os.cpu_count() or 0)
    try:
        if sys.platform == "win32":
            hw.os = "windows"
            hw.os_version = f"Windows {platform.release()} ({platform.version()})"
            hw.ram_gb = _windows_ram_gb()
            hw.cpu = _windows_cpu()
            nv = _nvidia()
            reg = _windows_registry_gpus()
            # nvidia-smi is exact for NVIDIA; keep registry entries for the other adapters
            hw.gpus = nv + [g for g in reg if not (g.vendor == "nvidia" and nv)]
        elif sys.platform == "darwin":
            hw.os = "macos"
            hw.os_version = f"macOS {platform.mac_ver()[0]}"
            hw.ram_gb = round(int(_sysctl("hw.memsize") or 0) / GB, 1)
            hw.cpu = _sysctl("machdep.cpu.brand_string") or platform.processor()
            hw.apple_silicon = platform.machine() == "arm64"
            if hw.apple_silicon:
                hw.gpus = [Gpu(f"{hw.cpu} GPU", round(hw.ram_gb * 2 / 3, 1), "apple", False)]
        else:
            hw.os = sys.platform
            hw.os_version = platform.platform()
            try:
                for line in Path("/proc/meminfo").read_text().splitlines():
                    if line.startswith("MemTotal:"):
                        hw.ram_gb = round(int(line.split()[1]) * 1024 / GB, 1)
            except OSError:
                pass
            hw.cpu = platform.processor()
            hw.gpus = _nvidia()
    except Exception:  # detection must never break setup
        pass
    hw.disk_free_gb = _disk_free_gb()
    return hw


# --------------------------------------------------------------------------- #
# Recommendation (pure)
# --------------------------------------------------------------------------- #


@dataclass
class Recommendation:
    model: str
    mode: str  # gpu | cpu
    num_ctx: int
    screenshot_max_side: int
    history_turns: int
    request_timeout_s: float
    summary: str
    expected_speed: str
    alternatives: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    download_gb: float = 0.0

    def config_patch(self) -> dict[str, Any]:
        return {"brain": {
            "provider": "ollama", "model": self.model, "num_ctx": self.num_ctx,
            "screenshot_max_side": self.screenshot_max_side, "history_turns": self.history_turns,
            "request_timeout_s": self.request_timeout_s,
        }}

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["config_patch"] = self.config_patch()
        d["model_label"] = MODELS.get(self.model, {}).get("label", self.model)
        return d


def _history_for(ctx: int) -> int:
    return 4 if ctx >= 16384 else 2 if ctx >= 8192 else 1


def recommend(hw: Hardware) -> Recommendation:
    gpu = hw.best_gpu
    budget = gpu.vram_gb if gpu else 0.0
    warnings: list[str] = []

    if gpu and budget >= 3.0:
        if budget >= 10:
            model, ctx, side = "qwen3-vl:8b", 16384, 1280
        elif budget >= 7.5:
            model, ctx, side = "qwen3-vl:8b", 8192, 1280
        elif budget >= 5:
            model, ctx, side = "qwen3-vl:4b", 16384, 1280
        elif budget >= 3.5:
            model, ctx, side = "qwen3-vl:4b", 8192, 1024
        else:
            model, ctx, side = "qwen3-vl:2b", 8192, 1024
        mode, timeout = "gpu", 300.0
        where = "unified memory" if gpu.vendor == "apple" else f"{gpu.vram_gb:g} GB VRAM"
        summary = f"GPU: {gpu.name} ({where})."
        speed = "about 2-8 seconds per step"
        if gpu.vendor == "amd":
            warnings.append("AMD GPUs need a Radeon card supported by Ollama (ROCm). If steps are slow, "
                            "Ollama is running on the CPU: pick the next smaller model.")
    else:
        mode, timeout = "cpu", 900.0
        if hw.ram_gb >= 16:
            model, ctx, side = "qwen3-vl:4b", 8192, 1024
        elif hw.ram_gb >= 8:
            model, ctx, side = "qwen3-vl:2b", 8192, 1024
        else:
            model, ctx, side = "qwen3-vl:2b", 4096, 960
            warnings.append(f"Only {hw.ram_gb:g} GB of RAM: local vision models may not run well on this PC.")
        names = ", ".join(g.name for g in hw.gpus) or "none found"
        summary = f"No GPU that Ollama can use (graphics: {names}); the model will run on the CPU."
        speed = "about 20-90 seconds per step on the CPU"
        warnings.append("CPU-only: tasks work but are slow. Simple, explicit tasks work best.")

    order = list(MODELS)
    idx = order.index(model)
    alternatives = [m for m in order if m != model and abs(order.index(m) - idx) == 1]
    size = MODELS[model]["size_gb"]
    if hw.disk_free_gb and hw.disk_free_gb < size + 2:
        warnings.append(f"Only {hw.disk_free_gb:g} GB free where Ollama stores models; {model} needs about {size:g} GB.")
    if hw.os == "windows" and hw.ram_gb and hw.ram_gb < 8:
        warnings.append("Windows with less than 8 GB RAM will swap heavily while the model runs.")
    return Recommendation(model, mode, ctx, side, _history_for(ctx), timeout, summary, speed,
                          alternatives, warnings, size)
