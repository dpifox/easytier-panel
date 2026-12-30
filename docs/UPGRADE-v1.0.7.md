# easytier-panel v1.0.7 安装、升级与发布

## 旧用户如何升级

已经启用白名单并经过多层反代的用户，请先核对白名单包含实际管理出口 IP。新版会从右向左跳过可信代理。详见[来源限制与恢复](UPGRADE-v1.0.4.md#反向代理与管理白名单)。
保留原目录、原账号及原安装标记。无需改名、移动目录或手动编辑 VERSION。先备份整个安装目录，保留所有者和权限。面板升级会短暂停机，节点无需重新配对。

**使用本地发行包**。在旧安装目录之外解压新版 ZIP，进入解压出的 easytier-panel-v1.0.7 目录，执行以下命令，按提示填写原安装路径。原来采用手动启动模式的，追加 `--no-autostart`。

~~~bash
bash scripts/upgrade.sh
~~~

**使用 GitHub 正式版**。使用本版附带的新版脚本。先前的在线脚本可能只识别旧 VERSION 格式。新版会询问现有安装目录，默认 /opt/easytier-panel，手动启动和开机自启模式均自动沿用。

~~~bash
bash upgrade-online.sh
~~~

使用 `bash upgrade-online.sh --check` 只核对本地与远端版本。已安装本版后，安装目录内也有新版 upgrade-online.sh。使用全新安装脚本时请指定空目录，不要覆盖已有实例。

## 兼容规则

- 面板默认品牌、启动页、浏览器标题、服务描述和发行包名统一为 easytier-panel。已保存的自定义品牌保持原样。需要恢复默认品牌时，在「系统设置 → 界面名称」清空品牌字段并保存。
- 在线脚本识别旧的 EasyTier Control Center、easytier-control-center 和新的 easytier-panel 版本文件。只比较三段数字版本。相同版本不重装，较低的远端版本不降级。
- [GitHub Releases](https://github.com/dpifox/easytier-panel/releases) 同时提供两种名称时，优先选择 easytier-panel，只有旧附件时使用 easytier-control-center。同名前缀优先 ZIP，其次 tar.gz。支持带或不带 v 的版本号。已选附件的 SHA-256、包内版本或目录结构不符时停止。
- 继续识别旧系统服务 etcc-panel-<编号>.service。新安装采用 easytier-panel-<编号>.service。原 .etcc 标记、HTTP 协议字段、浏览器会话与节点配对凭证继续使用，避免打断旧版连接。旧 Docker 和早期非原生安装请按 README 迁移。
- 原版升级脚本在更换程序前自动备份 SQLite。升级后核对「概览」版本、网络、节点心跳和个性化名称。备份与恢复注意事项见 [安全设置与恢复](UPGRADE-v1.0.4.md)。

## 发布新版

在项目根目录运行 `bash scripts/package-release.sh`，脚本会重新生成两个独立入口。将 dist/release 中的 easytier-panel-v1.0.7.zip、install-online.sh 和 upgrade-online.sh 上传至同一 GitHub Release，标签使用 v1.0.7 并设为最新正式版。可同时附上 tar.gz 和 SHA256SUMS。后续发布时相应更新版本号。

仅在最新正式版已附上对应脚本及完整面板包后，以下网络命令才可用。执行前请核对仓库来源。使用具备目标目录写入权限的账号，升级时使用原安装者身份。

首次安装

~~~bash
curl -fsSL --proto '=https' --proto-redir '=https' https://github.com/dpifox/easytier-panel/releases/latest/download/install-online.sh | bash
~~~

升级现有面板

~~~bash
curl -fsSL --proto '=https' --proto-redir '=https' https://github.com/dpifox/easytier-panel/releases/latest/download/upgrade-online.sh | bash
~~~

两个入口均可先下载到本机再使用 Bash 运行。传入 `--dir /实际安装路径` 可跳过路径提示。安装时请保留终端以输入密码和 HTTPS 设置。使用默认自启模式需要 systemd，手动模式首次安装使用 `bash install-online.sh --no-autostart`。
