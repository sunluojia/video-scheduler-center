#!/bin/sh
# 装了 Xvfb（带 crawl 角色的镜像）就先开一块虚拟屏幕，等它就绪再启动节点；
# 节点用 exec 接管进程，容器停止时直接收到 SIGTERM，先撤下节点再退出。
set -eu

if command -v Xvfb >/dev/null; then
    ready=$(mktemp)
    Xvfb -displayfd 3 -screen 0 1920x1080x24 -nolisten tcp 3>"$ready" &
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        [ -s "$ready" ] && break
        sleep 1
    done
    [ -s "$ready" ] || { echo "虚拟屏幕 Xvfb 没有启动起来" >&2; exit 1; }
    DISPLAY=":$(cat "$ready")"
    export DISPLAY
    rm -f "$ready"
fi

exec "$@"
