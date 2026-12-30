#!/usr/bin/env python3
"""Build the three bundled Agent packages from the pinned upstream release."""
import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from easytier_runtime import TARGETS, create_package, write_json

TAG = "v2.6.4"
ARCHIVES = {
    "x86_64": "61b659eaedba658fa66fe47d17e1426cdd77e5d02fa15fed447bb4357c09dfd6",
    "aarch64": "f533ec25a7ea714e09f645615012200278058525795cc3bb690ff011aec1a70f",
    "armv7hf": "af0186ce95ffbe90b0e9dc8df0e9a01563f59e94ea52212651950c34dc35ac37",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path, required=True, help="directory containing verified upstream ZIP files")
    args = parser.parse_args()

    version = (ROOT / "VERSION").read_text().splitlines()[0].split()[-1].removeprefix("v")
    bundle = ROOT / "bundle"
    bundle.mkdir(exist_ok=True)
    packages = []
    with tempfile.TemporaryDirectory(dir=bundle) as temp:
        temp = Path(temp)
        built = {}
        for target, (arch, _, _) in TARGETS.items():
            name = f"easytier-linux-{arch}-{TAG}.zip"
            package = temp / (target + ".tar.gz")
            info = create_package(args.archives / name, ARCHIVES[arch], target, TAG, version, ROOT, package)
            packages.append(info)
            built[info["sha256"]] = package
        for sha, package in built.items():
            package.replace(bundle / (sha + ".tar.gz"))
        write_json(bundle / "catalog.json", {"packages": packages})
    for info in packages:
        print(info["target"], info["tag"], info["sha256"])


if __name__ == "__main__":
    main()
