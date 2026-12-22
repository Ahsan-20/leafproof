"""The GPU models, run in Docker: layout detection, the second OCR, and the page reader.

Everything runs on this machine. Two containers are involved:

    leafproof-reader   layout boxes (PP-DocLayout_plus-L), the second OCR (PP-OCRv6), and the client of the reader
    leafproof-server   the page reader itself (PaddleOCR-VL-1.6 on vLLM), reachable only on a private Docker network

A long GPU job on a desktop machine can hang or lose the GPU, so every job runs under a watchdog: finished pages
are files on disk, a job without a new page for a while is killed and resumed, and a page the reader always hangs on
is set aside (it gets the Tesseract draft and is sent to review) instead of blocking the book.
"""
import contextlib
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from .workspace import WorkspaceError, book_dir, manifest, root, setting

HERE = Path(__file__).resolve().parent
READER_IMAGE = "leafproof-reader:0.1"
SERVER_IMAGE = ("ccr-2vdh3abv-pub.cnc.bj.baidubce.com/paddlepaddle/paddleocr-genai-vllm-server@sha256:"
                "5713fd30ab76094b7b6a20d95fd8e26fa9dc452bcc90ccb16f1fb056bd2a0f4d")
SERVER_MODEL = "PaddleOCR-VL-1.6-0.9B"
SERVER, NETWORK, PORT = "leafproof-server", "leafproof", 8118
CLIENT_MODELS, SERVER_MODELS = "leafproof-models", "leafproof-server-models"      # Docker volumes: downloaded once

# vLLM links against libcuda.so, but the GPU driver mount brings only libcuda.so.1
SERVER_START = (
    'mkdir -p /tmp/cudalib && ln -sf "$(ldconfig -p | grep -m1 "libcuda.so.1" | sed "s/.*=> //")" '
    "/tmp/cudalib/libcuda.so; export LIBRARY_PATH=/tmp/cudalib; "
    f"exec paddleocr genai_server --model_name {SERVER_MODEL} --host 0.0.0.0 --port {PORT} "
    "--backend vllm --backend_config /app/vllm_config.yaml")


def reader_image() -> str:
    return setting("reader", "image", READER_IMAGE)


def docker(*args) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise WorkspaceError("Docker not found: install Docker Desktop (or Docker Engine) first") from None


def require_images() -> None:
    if docker("info").returncode:
        raise WorkspaceError("Docker is not running")
    missing = [i for i in (reader_image(), SERVER_IMAGE) if docker("image", "inspect", i).returncode]
    if missing:
        raise WorkspaceError("the reader is not installed yet: run `leafproof setup` once")


# ---------------------------------------------------------------- GPU state
def gpu_info() -> list:
    """[(name, total memory in MiB)] from nvidia-smi; [] without an NVIDIA GPU."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, errors="replace")
    except FileNotFoundError:
        return []
    rows = [ln.rsplit(",", 1) for ln in r.stdout.splitlines() if "," in ln] if r.returncode == 0 else []
    return [(name.strip(), int(mem)) for name, mem in rows if mem.strip().isdigit()]


def other_gpu_programs() -> list:
    """Other programs that compute on the GPU: they can starve the reader or make the driver reset."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-compute-apps=process_name", "--format=csv,noheader"],
                           capture_output=True, text=True, errors="replace")
    except FileNotFoundError:
        return []
    return sorted({re.split(r'[\\/]', ln.strip())[-1] for ln in r.stdout.splitlines() if ln.strip()}) if r.returncode == 0 else []


def gpu_resets_since(t0: float) -> int:
    """Windows only: how often the driver reset the GPU since time.time() == t0 (System log, nvlddmkm event 153).
    After a reset the CUDA job inside the container hangs for good, so it is killed at once."""
    if os.name != "nt":
        return 0
    ms = int((time.time() - t0) * 1000) + 1000
    q = f"*[System[Provider[@Name='nvlddmkm'] and EventID=153 and TimeCreated[timediff(@SystemTime) <= {ms}]]]"
    r = subprocess.run(["wevtutil", "qe", "System", f"/q:{q}", "/f:text", "/c:50"], capture_output=True, text=True,
                       errors="replace")
    return r.stdout.count("Event ID: 153") if r.returncode == 0 else 0


# ---------------------------------------------------------------- one watched container run
def watched_run(name: str, cmd: list, count_missing, stall: int) -> tuple:
    """Run a container until it ends, hangs or loses the GPU. -> (ended | stalled | reset, output lines).
    count_missing() is polled: progress = fewer missing files."""
    docker("rm", "-f", name)                                          # left over from an interrupted run
    t_start = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace")
    out = []
    reader = threading.Thread(target=lambda: out.extend(proc.stdout), daemon=True)
    reader.start()
    n, t_last, how = count_missing(), time.time(), "ended"
    try:
        while proc.poll() is None:
            time.sleep(3)
            now = count_missing()
            if now != n:
                n, t_last = now, time.time()
            if gpu_resets_since(t_start):
                how = "reset"
            elif time.time() - t_last > stall:
                how = "stalled"
            if how != "ended":
                break
    finally:                                                          # also on Ctrl+C: never leave the GPU busy
        if proc.poll() is None:
            docker("rm", "-f", name)
            proc.kill()
    reader.join(timeout=10)
    return how, [ln.rstrip() for ln in out]


def last_error(lines: list) -> str:
    err = [ln.strip() for ln in lines if re.search(r"Error|error\(", ln)]
    return err[-1][:200] if err else (lines[-1][:200] if lines else "no output")


def client_cmd(name: str, *args, network=False, env=()) -> list:
    """`docker run` for a script of leafproof/container in the reader image, with the workspace's work folder."""
    return ["docker", "run", "--rm", "--name", name, "--gpus", "all",
            *(["--network", NETWORK] if network else []),
            *[x for e in env for x in ("-e", e)],
            "-v", f"{HERE / 'container'}:/app:ro", "-v", f"{root() / 'work'}:/work",
            "-v", f"{CLIENT_MODELS}:/root/.paddlex", reader_image(), "python", *args]


# ---------------------------------------------------------------- layout + second OCR
def detect(slug: str, pages=None, max_resets: int = 2) -> None:
    """layout/NNNN.json and witness/NNNN.json for every page that lacks them."""
    d = book_dir(slug)
    pages = pages or manifest(slug)["pages"]
    subs = ("layout", "witness")
    for sub in subs:
        (d / sub).mkdir(exist_ok=True)

    def missing():
        return [(p, sub) for p in pages for sub in subs if not (d / sub / f"{p:04d}.json").exists()]

    left, resets = missing(), 0
    while left:
        cmd = client_cmd(f"leafproof-layout-{slug}", "/app/detect.py", slug,
                         "--pages", ",".join(map(str, sorted({p for p, _ in left}))),
                         "--batch", str(setting("reader", "layout_batch", 4)))
        how, out = watched_run(f"leafproof-layout-{slug}", cmd, lambda: len(missing()),
                               setting("reader", "stall_seconds", 240))
        now = missing()
        resets += how == "reset"
        if not now:
            break
        print(f"  layout: {how} with {len(now)} files left ({last_error(out)})", flush=True)
        if resets >= max_resets:
            raise WorkspaceError(f"{slug}: the GPU driver was reset {resets} times. Close other GPU programs "
                                 f"({', '.join(other_gpu_programs()) or 'none seen'}) and run prep again: it resumes.")
        if len(now) >= len(left):
            raise WorkspaceError(f"{slug}: layout detection makes no progress:\n" + "\n".join(out[-15:]))
        left = now
    print(f"  layout and second OCR: {len(pages)} pages", flush=True)


# ---------------------------------------------------------------- page reader
def server_running() -> bool:
    return docker("container", "inspect", "-f", "{{.State.Running}}", SERVER).stdout.strip() == "true"


@contextlib.contextmanager
def server(timeout: int = 900):
    """Start the reader's vLLM server, wait until it answers, and always stop it: it holds most of the GPU."""
    if docker("network", "inspect", NETWORK).returncode:
        docker("network", "create", NETWORK)
    docker("rm", "-f", SERVER)
    try:
        r = docker("run", "-d", "--name", SERVER, "--gpus", "all", "--network", NETWORK,
                   "-e", "PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True",
                   "-v", f"{HERE / 'container'}:/app:ro", "-v", f"{SERVER_MODELS}:/home/paddleocr",
                   SERVER_IMAGE, "bash", "-c", SERVER_START)
        if r.returncode:
            raise WorkspaceError(f"cannot start the reader: {r.stderr.strip()[:400]}")
        print("  starting the page reader ...", flush=True)
        t0 = time.time()
        while True:
            log = docker("logs", "--tail", "60", SERVER)
            if "Application startup complete" in log.stdout + log.stderr:
                break
            if not server_running():
                raise WorkspaceError("the page reader stopped while starting:\n" + (log.stdout + log.stderr)[-1500:])
            if time.time() - t0 > timeout:
                raise WorkspaceError(f"the page reader did not start within {timeout // 60} minutes")
            time.sleep(3)
        yield
    finally:
        docker("rm", "-f", SERVER)


def read(slug: str, pages=None, max_resets: int = 2) -> None:
    """vl/NNNN.json for every page that lacks it. Needs a running server()."""
    d = book_dir(slug)
    pages = pages or manifest(slug)["pages"]
    (d / "vl").mkdir(exist_ok=True)
    # Pages come back in chunks. After a stall the next run reads one page per call, so the first unread page is
    # the one that hangs, and only that page is set aside. Capped: a broken server must still fail.
    set_aside, max_aside, chunk, resets = [], max(3, len(pages) // 50), 32, 0

    def missing():
        return [p for p in pages if p not in set_aside and not (d / "vl" / f"{p:04d}.json").exists()]

    left, t0 = missing(), time.time()
    total = len(left)
    while left:
        cmd = client_cmd(f"leafproof-read-{slug}", "/app/read.py", slug, "--pages", ",".join(map(str, left)),
                         "--chunk", str(chunk), "--server", f"http://{SERVER}:{PORT}/v1", network=True)
        how, out = watched_run(f"leafproof-read-{slug}", cmd, lambda: len(missing()),
                               setting("reader", "stall_seconds", 240))
        now = missing()
        if not now:
            break
        print(f"  reader: {how} with {len(now)} pages left ({last_error(out)})", flush=True)
        if how == "reset":
            resets += 1
            if resets >= max_resets:
                raise WorkspaceError(f"{slug}: the GPU driver was reset {resets} times. Close other GPU programs and "
                                     f"run prep again: it resumes.")
        elif how == "stalled" and chunk > 1:
            chunk = 1
        elif how == "stalled" and len(set_aside) < max_aside:
            set_aside.append(now[0])
            print(f"  page {now[0]} set aside: the reader hangs on it (Tesseract draft, sent to review)", flush=True)
        elif len(now) >= len(left):
            raise WorkspaceError(f"{slug}: the page reader makes no progress:\n" + "\n".join(out[-15:]))
        left = missing()
    if total:
        print(f"  page reader: {total - len(set_aside)} pages in {time.time() - t0:.0f}s", flush=True)


# ---------------------------------------------------------------- setup
def setup() -> None:
    """Build and pull the images, then download the models once (about 35 GB on disk; later runs need no network)."""
    if docker("info").returncode:
        raise WorkspaceError("Docker is not running")
    steps = [("building the reader image", ["docker", "build", "-t", reader_image(), str(HERE / "docker")]),
             ("downloading the vLLM server image", ["docker", "pull", SERVER_IMAGE]),
             ("downloading the layout and OCR models",
              ["docker", "run", "--rm", "--gpus", "all", "-v", f"{HERE / 'container'}:/app:ro",
               "-v", f"{CLIENT_MODELS}:/root/.paddlex", reader_image(), "python", "/app/detect.py", "--warm-up"])]
    for n, (what, cmd) in enumerate(steps, 1):
        print(f"[{n}/4] {what}", flush=True)
        if subprocess.run(cmd).returncode:
            raise WorkspaceError(f"setup stopped while {what}")
    print("[4/4] downloading the page reader's model", flush=True)
    with server(timeout=3600):
        name = "leafproof-warm-up"
        r = subprocess.run(["docker", "run", "--rm", "--name", name, "--gpus", "all", "--network", NETWORK,
                            "-v", f"{HERE / 'container'}:/app:ro", "-v", f"{CLIENT_MODELS}:/root/.paddlex",
                            reader_image(), "python", "/app/read.py", "--warm-up", "--server", f"http://{SERVER}:{PORT}/v1"])
        if r.returncode:
            raise WorkspaceError("the page reader did not answer the test page")
    print("setup complete", flush=True)
