"""Validate the staged native panel before stopping an existing installation."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import zipfile

RUNTIME = (
    "app/access.py", "app/server.py", "app/policy.py", "app/networks.py",
    "app/diagnostics.py", "app/static/diagnostics.js", "app/portmap.py", "app/control.py", "app/quality.py", "app/login_security.py", "app/transport.py",
    "app/easytier_runtime.py", "app/static/index.html", "app/static/app.js",
    "app/static/operations.js", "app/static/portmap.js", "app/static/qr.js", "app/static/style.css", "app/static/logo.svg",
    "agent/agent.py", "agent/windows.py", "agent/ws.zip", "scripts/panel-common.sh",
    "scripts/panel.py", "scripts/panel_service.py", "scripts/release_payload.py",
    "scripts/upgrade.sh", "scripts/backup-db.py", "scripts/node.py", "scripts/install-windows.ps1",
    "deploy/Caddyfile", "deploy/systemd/easytier-panel.service.in", "deploy/systemd/easytier-agent.service",
    "upgrade-online.sh", "start.sh", "stop.sh", "status.sh", "uninstall.sh",
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_runtime(root):
    for name in RUNTIME:
        path = root/name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size, f"缺少或无法使用发行文件 {name}")
        if name.endswith(".py"):
            try:
                compile(path.read_bytes(), name, "exec")
            except SyntaxError as exc:
                raise ValueError(f"发行文件 {name} 语法错误，行 {exc.lineno}") from exc
    try:
        with zipfile.ZipFile(root/"agent/ws.zip") as ws:
            require("websockets/sync/server.py" in ws.namelist() and ws.testzip() is None, "WebSocket 组件不完整")
    except zipfile.BadZipFile as exc:
        raise ValueError("WebSocket 组件损坏") from exc
    line = (root/"VERSION").read_text(encoding="utf-8").partition("\n")[0].strip()
    match = re.fullmatch(r"easytier-panel v([0-9]+\.[0-9]+\.[0-9]+)", line)
    require(match, "新版发行文件 VERSION 格式错误")
    version = match[1]
    for file, key in (("app/server.py", "APP_VERSION"), ("agent/agent.py", "VERSION")):
        source = (root/file).read_text(encoding="utf-8")
        require(f'{key} = "{version}"' in source.splitlines(), f"{file} 与 VERSION 版本不符")
    return version


def copy_bundle(source, destination, version):
    """Copy only the exact archives referenced by this catalog, ignoring old hashes."""
    catalog = source/"catalog.json"
    require(catalog.is_file() and not catalog.is_symlink(), "缺少内置包清单")
    destination.mkdir()
    shutil.copyfile(catalog, destination/"catalog.json")
    data = json.loads((destination/"catalog.json").read_bytes())
    packages = data.get("packages") if isinstance(data, dict) else None
    require(isinstance(packages, list) and packages, "无效或空的内置包清单")
    targets = set()
    for item in packages:
        require(isinstance(item, dict), "内置包清单条目无效")
        sha, target, tag = (item.get(k) for k in ("sha256", "target", "tag"))
        require(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha), "内置包 SHA-256 无效")
        require(isinstance(target, str) and target and target not in targets, "内置包架构缺失或重复")
        require(isinstance(tag, str) and tag and item.get("version")==f"{version}-et-{tag}",
                f"{target} 内置节点包版本与面板版本不匹配")
        targets.add(target)
        archive = source/(sha+".tar.gz")
        require(archive.is_file() and not archive.is_symlink() and archive.stat().st_size==item.get("size_bytes"),
                f"{target} 内置节点包缺失或大小不符")
        output = destination/archive.name
        shutil.copyfile(archive, output)
        with output.open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest()==sha, f"{target} 内置节点包校验失败")
    return targets


if __name__=="__main__":
    # The public release includes every supported Linux target.
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root/"app"))
    from easytier_runtime import TARGETS
    stage = Path(sys.argv[1])
    try:
        version = check_runtime(stage)
        require(stage.name=="easytier-panel-v"+version, "打包名称与 VERSION 不符")
        require(copy_bundle(root/"bundle", stage/"bundle", version)==set(TARGETS), "发行包缺少 Linux 架构或架构不符")
    except (OSError, ValueError) as exc:
        raise SystemExit(f"打包检查失败，{exc}") from exc
