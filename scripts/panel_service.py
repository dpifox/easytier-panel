"""Manage one system-level unit per panel. No passwords or runtime data in the unit."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

SYSTEM = Path("/etc/systemd/system")


def require(condition, error):
    if not condition:
        raise SystemExit(error)


class PanelService:
    def __init__(self, folder, name):
        require(isinstance(name,str) and re.fullmatch(r"(?:easytier|etcc)-panel-[a-f0-9]{24}\.service",name),
                "面板服务标记无效")
        self.folder = folder
        self.name = name
        self.unit = SYSTEM/name
        self.link = SYSTEM/"multi-user.target.wants"/name
        self.owner = hashlib.sha256(os.fsencode(folder)).hexdigest()
        self.prefix = [] if os.geteuid()==0 else ["sudo","--"]

    def render(self, template):
        # Path directives in systemd take the entire unquoted value, including spaces.
        path = str(self.folder)
        require(not any(ord(c)<32 for c in path) and "\\" not in path and not path.endswith(" "),
                "自启目录不能含反斜线、控制字符或结尾空格")
        require(re.fullmatch(r"/[a-zA-Z0-9._/+-]+",sys.executable), "请使用系统路径中的 Python 3.11+")
        values = dict(OWNER=self.owner, INSTANCE=self.name[:-8], DIR=path.replace("%","%%"),
                      UID=str(os.geteuid()), GID=str(os.getegid()), PYTHON=sys.executable)
        return re.sub(r"@([A-Z]+)@", lambda m: values[m[1]], template.read_text())

    def owned(self):
        require(not self.unit.is_symlink(),f"拒绝操作同名服务链接 {self.unit}")
        if self.link.is_symlink():
            require(self.link.resolve()==self.unit, f"发现指向其他服务的自启链接 {self.link}")
        else:
            require(not self.link.exists(), f"自启路径被占用 {self.link}")
        if not self.unit.exists():
            return False
        lines=self.unit.read_text().splitlines()
        require(f"# ETCC managed panel {self.owner}" in lines and
                "WorkingDirectory="+str(self.folder).replace("%","%%") in lines and
                f"User={os.geteuid()}" in lines and
                any(line.startswith("ExecStart=") and line.endswith(" -I -B -u scripts/panel.py service")
                    for line in lines),
                f"服务归属与安装目录或用户不符，已停止操作 {self.unit}")
        return True

    def preflight(self):
        self.owned()
        require(shutil.which("systemctl") and SYSTEM.is_dir(),
                "默认自启需要 systemd。仅手动运行可在安装或升级时指定 --no-autostart")
        require(subprocess.run(["systemctl","show","--property=Version","--value"],
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0,
                "无法连接系统级 systemd，未更改服务。仅手动运行可选择 --no-autostart")
        if self.prefix:
            require(shutil.which("sudo"),"注册或管理开机服务需要 sudo 权限，请使用具备权限的安装账户")
            subprocess.run(["sudo","-v"],check=True)

    def command(self,*args):
        subprocess.run([*self.prefix,*args],check=True)

    def ctl(self,*args):
        self.command("systemctl",*args)

    def stop(self):
        if self.owned():
            self.ctl("stop",self.name)

    def enable(self, content):
        self.owned()
        with tempfile.NamedTemporaryFile("w",dir=self.folder,prefix=".unit-") as temp:
            temp.write(content)
            temp.flush()
            self.command("install","-m","0644","-o","root","-g","root","--",temp.name,str(self.unit))
        self.ctl("daemon-reload")
        self.ctl("enable",self.name)
        require(self.link.is_symlink() and self.owned(), "未能创建面板自启链接")
        self.ctl("restart",self.name)
        self.ctl("is-active","--quiet",self.name)
        self.ctl("is-enabled","--quiet",self.name)

    def remove(self):
        exists=self.owned()
        if exists:
            self.ctl("stop",self.name)
            if subprocess.run(["systemctl","is-failed","--quiet",self.name]).returncode==0:
                self.ctl("reset-failed",self.name)
            self.ctl("disable",self.name)
        self.owned()
        if self.link.is_symlink():
            self.command("rm","--",str(self.link))
        if self.unit.exists():
            self.command("rm","--",str(self.unit))
        self.ctl("daemon-reload")
        require(not self.unit.exists() and not self.link.is_symlink(), "服务登记清理未完成，保留安装目录")
