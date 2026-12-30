# easytier-panel

easytier-panel 是一个用于管理 EasyTier 虚拟网络的 Web 面板。支持接入 Linux 和 Windows 节点、分配虚拟 IP、下发配置和查看网络流量。

面板采用 Linux 原生安装，默认开机自启，使用 SQLite 存储数据，无需 Docker 或独立数据库服务。

![easytier-panel 面板截图](https://cdn.nodeimage.com/i/XG4FFmZPIK1iTum5J6YsMHGXFg8DG3vg.webp)

## 主要功能

| 功能 | 支持的操作 |
| --- | --- |
| 节点管理 | 添加、升级和卸载节点，查看在线状态、版本和最后心跳 |
| 主网络管理 | 创建 IPv4 网段，绑定节点，自动分配或手动指定虚拟 IP |
| 列表排序 | 按名称、创建时间排序，也可手动调整节点和主网络的顺序 |
| 配置与拓扑 | 通过图形界面或 TOML 编辑配置，查看直连和中继路径 |
| 流量与配额 | 按节点或网络统计流量，设置月度或累计配额，超额时告警或自动暂停 |
| 网络互通 | 通过 Linux 网关连接两个主网络，选择完全隔离、网段白名单或全部互通 |

## 安装面板

准备一台运行 systemd 的 Linux 主机，安装 Bash 和 Python 3.11+（含 sqlite3 模块）。使用能写入安装目录且有 sudo 权限的账户，或使用 root。在线安装和升级还需安装 curl。

### 一键安装

自动下载并安装最新正式版。

```bash
curl -fsSL --proto '=https' --proto-redir '=https' https://github.com/dpifox/easytier-panel/releases/latest/download/install-online.sh | bash
```

### 本地安装

下载 [最新正式版](https://github.com/dpifox/easytier-panel/releases/latest) 中的面板安装包，解压后进入包含 `install.sh` 的目录执行：

```bash
bash install.sh
```

### 首次配置

1. **选择安装目录**。按回车默认安装到 `/opt/easytier-panel`，也可指定新目录或独立空目录。
2. **创建管理员账户**。输入用户名和至少 12 位的密码。
3. **选择访问方式**。按下表选择是否启用自动 HTTPS。
4. **登录面板**。打开终端显示的访问地址，使用刚创建的账户登录。

| 选择 | 后续操作 |
| --- | --- |
| `y` 自动 HTTPS | 填写已解析到服务器的公网域名，如 `panel.example.com`。面板使用 Caddy 2，请确保公网可访问 TCP 80 和 443 端口。 |
| `n` 手动配置 | 填写本地端口和可选的外部访问地址。默认监听 `127.0.0.1:8080`，远程访问时请配置 HTTPS 反向代理。 |

> 接入远程节点前，请在「系统设置 → 访问与域名」确认外部地址，确保节点可以访问面板。

## 升级面板

升级前请完整备份原安装目录。使用原安装账户选择以下任一方式，按提示选择**原安装目录**，默认路径为 `/opt/easytier-panel`。旧版用户无需改名或移动目录。

### 一键升级

自动检查最新正式版，仅在发现更高版本时升级。兼容新旧名称的原生安装。

```bash
curl -fsSL --proto '=https' --proto-redir '=https' https://github.com/dpifox/easytier-panel/releases/latest/download/upgrade-online.sh | bash
```

### 本地升级

将新版安装包解压到原安装目录之外，进入新版目录执行：

```bash
bash scripts/upgrade.sh
```

原面板未启用开机自启时，本地升级请追加 `--no-autostart`。升级会短暂重启面板，节点无需重新配对。

## 接入节点并创建网络

### 1. 接入节点

1. 打开「节点管理」，添加节点并复制对应系统的安装命令。
2. 在目标主机上执行命令。配对码仅可使用一次，15 分钟内有效。
3. 返回面板，确认节点显示在线。

| 节点系统 | 运行环境 |
| --- | --- |
| Linux | systemd、Python 3.11+、`curl`、`tar` 和 `sha256sum` |
| Windows | 为所有用户安装 64 位 Python 3.11+ 并加入 PATH，使用管理员 PowerShell 执行命令 |

升级节点时，在「节点管理 → 安装/更新」中选择「下发升级指令」。

### 2. 创建主网络

1. 打开「主网络」，填写名称、EasyTier 网络标识和 IPv4 网段，如 `10.110.110.0/24`。密钥留空时自动生成。
2. 配置至少一个其他节点可访问的对端地址（Peer）。同一主机上的不同实例应使用不同的监听端口。
3. 绑定节点并分配虚拟 IP，面板会自动下发配置。在「主网络 → 网络拓扑」查看连接路径，使用虚拟 IP 测试连通性。

### 3. 配置跨网互通（可选）

将两个网段不重叠的主网络绑定到同一台 Linux 网关，分别设置静态 IPv4 地址和不同的 TUN 接口名。网关需安装 `iproute2`、`nftables` 和 `sysctl`。

在「网络互通 → 新建方案」中选择目标网络、共享网关和访问策略，保存后点击「应用方案」。共享 Core 会重启，其他网络可能短暂断线。

## 日常管理

使用原安装账户，在**面板安装目录**执行以下命令。

| 操作 | 命令 |
| --- | --- |
| 查看运行和自启状态 | `bash status.sh` |
| 启动或重启 | `bash start.sh` |
| 停止并保留开机自启 | `bash stop.sh` |
| 查看最近 100 行日志 | `tail -n 100 data/panel.log` |

面板数据库位于 `data/data.db`，自动备份保存在 `data/backups/`。可在「系统设置 → 存储与清理」查看空间占用和调整保留策略。

## 卸载

> **卸载会永久删除对应安装目录及其中的全部数据和备份。** 请先将需要保留的文件复制到目录外。

| 卸载对象 | 操作 |
| --- | --- |
| 节点 | 在「节点管理 → 节点详情 → 其他 → 卸载节点」按提示操作。Linux 节点也可在安装目录执行 `sudo bash uninstall.sh`。 |
| 面板 | 在面板安装目录执行 `bash uninstall.sh`，核对路径后输入 `DELETE` 确认。 |

卸载面板不会自动卸载远程节点。如需全部移除，请先撤销网络互通方案，再卸载节点，最后卸载面板。
