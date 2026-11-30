"""Run one market refresh at a time, isolated from the HTTP server and its Python environment."""

import json
import os
import sqlite3
from contextlib import closing
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic
import uuid

from .snapshots import POOL_NAMES


def _prepare_interpreter(directory, progress):
    try:
        if version("baostock") == "0.9.4":
            return sys.executable
    except PackageNotFoundError:
        pass
    # A plain 'python run.py dashboard' can install the optional SDK without changing that Python.
    root = directory / ".market-runtime" / f"py{sys.version_info.major}{sys.version_info.minor}"
    executable = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    root.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root.parent / "setup.sqlite3", timeout=300)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        if not executable.is_file() or subprocess.run(
            [str(executable), "-m", "pip", "--version"], capture_output=True, timeout=45
        ).returncode:
            progress("首次更新，正在准备项目专用的 Python 环境")
            subprocess.run([sys.executable, "-m", "venv", str(root)], check=True, timeout=180)
        check_sdk = "import baostock; from importlib.metadata import version; assert version('baostock') == '0.9.4'"
        if subprocess.run([str(executable), "-c", check_sdk], capture_output=True, timeout=45).returncode:
            progress("首次更新，正在从 PyPI 安装行情依赖 BaoStock")
            subprocess.run([str(executable), "-m", "pip", "--disable-pip-version-check", "install",
                            "--index-url", "https://pypi.org/simple", "--retries", "2", "--timeout", "25",
                            "baostock==0.9.4"], check=True, timeout=600)
    return str(executable)


def run_worker(directory, progress, *, pool="hs300"):
    try:
        python = _prepare_interpreter(directory, progress)
    except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
        raise RuntimeError("行情依赖准备失败。请检查网络、磁盘空间和 Python venv，或用仓库的启动看板程序重试。") from exc
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent), "PYTHONIOENCODING": "utf-8"}
    result = None
    error = None
    cmd = [python, "-u", "-m", "quant_assistant.dashboard_updates", str(directory), pool]
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, encoding="utf-8", errors="replace") as proc:
        done, timed_out = Event(), Event()
        started = last_progress = monotonic()
        def watchdog():
            while not done.wait(5):
                now = monotonic()
                if now - last_progress > 900 or (pool == "hs300" and now - started > 3600):
                    timed_out.set()
                    proc.kill()
                    return
        guard = Thread(target=watchdog, name="market-timeout", daemon=True)
        guard.start()
        try:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if "progress" in event:
                    last_progress = monotonic()
                    progress(event["progress"])
                elif "error" in event:
                    error = event["error"]
                elif "result" in event:
                    result = event["result"]
        finally:
            done.set()
            guard.join()
        if timed_out.is_set():
            raise RuntimeError("行情或财报数据源超时，可稍后重试。")
        if proc.wait() or result is None:
            raise RuntimeError(error or "行情任务已中断，请重试。")
    return result


class MarketUpdates:
    def __init__(self, directory, runner=None, *, pool="hs300"):
        self.directory = directory
        self.pool = pool
        self.runner = runner
        self.lock = Lock()
        self.state = {"application": "quant-assistant", "pool": pool, "status": "idle", "message": "", "stage": ""}

    def snapshot(self):
        with self.lock:
            return self.state.copy()

    def start(self):
        with self.lock:
            if self.state["status"] != "running":
                self.state = {"application": "quant-assistant", "pool": self.pool, "status": "running",
                              "job_id": uuid.uuid4().hex, "stage": "prepare",
                              "message": f"准备更新{POOL_NAMES[self.pool]}行情"}
                Thread(target=self._run, daemon=True, name="market-refresh").start()
            return self.state.copy()

    def _run(self):
        def report(message):
            with self.lock:
                self.state.update(stage="working", message=str(message))
        try:
            result = (self.runner(self.directory, report) if self.runner is not None
                      else run_worker(self.directory, report, pool=self.pool))
            trade_date = result["date"]
            with self.lock:
                self.state.update(result, status="success", stage="complete", message=f"{trade_date} 全部策略已完成",
                                  trade_date=trade_date)
        except Exception as exc:
            with self.lock:
                self.state.update(status="error", stage="failed", message=str(exc) or "更新失败，请重试。")


def _worker_main():
    from contextlib import redirect_stdout
    from .update_market import run_market_update

    pipe = sys.stdout
    def emit(**data):
        print(json.dumps(data, ensure_ascii=True, allow_nan=False), file=pipe, flush=True)
    try:
        with redirect_stdout(sys.stderr):
            result = run_market_update(Path(sys.argv[1]), lambda message: emit(progress=message),
                                       pool=sys.argv[2] if len(sys.argv) > 2 else "hs300")
        emit(result=result)
    except Exception as exc:
        emit(error=str(exc))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_worker_main())
