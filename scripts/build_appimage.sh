#!/usr/bin/env bash
# 打 Linux 的 AppImage：dist/LCSAY-<版本>-x86_64.AppImage。
# 设了 LCSAY_BUILD_LABEL 就用它代替文件名里的版本号（测试包用，免得被当成正式版）。
#
#   PYTHON=.venv/bin/python scripts/build_appimage.sh
#
# 在哪个系统上打，就只能在同样新或更新的系统上跑（glibc 向后不兼容），
# 给别人用的要在 Ubuntu 22.04 上打，CI 就是这样。
set -euo pipefail
cd "$(dirname "$0")/.."
python="${PYTHON:-python}"

# AppImage 的启动头（静态链接，用户不用另装 libfuse2）。换版本时两行一起改
runtime_url=https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
runtime_sha256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d

version="$("$python" -c 'import re; print(re.search(r"__version__ = \"(.+?)\"", open("src/lcsay/__init__.py", encoding="utf-8").read())[1])')"
work="$PWD/build/appimage"
app="$work/AppDir"
out="$PWD/dist/LCSAY-${LCSAY_BUILD_LABEL:-$version}-x86_64.AppImage"

"$python" -m PyInstaller --noconfirm --clean --log-level WARN lcsay-linux.spec

# 截屏和 VR 用到时才加载，漏带了启动时看不出来
for part in QtDBus.abi3.so Qt/plugins/xcbglintegrations/libqxcb-glx-integration.so; do
    [ -f "dist/LCSAY/_internal/PySide6/$part" ] || { echo "包里缺 $part"; exit 1; }
done

rm -rf "$app"
mkdir -p "$app/usr/lib"
cp -r dist/LCSAY "$app/usr/lib/lcsay"
cp packaging/lcsay.desktop "$app/"
cp assets/brand/lcsay-icon.svg "$app/lcsay.svg"
ln -s lcsay.svg "$app/.DirIcon"
ln -s usr/lib/lcsay/LCSAY "$app/AppRun"

runtime="$work/runtime-$runtime_sha256"
[ -f "$runtime" ] || curl -fsSL --retry 3 -o "$runtime" "$runtime_url"
echo "$runtime_sha256  $runtime" | sha256sum --check --quiet

mksquashfs "$app" "$work/app.squashfs" -root-owned -noappend -comp zstd -quiet -no-progress
cat "$runtime" "$work/app.squashfs" > "$out"
chmod +x "$out"
echo "打好了：$out（$(du -m "$out" | cut -f1) MB）"
