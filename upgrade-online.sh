#!/usr/bin/env bash
# 使用 scripts/build-online.py 生成。可单独下载执行。
set -euo pipefail
umask 077
for python in /usr/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)"; do
  if [[ -x "$python" ]] && "$python" -I -B -c 'import tomllib,sqlite3,fcntl; from hashlib import scrypt' 2>/dev/null; then
    break
  fi
  python=""
done
if [[ -z "$python" ]]; then
  echo '需要 Linux、Bash 和 Python 3.11+（含 sqlite3、tomllib、hashlib.scrypt）。' >&2
  exit 1
fi
script_source="${BASH_SOURCE[0]:-}"
run_online() {
  # When Bash itself reads the script from a pipe, keep prompts on the terminal.
  if [[ -z "$script_source" && ! -t 0 ]]; then
    # /dev/tty can exist even when there is no controlling terminal (SSH/CI).
    # Never consume the script stream as answers or a password.
    if { : </dev/tty; } 2>/dev/null; then
      exec </dev/tty
    else
      exec </dev/null
    fi
  fi
  exec "$python" -I -B /dev/fd/3 upgrade "$@" 3<<'ETCC_RELEASE_PY'
"""Builds into two self-contained shell entry points. No third-party Python packages."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO = "dpifox/easytier-panel"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DEFAULT = "/opt/easytier-panel"
PRODUCTS = ("easytier-panel", "easytier-control-center")
HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
MAX_BYTES = 256 * 1024**2
MAX_EXPANDED = 512 * 1024**2
REQUIRED = ("VERSION", "install.sh", "scripts/upgrade.sh", "scripts/panel.py",
            "scripts/panel-common.sh", "app/server.py", "bundle/catalog.json")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def version(text):
    require(isinstance(text, str) and re.fullmatch(r"v?[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", text),
            "版本格式无效，需要 v主版本.次版本.修订号")
    return tuple(map(int, text.removeprefix("v").split(".")))


def installed_version(folder):
    file = folder/"VERSION"
    require(file.is_file() and not file.is_symlink(), "没有找到合法的 VERSION，请核对安装目录")
    with file.open(encoding="utf-8") as stream:
        line = stream.readline(256).strip()
    parts = line.split()
    product = "-".join(parts[:-1]).lower()
    require(product in PRODUCTS, "VERSION 不是 easytier-panel 版本文件")
    value = parts[-1]
    version(value)
    return value


class Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        require(parsed.scheme == "https" and parsed.netloc in HOSTS, "拒绝非 GitHub HTTPS 下载重定向")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    accept = "application/vnd.github+json" if url == API else "application/octet-stream"
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "easytier-panel"})
    opener = urllib.request.build_opener(Redirects())
    for attempt in range(3):
        try:
            return opener.open(request, timeout=30)
        except urllib.error.HTTPError as exc:
            if exc.code not in (500,502,503,504) or attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2**attempt)


def latest_release():
    with fetch(API) as response:
        data = response.read(4*1024**2+1)
    require(len(data) <= 4*1024**2, "GitHub 版本信息过大")
    release = json.loads(data)
    require(isinstance(release, dict) and release.get("draft") is False and release.get("prerelease") is False,
            "GitHub 未返回可用的正式版")
    return release


def asset_info(release, name):
    assets = release.get("assets")
    require(isinstance(assets, list), "缺少发布附件列表")
    matches = [a for a in assets if isinstance(a,dict) and a.get("name")==name and a.get("state")=="uploaded"]
    if not matches:
        return None
    require(len(matches)==1, "发布附件重名，已停止")
    item = matches[0]
    url = f"https://github.com/{REPO}/releases/download/{release['tag_name']}/{name}"
    require(item.get("browser_download_url")==url, "附件地址与仓库、版本或文件名不一致")
    require(type(item.get("size")) is int and 0 < item["size"] <= MAX_BYTES, "附件大小无效或超过 256 MiB")
    digest = item.get("digest")
    require(isinstance(digest,str) and re.fullmatch("sha256:[0-9a-f]{64}", digest),
            f"{name} 缺少 GitHub SHA-256，停止安装。请检查 Release 附件")
    return url, item["size"], digest[7:]


def latest():
    release = latest_release()
    raw_tag = release.get("tag_name")
    require(isinstance(raw_tag,str), "缺少 GitHub 版本标签")
    tag = raw_tag
    for product in PRODUCTS:
        if raw_tag.startswith(product+"-"):
            tag = raw_tag[len(product)+1:]
            break
    version(tag)
    for product in PRODUCTS:
        for ending in (f"-{prefix}{tag.removeprefix('v')}{ext}"
                       for ext in (".zip", ".tar.gz") for prefix in ("v","")):
            name = product + ending
            details = asset_info(release, name)
            if details:
                return tag, name, *details
    raise ValueError(f"{tag} 没有匹配版本的面板发行包，请在 Releases 上传 easytier-panel-v{tag.removeprefix('v')}.zip 或 .tar.gz")


def download(url, size, digest, target):
    started = time.monotonic()
    hasher = hashlib.sha256()
    print(f"正在下载，文件大小 {size/1024**2:.1f} MiB…", flush=True)
    with fetch(url) as source, target.open("xb") as out:
        while chunk := source.read(1024**2):
            require(out.tell()+len(chunk) <= size and time.monotonic()-started <= 600, "下载超时或文件超过声明大小")
            hasher.update(chunk)
            out.write(chunk)
        require(out.tell()==size and hasher.hexdigest()==digest, "附件大小或 SHA-256 不符，已停止")
    print("附件 SHA-256 校验通过。", flush=True)


def unpack(archive, destination, tag):
    destination.mkdir(mode=0o700)
    total = count = 0

    def member(name, directory, size, source):
        nonlocal total, count
        count += 1
        total += size
        require(count<=4096 and size>=0 and total<=MAX_EXPANDED, "解压文件过多或过大")
        path = PurePosixPath(name)
        require(name and not path.is_absolute() and ".." not in path.parts and "\\" not in name
                and not any(ord(c)<32 for c in name), "压缩包包含不安全路径")
        file = destination.joinpath(*path.parts)
        if directory:
            file.mkdir(parents=True,exist_ok=True)
            return
        file.parent.mkdir(parents=True,exist_ok=True)
        with source() as src, file.open("xb") as out:
            shutil.copyfileobj(src, out, 1024**2)
            require(out.tell()==size, "压缩包文件长度异常")

    if archive.suffix==".zip":
        with zipfile.ZipFile(archive) as z:
            for entry in z.infolist():
                kind = stat.S_IFMT(entry.external_attr >> 16)
                require(kind in (0,stat.S_IFREG,stat.S_IFDIR), "ZIP 含链接或特殊文件")
                member(entry.filename,entry.is_dir(),entry.file_size,lambda: z.open(entry))
    else:
        with tarfile.open(archive,"r|gz") as tar:
            for entry in tar:
                require(entry.isdir() or entry.isfile(), "TAR 含链接或特殊文件")
                member(entry.name,entry.isdir(),entry.size,lambda: tar.extractfile(entry))
    children = list(destination.iterdir())
    root = children[0] if len(children)==1 and children[0].is_dir() else destination
    require(all((root/name).is_file() for name in REQUIRED), "发行包缺少安装脚本、VERSION 或内置包清单")
    require(version(installed_version(root))==version(tag), "包内 VERSION 与 Release 标签不一致")
    return root


def ask_dir(upgrade):
    title = "现有面板安装目录" if upgrade else "面板安装目录"
    prompt = f"{title} [{DEFAULT}]："
    if sys.stdin.isatty():
        return input(prompt).strip() or DEFAULT
    # Read one line only. Preserve any following password for the native installer.
    print(prompt,end="",flush=True)
    line = bytearray()
    while True:
        ch = os.read(0,1)
        require(ch, "未收到目录选择，请在终端中运行，或传入 --dir")
        if ch == b"\n":
            break
        line.extend(ch)
        require(len(line)<=4096, "目录名过长")
    return line.decode().strip() or DEFAULT


def inspect(folder):
    marker = folder/".etcc"
    require(folder.is_dir() and marker.is_file() and not marker.is_symlink(),
            "没有找到 .etcc 安装标记，请填写原安装目录，首次部署请用安装脚本")
    require(folder.stat().st_uid==os.geteuid(), "请使用原安装目录的所有者身份运行升级")
    for item in (folder/"data/data.db", folder/"data/config.env"):
        require(not item.parent.is_symlink() and not item.is_symlink() and item.is_file() and item.stat().st_nlink==1,
                f"缺少原数据库或配置文件，或发现异常链接 {item}")
    with marker.open(encoding="utf-8") as f:
        data = json.loads(f.read(4096))
    require(isinstance(data,dict) and data.get("format")=="etcc-native-v1" and data.get("path")==str(folder),
            "安装标记与路径不符。旧 Docker 或旧 systemd 安装请按 README 迁移")
    service = data.get("service")
    require(service is None or isinstance(service,str) and re.fullmatch(r"(?:easytier|etcc)-panel-[a-f0-9]{24}\.service",service),
            "面板服务标记无效，已停止")
    return installed_version(folder), service


def main(argv):
    parser = argparse.ArgumentParser(prog=argv[0]+"-online.sh" if argv else "release_manager.py", description="从 dpifox/easytier-panel 获取 GitHub 最新正式发行包")
    parser.add_argument("action",choices=("install","upgrade"),help=argparse.SUPPRESS)
    parser.add_argument("--dir",help="指定面板目录并跳过目录询问，默认 /opt/easytier-panel")
    parser.add_argument("--check",action="store_true",help="仅核对版本和附件，不下载或安装")
    parser.add_argument("--no-autostart",action="store_true",help="手动启停模式。升级默认沿用原模式")
    parser.add_argument("--admin",help="首次安装的管理员用户名")
    parser.add_argument("--caddy",type=Path,help="本地 Caddy 2 可执行文件")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--manual",nargs="+",help="首次安装的端口及可选外部地址")
    modes.add_argument("--auto-domain",help="首次安装的 HTTPS 域名")
    args = parser.parse_args(argv)
    upgrade = args.action=="upgrade"
    require(not upgrade or not (args.admin or args.manual or args.auto_domain), "升级沿用面板设置，请勿传入首次安装选项")
    require(not args.manual or len(args.manual)<=2, "--manual 需要端口和可选外部地址")
    os.umask(0o077)
    target = Path(args.dir or (DEFAULT if args.check and not upgrade else ask_dir(upgrade))).expanduser()
    require(not target.is_symlink() and not any(ord(c)<32 for c in str(target)), "请指定实际安装目录，不能使用软链接或控制字符")
    folder = target.resolve()
    print("目标目录",folder,flush=True)
    if upgrade:
        local, service = inspect(folder)
        autostart = bool(service)
        print("本地版本",local,flush=True)
    elif not args.check:
        require(not folder.exists() or (folder.is_dir() and not any(folder.iterdir())),
                "目标目录不是空目录。已有安装请运行 upgrade-online.sh")
        parent = next(p for p in (folder,*folder.parents) if p.exists())
        require(os.access(parent,os.W_OK|os.X_OK), "目标位置不可写，请选择有权限的目录或使用有权限的安装账号")
    print("正在查询 GitHub 最新正式版…",flush=True)
    tag,name,url,size,digest = latest()
    print(f"GitHub 最新正式版 {tag}，附件 {name}",flush=True)
    if args.check:
        print(f"GitHub 声明的 SHA-256 为 {digest}（仅检查发布信息，未下载发行包）")
    if upgrade:
        if version(local) >= version(tag):
            print("已是最新版本，跳过升级。" if version(local)==version(tag) else "本地版本更高，跳过降级。")
            return
        print(f"可升级 {local} → {tag}，使用{'开机自启' if autostart and not args.no_autostart else '手动启动'}模式。")
    if args.check:
        return
    with tempfile.TemporaryDirectory(prefix="easytier-panel-release-") as work:
        archive = Path(work)/name
        download(url,size,digest,archive)
        root = unpack(archive,Path(work)/"unpacked",tag)
        if upgrade:
            require(inspect(folder)==(local,service), "下载期间本地版本或服务已变更，请重新检查")
        command = ["bash",str(root/("scripts/upgrade.sh" if upgrade else "install.sh")),"--dir",str(folder)]
        if args.no_autostart or (upgrade and not autostart):
            command.append("--no-autostart")
        if args.caddy:
            command.extend(["--caddy",str(args.caddy.resolve())])
        if args.admin:
            command.extend(["--admin",args.admin])
        if args.manual:
            command.extend(["--manual",*args.manual])
        if args.auto_domain:
            command.extend(["--auto-domain",args.auto_domain])
        print("正在执行发行包内的" + ("升级脚本，原安装器将先备份数据库。" if upgrade else "安装脚本。"),flush=True)
        status = subprocess.run(command).returncode
        require(status==0, f"发行包脚本退出码 {status}。请检查上述输出和 {folder}/data/panel.log")
        require(version(installed_version(folder))==version(tag), "安装后版本未匹配，请检查面板状态")
        print(f"{'升级' if upgrade else '安装'}完成，版本 {tag}，目录 {folder}")


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        raise SystemExit("操作已取消")
    except urllib.error.HTTPError as exc:
        tip = "请稍后重试，可能触发 GitHub 限流" if exc.code in (403,429) else "请检查仓库、最新正式版及附件是否可访问"
        raise SystemExit(f"GitHub 请求失败（HTTP {exc.code}），{tip}")
    except (EOFError,OSError,ValueError,RuntimeError,http.client.HTTPException,zipfile.BadZipFile,tarfile.TarError) as exc:
        raise SystemExit(f"操作未完成，{exc}")
ETCC_RELEASE_PY
}
run_online "$@"
