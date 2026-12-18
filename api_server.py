"""FastAPI 服务: 封装 m3u8_downloader 提供多任务下载 + 流式进度接口.

启动:
    ./scripts/start.sh              # 后台 (自动建 .venv + 装依赖, 写 run/server.pid)
    ./scripts/start.sh foreground   # 前台 (Ctrl-C 停止, 不写 pid 文件)
    python3 api_server.py           # 直跑 (读项目根 .env 的 HOST/PORT)

    三种方式都会加载项目根 .env (推荐从 .env.example 复制).

配置优先级: 环境变量 > 项目根 .env > 代码默认值. 可用键:
    HOST                       监听地址 (默认 0.0.0.0)
    PORT                       监听端口 (默认 8000)
    MAX_CONCURRENT_DOWNLOADS   同时运行的下载任务数 (默认 3)
    BATCH_LIMIT                单次批量导入任务上限 (默认 500)
    MAX_REGISTRY               任务注册表最大条目数 (默认 2000)
    TASK_TTL_SECONDS           已结束任务保留时间 (默认 1800)
    ACCESS_TOKEN               上传 token 兜底值: 仅当任务未提供 upload.token 时使用

接口:
    POST   /api/download              → 创建下载任务, 返回 {task_id}
                                        必填参数的前置校验不通过时 400 + 中文 detail
                                        (m3u8 来源 / 清晰度上限 / 上传前置条件),
                                        必然失败的任务不会被创建
    POST   /api/download/batch        → 批量创建下载任务, 返回 {created, skipped, errors}
                                        单行不合法只进 errors, 不影响同批其他行
    GET    /api/tasks                 → 列出所有任务 (状态快照)
    POST   /api/tasks/cancel-pending  → 取消所有排队中 (pending) 的任务
    GET    /api/tasks/{id}            → 单个任务详情
    GET    /api/tasks/{id}/stream     → StreamingResponse(NDJSON) 订阅进度 (先回放历史再实时)
    POST   /api/tasks/{id}/cancel     → 请求取消 (尽力而为)
    DELETE /api/tasks/{id}            → 从注册表移除已结束的任务
    GET    /api/health                → 健康检查
    GET    /api/diagnostics           → 排查用: 真正还在跑 (占着 worker 线程) 的任务
                                        (注册表状态可能已显示 cancelled, 见下方"取消")
    GET    /                          → 静态页面 web/index.html

并发:
    全局 ThreadPoolExecutor(max_workers=MAX_CONCURRENT) 控制同时运行的任务数,
    超出的任务在队列中等待 (状态 pending). MAX_CONCURRENT_DOWNLOADS 可调 (env/.env).

取消:
    m3u8_downloader 内部不提供取消点, 本服务通过 CancelHook 在每个分片回调时检查
    取消标志并抛出 (BaseException 派生, 绕过下载器的 except Exception 重试).
    因此取消是"尽力而为": 已在网络请求中的分片可能仍会短暂继续, 之后任务终止.
    尚未开始运行(仍在队列中)的任务可被立即取消.
    注意: hook 点之外的阶段 (拉 m3u8 / 加载密钥 / 上传预检 / 合并分片 / 上传重试)
    没有取消检查, 任务在这期间被取消时状态立刻变 cancelled (并立刻可 DELETE),
    但线程要等那段阻塞操作结束才退出 —— 期间它仍占着 worker slot, 新任务只能 pending.
    用 GET /api/diagnostics 看真实还在跑的 task id (包含已从注册表删除的"幽灵").
    注意: 下载器在取消/异常时不会等待线程池排干 (不再把剩余分片全部下载完),
    已提交未执行的分片会被取消, 因此取消后 CPU/带宽占用会立即回落.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import queue
import re
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from m3u8_downloader import (
    BaseHook,
    DownloadCancelled,
    DownloadConfig,
    HookContext,
    HTTPClient,
    M3U8Downloader,
    M3U8Playlist,
    M3U8Segment,
    SegmentMergeHook,
    UploadHook,
    YunpanUploadHook,
    create_upload_hook,
    log,
    parse_resolution_limit,
    upload_preflight,
)


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(BASE_DIR, ".env")


def _load_env_file(path: str = ENV_FILE) -> None:
    """把项目根 .env 注入 os.environ (setdefault 语义: 已存在的环境变量优先).

    优先级: 环境变量 > .env > 代码默认值. 优先用 python-dotenv (requirements.txt
    已含, 与 m3u8_downloader._load_token / pan_upload 一致); 未安装时退回手写解析,
    保证没装第三方包的解释器上 python3 api_server.py 也能读到 .env.
    """
    if not os.path.isfile(path):
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(dotenv_path=path, override=False)
        return
    except ImportError:
        pass
    with open(path, "r", encoding="utf-8") as fp:
        for raw in fp:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            if not key:
                continue
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]                      # 引号内原样保留
            else:
                val = val.split(" #", 1)[0].strip()  # 裸值: 去行尾注释
            os.environ.setdefault(key, val)


_load_env_file()


def _env_int(name: str, default: int) -> int:
    """读整型环境变量; 空/非法回退默认值并告警 (.env 是人工编辑的)."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        log(f"[warn] {name}={raw!r} 不是整数, 回退 {default}")
        return default


# 带 scheme 的来源, 如 http:// https:// hhttps:// file:// 等
_URL_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*)://")


def validate_m3u8_source(raw: str) -> Optional[str]:
    """校验 m3u8 来源 (URL 或本地路径): 合法返回 None, 否则返回可读的中文原因.

    规则与 m3u8_downloader._fetch_playlist 保持一致 (那里按 scheme 是否为
    http/https 决定走 HTTP 还是当本地文件 open()):
    - 带 scheme 的: 只接受 http/https, 且必须有主机名; 如 hhttps:// / ftp:// 一律拒绝
    - 不带 scheme 的: 视为本地文件路径, 语法放行 (存在性交由下载阶段判断)

    用例表 (共同契约, 改规则时与 web/js/utils/validate.js 一起改):
    tests/test_m3u8_source_validation.py
    """
    src = (raw or "").strip()
    if not src:
        return "缺少 URL"
    m = _URL_SCHEME_RE.match(src)
    if not m:
        # 形如 https:/host / https:host 的残缺写法 (真实本地路径几乎不可能这么开头)
        if re.match(r"^https?:\S", src, re.IGNORECASE):
            return "URL 格式错误: 缺少 // (应为 http:// 或 https://)"
        return None  # 本地路径
    scheme = m.group(1)
    if scheme.lower() not in ("http", "https"):
        return f"URL 协议不支持: {scheme}:// (仅支持 http/https)"
    if re.search(r"\s", src):
        return "URL 不能包含空白字符"
    if not urlparse(src).netloc:
        return "URL 缺少主机名"
    return None


def validate_resolution_limit(raw: Optional[str]) -> Optional[str]:
    """校验清晰度上限 (如 480p / 854x480): 合法返回 None, 否则返回可读的中文原因.

    空 / 未指定视为合法 (不限制清晰度, 选最高变体).
    规则本体在 m3u8_downloader.parse_resolution_limit() (下载器共用), 此处只把
    它抛出的 ValueError 转成 API 层的中文原因.

    用例表 (共同契约, 改规则时与 web/js/utils/validate.js 一起改):
    tests/test_resolution_limit.py
    """
    try:
        parse_resolution_limit(raw)
    except ValueError as e:
        return str(e)
    return None


# 上传前置条件失败的两种原因. 抽成常量, 保证 "创建前拦截" 与 _run() 的兼容兜底
# 输出完全一致 (用户在弹窗里看到的和日志里记的是同一句话).
UPLOAD_TOKEN_HINT = (
    "缺少上传 token: 请求未提供 upload.token, 且 .env 未配置 ACCESS_TOKEN "
    "(ACCESS_TOKEN 仅作兜底)"
)
NO_DISK_NEEDS_UPLOAD = "--no-disk 需要 --upload"


def validate_task_upload(
    upload: Optional["UploadConfig"],
    *,
    no_disk: bool = False,
) -> Optional[str]:
    """校验任务的上传前置条件: 合法返回 None, 否则返回可读的中文原因.

    这些条件在 `_run()` 里是**必然失败**的 (不触网也立刻报错), 所以在创建任务前
    就先拦下: 单条请求返回 400, 批量导入逐行进 errors —— 不制造“注定失败的
    任务记录”, 也就不会出现『任务秒变 error 但看不出为什么』的历史现象.

    - `--no-disk` 必须配合上传: 不落盘时数据只能交给 upload hook
    - 上传需要 token: 任务自带的 `upload.token` 优先, `.env` 的 `ACCESS_TOKEN`
      仅兜底; 两者皆空就是必然失败

    用例表: tests/test_upload_token_priority.py
    """
    if no_disk and upload is None:
        return NO_DISK_NEEDS_UPLOAD
    if upload is not None and not (upload.token or os.getenv("ACCESS_TOKEN")):
        return UPLOAD_TOKEN_HINT
    return None


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

MAX_CONCURRENT = _env_int("MAX_CONCURRENT_DOWNLOADS", 3)
DOWNLOAD_ROOT = os.path.join(BASE_DIR, "downloads")
BATCH_LIMIT = _env_int("BATCH_LIMIT", 500)   # 单次批量导入的任务上限
MAX_REGISTRY = _env_int("MAX_REGISTRY", 2000)  # 任务注册表最大条目数, 超过时按 finished_at 驱逐最旧

# 监听地址/端口. 优先级: 环境变量 > .env > 此处默认值.
# 用 `or` 而非 getenv 的 default: .env 写 `HOST=`(空值) 时也回退默认, 避免 bind ""
HOST = os.getenv("HOST") or "0.0.0.0"
PORT = _env_int("PORT", 8000)

# 内存控制常量
HISTORY_MAX = 200              # 每个任务保留的最大事件数（超出则丢弃旧事件）
SUBSCRIBER_QUEUE_MAX = 200     # 每个订阅者队列的缓冲区上限（慢消费时丢弃旧事件）
TERMINAL_TTL_SECONDS = int(os.getenv("TASK_TTL_SECONDS", "1800"))  # 已结束任务保留时间
CLEANUP_INTERVAL = 60          # 清理线程扫描间隔（秒）


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------


class UploadConfig(BaseModel):
    """通用上传配置: 后端无关的上传参数.

    支持通过 type 字段选择不同的上传后端 (yunpan / s3 / gcs / local 等).
    通用字段: type, path, token
    后端特有字段以 flat 方式内联 (兼容 yunpan 的 ondup / max_retries / delete_after_upload).
    """

    type: str = Field("yunpan", description="上传后端类型: yunpan / s3 / gcs / local")
    path: str = Field(..., description="远程/目标路径")
    token: Optional[str] = Field(None, description="认证 token (部分后端需要)")
    ondup: str = Field("overwrite", description="冲突策略 (yunpan): fail / overwrite / newcopy")
    max_retries: int = Field(5, description="上传重试次数")
    delete_after_upload: bool = Field(True, description="上传成功后是否删除本地分片")


class DownloadRequest(BaseModel):
    """下载请求参数, 字段与 m3u8_downloader 命令行参数一一对应."""

    m3u8_input: str = Field(..., description="m3u8 文件路径或 URL")
    output: str = Field("output.ts", description="输出文件名 (仅取 basename)")
    base_url: Optional[str] = Field(None, description="视频片段的根 URL")
    workers: int = Field(10, ge=1, le=64, description="并发下载线程数")
    retries: int = Field(3, ge=0, description="失败重试次数")
    timeout: int = Field(5, ge=1, description="HTTP 请求超时秒数")
    keep_temp: bool = Field(False, description="保留临时目录不删除")
    proxy: Optional[str] = Field(None, description="代理地址 http://host:port")
    headers: Optional[list[str]] = Field(None, description="自定义请求头, 格式 Key:Value")
    key_param: Optional[str] = Field(None, description="EXT-X-KEY 请求时附加的参数")
    key_format: Optional[str] = Field(None, description="EXT-X-KEY 返回的格式")
    segments: Optional[str] = Field(None, description="只下载指定位置的片段 (0 起始): 0,3,5 单个位置; 10-20 区间; 1600- 从 1600 到末尾; 空则全部")
    resolution: Optional[str] = Field(None, description="清晰度上限, 如 480p / 854x480; master playlist 中不选高于该值的变体; 空则选最高清晰度")
    no_merge: bool = Field(False, description="不合并, 保留分片目录 + m3u8")
    no_disk: bool = Field(False, description="不落磁盘, 直接推给 upload hook")

    # 上传配置 (可选, 传入时触发上传)
    upload: Optional[UploadConfig] = Field(None, description="上传配置")


class BatchDownloadRequest(BaseModel):
    """批量下载请求: tasks 为若干 DownloadRequest 字段的 JSON 对象.

    每个任务必填 m3u8_input / output; 其余字段为前端合并后的表单配置.
    使用 dict 而非 DownloadRequest, 以便逐条单独校验、跳过非法项, 而不至于整批 422.
    可选携带 line (原始行号), 仅用于错误/跳过明细回显, 不会传给 DownloadRequest.
    """

    tasks: list[dict] = Field(..., min_length=1, description="要批量创建的任务列表")


# ---------------------------------------------------------------------------
# 取消机制 (外部 Hook, 不修改下载器)
# ---------------------------------------------------------------------------


# 取消信号与下载器/pan_upload 共用同一个类型: 任一层检测到 cancel_event 都能抛它,
# 外层统一 except _Cancelled 收尾 (BaseException 派生, 绕过 except Exception 重试).
_Cancelled = DownloadCancelled


class CancelHook(BaseHook):
    """在下载生命周期回调点检查取消标志.

    检测到取消时:
    - 设置 ctx.should_continue=False 截断下游 hook 链
    - 抛出 _Cancelled(BaseException) 让下载器停止后续分片
    """

    def __init__(self, cancel_event: threading.Event) -> None:
        self._event = cancel_event

    def _check(self, ctx: HookContext) -> None:
        if self._event.is_set():
            ctx.should_continue = False
            raise _Cancelled()

    def on_playlist_parsed(self, ctx: HookContext) -> None:
        self._check(ctx)

    def on_segment(self, ctx: HookContext) -> None:
        self._check(ctx)

    def on_segment_data(self, ctx: HookContext) -> None:
        self._check(ctx)

    def on_all_downloaded(self, ctx: HookContext) -> None:
        # 所有分片下载完但尚未合并时, 取消请求也要生效 (否则合并会照常跑完并标记 done)
        self._check(ctx)


# ---------------------------------------------------------------------------
# 进度 Hook
# ---------------------------------------------------------------------------


class ProgressHook(BaseHook):
    """将下载生命周期事件转发给 Task."""

    def __init__(self, task: "Task") -> None:
        self.task = task
        self._done = 0
        self._lock = threading.Lock()

    def on_playlist_parsed(self, ctx: HookContext) -> None:
        playlist = ctx.playlist
        self.task.total = len(playlist)
        self.task.encrypted = playlist.is_encrypted
        self.task.emit({
            "type": "playlist",
            "total": self.task.total,
            "encrypted": playlist.is_encrypted,
            "target_duration": playlist.target_duration,
            "version": playlist.version,
        })

    def on_segment(self, ctx: HookContext) -> None:
        self._advance(ctx.segment_index, uri=ctx.segment.uri)

    def on_segment_data(self, ctx: HookContext) -> None:
        self._advance(ctx.segment_index, size=len(ctx.data), filename=ctx.filename)

    def on_all_downloaded(self, ctx: HookContext) -> None:
        self.task.emit({"type": "all_downloaded", "tmp_dir": ctx.tmp_dir, "total": self.task.total})

    def _advance(self, index: int, **extra) -> None:
        with self._lock:
            self._done += 1
            done = self._done
        self.task.done = done
        payload = {"type": "segment", "index": index, "done": done, "total": self.task.total}
        payload.update(extra)
        self.task.emit(payload)


# ---------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------


class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (TaskStatus.DONE, TaskStatus.ERROR, TaskStatus.CANCELLED)


@dataclass
class Task:
    id: str
    req: DownloadRequest
    status: TaskStatus = TaskStatus.PENDING
    total: int = 0
    done: int = 0
    encrypted: bool = False
    result: Optional[str] = None
    size: Optional[int] = None
    error: Optional[str] = None
    last_event: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None

    cancel_event: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _history: list[dict] = field(default_factory=list)
    _subscribers: "list[queue.Queue]" = field(default_factory=list)
    future: object = None

    # -- 事件广播 --------------------------------------------------------

    def emit(self, event: dict) -> None:
        """记录事件到历史并推给所有订阅者.

        历史有上限, 队列为有界队列; 慢消费/满队列时丢弃事件, 防止内存无限增长."""
        event.setdefault("ts", time.time())
        event["task_id"] = self.id
        self.last_event = event.get("type")
        with self._lock:
            self._history.append(event)
            while len(self._history) > HISTORY_MAX:
                self._history.pop(0)
            for q in self._subscribers:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass  # 消费者太慢, 丢弃该事件

    def set_status(self, status: TaskStatus, **extra) -> None:
        self.status = status
        if status == TaskStatus.RUNNING and self.started_at is None:
            self.started_at = time.time()
        if status.is_terminal:
            self.finished_at = time.time()
            # 任务结束后只保留最近 50 条事件用于回放和快照, 释放大部分历史内存
            with self._lock:
                if len(self._history) > 50:
                    del self._history[:-50]
        payload = {"type": "status", "status": status.value}
        if self.started_at is not None:
            payload["started_at"] = self.started_at
        if self.finished_at is not None:
            payload["finished_at"] = self.finished_at
        payload.update(extra)
        self.emit(payload)
        if status.is_terminal:
            self._close_subscribers()
            # 终态时立即释放 future 引用, 让 _run 帧和 downloader 对象可以被 GC 回收
            # 否则 future 会一直保留 _run 帧(含 M3U8Downloader / 解析后的 playlist 等)直到 TTL 清理
            self.future = None

    def _close_subscribers(self) -> None:
        with self._lock:
            for q in self._subscribers:
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
            self._subscribers.clear()  # 清空引用, 辅助 GC

    def subscribe(self) -> "tuple[list[dict], Optional[queue.Queue]]":
        """注册订阅者. 返回 (历史快照, 队列或None).

        若任务已结束, 队列为 None (只需回放历史即可)."""
        with self._lock:
            history = list(self._history)
            if self.status.is_terminal:
                return history, None
            q: "queue.Queue" = queue.Queue(maxsize=SUBSCRIBER_QUEUE_MAX)
            self._subscribers.append(q)
            return history, q

    def unsubscribe(self, q: "queue.Queue") -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def snapshot(self) -> dict:
        upload_path = self.req.upload.path if self.req.upload else None
        return {
            "id": self.id,
            "status": self.status.value,
            "input": self.req.m3u8_input,
            "output": self.result or self.req.output,
            "upload": upload_path,
            "total": self.total,
            "done": self.done,
            "encrypted": self.encrypted,
            "result": self.result,
            "size": self.size,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


# ---------------------------------------------------------------------------
# TaskManager
# ---------------------------------------------------------------------------


def _safe_name(name: str) -> str:
    """取 basename 并过滤危险字符, 防止路径穿越."""
    base = os.path.basename(name or "").strip() or "output.ts"
    return re.sub(r"[^\w.\-]", "_", base)


def _remove_empty_dir(path: Optional[str]) -> None:
    """删除空目录 (非空则不动); 用于兜底清理提前退出时留下的空临时目录."""
    if not path:
        return
    try:
        os.rmdir(path)
    except OSError:
        pass  # 不存在 / 非空 (下载器已接管或 keep_temp)


def _fail_task(
    task: "Task",
    message: str,
    *,
    stage: Optional[str] = None,
    exc: Optional[BaseException] = None,
) -> None:
    """把任务标记为失败, 并把原因写进服务端日志 (任务失败的唯一出口).

    只写 task.error 的话 run/server.log 里完全没有失败原因, 而秒失败的任务
    (缺少上传 token / 预检失败) 在前端也订阅不到事件流, 于是"没有任何错误信息".

    Args:
        message: 面向用户的错误文本 (同时进日志)
        stage: 失败阶段标记 (如 "preflight"), 会随 status 事件一起推给前端
        exc: 触发失败的异常; 传了就在日志里附完整 traceback
    """
    # 任务已被取消/已进终态时, 迟到的失败不再覆盖 cancelled 状态
    if task.status is TaskStatus.CANCELLED or task.status.is_terminal:
        log(f"[*] 任务 {task.id} 已是终态 ({task.status.value}), 忽略后续失败: {message}")
        return
    task.error = message
    where = f" ({stage})" if stage else ""
    log(f"[!] 任务 {task.id} 失败{where}: {message}")
    if exc is not None:
        # 在 except 块内调用时 sys.exc_info() 仍然有效, 这里能拿到完整 traceback
        log(traceback.format_exc().rstrip())
    extra: dict = {}
    if stage is not None:
        extra["stage"] = stage
    if exc is not None:
        extra["exception"] = type(exc).__name__
    task.set_status(TaskStatus.ERROR, message=message, **extra)


def _upload_token_source(upload: Optional["UploadConfig"]) -> Optional[str]:
    """本次任务实际使用的上传 token 来源.

    ``"task"`` = 请求/表单自带的 upload.token (优先)
    ``"env"``  = .env 的 ACCESS_TOKEN (仅兜底)
    ``None``   = 不上传

    批量导入把它回显给前端, 用用户一眼就能看出"我填的 token 到底用上了没",
    不用再去猜是前端没带上还是后端没兜底.
    """
    if upload is None:
        return None
    return "task" if upload.token else "env"


def _run_preflight(hook_type: str, token: str, task: Optional[Task] = None) -> dict:
    """上传预检: 根据后端类型执行认证/连通性检查 (统一走 m3u8_downloader.upload_preflight).

    传 task 时把重试过程通过事件流上报给前端 (preflight_retry),
    并把 cancel_event 传下去, 预检重试退避期间取消也能立即退出.
    """
    on_retry = None
    cancel_event = None
    if task is not None:
        cancel_event = task.cancel_event

        def on_retry(attempt, total, delay, error):
            task.emit({
                "type": "preflight_retry",
                "attempt": attempt,
                "total": total,
                "delay": delay,
                "message": str(error),
            })
    return upload_preflight(hook_type, token, on_retry=on_retry, cancel_event=cancel_event)


class TaskManager:
    # ---- 运行中线程的真实快照 (排查用) ----
    # 注册表状态是"对外宣称"的, 可能先一步变成终态; 这里记录的是"真的还在
    # 执行 _run() 的任务", 与状态无关. 只在 _run() 的 finally 里移除.
    _ACTIVE_LOCK = threading.Lock()
    _ACTIVE: dict = {}

    @classmethod
    def _mark_active(cls, task: Task, stage: str) -> None:
        with cls._ACTIVE_LOCK:
            info = cls._ACTIVE.get(task.id)
            if info is None:
                info = {
                    "task_id": task.id,
                    "input": task.req.m3u8_input,
                    "thread": threading.current_thread().name,
                    "started_at": time.time(),
                    "task": task,
                }
                cls._ACTIVE[task.id] = info
            info["stage"] = stage

    @classmethod
    def _clear_active(cls, task_id: str) -> None:
        with cls._ACTIVE_LOCK:
            cls._ACTIVE.pop(task_id, None)

    def __init__(self, max_concurrent: int) -> None:
        self._tasks: dict[str, Task] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=max_concurrent)
        self._cleanup_thread = threading.Thread(target=self._cleanup_loop, daemon=True)
        self._cleanup_thread.start()

    def create(self, req: DownloadRequest) -> Task:
        task_id = uuid.uuid4().hex[:12]
        task = Task(id=task_id, req=req)
        with self._lock:
            self._tasks[task_id] = task
        task.future = self._executor.submit(self._run, task)
        return task

    def get(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def pending_ids(self) -> list[str]:
        """仍在队列中等待 worker 的任务 id."""
        with self._ACTIVE_LOCK:
            running = set(self._ACTIVE)
        with self._lock:
            return [
                tid for tid, t in self._tasks.items()
                if t.status is TaskStatus.PENDING and tid not in running
            ]

    def active_workers(self) -> list[dict]:
        """真正还在执行 _run() 的任务 (占着 worker slot), 含注册表里已删除的.

        ``ghost`` 为 True 表示: 注册表里已经没有这个任务, 或者它的状态已经是终态
        (cancelled/error/done) —— 但线程还在跑, 之后还会继续占用 worker slot.
        """
        now = time.time()
        with self._ACTIVE_LOCK:
            entries = list(self._ACTIVE.values())
        with self._lock:
            registry = dict(self._tasks)
        rows = []
        for info in entries:
            task: Task = info["task"]
            tid = info["task_id"]
            reg = registry.get(tid)
            rows.append({
                "task_id": tid,
                "input": info["input"],
                "thread": info["thread"],
                "stage": info["stage"],
                # 最后一个事件类型能提示卡在哪个阶段: 只有 start = 拉取/解析 m3u8,
                # 有 playlist = 下载分片, all_downloaded = 合并中, preflight = 预检中
                # 用 task.last_event 而不是 _history[-1]: DELETE 会清空 history
                "last_event": task.last_event,
                "started_at": info["started_at"],
                "elapsed_seconds": round(now - info["started_at"], 1),
                "registry_status": reg.status.value if reg else None,
                "cancel_requested": task.cancel_event.is_set(),
                "ghost": reg is None or reg.status.is_terminal,
            })
        rows.sort(key=lambda r: r["started_at"])
        return rows

    def list(self) -> list[dict]:
        with self._lock:
            tasks = list(self._tasks.values())
        return [t.snapshot() for t in sorted(tasks, key=lambda t: t.created_at, reverse=True)]

    def registered_io_keys(self) -> "tuple[set[str], set[str]]":
        """返回当前注册表中所有任务的 (URL 集合, 规范化文件名集合), 用于批量去重."""
        with self._lock:
            tasks = list(self._tasks.values())
        urls = {t.req.m3u8_input.strip() for t in tasks}
        names = {_safe_name(t.req.output) for t in tasks}
        return urls, names

    def cancel(self, task_id: str) -> bool:
        task = self.get(task_id)
        if not task:
            return False
        if task.status.is_terminal:
            return False
        task.cancel_event.set()
        # 尽力取消 future: PENDING 时会成功, RUNNING 时一定返回 False (会由 _run 捕获 _Cancelled 收尾)
        if task.future is not None:
            task.future.cancel()
        # concurrent.futures.Future.cancel() 对 ThreadPoolExecutor 中的 future 只在 state == PENDING 时返回 True。
        # 一旦 worker 线程把任务从队列里取出开始执行,state 变成 RUNNING,cancel() 就一定返回False。                                                                                                                                                                                                                                                                                                                                                                                     
        # self._executor.submit(self._run, task) 之后,worker 线程取任务是毫秒级的事(从 PENDING → RUNNING 几乎没有窗口),
        # 再加上 _run 自身也会快速 set_status("running"),等到 cancel 进来时 
        # future 基本已经是 RUNNING,所以 cancel() 返回 False 是预期行为,不是异常
        # 不论 future.cancel() 结果如何, 都要把状态推进到 cancelled,
        # 否则 remove() 会因非终态而失败, 任务留在 registry 中
        if not task.status.is_terminal:
            task.set_status(TaskStatus.CANCELLED, reason="用户取消")
        return True

    def cancel_pending(self) -> list[str]:
        """取消所有仍在排队 (pending) 的任务, 返回被取消的 task_id 列表.

        已 running / 已终态的任务不受影响; 先快照再逐个 cancel, 避免持锁调用."""
        with self._lock:
            pending_ids = [tid for tid, t in self._tasks.items() if t.status is TaskStatus.PENDING]
        cancelled: list[str] = []
        for tid in pending_ids:
            if self.cancel(tid):
                cancelled.append(tid)
        return cancelled

    def remove(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return True
            if not task.status.is_terminal:
                return False
            del self._tasks[task_id]
        # 释放引用 辅助 GC — 必须在锁外操作避免死锁
        task._history.clear()
        task._subscribers.clear()
        task.future = None
        return True

    def _cleanup_loop(self) -> None:
        """后台线程: 定期清理超过 TTL 的已结束任务 + size cap 驱逐 + 显式 GC."""
        while True:
            time.sleep(CLEANUP_INTERVAL)
            # 显式触发循环 GC, 打破 task <-> future <-> _run 帧 之间的循环引用
            # (set_status 终态已释放 future, 这里兜底处理其他潜在循环)
            gc.collect()
            #保留的时间窗口,小于的任务会被清理
            cutoff = time.time() - TERMINAL_TTL_SECONDS
            with self._lock:
                stale = [
                    tid for tid, t in self._tasks.items()
                    if t.status.is_terminal
                    and t.finished_at is not None
                    and t.finished_at < cutoff
                ]
                # size cap: 即使 TTL 未到, 总量超限也按 finished_at 驱逐最旧的终态任务
                if len(self._tasks) > MAX_REGISTRY:
                    terminal_sorted = sorted(
                        [(tid, t) for tid, t in self._tasks.items() if t.status.is_terminal],
                        key=lambda x: x[1].finished_at or 0,
                    )
                    excess = len(self._tasks) - MAX_REGISTRY
                    for tid, _ in terminal_sorted[:excess]:
                        if tid not in stale:
                            stale.append(tid)
            for tid in stale:
                self.remove(tid)

    # -- 实际下载执行 ----------------------------------------------------

    def _run(self, task: Task) -> None:
        req = task.req
        if task.cancel_event.is_set():
            task.set_status(TaskStatus.CANCELLED, reason="启动前取消")
            return

        task.set_status(TaskStatus.RUNNING)
        self._mark_active(task, "starting")
        started = time.time()
        log(f"[*] 任务 {task.id} 启动: {req.m3u8_input}")
        tmp_dir: Optional[str] = None
        try:
            # 请求层面必然失败的组合 (缺 token / no_disk 缺 upload): 创建接口已经拦过
            # 一遍, 这里兜底直接调用 manager.create() 的场景. 放在建目录之前,
            # 避免留下一个永远用不上的空任务目录.
            upload_error = validate_task_upload(req.upload, no_disk=req.no_disk)
            if upload_error:
                _fail_task(task, upload_error)
                return

            # 每个任务独立目录, 避免输出/临时文件冲突
            task_dir = os.path.join(DOWNLOAD_ROOT, task.id)
            os.makedirs(task_dir, exist_ok=True)
            output_path = os.path.join(task_dir, _safe_name(req.output))
            # 不落盘模式不使用临时目录: 不创建 (下载数据直接交给上传 hook)
            tmp_dir = None if req.no_disk else os.path.join(task_dir, "tmp")
            if tmp_dir:
                # 必须显式创建: 下载器对已指定 tmp_dir 的配置不会再 mkdtemp,
                # 不创建的话每个分片写入都会 FileNotFoundError, 任务全部失败
                os.makedirs(tmp_dir, exist_ok=True)

            task.emit({"type": "start", "input": req.m3u8_input, "output": output_path})

            headers = HTTPClient.parse_headers(req.headers)
            http = HTTPClient(headers=headers, proxy=req.proxy, timeout=req.timeout)

            no_merge = req.no_merge
            if req.no_disk:
                # 不落盘模式没有临时目录可合并, 只能直接交给上传 hook
                # (no_disk 与 upload 的搭配已由 validate_task_upload() 保证)
                no_merge = True

            hooks: list[BaseHook] = [
                CancelHook(task.cancel_event),
                SegmentMergeHook(
                    output=output_path,
                    merge=not no_merge,
                    keep_temp=req.keep_temp,
                    tmp_dir=tmp_dir,
                    quiet=True,
                    cancel_event=task.cancel_event,
                ),
                ProgressHook(task),
            ]

            if req.upload:
                upload_cfg = req.upload
                # token 优先级: 任务自带的 upload.token (前端表单/请求) > .env 的
                # ACCESS_TOKEN. 后者只是兜底, 不能用它覆盖前端明确指定的 token,
                # 也不应当被用户误读成"启用上传就必须配置 ACCESS_TOKEN".
                # 两者皆空的情况已由 validate_task_upload() 拦下, 这里必非空.
                token = upload_cfg.token or os.getenv("ACCESS_TOKEN")
                # 下载前预检 (按后端类型分别校验)
                task.emit({"type": "preflight", "upload": upload_cfg.path, "backend": upload_cfg.type})
                self._mark_active(task, "preflight")
                try:
                    quota = _run_preflight(upload_cfg.type, token, task)
                except _Cancelled:
                    task.set_status(TaskStatus.CANCELLED, reason="预检中取消")
                    return
                except Exception as e:
                    _fail_task(task, f"上传预检失败: {e}", stage="preflight", exc=e)
                    return
                task.emit({
                    "type": "preflight_ok",
                    "upload": upload_cfg.path,
                    "total": quota.get("total"),
                    "used": quota.get("used"),
                    "free": quota.get("free"),
                })
                hooks.append(create_upload_hook(
                    upload_cfg.type,
                    token=token,
                    remote_prefix=upload_cfg.path,
                    ondup=upload_cfg.ondup,
                    max_retries=upload_cfg.max_retries,
                    delete_after_upload=upload_cfg.delete_after_upload,
                    cancel_event=task.cancel_event,
                ))

            config = DownloadConfig(
                m3u8_source=req.m3u8_input,
                output=output_path,
                base_url=req.base_url,
                workers=req.workers,
                retries=req.retries,
                no_merge=no_merge,
                keep_temp=req.keep_temp,
                tmp_dir=tmp_dir,
                no_disk=req.no_disk,
                key_param=req.key_param,
                key_format=req.key_format,
                segments=req.segments,
                resolution=req.resolution,
                quiet=True,
            )
            downloader = M3U8Downloader(
                config=config,
                http_client=http,
                hooks=hooks,
                cancel_event=task.cancel_event,
            )

            self._mark_active(task, "downloading")
            result = downloader.run()

            # 取消可能在下载收尾阶段 (全部下载完但未合并/收尾) 才生效,
            # 此时不应把任务标记为 done, 避免已取消的任务显示为成功
            if task.cancel_event.is_set():
                task.set_status(TaskStatus.CANCELLED, reason="运行中取消")
                return

            if os.path.exists(result) and os.path.isfile(result):
                task.size = os.path.getsize(result)
            task.result = result
            task.set_status(TaskStatus.DONE, result=result, size=task.size)

        except _Cancelled:
            task.set_status(TaskStatus.CANCELLED, reason="运行中取消")
        except SystemExit as e:
            _fail_task(task, f"下载器退出: {e}")
        except Exception as e:
            # 取消请求已经生效时, 阻塞阶段的网络异常不会再覆盖 cancelled 状态
            if task.cancel_event.is_set() or task.status is TaskStatus.CANCELLED:
                task.set_status(TaskStatus.CANCELLED, reason="运行中取消")
                return
            # str(e) 可能为空 (如无参的 ConnectionResetError()), 退回类型名,
            # 避免前端只显示一个空白的"错误"
            _fail_task(task, str(e) or f"{type(e).__name__} (无错误信息)", exc=e)
        finally:
            # 兜底: 预检失败/提前退出时清掉已经建成但没用到的临时目录
            _remove_empty_dir(tmp_dir)
            # 只有走到这里 worker slot 才真正释放; 之前 /api/tasks 可能早已显示终态
            self._clear_active(task.id)
            log(f"[*] 任务 {task.id} 线程退出 ({task.status.value}, 运行 {time.time() - started:.1f}s)")


manager = TaskManager(MAX_CONCURRENT)


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------


app = FastAPI(title="M3U8 Downloader API", version="2.0.0")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "max_concurrent": MAX_CONCURRENT}


@app.post("/api/download")
def download(req: DownloadRequest) -> dict:
    """创建下载任务, 立即返回 task_id (不阻塞)."""
    reason = validate_m3u8_source(req.m3u8_input)
    if reason:
        raise HTTPException(status_code=400, detail=reason)
    res_error = validate_resolution_limit(req.resolution)
    if res_error:
        raise HTTPException(status_code=400, detail=res_error)
    upload_error = validate_task_upload(req.upload, no_disk=req.no_disk)
    if upload_error:
        raise HTTPException(status_code=400, detail=upload_error)
    task = manager.create(req)
    return {"task_id": task.id, "status": task.status}


@app.post("/api/download/batch")
def download_batch(req: BatchDownloadRequest) -> dict:
    """批量创建下载任务: 逐个校验 + 去重后创建.

    去重规则: URL 或 规范化后的文件名 与本次批量内或当前注册表中仍在的任务重复 → 跳过.
    非法项(缺 URL/文件名、URL 校验不通过、参数校验失败、超出 BATCH_LIMIT)计入 errors,
    合法项照常创建. 返回 {"created": [...], "skipped": [...], "errors": [...]}.

    注意: 前端在提交前会先做同样的 URL 校验, 有任何 errors 就不发本请求;
    此处校验是兜底 (直接调 API 的客户端, 如脚本/curl).
    """
    created: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = []
    seen_urls, seen_names = manager.registered_io_keys()

    for i, raw in enumerate(req.tasks, start=1):
        if i > BATCH_LIMIT:
            errors.append({"line": i, "reason": f"超出单次导入上限 {BATCH_LIMIT}"})
            continue
        item = dict(raw)
        line_no = item.pop("line", i)
        url = str(item.get("m3u8_input") or "").strip()
        # upload 可能是字符串 (兼容) 或 UploadConfig dict
        upload_raw = item.get("upload")
        upload_path = ""
        if isinstance(upload_raw, str):
            upload_path = upload_raw.strip()
            if upload_path:
                item["upload"] = {"type": "yunpan", "path": upload_path}
            else:
                item["upload"] = None
        elif isinstance(upload_raw, dict):
            upload_path = str(upload_raw.get("path", "") or "").strip()

        if not url:
            errors.append({"line": line_no, "reason": "缺少 URL"})
            continue
        url_error = validate_m3u8_source(url)
        if url_error:
            errors.append({"line": line_no, "reason": url_error, "input": url})
            continue
        res_error = validate_resolution_limit(item.get("resolution"))
        if res_error:
            errors.append({"line": line_no, "reason": res_error, "input": url})
            continue
        if not upload_path:
            errors.append({"line": line_no, "reason": "缺少文件名", "input": url})
            continue
        if url in seen_urls:
            skipped.append({"line": line_no, "reason": "URL 重复", "input": url})
            continue
        name_key = upload_path
        if name_key in seen_names:
            skipped.append({"line": line_no, "reason": "文件名重复", "upload": upload_path})
            continue

        item["m3u8_input"] = url
        try:
            task_req = DownloadRequest(**item)
        except Exception as e:
            errors.append({"line": line_no, "reason": f"参数校验失败: {e}", "input": url})
            continue

        # 必然失败的上传前置条件 (缺 token / no_disk 缺 upload): 逐行报错, 不建任务
        upload_error = validate_task_upload(task_req.upload, no_disk=task_req.no_disk)
        if upload_error:
            errors.append({"line": line_no, "reason": upload_error, "input": url})
            continue

        seen_urls.add(url)
        seen_names.add(name_key)
        task = manager.create(task_req)
        created.append({
            "task_id": task.id,
            "m3u8_input": url,
            "upload": upload_path,
            "token_source": _upload_token_source(task_req.upload),
        })

    return {"created": created, "skipped": skipped, "errors": errors}


@app.get("/api/tasks")
def list_tasks() -> dict:
    return {"tasks": manager.list()}


@app.get("/api/diagnostics")
def diagnostics() -> dict:
    """排查用: 列出当前"真的还在跑"的任务, 而不是注册表宣称的状态.

    ``ghosts`` 里的 task_id = 已取消/已删除但线程还没退出, 仍占着 worker slot,
    新任务因此只能排队 pending.
    """
    active = manager.active_workers()
    pending = manager.pending_ids()
    return {
        "max_concurrent": MAX_CONCURRENT,
        "active_count": len(active),
        "pending_count": len(pending),
        "pending": pending,
        "ghosts": [r["task_id"] for r in active if r["ghost"]],
        "active": active,
    }


@app.post("/api/tasks/cancel-pending")
def cancel_pending_tasks() -> dict:
    """取消所有排队中 (pending) 的任务; running / 已终态的不受影响."""
    cancelled = manager.cancel_pending()
    return {"cancelled": cancelled, "count": len(cancelled)}


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str) -> dict:
    task = manager.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="task not found")
    return task.snapshot()


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: str) -> dict:
    task = manager.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="task not found")
    ok = manager.cancel(task_id)
    return {"task_id": task_id, "cancel_requested": ok, "status": task.status}


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str) -> dict:
    if not manager.remove(task_id):
        raise HTTPException(status_code=400, detail="任务不存在或未结束")
    return {"task_id": task_id, "removed": True}


@app.get("/api/tasks/{task_id}/stream")
async def stream_task(task_id: str, request: Request) -> StreamingResponse:
    """订阅任务进度: 先回放历史事件, 再实时推送 (NDJSON, HTTP Chunked)."""
    task = manager.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="task not found")

    history, q = task.subscribe()

    async def event_stream():
        yield json.dumps({"type": "connected", "task_id": task_id, "ts": time.time()}, ensure_ascii=False) + "\n"
        # 回放历史
        for ev in history:
            yield json.dumps(ev, ensure_ascii=False) + "\n"
        if q is None:
            # 任务已结束, 历史已包含终态
            return
        try:
            while True:
                # 检测客户端断开, 主动退出避免 finally 迟迟不执行导致 queue 泄漏
                if await request.is_disconnected():
                    break
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(1)
                    continue
                if item is None:
                    break
                #通过ndjson (newline defined json) 数组通过换行的方式来表示
                yield json.dumps(item, ensure_ascii=False) + "\n"
        finally:
            task.unsubscribe(q)

    return StreamingResponse(
        event_stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


# 静态页面挂载 (放最后, 避免拦截 /api/*)
_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


class _RevalidatingStaticFiles(StaticFiles):
    """静态资源加 ``Cache-Control: no-cache``: 允许缓存, 但每次使用前必须校验.

    ``web/`` 下是未打包的 ES 模块. StaticFiles 默认不发 Cache-Control, 浏览器就按
    启发式规则 (约 last-modified 至今的 10%) 直接复用缓存; 而已经加载进页面的模块
    更是一直用到刷新为止 —— 改了前端却只看到旧行为, 很容易误判成"后端没生效".
    no-cache 要求每次带 ETag/Last-Modified 回源校验: 没变时仍然是 304, 开销极小.
    """

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


if os.path.isdir(_WEB_DIR):
    app.mount("/", _RevalidatingStaticFiles(directory=_WEB_DIR, html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    def _log_config() -> dict:
        """uvicorn 默认日志没有时间戳, 复制默认配置给 formatter 补上 asctime."""
        from copy import deepcopy

        from uvicorn.config import LOGGING_CONFIG

        cfg = deepcopy(LOGGING_CONFIG)
        for formatter in cfg["formatters"].values():
            formatter["fmt"] = f"%(asctime)s {formatter['fmt']}"
            formatter["datefmt"] = "%Y-%m-%d %H:%M:%S"
        return cfg

    # 传 app 对象而非 "api_server:app" 字符串: 字符串形式会让 uvicorn 以
    # "api_server" 之名二次 import 本模块, 模块级的 manager = TaskManager(...)
    # 会执行两遍 —— 两个线程池 + 两个清理线程, __main__ 那份纯泄漏.
    log(f"[run] http://{HOST}:{PORT}")
    uvicorn.run(app, host=HOST, port=PORT, log_config=_log_config())
