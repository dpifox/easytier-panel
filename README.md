# Easytier-Panel

在一个面板里管理 Linux 和 Windows 节点、分配虚拟 IP、下发配置和查看 EasyTier 网络流量。面板在 Linux 上原生运行，使用 SQLite 存储数据，默认由 systemd 管理。

[安装面板](#安装面板) · [升级面板](#升级面板) · [v1.3.0 网络诊断与升级](docs/UPGRADE-v1.3.0.md) · [端口映射](docs/UPGRADE-v1.2.0.md) · [完整手册](docs/MANUAL.md) · [更新记录](CHANGELOG.md)

![easytier-panel 面板截图](https://cdn.nodeimage.com/i/XG4FFmZPIK1iTum5J6YsMHGXFg8DG3vg.webp)

## 主要功能

| 功能 | 支持的操作 |
| --- | --- |
| 节点管理 | 配对、查看心跳和版本、搜索、排序、批量升级、卸载 |
| 主网络 | 创建 IPv4 网段、批量入网、预览地址分配、维护网络密钥 |
| 连接质量 | 查看拓扑、直连率与趋势，按延迟、丢包或中继节点筛选排名 |
| 网络诊断 | 按节点查看趋势和历史路径，比较双向延迟、丢包和抖动，查看切换日志、连接矩阵、关键链路和中继负载 |
| 配置管理 | 编辑 TOML、继承模板、节点覆盖、预览重启影响和恢复历史配置 |
| 访问控制 | 管理 IPv4 入站 ACL，配置 VPN Portal 和导出客户端配置 |
| 流量与配额 | 按网络或节点统计，查看异常提醒，配置超额告警或暂停 |
| 端口映射 | Agent 内置 TCP/UDP 转发，内网与公网入口、来源白名单、端口段、批量操作、限速和月度配额 |
| 网络互通 | 通过 Linux 网关连接两个主网络，选择隔离、网段白名单或全部互通 |
| 登录安全 | 登录有效期、全员登出，按失败次数验证、强制验证或关闭验证码，支持本地图形验证和 Cloudflare Turnstile，独立设置封禁和 IP 白名单 |
| 存储与清理 | 设置采样、快照、历史版本、安装包、日志和备份的保留策略，查看清理结果 |

默认在同一来源登录失败 3 次后启用本地图形验证码。升级保留已有的自定义阈值。需要 Cloudflare 验证时，由 Owner 在「系统设置 → 登录安全」绑定密钥并试验，详见[配置说明](docs/UPGRADE-v1.1.1.md)。

## 安装面板

需要 Linux、Bash 和 Python 3.11+（含 sqlite3、tomllib 和 hashlib.scrypt）。默认启用开机自启，需要可用的 systemd。使用有目标目录写入权限且可运行 sudo 的账号，或使用 root。在线操作还需 curl 和可访问 GitHub 的网络。

### 一键安装

在交互终端执行，自动获取 [最新正式版](https://github.com/dpifox/easytier-panel/releases/latest)。已有面板请直接看[升级面板](#升级面板)。

```bash
curl -fsSL --proto '=https' --proto-redir '=https' https://github.com/dpifox/easytier-panel/releases/latest/download/install-online.sh | bash
```

### 本地安装

下载正式版附件中带版本号的面板 ZIP，在独立目录解压，进入包含 `install.sh` 的目录执行以下命令。

```bash
bash install.sh
```

无 systemd 或需要手动启停时，使用 `bash install.sh --no-autostart`。在线安装也可先单独下载脚本，运行 `bash install-online.sh --no-autostart`。

### 首次配置

1. 选择新目录或独立空目录。默认路径为 `/opt/easytier-panel`。
2. 创建管理员账号，设置至少 12 位的密码。
3. 自动 HTTPS 选 `y`，填入已解析的公网域名并确保 TCP 80 和 443 可用。使用自己的反向代理时选 `n`，默认监听 `127.0.0.1:8080`。
4. 打开终端提示的地址登录。在「系统设置 → 访问与域名」核实远程节点可以访问的外部地址。

## 升级面板

先对原安装目录做一致性快照，或停服后完整备份到目录外。用原安装账号操作，选择**原安装目录**。保留旧目录名和 `.etcc` 标记。升级会短暂重启面板，节点无需重新配对。

### 一键升级

支持新旧名称的 Linux 原生安装。仅升级到更高的正式版本，自动沿用原有启动模式。升级前会校验安装包，停服后备份 SQLite，启动后核对本机运行版本。

```bash
curl -fsSL --proto '=https' --proto-redir '=https' https://github.com/dpifox/easytier-panel/releases/latest/download/upgrade-online.sh | bash
```

只检查版本时，可在已安装 v1.0.7 或更新版本的面板目录执行以下命令。此操作不下载面板包、不停服。

```bash
bash upgrade-online.sh --check --dir "$PWD"
```

### 本地升级

将新 ZIP 解压到原安装目录之外，在**新版解压目录**执行以下命令。原来使用手动启动的请追加 `--no-autostart`。

```bash
bash scripts/upgrade.sh
```

若已安装过同版本的早期打包文件，在线入口会跳过。同版本更新安装器时也用本地升级。旧 Docker 或早期非原生服务请按[迁移说明](docs/MANUAL.md#旧版升级至原生面板)操作。

升级后检查「概览」、节点心跳和网络配置。原有 P2P 策略保留，ACL 和模板按需启用。面板升级不会自动升级 Agent。建议先在单台节点上验证 Agent v1.3.0。旧版有效拓扑可用于被动诊断，主动检测和 Agent 日志清理需升级节点。端口映射默认关闭，请由 Owner 在「端口映射 → 节点权限」启用。随包 Core 2.6.4 的 VPN Portal 使用共享配置，删除单个登记无法撤销已导出的配置。

## 接入节点并创建网络

1. 在「节点管理」添加节点，复制命令到目标主机执行。配对码单次使用，15 分钟有效。Linux 节点需要 systemd、Python 3.11+、curl、tar 和 sha256sum。Windows 节点请为所有用户安装 64 位 Python 3.11+，加入 PATH 后使用管理员 PowerShell。
2. 确认节点在线。在「主网络」创建网络，填入 EasyTier 网络标识和 IPv4 网段，例如 `10.110.110.0/24`。密钥留空可自动生成。
3. 至少配置一个可达的 Peer。同一机器上的多个实例应使用不同监听端口。绑定节点并分配地址，再在网络拓扑中核对连接。
4. 需要跨网访问时，选择两个网段不重叠的主网络，为共用的 Linux 网关设置独立 TUN 接口和静态地址。网关需要 iproute2、nftables 和 sysctl。应用互通方案可能使同机其他网络短暂重连，详见[互通说明](docs/NETWORK_INTERCONNECT.md)。

已有节点在「节点管理 → 安装/更新」下发升级指令。升级前请保留独立管理通道。

## 日常管理

在原安装目录用原安装账号执行。

| 操作 | 命令 |
| --- | --- |
| 查看运行和自启状态 | `bash status.sh` |
| 启动或重启 | `bash start.sh` |
| 停止面板并保留自启设置 | `bash stop.sh` |
| 查看最近的日志 | `tail -n 100 data/panel.log` |

数据库位于 `data/data.db`，SQLite 备份保存在 `data/backups/`。备份包含敏感信息，完整恢复还需对应配置、证书和程序文件。

## 卸载

**卸载会永久删除相应安装目录及其数据和备份。** 先将需要保留的文件备份到目录外。若要全部移除，先撤销互通方案，逐台卸载远程节点，最后卸载面板。

- 节点可在「节点管理 → 节点详情 → 其他 → 卸载节点」中处理。Linux 节点也可在其安装目录运行 `sudo bash uninstall.sh`。
- 面板请在面板安装目录运行 `bash uninstall.sh`，确认路径后输入 `DELETE`。此操作不会卸载远程节点。

[发行包构建与发布检查](docs/RELEASE.md) · [验证范围](docs/VALIDATION.md)
