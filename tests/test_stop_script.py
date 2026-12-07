"""stop.sh 的「有任务在跑就不停」契约.

用假服务 (真 HTTP + 真 pid 文件 + 真信号) 跑脚本本身, 断言的是外部可观察行为:
退出码、进程是否还活着、提示里有没有强制开关.

覆盖:
  - 有 running/pending 任务且没给 --force → 拒绝 (exit 1), 进程还活着
  - 同样的情况给 --force → 停止 (exit 0), 进程被 SIGTERM 干掉
  - 只有已结束的任务 → 正常停止
  - 查不到 /api/tasks (服务没响应) → 不阻止, 照常停止
  - 未知参数 → exit 2, 且不动进程
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STOP_SH = ROOT / "scripts" / "stop.sh"

# 假服务: 监听一个端口回 /api/tasks, 同时把自身 pid 写进 pid 文件, 然后挂着等信号.
STUB = r'''
import json, os, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer

pid_file, tasks_file, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
body = open(tasks_file, "rb").read()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/api/tasks":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


threading.Thread(target=HTTPServer(("127.0.0.1", port), Handler).serve_forever, daemon=True).start()
open(pid_file, "w").write(str(os.getpid()))
while True:
    time.sleep(1)
'''


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _task(status: str, task_id: str = "t1", **extra) -> dict:
    """一个任务快照, 字段与 api_server.Task.snapshot() 对齐 (假服务回它的形状)."""
    task = {
        "id": task_id,
        "status": status,
        "input": "https://example.test/video.m3u8",
        "done": 3,
        "total": 10,
    }
    task.update(extra)
    return task


class StopScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)
        self.pid_file = self.tmpdir / "server.pid"
        self.errors_file = self.tmpdir / "stub.err"
        self.stub = None

    def tearDown(self) -> None:
        if self.stub and self.stub.poll() is None:
            self.stub.kill()
            self.stub.wait(timeout=10)
        self._tmp.cleanup()

    # -- helpers ------------------------------------------------------------
    def _spawn_stub(self, tasks: list[dict]) -> int:
        """起假服务, 等它就绪, 返回它监听的端口."""
        tasks_file = self.tmpdir / "tasks.json"
        tasks_file.write_text(json.dumps({"tasks": tasks}, ensure_ascii=False), encoding="utf-8")
        port = _free_port()
        with self.errors_file.open("wb") as err:
            self.stub = subprocess.Popen(
                [sys.executable, "-c", STUB, str(self.pid_file), str(tasks_file), str(port)],
                stdout=subprocess.DEVNULL,
                stderr=err,
            )
        # 立刻回收: 否则被杀掉的假服务留在僵尸态, kill -0 仍成功, stop.sh 会白等 5s
        threading.Thread(target=self.stub.wait, daemon=True).start()
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/tasks", timeout=1) as resp:
                    json.load(resp)
                return port
            except (urllib.error.URLError, OSError):
                if self.stub.poll() is not None:
                    break
                time.sleep(0.05)
        self.fail(f"假服务没起来: {self.errors_file.read_text(encoding='utf-8')}")

    def _stop(self, *args: str, port: int | None = None) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "PID_FILE": str(self.pid_file),
            "HOST": "127.0.0.1",
            # 不传 port 时指向一个必定没人监听的端口, 模拟"查不到任务状态"
            "PORT": str(port if port is not None else _free_port()),
        }
        return subprocess.run(
            ["bash", str(STOP_SH), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def _alive(self) -> bool:
        return self.stub.poll() is None

    # -- cases --------------------------------------------------------------
    def test_refuses_when_task_running(self) -> None:
        port = self._spawn_stub([_task("running", "abc123")])
        done = self._stop(port=port)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertTrue(self._alive(), "有任务在跑却把服务杀了")
        self.assertTrue(self.pid_file.exists(), "拒绝停止时不该动 pid 文件")
        self.assertIn("已拒绝停止", done.stderr)
        self.assertIn("下载中 1", done.stderr)
        self.assertIn("abc123", done.stderr)
        self.assertIn("--force", done.stderr)

    def test_refuses_when_task_only_pending(self) -> None:
        # 排队中的任务同样会随内存注册表一起丢失, 也要拦
        port = self._spawn_stub([_task("pending", "queued1")])
        done = self._stop(port=port)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertTrue(self._alive())
        self.assertIn("等待中 1", done.stderr)

    def test_force_stops_with_running_task(self) -> None:
        port = self._spawn_stub([_task("running", "abc123")])
        done = self._stop("--force", port=port)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self._alive(), "--force 应该真的把服务停掉")
        self.assertFalse(self.pid_file.exists(), "停止后应清理 pid 文件")
        self.assertIn("--force", done.stdout)
        self.assertIn("1 个未结束的任务", done.stdout)

    def test_stops_when_no_active_task(self) -> None:
        port = self._spawn_stub([_task("done", "d1"), _task("error", "e1")])
        done = self._stop(port=port)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self._alive(), "没有活跃任务时应正常停止")

    def test_stops_when_api_unreachable(self) -> None:
        # 假服务的 /api/tasks 查不到 → 只告警, 不阻止 (卡死的服务正需要停掉)
        self._spawn_stub([])
        done = self._stop()  # 默认 PORT 指向一个没人监听的端口
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("查不到任务状态", done.stdout)
        self.assertFalse(self._alive())

    def test_noop_when_not_running(self) -> None:
        # 没有 pid 文件 → 直接 exit 0, 不去查询, 也不喊"查不到任务状态"
        done = self._stop()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("未找到", done.stdout)
        self.assertNotIn("查不到任务状态", done.stdout)

    def test_unknown_argument_rejected(self) -> None:
        port = self._spawn_stub([_task("running", "abc123")])
        done = self._stop("--kill", port=port)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("未知参数", done.stderr)
        self.assertTrue(self._alive(), "参数错误不该停止服务")


if __name__ == "__main__":
    unittest.main()
