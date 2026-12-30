#!/usr/bin/env python3
"""Build an Agent package from a verified public EasyTier release."""
import argparse
import json
import os
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from easytier_runtime import RELEASES_API, TAG, TARGETS, assets_for, create_package, download, github_open, release_for


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", nargs="?", default="latest")
    parser.add_argument("target", nargs="?", choices=TARGETS, default="x86_64-unknown-linux-gnu")
    args = parser.parse_args()
    if args.version == "latest":
        release = release_for("stable")
    else:
        tag = "v" + args.version.removeprefix("v")
        if not TAG.fullmatch(tag):
            parser.error("invalid upstream EasyTier version")
        with github_open(f"{RELEASES_API}/tags/{tag}", "application/vnd.github+json") as response:
            release = json.loads(response.read(8 * 1024 * 1024))
    if release["draft"] or (release["prerelease"] and os.environ.get("ALLOW_PRERELEASE") != "1"):
        parser.error("pre-releases require ALLOW_PRERELEASE=1, and drafts cannot be used")
    tag = release["tag_name"]
    asset = assets_for(release).get(args.target)
    if not asset:
        parser.error(f"{tag} does not include a supported archive for {args.target}")
    version = (ROOT / "VERSION").read_text().splitlines()[0].split()[-1].removeprefix("v")
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as temporary:
        tmp = Path(temporary)
        archive = tmp / "official.zip"
        package = tmp / "agent.tar.gz"
        download(asset, archive)
        info = create_package(archive, asset["digest"], args.target, tag, version, ROOT, package)
        bin_dir = dist / "easytier-binaries" / args.target
        bin_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(package) as tar:
            for name in ("easytier-core", "easytier-cli"):
                with tar.extractfile(f"easytier-agent/bin/{name}") as source, (tmp / name).open("wb") as destination:
                    shutil.copyfileobj(source, destination)
                (tmp / name).chmod(0o755)
                (tmp / name).replace(bin_dir / name)
        (bin_dir / "version.txt").write_text(tag + "\n")
        package.replace(dist / info["file_name"])
    print(f"Agent package: {dist / info['file_name']}")
    print(f"Panel version: {info['version']}")
    print(f"SHA-256: {info['sha256']}")


if __name__ == "__main__":
    main()
