import io
import json
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import easytier_runtime as runtime

TARGET = "x86_64-unknown-linux-gnu"


def make_release(directory, tag, prerelease):
    name = f"easytier-linux-x86_64-{tag}.zip"
    path = directory / name
    with zipfile.ZipFile(path, "w") as archive:
        for binary in ("easytier-core", "easytier-cli"):
            header = b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00"
            archive.writestr(f"easytier-linux-x86_64/{binary}", header + tag.encode())
    return {
        "tag_name": tag, "draft": False, "prerelease": prerelease,
        "assets": [{"name": name, "size": path.stat().st_size, "digest": f"sha256:{runtime.file_sha(path)}",
                    "browser_download_url": f"{runtime.REPO_URL}/releases/download/{tag}/{name}"}],
    }


def main():
    with tempfile.TemporaryDirectory() as directory:
        directory = Path(directory)
        stable = make_release(directory, "v9.0.0", False)
        preview = make_release(directory, "v9.1.0-rc.1", True)
        refresh = make_release(directory, "v9.1.0-rc.2", True)
        rolling = {"tag_name": "nightly", "draft": False, "prerelease": True}
        current_preview = [rolling, stable, preview]

        def open_fixture(url, accept):
            if url.endswith("/latest"):
                return io.BytesIO(json.dumps(stable).encode())
            if url.startswith(runtime.RELEASES_API):
                return io.BytesIO(json.dumps(current_preview).encode())
            return (directory / url.rsplit("/", 1)[-1]).open("rb")

        service = runtime.RuntimePackages(directory / "managed", ROOT, "test")
        service.seed = directory / "no-bundle"
        assert not service.queue(automatic=True)
        with patch.object(runtime, "github_open", open_fixture):
            assert service.synchronize("stable") == "v9.0.0"
            current = service.status()["packages"][0]
            sha = current["sha256"]
            assert current["source"] == "stable" and current["target"] == TARGET
            upgraded = runtime.RuntimePackages(directory / "managed", ROOT, "next-patch")
            assert next(p for p in upgraded.status()["packages"] if p["target"]==TARGET)["sha256"] == sha
            row, file = service.lookup(TARGET, sha)
            assert runtime.file_sha(file) == sha
            with tarfile.open(file) as archive:
                manifest = json.load(archive.extractfile("easytier-agent/manifest.json"))
                assert manifest["has_core"] and manifest["has_cli"]
                assert archive.getmember("easytier-agent/bin/easytier-core").mode == 0o755
                assert archive.getmember("easytier-agent/licenses/LGPL-3.0.txt")
            assert preview["tag_name"] == runtime.release_for("preview")["tag_name"]
            service.configure(False, "preview")
            assert service.synchronize("preview") == preview["tag_name"]
            previous = service.status()["packages"][0]
            current_preview.insert(0, refresh)
            assert service.synchronize("preview") == refresh["tag_name"]
            active = service.status()["packages"][0]
            assert active["sha256"] != previous["sha256"]
            assert service.lookup(TARGET, previous["sha256"])
            service.configure(False, "stable")
            assert service.status()["packages"][0]["sha256"] == sha
            service.configure(False, "preview")
            damaged = directory / refresh["assets"][0]["name"]
            # A fresh upstream digest that does not match the downloaded bytes must not be published.
            refresh["assets"][0]["digest"] = "sha256:" + "a" * 64
            try:
                service.synchronize("preview")
            except ValueError as exc:
                assert "SHA-256" in str(exc), (exc, damaged)
            else:
                raise AssertionError("damaged release was published")
            assert service.status()["packages"][0]["sha256"] == active["sha256"]
            assert service.lookup(TARGET, previous["sha256"])
    print("RUNTIME TEST PASSED: GitHub channel selection, digest, bundle contents, pinned downloads and rollback.")


if __name__ == "__main__":
    main()
