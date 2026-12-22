"""QA 端到端测试辅助：用真实子进程启动 run.py（随机空闲端口 + 临时 MAPS_DATA_DIR）。"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class AppServer:
    """管理与临时数据目录绑定的真实服务进程，保证测试不触碰 data/ 与固定端口。"""

    def __init__(self, *, root: Path | None = None, data_dir: Path | None = None, extra_env: dict | None = None):
        self._owns_root = root is None
        self.root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="mapslead_qa_"))
        self.data_dir = Path(data_dir) if data_dir is not None else self.root / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.root / "server.log"
        self.extra_env = dict(extra_env or {})
        self.port: int | None = None
        self.base_url = ""
        self.proc: subprocess.Popen | None = None
        self._log_file = None

    def start(self, timeout: float = 45.0) -> "AppServer":
        if self.proc is not None and self.proc.poll() is None:
            return self
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        env = os.environ.copy()
        for key in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "SCRAPER_BROWSER_CHANNEL"):
            env.pop(key, None)
        env["MAPS_DATA_DIR"] = str(self.data_dir)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env.update(self.extra_env)
        self._log_file = open(self.log_path, "ab")
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                """
import runpy, sys

def local_only(event, args):
    if event in ('socket.getaddrinfo', 'socket.connect'):
        host = args[0] if event == 'socket.getaddrinfo' else args[1][0]
        if host not in ('127.0.0.1', 'localhost', '::1'):
            raise OSError('external network disabled in QA')

sys.addaudithook(local_only)
from app import main
main._probe_google = lambda timeout=3: False
main._probe_google_proxy = lambda timeout=3: False
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name='__main__')
""",
                str(ROOT / "run.py"),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
            ],
            cwd=str(ROOT),
            env=env,
            stdout=self._log_file,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + timeout
        last_err: object = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"server exited early (code={self.proc.returncode}):\n{self.read_log()}"
                )
            try:
                resp = httpx.get(self.base_url + "/api/tasks", timeout=2.0, trust_env=False)
                if resp.status_code == 200:
                    return self
            except Exception as exc:  # server not up yet
                last_err = exc
            time.sleep(0.15)
        raise RuntimeError(
            f"server not ready in {timeout}s (last error: {last_err})\n{self.read_log()}"
        )

    def read_log(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        except Exception:
            return ""

    def stop(self, timeout: float = 10.0) -> None:
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

    def client(self, timeout: float = 30.0) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, timeout=timeout, trust_env=False)

    def cleanup(self) -> None:
        self.stop()
        if self._owns_root:
            shutil.rmtree(self.root, ignore_errors=True)


def wait_task(
    client: httpx.Client,
    task_id: str,
    *,
    terminal: tuple[str, ...] = ("completed", "failed", "cancelled"),
    timeout: float = 45.0,
    interval: float = 0.2,
    on_sample=None,
) -> dict:
    """轮询任务直到进入终态；返回最后一次任务快照。"""
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/tasks/{task_id}")
        resp.raise_for_status()
        last = resp.json()
        if on_sample is not None:
            on_sample(last)
        if last.get("status") in terminal:
            return last
        time.sleep(interval)
    raise AssertionError(f"task {task_id} did not reach {terminal} in {timeout}s; last={last}")


def wait_until(predicate, *, timeout: float = 20.0, interval: float = 0.1, message: str = "condition not met"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"{message} within {timeout}s")


def scan_dir_for_bytes(directory: Path, needle: str) -> list[str]:
    """扫描目录下所有文件（含 SQLite -wal/-shm）是否包含指定明文，返回命中文件名。"""
    hits: list[str] = []
    raw = needle.encode("utf-8")
    for path in Path(directory).rglob("*"):
        if not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except Exception:
            continue
        if raw in data:
            hits.append(str(path))
    return hits
