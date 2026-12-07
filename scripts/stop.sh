#!/usr/bin/env bash
# 停止由 start.sh 后台模式启动的 m3u8 API 服务 (对齐 movie_api 简化版).
#
# 用法:
#   ./scripts/stop.sh            # 有任务未结束 (running/pending) 时拒绝停止并给出清单
#   ./scripts/stop.sh --force    # 忽略未结束的任务, 照常停止
#
# 保护逻辑: 停之前先查 GET /api/tasks; 只要有 下载中(running) 或 等待中(pending) 的任务,
#           就打印清单并退出 1, 不发送任何信号. 任务注册表在内存里, 停服即全部丢失,
#           排在队列里的 pending 任务同样算数. 查不到任务状态 (服务无响应 / 无 python)
#           时只告警不阻止: 那种情形通常正是需要把服务停掉的情形.
#
# 流程: 读 run/server.pid → 先杀子进程再杀主进程 (SIGTERM) → 0.1s × 50 轮询 (5s)
#       → 超时 SIGKILL → 清理 pid 文件.
#
# 退出码: 0 已停止 / 本来就没运行; 1 有任务未结束被拒绝; 2 参数错误
#
# 环境变量 (测试用, 平时不用设):
#   HOST / PORT  查询任务状态用的地址 (优先级: 环境变量 > .env > 127.0.0.1:8000)
#   PID_FILE     覆盖 pid 文件路径
#
# 注意: start.sh foreground 前台实例不写 pid 文件, 不受本脚本管理 (用 Ctrl-C 停止).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PID_FILE="${PID_FILE:-$PROJECT_DIR/run/server.pid}"
ENV_FILE="${ENV_FILE:-$PROJECT_DIR/.env}"

# shellcheck disable=SC1091
source "$SCRIPT_DIR/_common.sh"

# ---- 参数: 只有 --force 一个开关 (不设 -f 短名, restart.sh 的 -f 是前台) ------
FORCE=0
for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        -h|--help)
            echo "用法: $SCRIPT_DIR/stop.sh [--force]"
            exit 0
            ;;
        *) echo "[error] 未知参数: $arg (无参=有任务就拒绝, --force=强制停止)" >&2; exit 2 ;;
    esac
done

# ---- 查询任务状态: 走本机 API, 输出 "<running> <pending>" 再逐行列活跃任务 -----
# 行格式: status \t id \t done/total \t input ; 超过 5 行时补一行 more \t 剩余数
# 返回非 0 = 查不到 (服务没起 / 没响应), 调用方按"不知道"处理, 不阻止停止.
query_active_tasks() {
    local host port py url
    host="${HOST:-$(env_get HOST)}"
    case "$host" in 0.0.0.0|::|"[::]"|"") host="127.0.0.1" ;; esac
    port="${PORT:-$(env_get PORT)}"
    port="${port:-8000}"
    url="http://${host}:${port}/api/tasks"

    py="$PROJECT_DIR/.venv/bin/python"
    [[ -x "$py" ]] || py="$(command -v python3 || true)"
    [[ -n "$py" ]] || return 1

    TASKS_URL="$url" "$py" - <<'PY'
import json, os, sys, time, urllib.request

url = os.environ["TASKS_URL"]
# 本机请求不走代理: 环境里的 http_proxy 会让 127.0.0.1 也绕一圈
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

tasks = None
for attempt in (1, 2):          # 一次重试, 抵掉偶发抖动; 服务真的没起就快速失败
    try:
        with opener.open(url, timeout=3) as resp:
            data = json.load(resp)
        # 真实接口是 {"tasks": [...]}; 裸数组写法一并容忍
        tasks = data.get("tasks", []) if isinstance(data, dict) else data
        break
    except Exception as exc:
        if attempt == 2:
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            raise SystemExit(1)
        time.sleep(0.5)

active = [t for t in tasks if t.get("status") in ("running", "pending")]
running = sum(1 for t in active if t.get("status") == "running")
print(f"{running} {len(active) - running}")
rows = [
    "\t".join((
        t.get("status", ""),
        str(t.get("id", "")),
        f'{t.get("done", 0)}/{t.get("total", 0)}',
        str(t.get("input", "")),
    ))
    for t in active
]
for row in rows[:5]:
    print(row)
if len(rows) > 5:
    print(f"more\t{len(rows) - 5}\t\t")
PY
}

# ---- 服务是否在跑: 不在跑就直接结束 (也省掉一次 HTTP 查询) -------------------
if [[ ! -f "$PID_FILE" ]]; then
    echo "[stop] 未找到 $PID_FILE, 服务可能未在运行"
    exit 0
fi

PID="$(cat "$PID_FILE" 2>/dev/null || true)"
if [[ -z "$PID" ]] || ! kill -0 "$PID" 2>/dev/null; then
    echo "[stop] 服务未在运行 (PID: ${PID:-未知})"
    rm -f "$PID_FILE"
    exit 0
fi

QUERY_OK=1
ACTIVE="$(query_active_tasks)" || { QUERY_OK=0; ACTIVE="0 0"; }

SUMMARY="${ACTIVE%%$'\n'*}"
RUNNING="${SUMMARY%% *}"
PENDING="${SUMMARY##* }"
ACTIVE_TOTAL=$((RUNNING + PENDING))

# ---- 保护判定: 有未结束的任务就到此为止 (不发信号, 不动 pid 文件) -------------
if [[ "$QUERY_OK" != "1" ]]; then
    echo "[warn] 查不到任务状态 (服务无响应?), 无法确认是否有下载在进行, 直接停止"
elif [[ "$FORCE" == "1" && "$ACTIVE_TOTAL" -gt 0 ]]; then
    echo "[stop] --force: 忽略 $ACTIVE_TOTAL 个未结束的任务 (下载中 $RUNNING, 等待中 $PENDING)"
elif [[ "$ACTIVE_TOTAL" -gt 0 ]]; then
    echo "[stop] 有任务未结束: 下载中 $RUNNING, 等待中 $PENDING — 已拒绝停止" >&2
    while IFS=$'\t' read -r st id prog input; do
        case "$st" in
            running|pending) printf '        %-8s %-10s %8s  %s\n' "$st" "$id" "$prog" "$input" >&2 ;;
            more) printf '        ... 另有 %s 个任务\n' "$id" >&2 ;;
        esac
    done < <(printf '%s\n' "$ACTIVE" | tail -n +2)
    echo >&2
    echo "  强制停止 (会中断正在下载的分片, 任务记录一并丢失):" >&2
    echo "      $SCRIPT_DIR/stop.sh --force" >&2
    echo "  或先在页面上取消任务, 等下载结束后再停." >&2
    exit 1
fi

# ---- 停止 --------------------------------------------------------------------
echo "[stop] 停止服务 PID: $PID"

# 先停子进程再停主进程, 避免主进程退出后端口仍被子进程占用
pkill -TERM -P "$PID" 2>/dev/null || true
kill -TERM "$PID" 2>/dev/null || true

for _ in $(seq 1 50); do
    if ! kill -0 "$PID" 2>/dev/null; then
        break
    fi
    sleep 0.1
done

if kill -0 "$PID" 2>/dev/null; then
    echo "[stop] 优雅停止超时 (5s), 强制结束"
    pkill -KILL -P "$PID" 2>/dev/null || true
    kill -KILL "$PID" 2>/dev/null || true
fi

rm -f "$PID_FILE"
echo "[stop] 已停止"
exit 0
