"""Offline tests for GitHub release selection, both launchers and protected extraction."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
import release_manager as rm


def rejects(fn):
    try:
        fn()
    except (ValueError,OSError):
        return
    raise AssertionError("expected rejection")


def release(blob,tag="v1.0.10",suffix=".zip",product="easytier-panel"):
    name=product+"-"+tag+suffix
    url=f"https://github.com/{rm.REPO}/releases/download/{tag}/{name}"
    asset=dict(name=name,browser_download_url=url,state="uploaded",size=len(blob),
               digest="sha256:"+hashlib.sha256(blob).hexdigest())
    return dict(tag_name=tag,draft=False,prerelease=False,assets=[asset])


def response(info,blob):
    def read(url):
        if url == rm.API:
            return io.BytesIO(json.dumps(info).encode())
        assert url == info['assets'][0]['browser_download_url']
        return io.BytesIO(blob)
    return patch.object(rm,"fetch",read)


def fixture(suffix):
    content={name:b"test" for name in rm.REQUIRED}
    content["VERSION"]=b"easytier-panel v1.0.10\n"
    output=io.BytesIO()
    if suffix==".zip":
        with zipfile.ZipFile(output,"w") as z:
            for key,data in content.items():
                z.writestr("release/"+key,data)
    else:
        with tarfile.open(fileobj=output,mode="w:gz") as tar:
            for key,data in content.items():
                member=tarfile.TarInfo("release/"+key)
                member.size=len(data)
                tar.addfile(member,io.BytesIO(data))
    return output.getvalue()


def main(work):
    assert rm.version("v1.0.10")>rm.version("1.0.9")
    assert rm.DEFAULT=="/opt/easytier-panel"
    for mode in ("install","upgrade"):
        script=ROOT/(mode+"-online.sh")
        assert (ROOT/"scripts/release_manager.py").read_text() in script.read_text()
        assert f"/dev/fd/3 {mode} " in script.read_text()
        subprocess.run(["bash",script,"--help"],check=True,stdout=subprocess.DEVNULL)
        # Both prompts must appear, without touching the actual default directory.
        result=subprocess.run(["bash",script],input=str(work)+"\n",text=True,capture_output=True)
        assert result.returncode and rm.DEFAULT in result.stdout and str(work) in result.stdout
        result=subprocess.run(["bash","-s","--","--dir",str(work)],input=script.read_text(),
                              start_new_session=True,text=True,capture_output=True)
        assert result.returncode and str(work) in result.stdout and "/dev/tty" not in result.stderr
    for suffix in (".zip",".tar.gz"):
        blob=fixture(suffix)
        info=release(blob,suffix=suffix)
        with response(info,blob):
            tag,name,url,size,digest=rm.latest()
            file=work/name
            rm.download(url,size,digest,file)
            assert rm.installed_version(rm.unpack(file,work/("ok"+suffix),tag))==tag
            rejects(lambda:rm.unpack(file,work/("bad"+suffix),"v1.0.1"))
            rejects(lambda:rm.download(url,size,"a"*64,work/("mismatch"+suffix)))
    for local_name in ("easytier-panel","easytier-control-center","EasyTier Control Center","EasyTier Panel"):
        (work/"VERSION").write_text(local_name+" v1.0.9\n")
        assert rm.installed_version(work)=="v1.0.9"
    (work/"VERSION").write_text("unrelated v1.0.9\n")
    rejects(lambda:rm.installed_version(work))
    old=release(blob,product="easytier-control-center")
    for name in rm.PRODUCTS:
        info=release(blob,product=name)
        with response(info,blob):
            assert rm.latest()[1]==name+"-v1.0.10.zip"
        info["tag_name"]=name+"-v1.0.10"
        asset=info["assets"][0]
        asset["browser_download_url"]=asset["browser_download_url"].replace("/v1.0.10/","/"+info["tag_name"]+"/")
        with response(info,blob):
            assert rm.latest()[0]=="v1.0.10"
    both=release(blob,suffix=".tar.gz")
    both["assets"].insert(0,old["assets"][0])
    with response(both,blob):
        assert rm.latest()[1]=="easytier-panel-v1.0.10.tar.gz"
    for change in [dict(draft=True),dict(prerelease=True),dict(assets=[]),dict(tag_name="v2.0.0"),
                   dict(tag_name="v1.0.10-rc1")]:
        with response(dict(release(blob),**change),blob):
            rejects(rm.latest)
    for change in [dict(digest=None),dict(state="new"),dict(size=-1),
                   dict(browser_download_url="https://example.test/fake.zip")]:
        info=release(blob)
        info["assets"][0].update(change)
        with response(info,blob):
            rejects(rm.latest)
    with zipfile.ZipFile(work/"unsafe.zip","w") as z:
        z.writestr("../outside",b"x")
    rejects(lambda:rm.unpack(work/"unsafe.zip",work/"unsafe","v1.0.10"))
    assert not (work/"outside").exists()
    with tarfile.open(work/"link.tar.gz","w:gz") as tar:
        item=tarfile.TarInfo("link")
        item.type=tarfile.SYMTYPE
        item.linkname="../outside"
        tar.addfile(item)
    rejects(lambda:rm.unpack(work/"link.tar.gz",work/"links","v1.0.10"))
    folder=work/"中文 目录"
    (folder/"data").mkdir(parents=True)
    (folder/"data/data.db").touch()
    (folder/"data/config.env").touch()
    (folder/".etcc").write_text(json.dumps(dict(format="etcc-native-v1",path=str(folder),service=None)))
    blob=fixture(".zip")
    args=["upgrade","--dir",str(folder)]
    def current(value):
        (folder/"VERSION").write_text("EasyTier Control Center "+value+"\n")
    with response(release(blob),blob),patch.object(rm,"download") as download:
        with patch.object(rm,"ask_dir",side_effect=AssertionError("unexpected prompt")):
            rm.main(["install","--check"])
        for value in ("v1.0.10","v1.1.0"):
            current(value)
            rm.main(args)
        current("v1.0.9")
        rm.main(args+["--check"])
        download.assert_not_called()
    def apply(command):
        assert command[1].endswith("scripts/upgrade.sh")
        assert command[2:]==["--dir",str(folder),"--no-autostart"]
        (folder/"VERSION").write_text("easytier-panel v1.0.10\n")
        return subprocess.CompletedProcess(command,0)
    with response(release(blob),blob),patch.object(subprocess,"run",side_effect=apply) as run:
        rm.main(args)
        run.assert_called_once()
    current("v1.0.9")
    with response(release(blob),b"bad"),patch.object(subprocess,"run") as run:
        rejects(lambda:rm.main(args))
        run.assert_not_called()
    assert rm.installed_version(folder)=="v1.0.9"
    with patch.object(rm,"fetch",side_effect=AssertionError("unexpected network access")):
        marker=folder/".etcc"
        data=json.loads(marker.read_text())
        marker.write_text(json.dumps(dict(data, service="other.service")))
        rejects(lambda:rm.main(args))
        unit="etcc-panel-"+"b"*24+".service"
        marker.write_text(json.dumps(dict(data,service=unit)))
        assert rm.inspect(folder)==("v1.0.9",unit)
        (folder/"data/data.db").unlink()
        (folder/"data/data.db").symlink_to(work/"keep")
        rejects(lambda:rm.main(args))


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as temp,contextlib.redirect_stdout(io.StringIO()):
        work=Path(temp).resolve()
        (work/"keep").touch()
        main(work)
    print("ONLINE INSTALL AND UPGRADE TESTS PASSED")
