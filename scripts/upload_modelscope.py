"""把 LCSAY 用的那个 GGUF 原样镜像到 ModelScope（国内 CDN）。

只做四件事：核对字节数与 SHA-256（对不上直接退出）、把 docs/modelscope/ 下的
Apache-2.0 合规文件 + GGUF（硬链接，不复制 811 MiB）拼到 staging、确保仓库存在、
上传。

不做重新量化、不改文件名、不删 LICENSE/NOTICE —— 上游是 Apache-2.0，
再分发合法，但 §4 的四条义务必须随附（见 docs/modelscope/ATTRIBUTION.md）。

Token：`--token`、环境变量 `MODELSCOPE_API_TOKEN`/`MODELSCOPE_TOKEN`（用户级或系统级都行），
或先跑过 `modelscope login`。
在 https://modelscope.cn/my/myaccesstoken 生成。

用法（`--size 1.7b` 传大的那个，默认 0.6b）：
    python scripts/upload_modelscope.py --dry-run        # 只核对 + 拼 staging
    python scripts/upload_modelscope.py                  # 真的传
    python scripts/upload_modelscope.py --repo 某人/Qwen3-ASR-0.6B-gguf
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lcsay.models import QWEN3_KEYS, Qwen3Model, qwen3_model

COMPLIANCE = ("README.md", "ATTRIBUTION.md", "LICENSE", "NOTICE")
ENDPOINT = "https://modelscope.cn"


def say(msg: str) -> None:
    print(msg, flush=True)


# Windows 控制台默认 GBK/cp1252，中文会炸；先切成 UTF-8
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def find_model(explicit: str | None, spec: Qwen3Model) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    candidates = [
        Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        / "LCSAY" / "models" / spec.file,
        Path.home() / ".cache" / "huggingface" / "hub"
        / ("models--" + spec.repo.replace("/", "--")) / "snapshots",
    ]
    for item in candidates:
        if item.is_file() and item.stat().st_size == spec.size:
            return item
        if item.is_dir():
            for hit in sorted(item.rglob(spec.file)):
                if hit.stat().st_size == spec.size:
                    return hit
    return candidates[0]


def verify(model: Path, spec: Qwen3Model) -> str:
    if not model.is_file():
        raise SystemExit(f"找不到模型：{model}\n先在程序里点『下载模型』，或用 --model 指定。")
    size = model.stat().st_size
    if size != spec.size:
        raise SystemExit(f"字节数不对：{size} != {spec.size}。这不是同一份文件，拒绝上传。")
    say(f"[1/3] 核对 SHA-256（{size / 1048576:.0f} MiB，几秒）…")
    digest = sha256_of(model)
    if digest != spec.sha256:
        raise SystemExit(f"SHA-256 不匹配：{digest}\n期望：{spec.sha256}\n拒绝上传。")
    say(f"      一致：{digest}")
    return digest


def stage(model: Path, stage_dir: Path, spec: Qwen3Model) -> Path:
    shared = Path(__file__).resolve().parents[1] / "docs" / "modelscope"
    own = shared if spec.key == QWEN3_KEYS[0] else shared / spec.key
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True)
    for name in COMPLIANCE:
        src = shared / name if name == "LICENSE" else own / name     # 许可证全文两边一样
        if not src.is_file():
            raise SystemExit(f"缺合规文件：{src}")
        shutil.copy2(src, stage_dir / name)
    target = stage_dir / spec.file
    try:
        os.link(model, target)           # 同卷硬链接：不占第二份 811 MiB
        how = "硬链接"
    except OSError:
        shutil.copy2(model, target)      # 跨卷只能复制
        how = "复制"
    say(f"[2/3] staging 就绪（{how}）：{stage_dir}")
    for item in sorted(stage_dir.iterdir()):
        say(f"      {item.name:24s} {item.stat().st_size:>12,d}")
    return target


def windows_env(name: str) -> str:
    """Windows 上刚用 setx 设的变量不会进已开的进程，只能去注册表读。不打印值。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    places = [
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ]
    for root, path in places:
        try:
            with winreg.OpenKey(root, path) as key:
                value, _kind = winreg.QueryValueEx(key, name)
        except OSError:
            continue
        if value:
            return str(value).strip()
    return ""


TOKEN_NAMES = ("MODELSCOPE_API_TOKEN", "MODELSCOPE_TOKEN", "MODELSCOPE_SDK_TOKEN")


def resolve_token(token: str | None) -> str:
    value = (token or "").strip()
    if value:
        return value
    for name in TOKEN_NAMES:
        value = (os.environ.get(name) or windows_env(name) or "").strip()
        if value:
            return value
    try:
        from modelscope.hub.api import ModelScopeConfig
        cookies = ModelScopeConfig.get_cookies()
    except Exception:  # noqa: BLE001
        cookies = None
    if cookies:
        for cookie in cookies:
            if cookie.name == "m_session_id" and cookie.value:
                return cookie.value
    raise SystemExit(
        "没有 ModelScope 凭证。去 https://modelscope.cn/my/myaccesstoken 生成一个，然后\n"
        "  set MODELSCOPE_API_TOKEN=<token>   或  加 --token <token>\n"
        "（本机 ~/.modelscope/credentials 里只有一个 SDK 自己生成的 session 文件，不是 token）")


def whoami(token: str) -> str:
    """token 当 m_session_id 用（SDK 就是这么发的）。/users/me 常年 400，用 /users/info。"""
    headers = {"Cookie": f"m_session_id={token}", "Content-Type": "application/json"}
    last = ""
    for path, field in (("/api/v1/users/info", "user_name"),
                        ("/api/v1/users/me", "Username")):
        try:
            request = urllib.request.Request(f"{ENDPOINT}{path}", headers=headers)
            with urllib.request.urlopen(request, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:          # noqa: BLE001 - 换下一个接口
            last = f"{path}: {exc}"
            continue
        if not payload.get("Success", True):
            last = f"{path}: {payload.get('Message')}"
            continue
        data = payload.get("Data") or {}
        name = data.get(field) or data.get("user_name") or data.get("Username")
        if name:
            return str(name)
        last = f"{path}: 没有用户名字段"
    raise SystemExit(f"token 无效或接口变了（{last}）")


def main() -> int:
    parser = argparse.ArgumentParser(description="把 GGUF 原样镜像到 ModelScope")
    parser.add_argument("--size", choices=QWEN3_KEYS, default=QWEN3_KEYS[0], help="传哪个模型")
    parser.add_argument("--repo", help="仓库名 owner/name；默认 <你的用户名>/<上游仓库名>")
    parser.add_argument("--model", help="本机 GGUF 路径；默认到 LCSAY 的模型文件夹里找")
    parser.add_argument("--stage", help="staging 目录；默认 %TEMP%/lcsay-modelscope")
    parser.add_argument(
        "--token",
        help="ModelScope access token（或用 MODELSCOPE_API_TOKEN / MODELSCOPE_TOKEN）")
    parser.add_argument("--dry-run", action="store_true", help="只核对 + 拼 staging，不上传")
    args = parser.parse_args()

    say("")
    say("  LCSAY -> ModelScope 镜像上传")
    spec = qwen3_model(args.size)
    model = find_model(args.model, spec)
    say(f"  模型：{model}")
    verify(model, spec)
    stage_dir = (
        Path(args.stage).expanduser() if args.stage
        else Path(tempfile.gettempdir()) / f"lcsay-modelscope-{spec.key}"
    )
    stage(model, stage_dir, spec)

    if args.dry_run:
        say("[3/3] --dry-run：没有上传。")
        return 0

    token = resolve_token(args.token)
    user = whoami(token)
    name = spec.repo.split("/")[1]
    repo = args.repo or f"{user}/{name}"
    say(f"[3/3] 登录为 {user}，仓库 {repo}，开始上传（{spec.size / 1048576:.0f} MiB）…")

    from modelscope.hub.api import HubApi

    api = HubApi()
    api.login(token)
    try:
        api.create_model(repo, visibility=5, license="Apache License 2.0",
                         original_model_id="Qwen/" + name.removesuffix("-gguf"))
        say(f"      已创建仓库 {repo}（public）")
    except Exception as exc:              # 已存在 / 无权限差异都允许继续试上传  # noqa: BLE001
        say(f"      仓库已存在或无需创建：{str(exc)[:160]}")
    info = api.upload_folder(
        repo_id=repo, folder_path=stage_dir, path_in_repo="",
        commit_message=f"mirror of {spec.repo} (apache-2.0, unmodified)", token=token,
    )
    say(f"      上传完成：{info}")
    say("")
    say(f'做完这步再改代码：src/lcsay/models.py 里 {spec.key} 那个模型的魔搭仓库填 "{repo}"')
    say("记得确认仓库可见性是「公开」，否则下载直链要登录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
