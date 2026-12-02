"""The model server that reads scanned pages on this machine.

Marker's vision model, Surya 2.5, is served here by llama.cpp's
``llama-server`` on the local GPU. Surya can start that server itself, but
its launcher relies on a Unix-only call and fails on Windows. So the
pipeline starts the server, waits until it answers, and hands Marker its
address through ``SURYA_INFERENCE_URL``.

Setting ``M2E_OCR_URL`` (or ``SURYA_INFERENCE_URL``) to a server that is
already running skips all of this, whatever kind of server it is.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MODEL_NAME = "datalab-to/surya-ocr-2.5"  # the name Marker asks the server for
GGUF_REPO = "datalab-to/surya-ocr-2.5-gguf"
MODEL_FILE = "surya-2.5.gguf"
MMPROJ_FILE = "surya-2.5-mmproj.gguf"
DEFAULT_PARALLEL = 8  # about 3 GB of GPU memory; the GPU is the limit beyond this
CTX_PER_SLOT = 12288  # tokens: Surya's budget for one full page
DEFAULT_PORT = 8089
STARTUP_SECONDS = 300


class OcrServerError(RuntimeError):
    pass


@dataclass
class Server:
    url: str  # OpenAI-style base, ending in /v1
    backend: str  # llamacpp | vllm: which client settings Surya should use
    parallel: int
    pid: int | None = None
    started_here: bool = False

    def env(self) -> dict[str, str]:
        """What Marker's environment needs in order to use this server."""
        return {
            "SURYA_INFERENCE_URL": self.url,
            "SURYA_INFERENCE_BACKEND": self.backend,
            "SURYA_INFERENCE_PARALLEL": str(self.parallel),
        }

    def describe(self) -> str:
        return f"{self.backend} at {self.url}"


def _get(url: str, timeout: float = 3.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, resp.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError, ValueError):
        return 0, ""


def is_ready(url: str) -> bool:
    """The server answers and serves the model Marker will ask for."""
    root = url[:-3] if url.endswith("/v1") else url
    status, _ = _get(f"{root.rstrip('/')}/health")
    if status != 200:
        return False
    status, body = _get(f"{url.rstrip('/')}/models")
    return status == 200 and MODEL_NAME in body


def tools_dir() -> Path:
    return Path(os.environ.get("M2E_TOOLS", "tools"))


def find_binary() -> Path | None:
    """llama-server: named by the environment, in ``tools/``, or on the PATH."""
    for var in ("M2E_LLAMA_SERVER", "LLAMA_CPP_BINARY"):
        value = os.environ.get(var)
        if value and Path(value).is_file():
            return Path(value)
    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    found = sorted(tools_dir().glob(f"llama.cpp/*/{name}"), reverse=True)
    if found:
        return found[0]
    on_path = shutil.which("llama-server")
    return Path(on_path) if on_path else None


def _hub_cache() -> Path:
    if os.environ.get("HUGGINGFACE_HUB_CACHE"):
        return Path(os.environ["HUGGINGFACE_HUB_CACHE"])
    home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    return home / "hub"


def _download(url: str, dest: Path, log) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    log(f"downloading {dest.name} ...")
    with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
        shutil.copyfileobj(resp, out, length=1 << 20)
    part.replace(dest)


def find_weights(log=print) -> tuple[Path, Path]:
    """The model and its image projector, downloading them once if need be."""
    snapshots = _hub_cache() / f"models--{GGUF_REPO.replace('/', '--')}" / "snapshots"
    if snapshots.is_dir():
        for snap in sorted(snapshots.iterdir(), reverse=True):
            model, mmproj = snap / MODEL_FILE, snap / MMPROJ_FILE
            if model.exists() and mmproj.exists():
                return model, mmproj
    local = tools_dir() / "models" / "surya-2.5"
    model, mmproj = local / MODEL_FILE, local / MMPROJ_FILE
    for path in (model, mmproj):
        if not path.exists():
            _download(f"https://huggingface.co/{GGUF_REPO}/resolve/main/{path.name}", path, log)
    return model, mmproj


def _state_file(work: Path) -> Path:
    return Path(work) / "ocr-server.json"


def _read_state(work: Path) -> dict:
    try:
        return json.loads(_state_file(work).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ensure_server(work: Path, log=print, parallel: int | None = None) -> Server:
    """A ready model server: one already running, or a new llama-server."""
    parallel = parallel or int(os.environ.get("M2E_OCR_PARALLEL", DEFAULT_PARALLEL))
    pinned = os.environ.get("M2E_OCR_URL") or os.environ.get("SURYA_INFERENCE_URL")
    if pinned:
        if not is_ready(pinned):
            raise OcrServerError(f"no model server serving {MODEL_NAME} answers at {pinned}")
        backend = os.environ.get("SURYA_INFERENCE_BACKEND", "llamacpp")
        return Server(pinned, backend, parallel)

    state = _read_state(work)
    if state.get("url") and is_ready(state["url"]):
        return Server(
            state["url"], "llamacpp", int(state.get("parallel", parallel)), state.get("pid")
        )

    binary = find_binary()
    if binary is None:
        raise OcrServerError(
            "llama-server was not found. Unpack a CUDA build of llama.cpp under "
            f"{tools_dir() / 'llama.cpp'}, or set M2E_LLAMA_SERVER to the binary, or set "
            "M2E_OCR_URL to a running server. See the README."
        )
    model, mmproj = find_weights(log)
    port = int(os.environ.get("M2E_OCR_PORT", DEFAULT_PORT))
    url = f"http://127.0.0.1:{port}/v1"
    cmd = [
        str(binary),
        "-m", str(model),
        "--mmproj", str(mmproj),
        "-ngl", "99",
        "--host", "127.0.0.1",
        "--port", str(port),
        "--parallel", str(parallel),
        "--ctx-size", str(max(16384, parallel * CTX_PER_SLOT)),
        "--alias", MODEL_NAME,
        "--jinja",
        "--special",
    ]  # fmt: skip
    Path(work).mkdir(parents=True, exist_ok=True)
    log_path = Path(work) / "ocr-server.log"
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    with open(log_path, "ab") as log_fp:
        proc = subprocess.Popen(cmd, stdout=log_fp, stderr=subprocess.STDOUT, creationflags=flags)
    log(f"starting the OCR model server ({binary.parent.name}, {parallel} slots) ...")
    deadline = time.time() + STARTUP_SECONDS
    while time.time() < deadline:
        if proc.poll() is not None:
            raise OcrServerError(
                f"llama-server exited at once (code {proc.returncode}); see {log_path}"
            )
        if is_ready(url):
            _state_file(work).write_text(
                json.dumps({"url": url, "pid": proc.pid, "parallel": parallel}), encoding="utf-8"
            )
            return Server(url, "llamacpp", parallel, proc.pid, started_here=True)
        time.sleep(1.0)
    proc.kill()
    raise OcrServerError(f"llama-server did not answer within {STARTUP_SECONDS} s; see {log_path}")


def stop_server(work: Path, log=print) -> bool:
    """Stop the server this pipeline started. True if there was one."""
    state = _read_state(work)
    pid = state.get("pid")
    _state_file(work).unlink(missing_ok=True)
    if not pid:
        return False
    if sys.platform == "win32":
        done = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False
        )
        stopped = done.returncode == 0
    else:
        try:
            os.kill(int(pid), 15)
            stopped = True
        except OSError:
            stopped = False
    if stopped:
        log("OCR model server stopped")
    return stopped


class OcrSession:
    """Starts the server on first use and stops it at the end, if it started it.

    A batch shares one session across its books, so the model loads once.
    """

    def __init__(self, work: Path, log=print):
        self.work = Path(work)
        self.log = log
        self.server: Server | None = None

    def get(self) -> Server:
        if self.server is None:
            self.server = ensure_server(self.work, self.log)
        return self.server

    def close(self) -> None:
        if self.server is not None and self.server.started_here:
            stop_server(self.work, self.log)
        self.server = None

    def __enter__(self) -> OcrSession:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
