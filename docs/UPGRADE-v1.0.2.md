# EasyTier Control Center v1.0.2 升级与回滚

适用范围为已有的 Linux 原生面板和固定目录节点。可从 v1.0.1、v1.0.0、v0.15.0 或文件名为 v0.14.0、内部版本为 v0.13.0 的原生面板升级。面板保持 Linux 原生安装，数据库仍为 SQLite。

**先备份，再升级主控，保留旧节点观察。** 先选一台可中断的 Linux 节点和一台测试 Windows 主机验收，通过后再分批升级。升级面板会短时中断管理接口，节点升级会重启本机 Agent 和 Core。为远程主机保留独立的 SSH、控制台或远程桌面通道。

从 v1.0.1 升级后，刷新浏览器，在「概览」查看主控版本，在「节点管理」核对实际运行的节点版本。已有节点可保持原版本，后文的节点升级步骤按需执行。

## 目录与权限

面板的常规备份在安装目录的 data/backups/。Linux 节点升级在 /opt/easytier-agent 内下载和解包，完成后清理暂存文件。Windows 安装器在内存校验系统组件，在 %ProgramFiles%\EasyTier-Agent 内更新。安装程序只调整各自安装目录和内容的权限，保留父目录、同级目录的所有者和访问权限。系统服务、服务账号和计划任务由操作系统管理，退役请使用对应卸载脚本。

升级前核实 data/、config/ 和 state/ 中没有指向外部的软链接、硬链接或挂载。自定义 EasyTier 日志和凭据路径须在节点 state/ 内，建议使用相对路径。若出现相关报错，请备份并将外部文件迁回对应目录，不要对整个 /opt、/srv 或 Program Files 递归修改权限。

## 1. 主控备份与升级

用原面板安装账号执行。原来由 root 安装就继续用 root。确认没有未完成的部署、互通、卸载和备份操作。检查磁盘空间，至少能容纳新包、旧目录副本和数据库备份。记录当前访问地址、版本、服务名和自启方式。

以下脚本从下载了新版 ZIP 的目录执行。把 PANEL 改成旧安装目录的绝对路径。备份和解压目录必须在旧目录之外。若以前手动禁用了自启，且希望继续手动启动，在升级命令末尾加 --no-autostart。

~~~bash
set -euo pipefail
umask 077
PANEL=/srv/easytier-panel
ZIP="$PWD/easytier-control-center-v1.0.2.zip"
test -f "$PANEL/.etcc"
test -s "$PANEL/data/data.db"
test -s "$PANEL/data/config.env"
unzip -tq "$ZIP"
WORK="$(mktemp -d "$HOME/etcc-upgrade.XXXXXXXX")"
printf '备份目录 %s\n' "$WORK"
unzip -q "$ZIP" -d "$WORK"
NEW="$WORK/easytier-control-center-v1.0.2"
test -f "$NEW/scripts/upgrade.sh"
bash "$PANEL/status.sh"
bash "$PANEL/stop.sh"
tar -C "$PANEL" -czf "$WORK/before.tar.gz" .
tar -tzf "$WORK/before.tar.gz" >/dev/null
(cd "$WORK" && sha256sum before.tar.gz > before.sha256 && sha256sum -c before.sha256)
bash "$NEW/scripts/upgrade.sh" --dir "$PANEL"
bash "$PANEL/status.sh"
~~~

备份包含密钥、历史记录和证书，请另存到受保护的异机位置。备份失败时先处理错误，如尚未升级可用原目录的 start.sh 恢复服务。升级脚本会另存 SQLite 备份到原目录的 data/backups/，并保留账号、JWT 密钥、节点、网络、配置、证书和访问设置。不要把新版文件直接覆盖到正在运行的面板，也不要用卸载脚本排错。

### 主控验收

1. 检查状态显示运行中及预期的开机自启状态。访问实际面板地址的 /health，确认版本 1.0.2。登录后核对节点数、网络、实例地址、配额与近期统计。出现异常查看 data/panel.log。
2. 旧节点继续走原 HTTP 接口，暂时保持其原有周期。先确认旧节点能上报、执行和回传指令。核实新的外部地址与原地址一致，并且节点可以通过 HTTPS 访问。
3. 在「系统设置 → 节点通信设置」由 Owner 或 Admin 设置团队策略。默认自动模式，轮询和心跳各 15 秒，流量与拓扑各 30 秒，离线阈值 90 秒，WebSocket 重试 60 秒。长连接有任务时主动通知。调整采样和拓扑周期时用心跳的整数倍，离线阈值不低于三倍心跳。旧 Agent 升级后才应用新周期。
4. 如果自行反代，需保留原 API、安装包和脚本路径，转发 Authorization 和 X-ETCC-Claim，允许 /agent/v1/ws 协议升级，不缓存含配对码的响应。访问日志隐藏 token 查询参数。默认自动 HTTPS 仍使用项目内的 Caddy 配置。

已有 Nginx 反代可把下段放入同一 HTTPS server 块，按实际本机监听端口修改。原有其他路径继续转发到面板。先检查配置再重载代理。

~~~nginx
location = /agent/v1/ws {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 120s;
    proxy_send_timeout 120s;
}
~~~

## 2. 使用原节点记录保留数据升级

在「节点管理 → 原节点详情 → 升级 / 重装 → 手动安装 / 更新」生成一次性命令。在对应主机执行其中一条，15 分钟内完成配对。每次重新生成会替换上一次的配对码。不要删除或重建原节点，不要把命令发到聊天、工单或公开日志。配对成功会轮换凭证，配置和状态目录保留。安装器输出目录后，仍须在面板核对版本和最近心跳。

### 下发升级指令

Owner 或 Admin 打开「节点管理 → 安装/更新」或「节点详情 → 升级 / 重装」，选择「下发升级指令」并确认。在「命令记录」查看结果。远程升级通过 HTTPS（本机回环测试除外）下发面板自带的 Agent 和 WebSocket 组件。保留原配对、配置、统计和手动停止状态。Core 和 CLI 版本保持不变，需要更新这两个组件时使用手动安装。升级会短暂重启节点服务，建议预留独立管理通道。

v1.0.1 及更早节点没有此能力，先在原主机执行一次「手动安装 / 更新」，等待新心跳。面板升级不会自动重装现有节点。离线节点 24 小时内上线会执行已下发的任务，领取后 30 分钟仍无回执，请核对节点状态。下发时未使用的配对码失效。若主控版本或升级包在领取前发生变化，任务会失败，需要重新下发。

Agent 在安装目录内的 updates/ 交替使用两个版本目录。校验 SHA-256、版本与启动依赖后重启，通过目标版本心跳确认。若试运行在确认前退出，下次启动使用上次确认的版本。手动重装会清除版本选择记录，改用安装器自带的 Agent。不要自行改动 updates/ 下的文件。

### Linux

安装目录固定为 /opt/easytier-agent。升级前确认系统 Python 3.11+、systemd、curl 和 tar 可用。脚本不修改 /opt 的属主和权限。生产主机应限制不可信账号替换安装目录的能力。更早版本的自定义目录请单独迁移，不能使用本流程强行覆盖。

下面的整机回滚副本由管理员手工创建，安装器不会在外部生成备份。请在独立管理通道中执行备份。备份目录仅 root 可读，包含原服务文件和原节点目录。

~~~bash
set -euo pipefail
NBACK="$(sudo mktemp -d /var/tmp/etcc-node.XXXXXXXX)"
printf '节点备份目录 %s\n' "$NBACK"
sudo systemctl stop easytier-agent.service
sudo tar -C /opt -czf "$NBACK/node.tar.gz" easytier-agent
sudo tar -tzf "$NBACK/node.tar.gz" >/dev/null
sudo cp -a /etc/systemd/system/easytier-agent.service "$NBACK/"
sudo systemctl start easytier-agent.service
~~~

随后执行原节点弹窗中的 Linux 命令。核实原 config/、state/、实例地址和手动停止状态。检查服务及卸载触发器。

~~~bash
sudo systemctl is-enabled easytier-agent.service etcc-agent-remove.path
sudo systemctl is-active easytier-agent.service etcc-agent-remove.path
sudo tail -n 60 /opt/easytier-agent/state/agent.log
~~~

### Windows x64 / ARM64

用管理员 PowerShell 5.1 或更高版本，在 Program Files 下为所有用户安装相应架构的 64 位 Python 3.11+ 并加入 PATH。任务计划程序需可运行 SYSTEM 启动任务。安装器使用 [EasyTier v2.6.4 Windows 发行包](https://github.com/EasyTier/EasyTier/releases/tag/v2.6.4)，核对写入安装器的 SHA-256。摘要取自 [Scoop EasyTier 清单](https://github.com/ScoopInstaller/Extras/blob/master/bucket/easytier.json) 的 v2.6.4 版本。清单主分支会随上游更新，本安装器固定版本。

若目标主机无法直接连接 GitHub，可先将相应架构的原始 ZIP 放到本机，再在同一个管理员 PowerShell 中设置离线包路径。以下为 x64 示例，ARM64 使用 easytier-windows-arm64-v2.6.4.zip。

~~~powershell
$env:ETCC_WINDOWS_ZIP = 'C:\Temp\easytier-windows-x86_64-v2.6.4.zip'
~~~

执行面板提供的 Windows 命令。程序、配置、状态、密钥、日志和 uninstall.cmd 都位于 %ProgramFiles%\EasyTier-Agent。开机任务名为 ETCC-EasyTier-Agent。再次升级前先备份该目录和任务定义，在原机使用原记录的新命令。Linux 的自动跨网互通依赖 nftables 和 Linux 路由管理，Windows 只作普通受管节点。

~~~powershell
Get-ScheduledTask -TaskName 'ETCC-EasyTier-Agent' | Select-Object TaskName,State
Get-Content "$env:ProgramFiles\EasyTier-Agent\state\agent.log" -Tail 60
~~~

## 3. 生产放行检查

- 先从可丢弃节点测试。确认节点版本、原配置、心跳、命令回执、实际隧道连通、流量和拓扑正常。重启主机后验证服务或任务自动启动。Windows 另查虚拟网卡驱动及防火墙放行情况。
- 通过测试代理断开 WSS，保持 HTTPS 可达。核对节点回退后仍可领取和回传指令，再恢复代理并观察自动重连。只需临时停用长连接时，可在通信设置选「仅 HTTP 轮询」，面板地址继续使用 HTTPS。
- 拖动节点和主网络列表的六点手柄。刷新确认当前账号在当前浏览器保留顺序。
- 验收期间监视主控 CPU、线程、内存、数据库占用、错误日志和离线数量。长连接会增加常驻连接和线程，按实际节点数量压测。任一关键功能异常先暂停扩容。

### 删除和卸载的区别

打开节点详情，在「命令记录」右侧选择「其他」。

| 操作 | 主控 | 节点主机 |
|---|---|---|
| 删除节点，不勾选同步 | 清理记录、凭证、实例、关联、配置、统计、配额和命令 | 不下发操作，原进程和网络可能继续运行 |
| 仅下发远程卸载 | 成功后保留节点记录和统计，解除配对 | 清除程序、配置、状态和自启登记 |
| 删除并勾选同步 | 成功回执到达后才清理记录 | 先授权，再执行卸载 |

只有 Owner 或 Admin 可执行上述操作，需输入节点名。审计、已有备份和共享主网络保留。仅删除记录不会收回已分发的网络密钥，也不会移除本机路由。应避免复用仍在线的节点地址，必要时另行轮换网络密钥。网关退役前优先移除已应用的互通。

远程卸载依赖 HTTPS 和新版安装器。离线 24 小时未领取的请求作废，领取后需在 10 分钟内请求授权，30 分钟无回执会标记失败并保留记录。删除已领取命令的记录不能中止已经执行的本机操作。连接中断时主机可能已清理但回执未送达，先核实服务、任务和目录。若管理连接依赖将被卸载的隧道，应使用独立管理网络。手动卸载使用 Linux 目录中的 sudo bash uninstall.sh 或以管理员运行 Windows 的 uninstall.cmd。手动卸载不清理面板记录。

## 4. 回滚

1. 若仅长连接异常，优先切换到轮询并核对代理。若需回退版本，暂停变更并隔离节点访问，防止备份中的旧命令在恢复后执行。确认升级后产生的记录已另外留存，恢复旧库会丢失备份之后的写入。
2. 在原账号下停止面板并确认端口释放。把 PANEL 和 WORK 设置为步骤 1 的真实路径。确认备份校验通过且用户有父目录写权限。下面适用于升级前后自启模式相同的原生安装。若原来为手动启动且升级新增了服务，先用新版升级脚本配合 --no-autostart 解除新增登记。

~~~bash
set -euo pipefail
(cd "$WORK" && sha256sum -c before.sha256)
bash "$PANEL/stop.sh"
FAILED="$PANEL.failed-$(date +%Y%m%d%H%M%S)"
test ! -e "$FAILED"
mv -- "$PANEL" "$FAILED"
mkdir -m 700 -- "$PANEL"
tar -xzf "$WORK/before.tar.gz" -C "$PANEL"
bash "$PANEL/start.sh"
bash "$PANEL/status.sh"
~~~

3. 检查旧版本、原账户和待执行命令，再分批恢复节点访问。已轮换凭证的节点若显示 401，从已恢复的主控重新生成配对命令，使用原记录。v0.15.0 之前的控制面不提供新版远程卸载和通信设置。
4. 若需回退原 Linux 节点，在独立控制台停止服务，备份当前目录和相关服务文件。回退至 v0.15.0 时保留原有卸载单元并从对应备份恢复。仅回退到未配备远程卸载的更早版本时，停用 etcc-agent-remove.path。仅当旧版不含这两个单元时，核实单元首行是本项目的 ETCC removal 标记后再移出系统单元目录。将原节点目录和 easytier-agent.service 从 NBACK 恢复至原路径，保持原 UID 和 GID。执行 sudo systemctl daemon-reload 和 sudo systemctl enable --now easytier-agent.service，再核对配对。不要为回滚执行卸载。
5. 退回旧版软件不会复原已被远程卸载的主机。恢复这些节点需要单独的节点备份和对应主控记录。

## 验证边界

本地测试覆盖真实 SQLite 迁移、旧 Agent、WS/WSS 切换、HTTPS 回退、受控卸载回执、安装包校验和前端逻辑。服务注册、特权清理和网络命令在隔离测试中模拟。尚未在目标 Windows、真实 systemd 重启、公网证书、ARM 主机、生产规模或实际 TUN 转发环境做实机验收。以上检查通过前不要全量上线。
