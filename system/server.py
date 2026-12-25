"""Capsule server.

Serves the browser interface, runs one Python (Jupyter) kernel for the code cells,
and reports this machine's specification and live usage. Everything the kernel
downloads or caches is redirected into the Capsule folder.
"""
import argparse
import hmac
import json
import os
import platform
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import date
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
SYSTEM = ROOT / "system"
STATIC = SYSTEM / "static"
RUNTIME = ROOT / "runtime"
WORKSPACE = ROOT / "workspace"
CACHE = RUNTIME / "cache"
HOME = RUNTIME / "home"

# Where libraries would normally write outside the folder, and where they write instead.
ISOLATION = {
    "XDG_CACHE_HOME": CACHE / "xdg",
    "XDG_CONFIG_HOME": RUNTIME / "config",
    "XDG_DATA_HOME": RUNTIME / "share",
    "XDG_STATE_HOME": RUNTIME / "state",
    "PIP_CACHE_DIR": CACHE / "pip",
    "UV_CACHE_DIR": CACHE / "uv",
    "HF_HOME": CACHE / "huggingface",
    "TORCH_HOME": CACHE / "torch",
    "MPLCONFIGDIR": CACHE / "matplotlib",
    "KERAS_HOME": CACHE / "keras",
    "TFHUB_CACHE_DIR": CACHE / "tfhub",
    "NLTK_DATA": CACHE / "nltk_data",
    "SCIKIT_LEARN_DATA": CACHE / "scikit_learn_data",
    "NUMBA_CACHE_DIR": CACHE / "numba",
    "CUDA_CACHE_PATH": CACHE / "cuda",
    "TRITON_CACHE_DIR": CACHE / "triton",
    "TORCHINDUCTOR_CACHE_DIR": CACHE / "torchinductor",
    "WANDB_DIR": RUNTIME / "wandb",
    "WANDB_CACHE_DIR": CACHE / "wandb",
    "WANDB_CONFIG_DIR": RUNTIME / "config" / "wandb",
    "KAGGLE_CONFIG_DIR": RUNTIME / "config" / "kaggle",
    "IPYTHONDIR": RUNTIME / "ipython",
    "JUPYTER_CONFIG_DIR": RUNTIME / "jupyter" / "config",
    "JUPYTER_DATA_DIR": RUNTIME / "jupyter" / "data",
    "JUPYTER_RUNTIME_DIR": RUNTIME / "jupyter" / "runtime",
    "PYTHONUSERBASE": RUNTIME / "userbase",
    "TMPDIR": RUNTIME / "tmp",
}
if os.name == "nt":
    ISOLATION["TEMP"] = RUNTIME / "tmp"
    ISOLATION["TMP"] = RUNTIME / "tmp"

for _key, _path in ISOLATION.items():
    _path.mkdir(parents=True, exist_ok=True)
    os.environ[_key] = str(_path)
os.environ["PYTHONNOUSERSITE"] = "1"
os.environ["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"

from jupyter_client import KernelManager  # noqa: E402  (after the environment is set)
import psutil  # noqa: E402

TOKEN = secrets.token_urlsafe(24)
WINDOWS_NO_CONSOLE = 0x08000000 if os.name == "nt" else 0


def run_cmd(cmd, timeout=8):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=WINDOWS_NO_CONSOLE)
        return out.stdout.strip()
    except Exception:
        return ""


def gb(n):
    return f"{n / 1024 ** 3:.1f} GB"


# ---------------------------------------------------------------------------
# Kernel environment: all caches, temp files and "home" inside the folder,
# every CPU thread available to numeric libraries.
# ---------------------------------------------------------------------------
def kernel_env():
    env = dict(os.environ)
    HOME.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(HOME)
    if os.name == "nt":
        env["USERPROFILE"] = str(HOME)
        env["APPDATA"] = str(HOME / "AppData" / "Roaming")
        env["LOCALAPPDATA"] = str(HOME / "AppData" / "Local")
        Path(env["APPDATA"]).mkdir(parents=True, exist_ok=True)
        Path(env["LOCALAPPDATA"]).mkdir(parents=True, exist_ok=True)
    threads = str(os.cpu_count() or 1)
    for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                "NUMEXPR_NUM_THREADS", "NUMEXPR_MAX_THREADS", "VECLIB_MAXIMUM_THREADS"):
        env.setdefault(key, threads)
    env.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
    env.setdefault("TOKENIZERS_PARALLELISM", "true")
    env.setdefault("MPLBACKEND", "module://matplotlib_inline.backend_inline")
    bindir = Path(sys.executable).parent
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    env["VIRTUAL_ENV"] = sys.prefix
    env["CAPSULE_ROOT"] = str(ROOT)
    env["CAPSULE_WORKSPACE"] = str(WORKSPACE)
    env["PYTHONUNBUFFERED"] = "1"
    return env


# ---------------------------------------------------------------------------
# Kernel: one Jupyter kernel; outputs are pushed to the browser over SSE.
# ---------------------------------------------------------------------------
class Kernel:
    def __init__(self):
        self.km = None
        self.kc = None
        self.status = "starting"
        self.subscribers = set()
        self.msg_cell = {}
        self.lock = threading.Lock()

    def broadcast(self, event):
        for q in list(self.subscribers):
            q.put(event)

    def set_status(self, state):
        self.status = state
        self.broadcast({"type": "status", "state": state})

    def start(self):
        self.set_status("starting")
        try:
            self.km = KernelManager(kernel_name="python3")
            # The kernel only listens on 127.0.0.1; hide its "TCP without encryption" warning.
            self.km.start_kernel(env=kernel_env(), cwd=str(WORKSPACE),
                                 extra_arguments=["--IPKernelApp.log_level=ERROR"])
            self._connect()
        except Exception as exc:  # report instead of crashing the server
            print(f"[capsule] Kernel failed to start: {exc}", flush=True)
            self.set_status("dead")

    def _connect(self):
        kc = self.km.client()
        kc.start_channels()
        kc.wait_for_ready(timeout=120)
        self.kc = kc
        threading.Thread(target=self._iopub_loop, args=(kc,), daemon=True).start()
        threading.Thread(target=self._shell_loop, args=(kc,), daemon=True).start()
        self.set_status("idle")

    def pid(self):
        try:
            prov = getattr(self.km, "provisioner", None)
            proc = getattr(prov, "process", None)
            if proc is not None:
                return proc.pid
            return self.km.kernel.pid
        except Exception:
            return None

    def _finish(self, parent, status="ok"):
        cell = self.msg_cell.pop(parent, None)
        if cell:
            self.broadcast({"type": "done", "cell": cell, "status": status})

    def _iopub_loop(self, kc):
        while self.kc is kc:
            try:
                msg = kc.get_iopub_msg(timeout=0.5)
            except queue.Empty:
                continue
            except Exception:
                if self.kc is not kc:
                    break
                time.sleep(0.2)
                continue
            mtype = msg["header"]["msg_type"]
            content = msg.get("content", {})
            parent = msg.get("parent_header", {}).get("msg_id")
            cell = self.msg_cell.get(parent)
            if mtype == "status":
                state = content.get("execution_state")
                if state in ("busy", "idle"):
                    self.set_status(state)
                if state == "idle" and parent in self.msg_cell:
                    self._finish(parent)
                continue
            if not cell:
                continue
            if mtype == "execute_input":
                self.broadcast({"type": "count", "cell": cell, "count": content.get("execution_count")})
            elif mtype == "stream":
                self.broadcast({"type": "output", "cell": cell, "output": {
                    "output_type": "stream", "name": content.get("name", "stdout"), "text": content.get("text", "")}})
            elif mtype in ("execute_result", "display_data", "update_display_data"):
                out = {"output_type": "execute_result" if mtype == "execute_result" else "display_data",
                       "data": content.get("data", {}), "metadata": content.get("metadata", {})}
                if mtype == "execute_result":
                    out["execution_count"] = content.get("execution_count")
                self.broadcast({"type": "output", "cell": cell, "output": out})
            elif mtype == "error":
                self.broadcast({"type": "output", "cell": cell, "output": {
                    "output_type": "error", "ename": content.get("ename", ""),
                    "evalue": content.get("evalue", ""), "traceback": content.get("traceback", [])}})
            elif mtype == "clear_output":
                self.broadcast({"type": "clear", "cell": cell, "wait": bool(content.get("wait"))})

    def _shell_loop(self, kc):
        while self.kc is kc:
            try:
                msg = kc.get_shell_msg(timeout=0.5)
            except queue.Empty:
                continue
            except Exception:
                if self.kc is not kc:
                    break
                time.sleep(0.2)
                continue
            if msg["header"]["msg_type"] == "execute_reply":
                status = msg.get("content", {}).get("status", "ok")
                parent = msg.get("parent_header", {}).get("msg_id")
                if status == "aborted":
                    self._finish(parent, "aborted")

    def execute(self, code, cell):
        if self.kc is None:
            raise RuntimeError("The Python kernel is not running yet.")
        msg_id = self.kc.execute(code, allow_stdin=False, stop_on_error=True)
        self.msg_cell[msg_id] = cell
        return msg_id

    def interrupt(self):
        if self.km is not None:
            self.km.interrupt_kernel()

    def restart(self):
        with self.lock:
            self.set_status("restarting")
            old = self.kc
            self.kc = None
            if old is not None:
                try:
                    old.stop_channels()
                except Exception:
                    pass
            for parent in list(self.msg_cell):
                self._finish(parent, "aborted")
            try:
                self.km.restart_kernel(now=True, env=kernel_env())
            except TypeError:
                self.km.restart_kernel(now=True)
            self._connect()

    def shutdown(self):
        try:
            if self.kc is not None:
                self.kc.stop_channels()
            if self.km is not None:
                self.km.shutdown_kernel(now=True)
        except Exception:
            pass


KERNEL = Kernel()


# ---------------------------------------------------------------------------
# Machine information
# ---------------------------------------------------------------------------
PROBE = r"""
import json, importlib.metadata as md
info = {"packages": [], "count": 0}
names = ["torch", "torchaudio", "torchvision", "transformers", "datasets", "accelerate", "tensorflow",
         "jax", "numpy", "pandas", "scipy", "scikit-learn", "matplotlib", "librosa", "soundfile", "timm",
         "shap", "jiwer", "opencv-python", "xgboost", "lightgbm"]
dists = {d.metadata["Name"].lower(): d.version for d in md.distributions() if d.metadata["Name"]}
info["count"] = len(dists)
info["packages"] = [f"{n} {dists[n]}" for n in names if n in dists]
try:
    import torch
    info["torch"] = torch.__version__
    info["cuda"] = torch.cuda.is_available()
    info["cuda_version"] = torch.version.cuda
    info["cuda_devices"] = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())] if info["cuda"] else []
    mps = getattr(torch.backends, "mps", None)
    info["mps"] = bool(mps and mps.is_available())
except Exception:
    info["torch"] = None
print(json.dumps(info))
"""


def os_name():
    system = platform.system()
    if system == "Darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if system == "Windows":
        return f"Windows {platform.release()} (build {platform.version()})"
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip('"')
    except Exception:
        pass
    return f"{system} {platform.release()}"


def cpu_name():
    system = platform.system()
    if system == "Darwin":
        return run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor()
    if system == "Windows":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except Exception:
            return platform.processor()
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or platform.machine()


def nvidia_gpus(live=False):
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    fields = "name,memory.total,memory.used,utilization.gpu,temperature.gpu,driver_version"
    out = run_cmd([exe, f"--query-gpu={fields}", "--format=csv,noheader,nounits"], timeout=4)
    gpus = []
    for line in out.splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) < 6:
            continue
        num = lambda v: float(v) if re.match(r"^[\d.]+$", v) else None  # noqa: E731
        gpus.append({"name": p[0], "memory_total_mb": num(p[1]), "memory_used_mb": num(p[2]),
                     "util": num(p[3]), "temp": num(p[4]), "driver": p[5], "backend": "CUDA"})
    return gpus


def apple_gpu_live():
    out = run_cmd(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], timeout=3)
    util = re.search(r'"Device Utilization %"=(\d+)', out)
    mem = re.search(r'"In use system memory"=(\d+)', out)
    return (float(util.group(1)) if util else None, int(mem.group(1)) if mem else None)


def gpu_static():
    gpus = nvidia_gpus()
    if gpus:
        return gpus
    system = platform.system()
    if system == "Darwin":
        try:
            data = json.loads(run_cmd(["system_profiler", "SPDisplaysDataType", "-json"], timeout=15) or "{}")
            for item in data.get("SPDisplaysDataType", []):
                gpus.append({"name": item.get("sppci_model", "GPU"), "cores": item.get("sppci_cores"),
                             "backend": "Metal (PyTorch device: mps)" if platform.machine() == "arm64" else "Metal"})
        except Exception:
            pass
    elif system == "Windows":
        out = run_cmd(["powershell", "-NoProfile", "-Command",
                       "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json"], timeout=15)
        try:
            items = json.loads(out) if out else []
            items = items if isinstance(items, list) else [items]
            for it in items:
                gpus.append({"name": it.get("Name"), "backend": "DirectX"})
        except Exception:
            pass
    else:
        for line in run_cmd(["sh", "-c", "lspci 2>/dev/null | grep -Ei 'vga|3d|display'"]).splitlines():
            gpus.append({"name": line.split(":", 2)[-1].strip(), "backend": ""})
    return gpus


class Machine:
    def __init__(self):
        self.spec = None
        self.lock = threading.Lock()
        self.sizes = {"runtime": None, "workspace": None}
        psutil.cpu_percent(percpu=True)  # prime the counters

    def gather(self):
        mac_perf = None
        if platform.system() == "Darwin":
            p = run_cmd(["sysctl", "-n", "hw.perflevel0.physicalcpu"])
            e = run_cmd(["sysctl", "-n", "hw.perflevel1.physicalcpu"])
            if p.isdigit() and e.isdigit():
                mac_perf = (int(p), int(e))
        probe = {}
        try:
            out = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=120,
                                 env=kernel_env(), creationflags=WINDOWS_NO_CONSOLE).stdout.strip().splitlines()
            probe = json.loads(out[-1]) if out else {}
        except Exception:
            pass
        disk = psutil.disk_usage(str(ROOT))
        spec = {
            "os": os_name(), "arch": platform.machine(), "cpu": cpu_name(),
            "cores": psutil.cpu_count(logical=False) or os.cpu_count(), "threads": psutil.cpu_count(logical=True) or os.cpu_count(),
            "mac_perf": mac_perf, "ram": psutil.virtual_memory().total, "gpus": gpu_static(),
            "disk_free": disk.free, "disk_total": disk.total,
            "python": platform.python_version(), "probe": probe,
        }
        with self.lock:
            self.spec = spec
        return spec

    def device(self, spec):
        pr = spec["probe"]
        if pr.get("cuda") or any(g.get("backend") == "CUDA" for g in spec["gpus"]):
            return "cuda"
        if pr.get("mps") or (platform.system() == "Darwin" and spec["arch"] == "arm64"):
            return "mps"
        return "cpu"

    def rows_and_text(self, spec):
        apple = platform.system() == "Darwin" and spec["arch"] == "arm64"
        cpu = f"{spec['cpu']}, {spec['cores']} cores"
        if spec["mac_perf"]:
            cpu += f" ({spec['mac_perf'][0]} performance + {spec['mac_perf'][1]} efficiency)"
        cpu += f", {spec['threads']} threads"
        ram = gb(spec["ram"]) + (" unified memory (shared with the GPU)" if apple else " RAM")
        gpu_lines = []
        for g in spec["gpus"]:
            s = g.get("name") or "GPU"
            if g.get("cores"):
                s += f", {g['cores']}-core GPU"
            if g.get("memory_total_mb"):
                s += f", {g['memory_total_mb'] / 1024:.1f} GB VRAM"
            if g.get("backend"):
                s += f", {g['backend']}"
            gpu_lines.append(s)
        gpu = "; ".join(gpu_lines) or "none detected"
        pr = spec["probe"]
        if pr.get("torch"):
            torch = f"{pr['torch']} (CUDA available: {'yes' if pr.get('cuda') else 'no'}"
            if pr.get("cuda_version"):
                torch += f", CUDA {pr['cuda_version']}"
            torch += f", MPS available: {'yes' if pr.get('mps') else 'no'})"
        else:
            torch = "not installed yet"
        dev = self.device(spec)
        threads = spec["threads"]
        if dev == "cuda":
            vram = max((g.get("memory_total_mb") or 0) for g in spec["gpus"]) / 1024 if spec["gpus"] else 0
            budget = f"about {vram * 0.85:.0f} GB of GPU memory" if vram else "the GPU memory"
        elif dev == "mps":
            budget = f"about {spec['ram'] / 1024 ** 3 * 0.65:.0f} GB (unified memory shared with the system)"
        else:
            budget = f"about {spec['ram'] / 1024 ** 3 * 0.7:.0f} GB of RAM"
        pkgs = ", ".join(pr.get("packages", [])) or "none besides Capsule itself"
        rows = [["OS", f"{spec['os']} ({spec['arch']})"], ["CPU", cpu], ["Memory", ram], ["GPU", gpu],
                ["Free disk", f"{gb(spec['disk_free'])} of {gb(spec['disk_total'])}"],
                ["Python", f"{spec['python']} (inside Capsule)"], ["PyTorch", torch],
                ["Best device", dev], ["Packages", f"{pr.get('count', 0)} installed"]]
        workers = "0 (safe default in notebooks on macOS/Windows; use more only if the Dataset class is in a .py file)" \
            if platform.system() in ("Darwin", "Windows") else f"up to {max(1, threads - 1)}"
        text = "\n".join([
            f"Machine specification (from Capsule, {date.today().isoformat()})",
            f"- OS: {spec['os']} ({spec['arch']})",
            f"- CPU: {cpu}",
            f"- Memory: {ram}",
            f"- GPU: {gpu}",
            f"- Free disk space: {gb(spec['disk_free'])}",
            f"- Python: {spec['python']} in an isolated environment",
            f"- PyTorch: {torch}",
            f"- Installed packages: {pkgs}",
            "",
            "How to write code for this machine",
            "- Code runs in a Jupyter-style notebook, one cell at a time. The working folder is the notebook's folder.",
            "- Install packages inside a cell with: %pip install <package>. They are installed inside the Capsule folder.",
            f"- Use PyTorch device \"{dev}\" and fall back to \"cpu\" if it is not available.",
            f"- Use up to {threads} CPU threads (e.g. torch.set_num_threads({threads})). DataLoader num_workers: {workers}.",
            f"- Keep model and batch memory within {budget}.",
            "- Save datasets under data/ and results under outputs/, relative to the notebook.",
            "- Hugging Face, PyTorch, pip and temp caches are already redirected into the Capsule folder. Do not change HF_HOME, TORCH_HOME or other cache paths.",
            "- Prefer small, separate cells (setup, data, model, training, evaluation) and print progress.",
            "- Start every cell with a one-line title comment, for example: # Step 2: Load the data. Capsule shows it as the block's heading.",
            "",
            "Save progress so work can resume where it stopped",
            "- Every cell must save its results to disk (under outputs/ or checkpoints/) and, when run again, skip work that is already finished and continue from the saved point.",
            "- Each cell should load what it needs from disk at its start, so the notebook can be resumed from any cell after a restart or crash, without re-running earlier cells.",
            "- Training: save a checkpoint (model, optimizer, scheduler, epoch/step, random-number state, best score) at least every epoch and every few hundred steps, and resume automatically from the latest checkpoint.",
            "- Long loops (downloads, preprocessing, feature extraction, evaluation): process in chunks, save each finished chunk, and keep a small progress file so a restart continues from the last finished item.",
            "- Write files safely: save to a temporary file first, then rename it, so an interrupted save never corrupts earlier results.",
            "- Print what was loaded from disk and what is still left to do, so the user can see where the run will continue.",
        ])
        return rows, text

    def spec_payload(self, refresh=False):
        with self.lock:
            spec = self.spec
        if spec is None or refresh:
            spec = self.gather()
        rows, text = self.rows_and_text(spec)
        return {"rows": rows, "text": text, "device": self.device(spec)}

    def live(self):
        per = psutil.cpu_percent(percpu=True)
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage(str(ROOT))
        gpus = []
        for g in nvidia_gpus(live=True):
            gpus.append({"name": g["name"], "util": g["util"],
                         "mem_used": (g["memory_used_mb"] or 0) * 1024 ** 2, "mem_total": (g["memory_total_mb"] or 0) * 1024 ** 2})
        if not gpus and platform.system() == "Darwin":
            util, mem = apple_gpu_live()
            name = (self.spec or {}).get("gpus", [{}])
            gpus.append({"name": (name[0].get("name") if name else None) or "GPU", "util": util,
                         "mem_used": mem, "mem_total": None})
        kmem = None
        pid = KERNEL.pid()
        if pid:
            try:
                proc = psutil.Process(pid)
                kmem = proc.memory_info().rss + sum(c.memory_info().rss for c in proc.children(recursive=True))
            except Exception:
                kmem = None
        return {"cpu": per, "cpu_total": sum(per) / len(per) if per else 0,
                "mem_used": vm.total - vm.available, "mem_total": vm.total,
                "disk_used": disk.used, "disk_total": disk.total, "gpus": gpus,
                "kernel_mem": kmem, "kernel": KERNEL.status, "sizes": self.sizes}

    def size_loop(self):
        while True:
            for name, path in (("runtime", RUNTIME), ("workspace", WORKSPACE)):
                total = 0
                for dirpath, _dirs, files in os.walk(path):
                    for f in files:
                        try:
                            total += os.lstat(os.path.join(dirpath, f)).st_size
                        except OSError:
                            pass
                self.sizes[name] = total
            time.sleep(30)


MACHINE = Machine()


# ---------------------------------------------------------------------------
# Notebooks (.ipynb in the workspace folder)
# ---------------------------------------------------------------------------
KERNELSPEC = {"kernelspec": {"display_name": "Python 3 (Capsule)", "language": "python", "name": "python3"},
              "language_info": {"name": "python"}}
SKIP_DIRS = {"data", "outputs", "checkpoints", ".ipynb_checkpoints", "__pycache__"}


def list_notebooks():
    found = []
    base_depth = len(WORKSPACE.parts)
    for dirpath, dirs, files in os.walk(WORKSPACE):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS and len(Path(dirpath).parts) - base_depth < 3]
        for f in files:
            if f.endswith(".ipynb") and not f.startswith("."):
                found.append(Path(dirpath, f).relative_to(WORKSPACE).as_posix())
    return sorted(found, key=str.lower)


def nb_path(rel):
    p = (WORKSPACE / rel).resolve()
    if p.suffix != ".ipynb" or WORKSPACE.resolve() not in p.parents:
        raise ValueError("Invalid notebook path")
    return p


def empty_notebook(cells=None):
    cells = cells or [""]
    return {"cells": [{"id": uuid.uuid4().hex[:8], "cell_type": "code", "metadata": {}, "execution_count": None,
                       "source": src, "outputs": []} for src in cells],
            "metadata": dict(KERNELSPEC), "nbformat": 4, "nbformat_minor": 5}


def write_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


WELCOME = [
    "# Welcome to Capsule. Run a cell with Shift+Enter.\n"
    "import os, platform, sys\n"
    "print('Python', sys.version.split()[0], 'on', platform.platform())\n"
    "print('CPU threads:', os.cpu_count())\n"
    "print('Working folder:', os.getcwd())",
    "# Install packages like this. They stay inside the Capsule folder.\n"
    "# %pip install numpy pandas matplotlib\n"
    "# %pip install torch torchaudio",
    "# Pick the fastest device available for PyTorch (after installing torch).\n"
    "try:\n"
    "    import torch\n"
    "    device = 'cuda' if torch.cuda.is_available() else 'mps' if torch.backends.mps.is_available() else 'cpu'\n"
    "    print('PyTorch', torch.__version__, '-> device:', device)\n"
    "except ImportError:\n"
    "    print('PyTorch is not installed yet. Run: %pip install torch')",
]


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
LOCKED = ("<!doctype html><meta charset=utf-8><title>Capsule</title><body style='font:15px system-ui;padding:40px'>"
          "<h2>Capsule is running</h2><p>Open the link printed in the terminal (it contains a private access key).</p>")


class Handler(BaseHTTPRequestHandler):
    server_version = "Capsule"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _authed(self):
        morsel = SimpleCookie(self.headers.get("Cookie") or "").get("capsule_token")
        return morsel is not None and hmac.compare_digest(morsel.value, TOKEN)

    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _static(self, name):
        p = (STATIC / name).resolve()
        if STATIC.resolve() not in p.parents or not p.is_file():
            return self._send(404, "Not found", "text/plain")
        self._send(200, p.read_bytes(), MIME.get(p.suffix, "application/octet-stream"))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, "Forbidden", "text/plain")
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/" and "token" in q and hmac.compare_digest(q["token"][0], TOKEN):
            return self._send(302, "", "text/plain", {
                "Set-Cookie": f"capsule_token={TOKEN}; Path=/; HttpOnly; SameSite=Strict", "Location": "/"})
        if u.path.startswith("/static/"):
            return self._static(u.path[len("/static/"):])
        if not self._authed():
            return self._send(401, LOCKED, "text/html; charset=utf-8")
        try:
            if u.path == "/":
                return self._static("index.html")
            if u.path == "/api/notebooks":
                return self._send(200, {"notebooks": list_notebooks()})
            if u.path == "/api/notebook":
                p = nb_path(q.get("path", [""])[0])
                return self._send(200, p.read_text(encoding="utf-8"))
            if u.path == "/api/system/spec":
                return self._send(200, MACHINE.spec_payload(refresh="refresh" in q))
            if u.path == "/api/system/live":
                return self._send(200, MACHINE.live())
            if u.path == "/api/events":
                return self._events()
            return self._send(404, {"error": "Not found"})
        except ValueError as exc:
            return self._send(400, {"error": str(exc)})
        except FileNotFoundError:
            return self._send(404, {"error": "Notebook not found"})

    def do_POST(self):
        if not self._host_ok() or not self._authed() or self.headers.get("X-Capsule") != "1":
            return self._send(403, {"error": "Forbidden"})
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            body = self._body()
            if u.path == "/api/notebook":
                p = nb_path(q.get("path", [""])[0])
                body.setdefault("metadata", {}).update(KERNELSPEC)
                body["nbformat"], body["nbformat_minor"] = 4, 5
                write_json(p, body)
                return self._send(200, {"ok": True})
            if u.path == "/api/notebook/new":
                name = re.sub(r"[^\w\- .]", "", str(body.get("name", ""))).strip() or "untitled"
                name = name[:-6] if name.lower().endswith(".ipynb") else name
                p, i = WORKSPACE / f"{name}.ipynb", 1
                while p.exists():
                    i += 1
                    p = WORKSPACE / f"{name} {i}.ipynb"
                write_json(p, empty_notebook())
                return self._send(200, {"path": p.relative_to(WORKSPACE).as_posix()})
            if u.path == "/api/execute":
                KERNEL.execute(str(body.get("code", "")), str(body.get("cell", "")))
                return self._send(200, {"ok": True})
            if u.path == "/api/interrupt":
                KERNEL.interrupt()
                return self._send(200, {"ok": True})
            if u.path == "/api/restart":
                threading.Thread(target=KERNEL.restart, daemon=True).start()
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "Not found"})
        except ValueError as exc:
            return self._send(400, {"error": str(exc)})
        except RuntimeError as exc:
            return self._send(409, {"error": str(exc)})

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = queue.Queue()
        KERNEL.subscribers.add(q)
        q.put({"type": "status", "state": KERNEL.status})
        try:
            while True:
                try:
                    event = q.get(timeout=15)
                    self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            KERNEL.subscribers.discard(q)
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def free_port(start):
    for port in range(start, start + 200):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit("[capsule] No free port found.")


def main():
    ap = argparse.ArgumentParser(description="Capsule research notebook")
    ap.add_argument("--port", type=int, default=8790, help="first port to try (default 8790)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    args = ap.parse_args()

    WORKSPACE.mkdir(parents=True, exist_ok=True)
    (WORKSPACE / "data").mkdir(exist_ok=True)
    (WORKSPACE / "outputs").mkdir(exist_ok=True)
    (WORKSPACE / "checkpoints").mkdir(exist_ok=True)
    if not list_notebooks():
        write_json(WORKSPACE / "welcome.ipynb", empty_notebook(WELCOME))

    threading.Thread(target=KERNEL.start, daemon=True).start()
    threading.Thread(target=MACHINE.gather, daemon=True).start()
    threading.Thread(target=MACHINE.size_loop, daemon=True).start()

    port = free_port(args.port)
    server = Server(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/?token={TOKEN}"
    print("\n  Capsule is running.", flush=True)
    print(f"  Open: {url}", flush=True)
    print("  Stop: press Ctrl+C in this terminal.\n", flush=True)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[capsule] Stopping...", flush=True)
    finally:
        KERNEL.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
