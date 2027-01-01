"""Package and synchronize verified EasyTier releases for node installation."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

REPO_URL = "https://github.com/EasyTier/EasyTier"
RELEASES_API = "https://api.github.com/repos/EasyTier/EasyTier/releases"
TARGETS = {
    "x86_64-unknown-linux-gnu": ("x86_64", 2, 62),
    "aarch64-unknown-linux-gnu": ("aarch64", 2, 183),
    "armv7-unknown-linux-gnueabihf": ("armv7hf", 1, 40),
}
CHANNELS = ("stable", "preview")
TAG = re.compile(r"v\d+\.\d+\.\d+(?:[-.][A-Za-z0-9][A-Za-z0-9.-]{0,39})?")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_ASSET = 100 * 1024 * 1024
MAX_BINARY = 96 * 1024 * 1024
MAX_MANAGED_BYTES = 512 * 1024 * 1024
SYNC_INTERVAL = 6 * 60 * 60
DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
LAUNCHER = b"""#!/bin/bash
dir="$(cd "$(dirname "$0")/.." && pwd)"
python="$dir/python3"
if [[ ! -x "$python" ]]; then python=/usr/bin/python3; fi
exec "$python" -I -B "$dir/agent.py" "$@"
"""


class GitHubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urllib.parse.urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in DOWNLOAD_HOSTS:
            raise ValueError("GitHub 下载重定向到了意外地址")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def github_open(url: str, accept: str):
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "easytier-panel"})
    return urllib.request.build_opener(GitHubRedirect()).open(request, timeout=30)


def release_for(channel: str) -> dict:
    url = f"{RELEASES_API}/latest" if channel == "stable" else f"{RELEASES_API}?per_page=30"
    with github_open(url, "application/vnd.github+json") as response:
        data = json.loads(response.read(8 * 1024 * 1024))
    releases = [data] if channel == "stable" else data
    for item in releases:
        if not item["draft"] and item["prerelease"] == (channel == "preview") and TAG.fullmatch(item["tag_name"]):
            return item
    raise ValueError("没有找到符合通道要求的官方版本")


def assets_for(release: dict) -> dict:
    tag = release["tag_name"]
    if not TAG.fullmatch(tag):
        raise ValueError("版本标签无效")
    listed = {a["name"]: a for a in release["assets"]}
    result = {}
    for target, (arch, _, _) in TARGETS.items():
        name = f"easytier-linux-{arch}-{tag}.zip"
        if name not in listed:
            continue
        item = listed[name]
        url = f"{REPO_URL}/releases/download/{tag}/{name}"
        digest = item.get("digest") or ""
        size = item["size"]
        if item["browser_download_url"] != url or not digest.startswith("sha256:") or not DIGEST.fullmatch(digest[7:]):
            raise ValueError(f"{name} 缺少可信的 GitHub SHA-256")
        if type(size) is not int or not 0 < size <= MAX_ASSET:
            raise ValueError(f"{name} 的附件大小超出限制")
        result[target] = {"url": url, "digest": digest[7:], "size": size}
    if not result:
        raise ValueError("此版本没有匹配的 Linux Core/CLI 附件")
    return result


def download(asset: dict, output: Path) -> None:
    size = 0
    started = time.monotonic()
    with github_open(asset["url"], "application/octet-stream") as response, output.open("wb") as stream:
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > asset["size"] or time.monotonic() - started > 180:
                raise ValueError("GitHub 下载超出大小或时间限制")
            stream.write(chunk)
    if size != asset["size"]:
        raise ValueError("GitHub 下载长度不符")


def file_sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def archive_file(tar, name: str, source, length: int, mode: int = 0o644) -> None:
    member = tarfile.TarInfo(f"easytier-agent/{name}")
    member.size = length
    member.mode = mode
    tar.addfile(member, source)


def create_package(archive: Path, sha: str, target: str, tag: str, version: str, root: Path, output: Path) -> dict:
    if not TAG.fullmatch(tag) or not DIGEST.fullmatch(sha) or archive.stat().st_size > MAX_ASSET or file_sha(archive) != sha:
        raise ValueError("官方附件 SHA-256 校验失败")
    _, elf_class, machine = TARGETS[target]
    source = f"{REPO_URL}/archive/refs/tags/{tag}.tar.gz"
    manifest = {
        "version": f"{version}-et-{tag}", "target": target, "has_core": True, "has_cli": True,
        "core_version": tag, "cli_version": tag, "upstream_sha256": sha, "source_url": source,
    }
    with zipfile.ZipFile(archive) as zf, tempfile.TemporaryDirectory(dir=output.parent) as temp:
        if len(zf.infolist()) > 64:
            raise ValueError("官方附件文件数量超出限制")
        binaries = {}
        for binary in ("easytier-core", "easytier-cli"):
            candidates = [z for z in zf.infolist() if PurePosixPath(z.filename).name == binary and not z.is_dir()]
            if len(candidates) != 1:
                raise ValueError(f"官方附件应包含一份 {binary}")
            entry = candidates[0]
            mode = entry.external_attr >> 16
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG) or not 20 <= entry.file_size <= MAX_BINARY:
                raise ValueError(f"{binary} 的类型或大小无效")
            dest = Path(temp) / binary
            with zf.open(entry) as src, dest.open("wb") as dst:
                header = src.read(20)
                if header[:6] != b"\x7fELF" + bytes((elf_class, 1)) or int.from_bytes(header[18:20], "little") != machine:
                    raise ValueError(f"{binary} 与 {target} 架构不匹配")
                dst.write(header)
                shutil.copyfileobj(src, dst, 1024 * 1024)
            binaries[binary] = dest
            manifest[binary.removeprefix("easytier-") + "_sha256"] = file_sha(dest)
        with output.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w|") as tar:
            for name, src in binaries.items():
                with src.open("rb") as stream:
                    archive_file(tar, f"bin/{name}", stream, src.stat().st_size, 0o755)
            assets = {
                "agent.py": root / "agent/agent.py",
                "ws.zip": root / "agent/ws.zip",
                "systemd/easytier-agent.service": root / "deploy/systemd/easytier-agent.service",
                "licenses/LGPL-3.0.txt": root / "docs/licenses/LGPL-3.0.txt",
                "licenses/GPL-3.0.txt": root / "docs/licenses/GPL-3.0.txt",
            }
            for name, src in assets.items():
                data = src.read_bytes()
                archive_file(tar, name, io.BytesIO(data), len(data))
            data_files = {
                "bin/easytier-agent": LAUNCHER,
                "manifest.json": json.dumps(manifest, separators=(",", ":")).encode(),
                "README.txt": f"EasyTier {tag} Core and CLI (LGPL-3.0). Corresponding source: {source}\n".encode(),
            }
            for name, data in data_files.items():
                archive_file(tar, name, io.BytesIO(data), len(data), 0o755 if name.startswith("bin/") else 0o644)
    return {
        "target": target, "tag": tag, "version": manifest["version"], "asset_sha": sha,
        "sha256": file_sha(output), "size_bytes": output.stat().st_size,
        "file_name": f"easytier-agent-{manifest['version']}-{target}.tar.gz",
    }


def write_json(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


class RuntimePackages:
    def __init__(self, directory: Path, root: Path, version: str):
        self.directory = directory
        self.root = root
        self.version = version
        self.limit = MAX_MANAGED_BYTES
        self.seed = root / "bundle"
        self.state_path = directory / "settings.json"
        self.lock = threading.RLock()
        self.running = False

    def _read_state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except FileNotFoundError:
            return {"enabled": False, "channel": "stable", "active": {}, "entries": {}, "checks": {}}

    def _bundled(self) -> list[dict]:
        try:
            return json.loads((self.seed / "catalog.json").read_text())["packages"]
        except FileNotFoundError:
            return []

    def _current(self, data: dict) -> list[dict]:
        channel = data["channel"]
        bundled = {
            row["sha256"]: row for row in self._bundled()
            if (self.seed / (row["sha256"] + ".tar.gz")).is_file()
        }
        result = {row["target"]: {**row, "source": "bundled"} for row in bundled.values()}
        for target, sha in data["active"].get(channel, {}).items():
            row = bundled.get(sha)
            if row is None and (self.directory / (sha + ".tar.gz")).is_file():
                row = data["entries"].get(sha)
            # A panel patch does not invalidate a previously selected runtime.
            # Installers and remote upgrades source Agent files from the panel.
            if row and row["target"] == target:
                result[target] = {**row, "source": channel}
        return list(result.values())

    def status(self) -> dict:
        with self.lock:
            data = self._read_state()
            return {
                "enabled": data["enabled"], "channel": data["channel"], "running": self.running,
                "packages": self._current(data), "check": data["checks"].get(data["channel"], {}),
                "interval_hours": SYNC_INTERVAL // 3600,
            }

    def lookup(self, target: str, expected_sha: str) -> tuple[dict, Path] | None:
        with self.lock:
            data = self._read_state()
            for row in [*self._bundled(), *data["entries"].values()]:
                if row["target"] != target or row["sha256"] != expected_sha:
                    continue
                for directory in (self.directory, self.seed):
                    file = directory / (expected_sha + ".tar.gz")
                    if file.is_file():
                        return row, file
        return None

    def prune(self):
        """Keep both channels and honour installers pinned in the past hour."""
        with self.lock:
            if self.running or not self.state_path.is_file():
                return 0
            data = self._read_state()
            keep = {sha for targets in data["active"].values() for sha in targets.values()}
            now = time.time()
            expired = []
            changed = False
            for sha, row in data["entries"].items():
                if not DIGEST.fullmatch(sha) or sha in keep:
                    continue
                if "retired_at" not in row:
                    row["retired_at"] = now
                    changed = True
                elif now - row["retired_at"] > 3600:
                    expired.append(sha)
            if expired or changed:
                for sha in expired:
                    (self.directory/(sha+".tar.gz")).unlink(missing_ok=True)
                    del data["entries"][sha]
                write_json(self.state_path,data)
            return len(expired)

    def configure(self, enabled: bool, channel: str) -> None:
        with self.lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            data = self._read_state()
            changed = (enabled, channel) != (data["enabled"], data["channel"])
            data.update(enabled=enabled, channel=channel)
            write_json(self.state_path, data)
        if enabled and changed:
            self.queue()

    def queue(self, automatic: bool = False) -> bool:
        with self.lock:
            data = self._read_state()
            channel = data["channel"]
            last_attempt = data["checks"].get(channel, {}).get("at", 0)
            if self.running or (automatic and (not data["enabled"] or time.time() - last_attempt < SYNC_INTERVAL)):
                return False
            self.running = True
            threading.Thread(target=self._worker, args=(channel,), daemon=True).start()
            return True

    def _worker(self, channel: str) -> None:
        report = {"at": int(time.time())}
        try:
            report["tag"] = self.synchronize(channel)
        except Exception as exc:
            report["error"] = str(exc)[:400]
            print(f"EasyTier {channel} sync failed: {exc}", flush=True)
        finally:
            with self.lock:
                try:
                    self.directory.mkdir(parents=True, exist_ok=True)
                    data = self._read_state()
                    data["checks"][channel] = report
                    write_json(self.state_path, data)
                finally:
                    self.running = False

    def synchronize(self, channel: str) -> str:
        release = release_for(channel)
        tag = release["tag_name"]
        assets = assets_for(release)
        self.directory.mkdir(parents=True, exist_ok=True)
        data = self._read_state()
        bundled = {row["sha256"]: row for row in self._bundled()}
        cached = [*bundled.values(), *data["entries"].values()]
        with tempfile.TemporaryDirectory(prefix=".sync-", dir=self.directory) as stage:
            stage = Path(stage)
            selected = {}
            pending = {}
            for target, asset in assets.items():
                row = next((
                    row for row in cached
                    if row["target"] == target and row["asset_sha"] == asset["digest"]
                    and row["version"] == f"{self.version}-et-{tag}" and self.lookup(target, row["sha256"])
                ), None)
                if row is None:
                    archive = stage / "asset.zip"
                    download(asset, archive)
                    package = stage / (target + ".tar.gz")
                    row = create_package(archive, asset["digest"], target, tag, self.version, self.root, package)
                    pending[row["sha256"]] = package
                    archive.unlink()
                selected[target] = row

            with self.lock:
                data = self._read_state()
                active = data["active"].setdefault(channel, {})
                for target, row in selected.items():
                    sha = row["sha256"]
                    if sha not in bundled:
                        data["entries"][sha] = row
                    active[target] = sha
                keep = {sha for targets in data["active"].values() for sha in targets.values()}
                now = time.time()
                # A generated installer may still be downloading its pinned package.
                for sha in list(data["entries"]):
                    row = data["entries"][sha]
                    if sha in keep:
                        row.pop("retired_at", None)
                    elif now - row.setdefault("retired_at", now) > 3600:
                        del data["entries"][sha]
                if sum(row["size_bytes"] for row in data["entries"].values()) > self.limit:
                    raise ValueError("托管版本已超过容量上限，稍后再试以保留仍可用的安装链接")
                for sha, package in pending.items():
                    os.replace(package, self.directory / (sha + ".tar.gz"))
                write_json(self.state_path, data)
                for file in self.directory.glob("*.tar.gz"):
                    sha = file.name.removesuffix(".tar.gz")
                    if DIGEST.fullmatch(sha) and sha not in data["entries"] and sha not in keep:
                        file.unlink(missing_ok=True)
        return tag
