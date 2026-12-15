"""排查接口 /api/diagnostics 的回归用例.

锁住的契约: 注册表状态 (可能早已 cancelled, 甚至已 DELETE) 与"真的还在占着
worker slot 的任务"是两回事; /api/diagnostics 必须把后者暴露出来, 否则
"取消后后台还在跑 / 新任务只 pending"只能靠猜.

不触网、不写 downloads/: 任务不会被真正执行 (_NoRunExecutor), active 由用例手动标记.

    .venv/bin/python -m unittest tests.test_diagnostics -v
"""

from __future__ import annotations

import unittest
from unittest import mock

try:
    from fastapi.testclient import TestClient

    import api_server
    from api_server import DownloadRequest, TaskManager, TaskStatus

    API_IMPORT_ERROR = ""
except Exception as e:  # pragma: no cover - 缺依赖时整文件跳过
    API_IMPORT_ERROR = f"{type(e).__name__}: {e}"


class _FakeFuture:
    def cancel(self) -> bool:
        return True


class _NoRunExecutor:
    """submit 只返回 future, 不执行 _run: 任务停在 pending."""

    def submit(self, fn, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        return _FakeFuture()


@unittest.skipIf(API_IMPORT_ERROR, f"无法导入 api_server: {API_IMPORT_ERROR}")
class DiagnosticsEndpointTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(api_server.app)
        self.mgr = TaskManager(max_concurrent=1)
        self.mgr._executor = _NoRunExecutor()
        self._patch = mock.patch.object(api_server, "manager", self.mgr)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.addCleanup(lambda: TaskManager._ACTIVE.clear())

    def _create(self, name: str):
        return self.mgr.create(DownloadRequest(m3u8_input=f"https://example.com/{name}.m3u8"))

    def test_pending_tasks_are_not_active(self):
        task = self._create("a")
        body = self.client.get("/api/diagnostics").json()

        self.assertEqual(body["active"], [])
        self.assertEqual(body["pending"], [task.id])
        self.assertEqual(body["ghosts"], [])

    def test_cancelled_task_still_holding_slot_is_reported_as_ghost(self):
        """已取消 (甚至已删除) 但线程未退出的任务必须被标成 ghost."""
        task = self._create("a")
        self.mgr.cancel(task.id)
        self.assertIs(task.status, TaskStatus.CANCELLED)
        self.assertTrue(self.mgr.remove(task.id), "终态任务可以从注册表删除")

        # 模拟 _run() 还没走到 finally: 线程仍在跑
        TaskManager._mark_active(task, "downloading")

        body = self.client.get("/api/diagnostics").json()
        self.assertEqual(body["active_count"], 1)
        self.assertEqual(body["ghosts"], [task.id])
        row = body["active"][0]
        self.assertIsNone(row["registry_status"], "注册表里已经没有它了")
        self.assertTrue(row["cancel_requested"])
        self.assertEqual(row["stage"], "downloading")
        self.assertGreaterEqual(row["elapsed_seconds"], 0)

    def test_running_task_not_ghost(self):
        task = self._create("a")
        task.set_status(TaskStatus.RUNNING)
        TaskManager._mark_active(task, "downloading")

        body = self.client.get("/api/diagnostics").json()
        self.assertEqual(body["ghosts"], [])
        self.assertEqual(body["active"][0]["registry_status"], "running")
        self.assertEqual(body["pending"], [])

    def test_active_task_leaves_snapshot_after_exit(self):
        task = self._create("a")
        TaskManager._mark_active(task, "starting")
        TaskManager._clear_active(task.id)
        self.assertEqual(self.client.get("/api/diagnostics").json()["active"], [])


if __name__ == "__main__":
    unittest.main()
