"""Marker's vision mode on a Modal GPU, for scanned books.

Deploy once::

    uv run --extra modal modal deploy src/m2e/modal_app.py

then ``m2e convert book.pdf --ocr modal`` sends each chunk of a scanned PDF
here and gets Marker's JSON back. Nothing is kept on Modal between calls
except the model weights, in a Volume.

How it works. Marker's vision model is served by vLLM, which Marker's own
launcher starts inside Docker. A Modal GPU container cannot run Docker, so
the container starts ``vllm serve`` itself, with the arguments that launcher
would have used, and points Marker at it through ``SURYA_INFERENCE_URL``.
Marker then runs with the same command line as on the local machine.

This file is imported inside the container, where the ``m2e`` package does
not exist, so it imports nothing from it. ``tests/test_units.py`` checks
that the versions pinned here match the local ones.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

import modal

APP_NAME = "m2e-marker"
MARKER_VERSION = "2.2.1"  # must equal m2e.marker_run.MARKER_VERSION
VLLM_VERSION = "0.25.1"  # the server version Surya pins (vllm/vllm-openai:v0.25.1)
MODEL = "datalab-to/surya-ocr-2.5"
GPU = "L40S"
PORT = 8000
MARKER_BIN = "/opt/marker/bin/marker_single"

# vLLM leaves most of its dependencies unpinned, and a later transformers
# rejects the image-size arguments Surya's launcher passes. Resolving as of
# the day after this vLLM came out gives what its Docker image was built with.
VLLM_RESOLVED_AS_OF = "2026-07-15T00:00:00Z"

# vLLM and Marker need different builds of OpenCV, so Marker gets its own
# virtualenv beside the image's Python.
image = (
    modal.Image.from_registry("nvidia/cuda:12.9.0-devel-ubuntu22.04", add_python="3.12")
    .entrypoint([])
    .uv_pip_install(f"vllm=={VLLM_VERSION}", extra_options=f"--exclude-newer {VLLM_RESOLVED_AS_OF}")
    .run_commands(
        "python -m venv /opt/marker",
        f"/opt/marker/bin/pip install --no-cache-dir marker-pdf=={MARKER_VERSION}",
    )
    .env({"HF_XET_HIGH_PERFORMANCE": "1", "PYTHONUTF8": "1"})
)

app = modal.App(APP_NAME)
hf_cache = modal.Volume.from_name("m2e-hf-cache", create_if_missing=True)
model_cache = modal.Volume.from_name("m2e-datalab-cache", create_if_missing=True)


def _healthy() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=3) as resp:
            return resp.status == 200
    except OSError:
        return False


@app.cls(
    image=image,
    gpu=GPU,
    volumes={"/root/.cache/huggingface": hf_cache, "/root/.cache/datalab": model_cache},
    scaledown_window=300,
    timeout=3600,
    retries=modal.Retries(max_retries=3, backoff_coefficient=1.0, initial_delay=5.0),
    max_containers=1,
)
@modal.concurrent(max_inputs=4)
class MarkerOCR:
    """One container: a vLLM server and Marker beside it."""

    @modal.enter()
    def start(self) -> None:
        # the arguments Surya's own launcher passes, sized for a 48 GB card
        cmd = [
            "vllm", "serve", MODEL,
            "--host", "127.0.0.1",
            "--port", str(PORT),
            "--no-enforce-eager",
            "--max-num-seqs", "64",
            "--dtype", "bfloat16",
            "--max-model-len", "24576",
            "--max-num-batched-tokens", "16384",
            "--gpu-memory-utilization", "0.85",
            "--enable-prefix-caching",
            "--mm-processor-kwargs", json.dumps({"min_pixels": 3136, "max_pixels": 6291456}),
            "--served-model-name", MODEL,
        ]  # fmt: skip
        self.server = subprocess.Popen(cmd)
        deadline = time.time() + 1200
        while not _healthy():
            if self.server.poll() is not None:
                raise RuntimeError(f"vllm serve exited with code {self.server.returncode}")
            if time.time() > deadline:
                raise RuntimeError("vllm serve did not become healthy in 20 minutes")
            time.sleep(2)
        hf_cache.commit()

    @modal.method()
    def convert(self, pdf: bytes, flags: list[str]) -> dict:
        """Run Marker's vision mode over a PDF. Returns its JSON as text."""
        started = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "book.pdf"
            src.write_bytes(pdf)
            out = Path(tmp) / "out"
            env = dict(
                os.environ,
                SURYA_INFERENCE_URL=f"http://127.0.0.1:{PORT}/v1",
                SURYA_INFERENCE_BACKEND="vllm",
                VLLM_GPU_TYPE="l40s",  # sizes the client's request fan-out
                # four calls at a time, each sending this many pages at once,
                # stays under the server's 64 sequences
                SURYA_INFERENCE_PARALLEL="12",
                TORCH_DEVICE="cpu",  # the GPU belongs to the vision model
                PYTHONIOENCODING="utf-8",
            )
            cmd = [MARKER_BIN, str(src), "--mode", "vllm", *flags]
            cmd += ["--output_dir", str(out), "--disable_tqdm"]
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, errors="replace")
            result = out / "book" / "book.json"
            if proc.returncode != 0 or not result.exists():
                tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-25:])
                raise RuntimeError(f"Marker failed (exit {proc.returncode}):\n{tail}")
            tree = result.read_text(encoding="utf-8")
            # what Marker complained about, if anything: a page it gave up on
            noise = [
                line
                for line in (proc.stderr or "").splitlines()
                if "WARNING" in line or "ERROR" in line or "failed" in line.lower()
            ]
        model_cache.commit()
        return {"json": tree, "seconds": round(time.time() - started, 1), "log": noise[-40:]}

    @modal.exit()
    def stop(self) -> None:
        self.server.terminate()
