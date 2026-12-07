#!/usr/bin/env bash
# 重启 m3u8 API 服务
#
# 用法:
#   ./scripts/restart.sh                  # 后台重启 (有任务进行中被拒绝, 不会重启)
#   ./scripts/restart.sh foreground       # 前台重启 (等同 -f / --foreground, 透传给 start.sh)
#   ./scripts/restart.sh --force          # 有任务进行中也强制重启 (只透传给 stop.sh)
#   ./scripts/restart.sh --force foreground   # 两者可叠加
#
# stop.sh 拒绝停止 (exit 1) 时本脚本直接退出, 不启动, 也不会顶掉正在跑的实例.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --force 只给 stop.sh, 其余参数原样给 start.sh (它们都是无空格的开关, 用空格拼接避免了
# 空数组展开在 bash 3.2 + set -u 下的报错)
STOP_ARG=""
START_ARGS=""
for arg in "$@"; do
    case "$arg" in
        --force) STOP_ARG="--force" ;;
        *) START_ARGS="${START_ARGS:+$START_ARGS }$arg" ;;
    esac
done

echo "==> stop"
# shellcheck disable=SC2086
if ! "$SCRIPT_DIR/stop.sh" $STOP_ARG; then
    echo "[restart] 停止被拒绝, 未重启 (任务还在跑; 确需重启请加 --force)" >&2
    exit 1
fi

# 短暂等待端口释放
sleep 1

echo "==> start"
# shellcheck disable=SC2086
exec "$SCRIPT_DIR/start.sh" $START_ARGS
