# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Agent skills

### Issue tracker

Issues and specs live as markdown files under `.scratch/<feature-slug>/` in this repo. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical triage roles, recorded as `Status:` lines in issue files (default label names). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Project overview

A single-file Python CLI tool (`m3u8_downloader.py`) that downloads HLS video streams from M3U8 playlists, with AES-128 decryption support. Zero required dependencies beyond Python stdlib. Optional deps: `tqdm` (progress bar), `pycryptodome` (AES decryption).

## Commands

```bash
# Syntax check
python3 -c "import py_compile; py_compile.compile('m3u8_downloader.py', doraise=True)"

# Run
python3 m3u8_downloader.py <m3u8_file_or_url> [options]

# Tests (from repo root; needs requirements.txt deps, stdlib `unittest` only)
.venv/bin/python -m unittest
.venv/bin/python -m unittest -v tests.test_m3u8_source_validation

# Frontend parser tests (Node >= 22 built-in runner, zero deps; root package.json sets type=module)
node --test 'tests/js/*.test.js'
```

### Tests (`tests/`)

`tests/test_m3u8_source_validation.py` guards the m3u8-source validation contract:
- `ValidateM3u8SourceTest` — table-driven cases for `api_server.validate_m3u8_source()`
- `DownloadEndpointValidationTest` — `TestClient` contract for both entries (`/api/download` → 400, `/api/download/batch` → per-line `errors`), with `manager` replaced by a fake so no test touches the network or writes to `downloads/`

The `CASES` table in that file is the **shared contract** for three places that must change together: `api_server.validate_m3u8_source()`, `web/js/utils/validate.js` `validateM3u8Source()`, and the table itself.

`tests/test_resolution_limit.py` guards the `--resolution` (清晰度上限) contract:
- `ParseResolutionLimitTest` — `m3u8_downloader.parse_resolution_limit()` (the single parser/validator; `"480p"` → `(None, 480)`, `"854x480"` → `(854, 480)`; invalid raises `ValueError` with a Chinese message)
- `SelectVariantByLimitTest` — variant selection against a fake `HTTPClient`: height-only cap, dual-dimension cap (a too-wide `1920x480` loses to `854x480`), all-above-limit → `M3U8DownloadError` listing available resolutions, no `RESOLUTION` on any variant → warn + fall back to bandwidth
- `ValidateResolutionLimitTest` / `DownloadEndpointResolutionTest` — `api_server.validate_resolution_limit()` and the `/api/download` (400) + `/api/download/batch` (per-line `errors`) contract

Its `PARSE_CASES` / `INVALID_CASES` tables are likewise the **shared contract** for `m3u8_downloader.parse_resolution_limit()`, `api_server.validate_resolution_limit()`, `web/js/utils/validate.js` `validateResolutionLimit()`, and the tables themselves — the API/JS layers only re-wrap the downloader's message, so all three must keep returning the same text.

`tests/test_no_disk_tmpdir.py` guards the temp-dir contract of `--no-disk`: no_disk mode never calls `mkdtemp` / `NamedTemporaryFile` (`config.tmp_dir` stays `None`), while the normal path creates exactly one temp dir that `run()` removes even when a hook raises (cleanup lives in `run()`'s `finally`, not in `_finalize()`).

`tests/test_segment_filter.py` guards `--segments` (片段过滤): `ParseSegmentRangesTest` covers `M3U8Downloader._parse_segment_ranges()` (`"0,3,5"` → singles, `"10-20"` → inclusive range, `"1600-"` → to the end, invalid items warned + dropped), `ApplySegmentFilterTest` covers `_apply_segment_filter()` (range clipped at the tail, out-of-range start warned + ignored, all out of range → `M3U8DownloadError`, `M3U8Segment.index` keeps the original playlist position after filtering), and `PlaylistUploadCompletenessTest` guards the full-playlist contract: the uploaded `playlist.m3u8` always lists **every** segment even when only a subset is downloaded (`HookContext.full_playlist` is the pre-filter copy; a partial playlist from run N would otherwise overwrite the complete one a batch-by-batch upload to the same remote dir accumulated).

`tests/test_static_assets.py` guards the static-asset cache contract: everything under `web/` is served with `Cache-Control: no-cache` (browsers must revalidate, so a `web/` edit is picked up on the next page load) while ETag/Last-Modified still produce `304` for unchanged files.

`tests/js/importFormat.test.js` (Node built-in runner) guards the batch-import format parser at its public seam — `parseFormatDecl()` / `tokenizeLine()` / `parseImportText()` in `web/js/utils/importFormat.js`: declaration separators (`,`/`，`/whitespace), alias normalization, unknown/duplicate/missing-required errors, shell-style quoting (`""` = empty column, `\" \\ \n \t`, unquoted backslash literal, unterminated quote), column-count rules, empty-column fallback to the form snapshot, and int/bool conversion failures.

`tests/js/exportTasks.test.js` (Node built-in runner) guards the 「导出任务」 seam — `EXPORT_STATUSES` / `exportLine()` / `exportSelection()` / `exportFileName()` in `web/js/utils/exportTasks.js`: the status table matching the backend `TaskStatus` values, multi-select filtering that keeps list order, empty selection producing no text, the first field being `upload` → basename of `output` → `output.ts` with whitespace collapsed to `_`, the multi-status filename (`tasks-<ts>.txt`), and the round-trip contract — exported text parsed back by `parseImportText()` under the default `path url` declaration yields the same URLs and remote paths.

`tests/test_import_format_contract.py` guards the field table against silent drift: it regex-extracts the pure-literal `FIELD_DEFS` from the JS module and asserts every `api` target exists on `DownloadRequest` / `UploadConfig`, that `url → m3u8_input` and `path → upload.path` are the only required columns, and that aliases normalize to distinct fields. `FIELD_DEFS` is the single authority — the modal chips, the parser, and this test all read it.

`tests/test_stop_script.py` guards the stop guard in `scripts/stop.sh` by running the script itself against a stub service (real HTTP, real pid file, real signals): a `running`/`pending` task makes it exit 1 with the task list and the process still alive, `--force` stops it, a registry holding only terminal tasks stops normally, an unreachable `/api/tasks` only warns and still stops, a missing pid file is a silent no-op (no HTTP query), and an unknown argument exits 2 without touching the process. The stub serves the real `{"tasks": [...]}` shape and reaps its own pid (otherwise the zombie keeps `kill -0` true and every stop case burns the full 5s grace window).

`tests/test_upload_token_priority.py` guards the upload-token contract: `_run()` gives the task's `upload.token` priority over `.env` `ACCESS_TOKEN` (env used only when the task has none), `api_server.validate_task_upload()` is the single definition of the "would fail instantly" pre-conditions (missing token, `no_disk` without upload), and both creation entries reject them before `manager.create()` — `/api/download` → 400 with a Chinese `detail`, `/api/download/batch` → per-line `errors` — so no doomed task ever enters the registry. A missing-token `detail` is byte-identical to the `task.error` `_run()` would have produced (same constants).

`tests/test_task_failure_logging.py` guards failure visibility in `TaskManager._run()` (`DOWNLOAD_ROOT` patched to a temp dir, `TaskManager.__new__` so no thread pool / cleanup thread): every failure exit goes through `_fail_task()` and prints `[!] 任务 <id> 失败...` with the reason, unexpected exceptions add a full traceback, and an empty `str(e)` falls back to the exception type name so the UI never shows a blank error.

## Architecture

```
dataclasses:
  KeyInfo       — AES-128 key (method, key_uri, key_data, iv)
  M3U8Segment   — single segment (uri, duration, key)
  M3U8Variant   — one stream of a master playlist (uri, bandwidth, width, height, resolution)
  M3U8Playlist  — parsed playlist (segments, variants, version, media_sequence, is_encrypted)

classes:
  HTTPClient    — wraps urllib.request with proxy/headers/timeout. Methods: get(), get_text()
  M3U8Downloader — orchestrator. Constructor takes all config, run() executes full pipeline

pipeline: fetch → parse → [select master variant] → resolve_base_url → load_keys → download_segments → [decrypt] → merge
```

When `--no-merge` is set, the merge step is skipped; downloaded segments and the m3u8 file are moved to `{output}_segments/` directory.

## Unified Downloader

The `unified_downloader.py` script replaces individual wrapper scripts with intelligent domain detection:

```bash
# Auto-detects domain and applies appropriate configuration
python3 unified_downloader.py <m3u8_url> [options...]

# Examples:
python3 unified_downloader.py https://missav.ai/video.m3u8
python3 unified_downloader.py https://7mmtv.sx/video.m3u8 --no-merge

# View configuration
python3 unified_downloader.py --config

# Get help
python3 unified_downloader.py --help
```

Domain configuration is stored in `domain_config.{json,toml}`. The script tries TOML first (if `toml` package is installed), then falls back to JSON.

## Web API server (`api_server.py`)

A FastAPI wrapper that exposes `m3u8_downloader` as an HTTP service with a multi-task queue and streaming progress. It **imports** `M3U8Downloader` / hooks as a library and does not modify the downloader.

```bash
./scripts/start.sh                 # background (auto .venv + pip sync, writes run/server.pid)
./scripts/start.sh foreground      # foreground (Ctrl-C to stop, no pid file)
python3 api_server.py              # direct run — all three read the project-root .env
# open http://localhost:8011/      (PORT from .env, default 8000)
```

Endpoints:

```
POST   /api/download            — create a task, returns {task_id} (non-blocking);
                                 400 with a Chinese `detail` when `m3u8_input` fails
                                 `validate_m3u8_source()`, when `resolution` fails
                                 `validate_resolution_limit()`, or when the upload
                                 pre-conditions fail `validate_task_upload()`
                                 (missing token / `no_disk` without upload) — a task
                                 that would fail instantly is never created
POST   /api/download/batch      — batch create tasks, returns {created, skipped, errors}:
                                 each `created` entry is `{task_id, m3u8_input, upload,
                                 token_source}` where `token_source` is `task` (the
                                 request/frontend supplied `upload.token`) or `env`
                                 (fell back to `.env` `ACCESS_TOKEN`), so the UI can
                                 show which token was actually used;
                                 dedupes by URL / sanitized output filename against the
                                 current registry + the batch itself; malformed entries
                                 land in errors (per-line, with optional `line` echoed back),
                                 including `m3u8_input` scheme validation,
                                 `resolution` format validation and the same
                                 `validate_task_upload()` pre-conditions
GET    /api/tasks               — list all task snapshots
POST   /api/tasks/cancel-pending — cancel every still-queued (`pending`) task in one
                                 call, returns `{cancelled: [task_id], count}`;
                                 `running` / terminal tasks are untouched
GET    /api/tasks/{id}          — single task detail
GET    /api/tasks/{id}/stream   — NDJSON stream (application/x-ndjson, HTTP Chunked):
                                  replays event history, then pushes live events
POST   /api/tasks/{id}/cancel   — request cancellation (best-effort)
DELETE /api/tasks/{id}          — remove a terminated task from the registry
GET    /api/health              — health check + max_concurrent
GET    /api/diagnostics         — 排查用: 真正还在跑 (占着 worker slot) 的任务,
                                 `ghosts` = 已取消/已删除但线程未退出的 (取消只在 hook 点
                                 生效, 拉 m3u8 / 预检 / 合并 / 上传重试期间不检查);
                                 注册表状态不代表线程已退出
GET    /                         — serves web/index.html (StaticFiles)
```

### Configuration

`api_server.py` loads the project-root `.env` at import time (`_load_env_file()`; shell scripts only parse `.env` for display/port probing). Priority: **environment variable > `.env` > code default**. Copy `.env.example` to start:

| Key | Default | Purpose |
|---|---|---|
| `HOST` / `PORT` | `0.0.0.0` / `8000` | uvicorn bind address (read by `api_server.py`, not the shell scripts) |
| `MAX_CONCURRENT_DOWNLOADS` | `3` | ThreadPoolExecutor size |
| `BATCH_LIMIT` | `500` | per-batch task limit on `/api/download/batch` |
| `MAX_REGISTRY` | `2000` | registry cap; evicts oldest terminal tasks beyond it |
| `TASK_TTL_SECONDS` | `1800` | how long terminal tasks stay in the registry |
| `ACCESS_TOKEN` | — | 上传 token **兜底值**: 仅在任务未提供 `upload.token` 时使用（请求 / 前端表单里的 token 优先，绝不覆盖它） |

`_load_env_file()` prefers python-dotenv and falls back to a hand-rolled parser with `setdefault` semantics (existing env vars win), so `python3 api_server.py` works even on interpreters without python-dotenv.

Key design points:
- **`.env` loading**: `_load_env_file()` runs **before** the config constants, so every `os.getenv`-backed setting (`MAX_CONCURRENT_DOWNLOADS`/`BATCH_LIMIT`/`MAX_REGISTRY`/`TASK_TTL_SECONDS`/`HOST`/`PORT`/`ACCESS_TOKEN`) also reads `.env`; the `ACCESS_TOKEN` fallback no longer depends on the shell pre-sourcing `.env`.
- **Concurrency**: global `ThreadPoolExecutor(max_workers=MAX_CONCURRENT)`; excess tasks wait as `pending`. Tunable via env `MAX_CONCURRENT_DOWNLOADS` (default 3).
- **Task model**: `Task` holds status (`pending/running/done/error/cancelled`), progress, event history, subscriber queues, and a `cancel_event`. `TaskManager` owns the registry + executor.
- **Output isolation**: each task writes to `downloads/{task_id}/`; `_safe_name()` sanitizes the basename to prevent path traversal and filename collisions between concurrent tasks.
- **Progress**: `ProgressHook` (subclass of `BaseHook`) forwards `on_playlist_parsed / on_segment / on_segment_data / on_all_downloaded` into the task's event queue; `set_status()` broadcasts terminal states.
- **Streaming/subscribe**: `Task.subscribe()` snapshots history and registers a queue under a lock (no lost/duplicate events); terminal state pushes a `None` sentinel to close streams. Reconnecting or opening a new tab replays history.
- **Cancellation**: the downloader has no built-in cancel point. `CancelHook` checks `cancel_event` in segment callbacks and raises `_Cancelled(BaseException)` — deriving from `BaseException` (not `Exception`) bypasses the downloader's `except Exception` retry loop. Queued (not-yet-started) tasks are cancelled immediately via `future.cancel()`; running tasks are best-effort (in-flight segments may finish first).
- **Cancellation is not a thread kill**: `manager.cancel()` sets `cancel_event` and marks the status `cancelled` immediately, and `set_status` drops `task.future` on terminal states — so the registry (and the UI) can say cancelled while `_run()` still holds a `ThreadPoolExecutor` slot, and `DELETE` succeeds on a still-running task. `CancelHook` fires at hook points, and `M3U8Downloader` / `SegmentMergeHook` / `YunpanUploadHook` / `pan_upload` now also check `cancel_event` outside hooks: fetch/keys, the segment wait loop (0.25s polling instead of blocking `as_completed`, so cancel frees the outer slot even when every in-flight request hangs), retry backoffs (`Event.wait`), chunked merge, upload retries, and preflight. Late failures from a cancelled task no longer overwrite `cancelled` (`_fail_task` ignores terminal tasks). Remaining unavoidable window: a single blocking socket call / 600s upload read can keep a worker thread alive briefly after the outer task releases its slot. `GET /api/diagnostics` reports the real alive workers (incl. ghosts) with `stage`/`last_event`, and `_run()` logs `任务 <id> 启动` / `任务 <id> 线程退出` so `server.log` timestamps show real lifetimes. `tests/test_diagnostics.py` + `tests/test_cancel_checks.py` guard that contract.
- **Existing ghosts need a restart**: a pre-fix ghost blocked in a socket call cannot be killed in-process; restart the service (`./scripts/stop.sh --force && ./scripts/start.sh` or `systemctl restart`) to reclaim its worker slot.
- **Failure visibility**: every failure exit in `_run()` goes through the module-level `_fail_task(task, message, stage=…, exc=…)`, which sets `task.error`, prints `[!] 任务 <id> 失败…` via `log()`, dumps the traceback when `exc` is given, then `set_status(ERROR, …)`. Writing only `task.error` hid the cause completely: `run/server.log` stayed silent and a task that dies *instantly* (missing upload token, failed preflight) is already terminal when the browser first subscribes, so nothing reached the UI either. `str(e)` empty → falls back to the exception type name (no blank error text).
- **Upload preflight**: when `--upload` / `upload` is set, `m3u8_downloader.upload_preflight()` (the single shared entry point, called by both CLI `main()` and `api_server._run_preflight`) validates the token via `pan_upload.preflight_check()` **before** any segment is downloaded, so an expired token fails fast. **Token priority: the task's `upload.token` (frontend form / API request) always wins; `.env` `ACCESS_TOKEN` is only a fallback used when the task carries none** — `.env` is never required when the frontend supplies a token. The batch import carries the form's upload options (token / ondup / max_retries / delete_after_upload) into every task and only takes `path` from the line, so typing a token in the form works even with 远程目录 left blank. **Pre-conditions that would fail instantly are rejected at creation time** (`validate_task_upload()`: missing token, `no_disk` without upload) — `_run()` re-checks the same function as defense in depth, which is why the 400 `detail` and the `task.error` text come from shared constants. `preflight_check` retries only transient failures (`httpx.RequestError`, 5xx/429, non-JSON body) with 1s/2s/4s backoff (`PREFLIGHT_RETRIES=3`); `PreflightAuthError` (errno != 0 / 401 / 403) propagates immediately with no retry. It deliberately ignores the task's proxy/headers (plain one-shot `httpx.get`). The API emits `preflight` / `preflight_retry` / `preflight_ok` events which the frontend renders.
- **`__main__`**: passes the `app` object (not the `"api_server:app"` string) to `uvicorn.run` — the string form makes uvicorn re-import the module as `api_server`, executing the module-level `manager = TaskManager(...)` twice (two thread pools + two cleanup threads, the `__main__` copy a pure leak).
- **Note**: the task registry is in-memory; a server restart loses task records (files under `downloads/` remain).


## Service scripts (`scripts/*.sh`)

Shell scripts to run the FastAPI service (structure aligned with `movie_api`; Linux/macOS; Windows is not supported):

```bash
./scripts/start.sh                  # background: auto .venv + pip sync + nohup (writes run/server.pid, run/server.log)
./scripts/start.sh foreground       # foreground: exec .venv/bin/python api_server.py (Ctrl-C to stop; no pid file; -f/--foreground 同义)
./scripts/stop.sh                   # stop: refuses while a task is running/pending (exit 1 + task list); --force ignores them
./scripts/restart.sh                # stop + start (forwards env / args to start.sh; `restart.sh foreground` works; `restart.sh --force` force-stops first)
./scripts/status.sh                 # show pid, elapsed time, listener on PORT
tail -f run/server.log              # follow logs
```

Environment variables (optional):
- `HOST` / `PORT` — read by `api_server.py` itself (priority: env > `.env` > default `0.0.0.0:8000`); the scripts only reuse them for display and port probing
- `MAX_CONCURRENT` — forwarded to `MAX_CONCURRENT_DOWNLOADS` **only when explicitly set** (an unconditional default would override `.env`'s value)
- `PYTHON` — bootstrap interpreter for creating `.venv` (default `python3`)
- `SKIP_PIP` — set `1` to skip the per-start dependency sync

venv:
- `start.sh` creates `.venv` if missing (`$PYTHON -m venv`), then runs `pip install -r requirements.txt` on every start (idempotent); a failed sync is only a warning (network blips shouldn't block restarts), followed by a hard `import fastapi, uvicorn` check
- launch command: `.venv/bin/python api_server.py` — the app decides HOST/PORT; the uvicorn CLI is not used

Layout:
- `run/server.pid` — background-mode pid; `stop.sh` kills children first (`pkill -P`) then the parent, so the port is released even when a child holds it
- `run/server.log` — combined stdout + stderr, appended
- `run/` is git-ignored
- `stop.sh` only manages background instances: foreground runs don't write a pid file — stop them with Ctrl-C

Exit codes (suitable for `systemctl` / CI):
- `start.sh` — `0` started; `1` already running / process exited within 1s (log tail printed); `2` bad arguments
- `stop.sh` — `0` stopped or nothing to stop (idempotent); `1` refused because tasks are still `running`/`pending`; `2` bad arguments. Graceful window is 5s (0.1s × 50 polling) before SIGKILL — with active downloads / open NDJSON streams it will usually SIGKILL; the task registry is in-memory, so nothing durable is lost
- `status.sh` — `0` running; `1` stale pid; `3` not running

Stop guard: `stop.sh` queries `GET /api/tasks` (via `.venv/bin/python` + stdlib, proxy bypassed) before sending any signal. Any `running` **or** `pending` task → prints the list and exits 1 without touching the process; `--force` (no `-f` short form, that means *foreground* in `restart.sh`/`start.sh`) skips the guard. `pending` counts because the registry is in-memory, so queued work dies with the process too. When the API can't be reached the script only **warns** and stops anyway — an unresponsive server is usually the one you're trying to kill. `restart.sh` aborts instead of starting a second instance when `stop.sh` refuses.

Note: `GET /api/tasks` returns `{"tasks": [...]}`, not a bare list — `scripts/stop.sh` tolerates both, but the wrapped shape is the real contract.

Port check: `start.sh` probes `$PORT` (via `scripts/_common.sh` `port_in_use`: ss → lsof → netstat, whichever exists) and only **warns** if busy — the shell-side PORT is a coarse parse of `.env` and doesn't own the veto; the real verdict is the post-launch `kill -0` liveness check + log tail.

Launch: `start.sh` runs `.venv/bin/python api_server.py` (the app reads HOST/PORT from env/`.env` itself). The systemd unit still invokes `python3 -m uvicorn api_server:app --host ... --port ...` with the system python — unchanged here, it relies on its own `EnvironmentFile` + shell expansion.

### systemd deployment (production / server)

```bash
sudo ./scripts/install-systemd.sh                              # install with defaults
sudo ./scripts/install-systemd.sh --user=m3u8-downloader --dir=/opt/m3u8  # custom paths
sudo ./scripts/install-systemd.sh --no-start                   # install but don't start
sudo systemctl {status|restart|stop|start} m3u8-downloader
sudo journalctl -u m3u8-downloader -f
```

The installer (`scripts/install-systemd.sh`):
- Verifies root + `systemctl` + `api_server.py` + `fastapi/uvicorn/pydantic`
- Creates system user/group (default `m3u8-downloader`) if missing; chowns `<INSTALL_DIR>/{run,downloads}` to it
- Renders `scripts/m3u8-downloader.service` (substituted paths) → `/etc/systemd/system/m3u8-downloader.service`
- Renders `scripts/m3u8-downloader.logrotate` → `/etc/logrotate.d/m3u8-downloader` (daily, 7 generations, gzip, `copytruncate`)
- `daemon-reload` + `enable`, then `start` (or `restart` if already running)

The unit uses `Type=simple`, `LogsDirectory=m3u8-downloader` (`/var/log/m3u8-downloader/server.log`), `EnvironmentFile=-<INSTALL_DIR>/.env` (optional; leading `-` means missing file is OK), and a `/bin/sh -c '...'` `ExecStart` so `$HOST`/`$PORT` env vars are honored at exec time (systemd itself does not expand variables in `ExecStart`). Hardening: `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`, `ProtectHome`, explicit `ReadWritePaths`.

The shell scripts and the systemd unit don't share runtime files — don't run both at once (they'd fight for the same port):
- `start.sh` → `run/server.pid` + `run/server.log` (project-local, dev)
- systemd → `/run/m3u8-downloader.pid` + `/var/log/m3u8-downloader/server.log` (system-managed, prod)

### Log rotation

`scripts/m3u8-downloader.logrotate` covers both `<INSTALL_DIR>/run/server.log` (dev) and `/var/log/m3u8-downloader/server.log` (prod) in one block: `daily`, `rotate 7`, `compress`, `delaycompress`, `copytruncate`. The `copytruncate` directive keeps the running process writing to the same inode — no SIGHUP needed (uvicorn doesn't handle SIGHUP). Installed by `install-systemd.sh` to `/etc/logrotate.d/m3u8-downloader`. Verify with `logrotate -d /etc/logrotate.d/m3u8-downloader`.


## Web UI (`web/index.html`)

Single-file frontend served by `api_server.py`. Multi-task download manager:
- Form covers all `m3u8_downloader` parameters (input, output, base_url, workers, retries, timeout, proxy, headers, key_param, segments, resolution, no_merge/keep_temp/no_disk, and the Baidu upload options).
- "添加下载任务" posts to `/api/download`; each task renders an independent card with its own progress bar, status badge, stats, per-task log, cancel/remove buttons.
- Each card subscribes to `/api/tasks/{id}/stream` via `fetch` + `ReadableStream` reader, parsing NDJSON line-by-line.
- On load, `GET /api/tasks` restores existing tasks and reconnects streams for non-terminal ones.
- **Form memory**: on successful submit, `saveForm()` persists the form to `localStorage["m3u8_last_form"]`; `restoreForm()` refills it on next load (includes `upload_token`).
- **Source validation (`web/js/utils/validate.js`)**: `validateM3u8Source()` mirrors `api_server.validate_m3u8_source()` — a source with a scheme must be `http`/`https` with a non-empty host (so `hhttps://` is rejected), while a scheme-less string is treated as a local path and passes; `http:/x` (missing `//`) is also flagged. The single-task form validates on submit, and batch import validates every line in `updateImportPreview()`, which disables "导入" and shows the offending line's raw text; `importTasks()` hard-returns before `createBatchTasks()` whenever any line fails, so a bad batch never hits the API. Dedupe `skipped` entries are **not** treated as errors and never block a batch.
- **Resolution cap validation (`validateResolutionLimit()` in the same file)**: mirrors `m3u8_downloader.parse_resolution_limit()` (empty/absent = unrestricted, `480p` = height only, `854x480` = both dimensions, anything else rejected) and returns the downloader's message, so the user sees the same text as the API. Checked on submit by the single-task form and against the form-level `resolution` before batch import; per-line `resolution` values are validated during the batch parse by the same function.
- **Batch import format (`web/js/utils/importFormat.js`)**: the 「导入格式（列声明）」input declares the per-line column order (default `path url`; empty declaration = default). Column names normalize to `lower + 去[-_\s]`, so `Access-Token` / `access_token` / `accessToken` all mean `upload.token`. `path` = remote **directory prefix** (`upload.path`, replaces the form's 远程目录) and `url` = m3u8 source — both required; any other column left empty falls back to the form snapshot, and booleans must be written explicitly (`no_merge=false`) because an empty value means "use the form". Lines split on whitespace/Tab with shell-style quoting (`""` skips a middle column, `\" \\ \n \t` inside quotes, unquoted backslashes literal). `headers` is **not** a per-line column: its values contain `;`/spaces, so any splitting rule would corrupt cookies/UAs silently — it always comes from the form, and cross-site batches are split instead. Declaration errors render under the format input and disable 导入; line errors render as `第 N 行 <field>: <reason> — <原始行>`. The format string is remembered in `localStorage["m3u8_import_format"]` (independent of `m3u8_last_form`) and kept after a successful import; the chips above the toolbar render from `FIELD_DEFS` and **toggle**: an unselected chip inserts its column at the cursor, an already-selected chip (highlighted, `aria-pressed`) removes it — `declaredFieldKeys()` drives the highlight, `removeFormatField()` does the removal, and `materializeFormatDecl()` writes the implicit default (`空` ≡ `path url`) into the input before an insert so clicking an unselected chip can't silently drop the two highlighted default columns. Required columns are removable too: the removal surfaces as the ordinary `缺少必填字段: url` declaration error, and one more click restores them. `FIELD_DEFS` is the single authority (parser + chips + `tests/test_import_format_contract.py`). 弹窗默认只留一行摘要，长规则收在标题下的「详细说明」`<details>` 面板里（点击展开、点击面板外或关闭弹窗时收起，零 JS 状态）。 校验只在失焦 / 点「导入」/ 离散动作（chips、重置、选择 .txt、打开弹窗）时跑：输入过程中不校验（打字中间态会误报），`input` 只把上一次校验留下的按钮门槛解除，让下一次点击重新校验。
- **Static asset caching (`_RevalidatingStaticFiles`)**: `web/` is mounted with `Cache-Control: no-cache` (ETag/Last-Modified kept, so unchanged files still answer `304`). ES modules are fetched **once per page load**, so after editing anything under `web/` an already-open tab keeps running the old code until the page is reloaded — restarting the server does not refresh it. `tests/test_static_assets.py` guards both halves (header present, 304 on unchanged).
- **Layout / responsive (`web/css/layout.css`)**: the task-list `h2` is a 3-track grid (`minmax(0,1fr) auto minmax(0,1fr)`) so 「运行中/等待中/总计」 is *truly* centered regardless of the title / button-group widths; `@media (max-width: 720px)` keeps the form `.grid` two-column (all short numeric fields) but turns `.actions` into a `1fr 1fr` (2×2) grid — the button labels are long — and moves the `h2` button group to its own full-width row via `grid-template-areas` (`.btn-group` is a segmented control: `inline-flex` + 1px gap, rounded only on the outer corners).
- **Failure rendering (`taskCard.setError()`)**: `applySnapshot()` renders `snap.error` into an inline `.task-error` block whenever `status === "error"` — this is the *only* path an instantly-failed task can take, because `refresh()` subscribes streams only for `running` tasks, so a task that is already terminal never gets an event replay. `eventStream` routes the live `status`/`error` event through the same function, and both paths are idempotent (`lastError` guard) so the 2s poll doesn't duplicate the log line.
- **Batch import carries the upload options (`collectUploadOptions()`)**: `importBaseTask()` builds each task's baseline from `collectRequest()` plus a fresh `collectUploadOptions()` (never inheriting `shared.upload`, which only exists when 远程目录 is filled, so inheriting silently dropped `token` / `ondup` / `max_retries` / `delete_after_upload`); `parseImportText()` then overlays the per-line columns and assembles `upload{type:"yunpan", path:<line>}`. The preview shows the token source in three states — `token: 行内 X 行 + 表单` / `token: 表单` / `token: 仅 .env 兜底` — and the result line echoes the backend's `created[].token_source` (labelled 表单/行内 token), so "did my token get used?" is answered on screen.
- **Export tasks (`导出任务` → `openExportModal()` + `web/js/utils/exportTasks.js`)**: the button opens a small modal with one checkbox per task status (`EXPORT_STATUSES`: pending / running / done / error / cancelled, values matching the backend `TaskStatus` enum), each row showing how many tasks the snapshot holds in that status. Only 等待中 is pre-checked (the old behaviour); the 导出 button is enabled only when the selection matches at least one task, and the preview reads `已选 N 个任务 (已完成 1, 失败 1)`. The task list is fetched **once when the modal opens**, and both the preview counts and the downloaded file come from that same snapshot, so the number shown is the number exported; nothing survives a close. Export downloads `<status|tasks>-<epoch-ms>.txt` — one `文件名 URL` line per task, byte-for-byte the default `path url` shape `parseImportText()` accepts, so the file round-trips through 「选择 .txt 文件」 (clear the format box, or declare `path url`, first). The first field is `snapshot.upload` (the remote upload path) falling back to the **basename** of `snapshot.output` (a finished task's `output` is the local absolute result path and must never land in the txt as a remote dir), with whitespace collapsed to `_` to keep the two-field line unambiguous. Built client-side via `Blob` + `URL.createObjectURL`, no backend endpoint. Tokens are deliberately never written into the txt.
- **Cancel all pending (`取消全部等待中` → `cancelAllPending()`)**: confirms the count from a fresh `/api/tasks` snapshot, then makes one `POST /api/tasks/cancel-pending` call and applies the returned ids (`taskCard.setStatus()`) before `refresh()`. Deliberately **not** N × `cancelTask()` — a 500-task batch would otherwise fire 500 requests. `running` tasks are intentionally excluded (they'd need the `CancelHook` path one by one, still available via the per-card 取消 button).

## Legacy Wrapper scripts

All wrappers pass `"$@"` through to `m3u8_downloader.py`.

## Key implementation details

- **Segment filtering (`--segments`)**: `_parse_segment_ranges()` is the single parser — `"0,3,5"` singles, `"10-20"` inclusive range, `"1600-"` from 1600 to the last segment, empty/absent = no filter. Invalid items (`"abc"`, `"20-10"`, `"-5"`) are warned about and skipped rather than failing the run; `_apply_segment_filter()` then clips ranges at the tail, drops out-of-range starts with a warning, and raises `M3U8DownloadError` only when nothing is selected. `M3U8Segment.index` keeps the original playlist position, so segment filenames / merge order / derived IV are unaffected by filtering. The API and web form pass the string through unchanged (no separate validation layer).
- **`playlist.m3u8` is always the complete playlist**: `run()` snapshots `HookContext.full_playlist` (a `replace()` copy of `M3U8Playlist` with the same segment list) **before** `_apply_segment_filter()` mutates `playlist.segments`, and `YunpanUploadHook.on_playlist_parsed()` uploads `full_playlist` (falling back to `ctx.playlist`), logging `(完整 N 个片段, 本次下载 M 个)` when they differ. `ctx.playlist` stays the filtered list — progress/journal hooks keep reporting only the segments actually downloaded. Rationale: batches sharing one remote prefix would otherwise each overwrite the remote manifest with a manifest covering only their own segments (segment filenames use the original index, so one full manifest serves every batch).
- **M3U8 parsing**: `_parse_playlist()` handles `#EXT-X-KEY` with a regex, tracks stateful current_key across segments. Supports METHOD=AES-128, METHOD=NONE. A playlist whose only content is `#EXT-X-STREAM-INF` + URI pairs is a *master playlist* (`is_master`), not an empty one.
- **Master playlist / resolution cap**: `run()` resolves a master playlist once (`_resolve_master_playlist()`) — it picks a variant, fetches that variant's m3u8, re-points `config.m3u8_source` at it, and continues the normal pipeline. Without `--resolution` it picks the highest by `(pixels, bandwidth)` (`_select_best_variant()`); with `--resolution` (`_select_variant_by_limit()`) it first filters to variants with a known `RESOLUTION` inside the limit — `height <= max_height` **and** (`max_width is None` or `width <= max_width`) — then takes the highest of those. **No variant inside the limit is an error, not a silent downgrade** (`M3U8DownloadError` listing the available resolutions); variants that carry only `BANDWIDTH` make the cap unenforceable, so it warns and falls back to bandwidth. The cap is parsed once in `__init__`, so a malformed value fails before any network I/O. A single-quality playlist has no variant to filter — the cap is logged as ignored.
- **IV calculation**: explicit `IV=0x...` from KEY tag, or `struct.pack(">Q", media_sequence + i).rjust(16, b"\x00")`.
- **Decryption**: `_decrypt()` static method — AES-128-CBC + PKCS7 unpadding. Done in `_download_single()` right after download, so segments on disk are already plaintext.
- **Key caching**: `_load_keys()` caches key bytes by URI — same key URI only downloaded once.
- **Base URL resolution**: prioritized: `--base_url` arg → auto-derived from m3u8 URL → error.
- **Progress**: uses `tqdm` if importable, falls back to text progress every 100 segments.
- **Logging**: all CLI output goes through `log()` (defined in `m3u8_downloader.py`, re-exported by `api_server.py`; `pan_upload.py` keeps its own copy to stay importable standalone) which prefixes `[yyyy-MM-dd HH:mm:ss]` and flushes — no bare `print()` for messages. `ProgressBar.write` / `pan_upload.log_tqdm` use `tqdm.write` with the same prefix so progress bars aren't torn. `api_server` also passes a timestamped `log_config` to `uvicorn.run` (uvicorn's defaults have no `asctime`). Format constant: `LOG_TIME_FORMAT`.
- **Retry**: each segment retries with 1s/2s/3s backoff before reporting failure.
