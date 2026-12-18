"""阻塞阶段取消检查的回归用例.

锁住的契约: 取消不能只在 hook 回调点生效. 拉 m3u8 / 加载密钥 / 等待分片完成 /
重试退避 / 合并大文件期间必须能立即退出, 否则任务状态已是 cancelled (可 DELETE)
但线程仍占着 worker slot, 新任务只能排队 pending.

    .venv/bin/python -m unittest tests.test_cancel_checks -v
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from unittest import mock

import m3u8_downloader
from m3u8_downloader import (
    DownloadCancelled,
    DownloadConfig,
    M3U8Downloader,
    M3U8Playlist,
    M3U8Segment,
    SegmentMergeHook,
)


class _HangingDownloader(M3U8Downloader):
    """_download_segment_task 永远卡在网络请求里, 模拟所有在飞分片都超时挂起."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.release = threading.Event()
        self.entered = threading.Event()

    def _download_segment_task(self, *args, **kwargs):  # noqa: ANN002, ANN003
        self.entered.set()
        self.release.wait(10)
        return (0, "", "ok")


class DownloadCancelPollingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _downloader(self, cancel_event: threading.Event):
        d = _HangingDownloader(
            DownloadConfig(
                m3u8_source="https://example.com/p.m3u8",
                base_url="https://example.com/",
                output=os.path.join(self.tmp.name, "out.ts"),
                tmp_dir=self.tmp.name,
                workers=2,
                quiet=True,
            ),
            cancel_event=cancel_event,
        )
        self.addCleanup(d.release.set)  # 别让后台分片线程挂到测试结束
        return d

    def test_download_loop_exits_promptly_when_workers_hang(self):
        """所有分片卡在网络请求时, 取消也要在轮询周期内退出主线程."""
        cancel_event = threading.Event()
        d = self._downloader(cancel_event)
        playlist = M3U8Playlist(segments=[M3U8Segment(uri=f"{i}.ts", index=i) for i in range(4)])

        threading.Timer(0.3, cancel_event.set).start()
        started = time.time()
        with self.assertRaises(DownloadCancelled):
            d._download_segments(playlist)
        elapsed = time.time() - started

        self.assertLess(elapsed, 2.0, "取消后主线程应立即退出, 不再等所有在飞请求")
        self.assertTrue(d.entered.wait(1), "至少应已提交分片任务")

    def test_cancel_before_download_starts_no_submit(self):
        cancel_event = threading.Event()
        cancel_event.set()
        d = self._downloader(cancel_event)
        playlist = M3U8Playlist(segments=[M3U8Segment(uri="0.ts", index=0)])

        with self.assertRaises(DownloadCancelled):
            d._download_segments(playlist)
        self.assertFalse(d.entered.is_set())

    def test_fetch_playlist_checks_cancel_before_network(self):
        cancel_event = threading.Event()
        cancel_event.set()
        d = self._downloader(cancel_event)
        http = mock.Mock()
        d.http = http

        with self.assertRaises(DownloadCancelled):
            d._fetch_playlist()
        http.get_text.assert_not_called()


class MergeCancelTest(unittest.TestCase):
    def test_merge_loop_checks_cancel(self):
        """合并大文件期间取消不能等到整个文件复制完."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        seg_path = os.path.join(tmp.name, m3u8_downloader.SEGMENT_FILENAME_TPL.format(0))
        with open(seg_path, "wb") as f:
            f.write(b"x" * (3 * 1024 * 1024))

        cancel_event = threading.Event()
        cancel_event.set()
        hook = SegmentMergeHook(
            output=os.path.join(tmp.name, "out.ts"),
            tmp_dir=tmp.name,
            quiet=True,
            cancel_event=cancel_event,
        )
        playlist = M3U8Playlist(segments=[M3U8Segment(uri="0.ts", index=0)])
        ctx = m3u8_downloader.HookContext(playlist=playlist, tmp_dir=tmp.name)

        with self.assertRaises(DownloadCancelled):
            hook.on_all_downloaded(ctx)


class PreflightCancelTest(unittest.TestCase):
    def test_preflight_cancel_before_first_request(self):
        """预检还没发请求就被取消时, 不应发起任何网络调用."""
        import pan_upload

        cancel_event = threading.Event()
        cancel_event.set()
        with mock.patch.object(pan_upload, "_preflight_once") as once:
            with self.assertRaises(DownloadCancelled):
                pan_upload.preflight_check("token", cancel_event=cancel_event)
        once.assert_not_called()

    def test_upload_retry_backoff_wakes_on_cancel(self):
        import pan_upload

        cancel_event = threading.Event()
        cancel_event.set()
        with mock.patch.object(pan_upload, "_do_upload_bytes") as once:
            with self.assertRaises(DownloadCancelled):
                pan_upload.upload_bytes(b"x", "a.ts", "/remote/a.ts", "token", "overwrite", 3,
                                        cancel_event=cancel_event)
        once.assert_not_called()


if __name__ == "__main__":
    unittest.main()
