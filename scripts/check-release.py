"""Check the actual release artifacts, without running a downloaded installer."""
import argparse
import hashlib
import http.client
from pathlib import Path
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
sys.path.insert(0, str(ROOT/"app"))
import release_manager as manager
from release_manager import require
from release_payload import check_runtime, copy_bundle
from easytier_runtime import TARGETS


def check(directory, online=False):
    tag = manager.installed_version(ROOT)
    name = "easytier-panel-" + tag
    launchers = ("install-online.sh", "upgrade-online.sh")
    required = {name+".zip", *launchers}
    artifacts = {}
    for line in (directory/"SHA256SUMS").read_text().splitlines():
        digest, _, filename = line.partition("  ")
        require(filename in required | {name+".tar.gz"} and filename not in artifacts, f"清单文件名无效或重复 {filename}")
        path = directory/filename
        require(path.is_file() and not path.is_symlink(), f"附件不存在或为软链接 {filename}")
        with path.open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest()==digest, f"本地校验失败 {filename}")
        artifacts[filename] = (path.stat().st_size, digest)
    require(required <= artifacts.keys(), "SHA256SUMS 必须包含版本 ZIP 和两个独立在线脚本")
    for filename in launchers:
        require((directory/filename).read_bytes()==(ROOT/filename).read_bytes(), f"独立脚本与源码不一致 {filename}")
    for filename in artifacts:
        if filename in launchers:
            continue
        with tempfile.TemporaryDirectory(prefix="etcc-check-") as temp:
            root = manager.unpack(directory/filename, Path(temp)/"unpacked", tag)
            require(root.name==name, "压缩包顶层目录名错误")
            for script in launchers:
                require((root/script).read_bytes()==(directory/script).read_bytes(), f"包内外脚本不一致 {script}")
            version = check_runtime(root)
            targets = copy_bundle(root/"bundle", Path(temp)/"checked", version)
            require(targets==set(TARGETS), "内置节点包架构不完整")
            require(len(list((root/"bundle").glob("*.tar.gz")))==len(targets), "混入未登记的节点包")
        print(f"已验证 {filename} 结构、版本、两份入口及 {len(targets)} 个内置包")
    if online:
        release = manager.latest_release()
        require(release.get("tag_name")==tag, f"GitHub 最新正式版不是 {tag}")
        for filename, expected in artifacts.items():
            asset = manager.asset_info(release, filename)
            require(asset and asset[1:]==expected, f"GitHub 附件缺失或与本地不符 {filename}")
        for filename in launchers:
            url = f"https://github.com/{manager.REPO}/releases/latest/download/{filename}"
            size, digest = artifacts[filename]
            with manager.fetch(url) as response:
                content = response.read(size+1)
            require(len(content)==size and hashlib.sha256(content).hexdigest()==digest,
                    f"README 一键命令返回的 {filename} 与本地不符，请核对 Latest 和缓存")
        print(f"GitHub 最新正式版 {tag} 的附件信息和两个一键脚本均与本地清单相符")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description="检查发布附件及其校验清单，不启动面板")
    parser.add_argument("directory", type=Path, nargs="?", default=ROOT/"dist/release")
    parser.add_argument("--latest", action="store_true", help="额外比对 GitHub 最新正式版附件信息")
    args = parser.parse_args()
    try:
        check(args.directory, args.latest)
    except (OSError, ValueError, EOFError, RuntimeError, http.client.HTTPException, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise SystemExit(f"发布检查失败，{exc}") from exc
