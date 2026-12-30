#!/usr/bin/env bash
# 把打好的 AppImage 真跑一遍：能启动、窗口出得来、再开一个会让位、子进程用的是系统的库。
#
#   scripts/smoke_appimage.sh dist/LCSAY-1.7.2-x86_64.AppImage
#
# 要有 DISPLAY（没有桌面就用 xvfb-run）。数据目录全新，不联网、不往统计里添新安装。
set -euo pipefail
image="$(realpath "$1")"
home="$(mktemp -d /tmp/lcsay-smoke-XXXXXX)"
[ -n "$home" ] || { echo "临时目录为空"; exit 9; }
export LCSAY_HOME="$home" LCSAY_UPDATE_HOME=none
export APPIMAGE_EXTRACT_AND_RUN="${APPIMAGE_EXTRACT_AND_RUN:-}"
[ -n "$APPIMAGE_EXTRACT_AND_RUN" ] || unset APPIMAGE_EXTRACT_AND_RUN
first=""
trap '[ -z "$first" ] || kill "$first" 2>/dev/null || true; sleep 0.5; rm -rf "$home"' EXIT

fail() { echo "没通过：$1"; tail -n 40 "$home"/*.log "$home"/logs/*.log 2>/dev/null || true; exit 1; }

"$image" --version || fail "--version"
QT_QPA_PLATFORM=offscreen timeout 60 "$image" --smoke-ui -v > "$home/smoke.log" 2>&1 || fail "--smoke-ui"
grep -q "界面已就绪" "$home/smoke.log" || fail "界面没起来"
if grep -E "cannot open shared object|undefined symbol|PortAudio library not found" "$home/smoke.log"; then
    fail "有库没加载上"
fi

"$image" > "$home/first.log" 2>&1 &
first=$!
for _ in $(seq 60); do
    grep -qs '"started"\|已启动\|"ok"' "$home/startup.json" && break
    kill -0 "$first" 2>/dev/null || fail "正式启动后自己退了"
    sleep 1
done
cat "$home/startup.json" || fail "60 秒内窗口没出来"; echo

app_pid="$(pgrep -f "/lcsay/LCSAY|AppRun" | while read -r pid; do
    tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | grep -qx "LCSAY_HOME=$home" && echo "$pid"
done | tail -1)"
grep -q libqxcb "/proc/$app_pid/maps" || fail "没走 X11"

timeout 30 "$image" > "$home/second.log" 2>&1 || fail "第二个没有让位"
kill -0 "$first" 2>/dev/null || fail "第一个被带走了"
echo "AppImage 冒烟检查通过"
