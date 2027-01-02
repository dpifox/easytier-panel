# easytier-panel v1.3.0 验证范围

在 Linux x86_64 使用临时目录、临时数据库和本机回环地址运行。以下命令从包根目录执行。尖括号部分指向本机解压出的文件或目录，运行时请替换成实际路径。

| 入口 | 覆盖内容 |
|---|---|
| `bash scripts/test.sh` | 原有安装、升级、身份与角色、通信、实例、配置、监控、互通及脚本测试。新增控制 API 及前端回归。 |
| `python3 tests/online_release_test.py <v1.2.0解压目录> <附件目录>` | 只替换临时测试脚本的下载函数。新装、旧版内置升级脚本和新版升级入口，核对旧登录会话、品牌、配对凭据、IP、TOML、备份完整性、错误摘要和同版跳过。 |
| `python3 scripts/check-release.py <附件目录>` | 对照 SHA256SUMS，验证压缩包、版本、内外脚本及三种架构的节点包。正式发布后追加 `--latest` 检查实际 GitHub 元数据和两条一键链接。 |
| `python3 tests/verification_test.py` | 登录策略、权限、密钥保留和清除、临时封禁、域名与操作、令牌复用和服务异常。使用模拟 Siteverify 响应，未使用真实站点密钥。 |
| `python3 tests/mapping_test.py` | 本机 TCP、UDP、Linux 回环网卡绑定、来源限制、并发与限速、月配额、权限、过期停用、事件去重及存储清理。TUN 信息使用模拟值。 |
| `python3 tests/session_team_test.py` | 四种团队角色、添加成员、权限、修改显示名称、登录时长、重启持久化和全员登出。 |
| `python3 tests/diagnostics_test.py` | 真实 HTTP 与 SQLite，模拟定向拓扑、丢包、延迟、切换及 ICMP 回包。核对角色授权、队列、压缩历史、容量压力、行数和日期清理、临时备份与节点日志。 |
| `python3 tests/retention_test.py` | 自动与手动清理、关闭自动清理、快照与趋势、历史版本、任务、备份、安装包、日志轮换和 SQLite 完整性。 |
| `python3 tests/control_test.py` | 连接去重、历史采样、模板及独立默认值、冲突、ACL、密钥、历史恢复、Portal 地址保留与一次性回执、Viewer 限制。Node.js 运行页面代码并连接测试 HTTP 服务，覆盖两套主题、排名筛选、二维码编码和批量加入。 |
| `python3 tests/upgrade_from_107.py <原版解压目录>` | 用 v1.0.7 原安装器创建测试实例，原地升级并复查登录、网络及节点 ID、静态地址、原始 TOML、备份、SQLite 完整性及外键。 |
| `python3 tests/live_pairing.py` 和 `python3 tests/tls_transport_test.py` | 本地 Agent 下载、安装、配对、心跳，临时 TLS 代理下的断线、轮询回退及 WSS 重连。 |
| `python3 tests/live_portal.py <core> <cli>` | 本机面板、Agent 与 2.6.4 Core/CLI 真实启动，验证 ACL 和 Portal 配置下发、读取结果及命令历史脱敏。 |
| `ET_TEST_CORE=<core> ET_TEST_CLI=<cli> python3 tests/control_test.py` | 额外启动真实 Core，使用 CLI 确认 ACL 端口以及 WireGuard 配置可读取。 |

正式发布时建议另在回环 HTTPS 测试服务中运行两份未改写的在线脚本，检查下载重定向、终端输入及无终端版本检查。线上 v1.3.0 附件需在正式发布后复核，步骤见[发布说明](RELEASE.md)。安装测试还覆盖新版文件缺失或节点包损坏时旧进程继续服务。

本版使用 Playwright 和无头 Chromium 138 在桌面与 390 像素宽视口测试。可用 ET_TEST_BROWSER=1 及 CHROMIUM_PATH 指向本地浏览器，分别运行 tests/control_test.py 和 tests/diagnostics_test.py。覆盖排名、配置、ACL、密钥、批量入网、Portal、诊断趋势回看、矩阵、链路换向和阈值保存。未在真实移动端或 Windows、ARM 设备运行。主动检测使用受控的 ping 命令回包。没有实测跨设备 TUN、外网通信、生产代理或真实 Cloudflare 站点验证。

下列旧版记录保留原验收范围，以文首表格和本版说明为准。

# easytier-panel v1.0.7 验证范围

- 使用临时 SQLite 数据库和本机 HTTP 服务验证单层与多层转发、伪造来源、白名单预检不写入、保存防误锁、登录保护和节点路径。
- 测试 Owner 上传、无权写入、无效像素、PNG 内容、只修改名称、重启保留、白名单拦截与恢复默认。Node.js 前端测试使用模拟画布与 DOM 验证非方形图片定位、预览、登录页与标签页图标切换。
- 使用本地发行文件模拟 GitHub 下载并在临时目录从 v1.0.6 原地升级。未连接生产反代，未在真实浏览器中验证图片解码与标签页缓存。

# easytier-panel v1.0.6 验证记录

- 使用 Linux x86_64 临时目录验证新版在线入口。用本地 ZIP 模拟 GitHub 发行记录，分别安装新旧名称的面板包，并实际运行 v1.0.4 至 v1.0.5 再至 v1.0.6 的原地升级。核对版本、旧会话、网络 ID、自定义品牌、登录策略、数据库备份和手动启动模式。
- 验证新旧 VERSION 名称、附件优先级、ZIP 和 tar.gz 解包、同版跳过、禁止自动降级、错误摘要及越界路径。通过实际 GitHub 接口检查旧名称发行附件。新版尚未发布，发布前请用本地发行包安装或升级。
- 全套本地回归使用 `bash scripts/test.sh`。另用 `python3 tests/live_pairing.py` 验证本机内置 Agent 下载、安装、配对和心跳。校验三个架构的内置包和二进制摘要。系统服务和 Windows 计划任务使用测试替身，未在真实 Windows、ARM 主机或生产环境执行。

---

# v1.0.4 验证记录

- 在 Linux x86_64 临时目录安装原 v1.0.3 发行包，创建带密钥的测试网络，生成备份并模拟旧文件权限较宽的情况。原地升级到 v1.0.4 后，核对版本、原会话、账号重新登录、网络 ID 和密钥、升级前备份与历史备份权限。
- 运行 `python3 tests/login_security_test.py`。覆盖验证码的来源绑定、正确答案、失效与重放，滚动窗口、并发失败、临时封禁与到期、进程重启、Owner 权限、解封、可信代理、IPv4/IPv6 白名单和防止误锁。使用临时数据库和测试账户，验证备份权限、拒绝软链接和 SQLite 完整性。
- 使用项目的 Node.js 前端测试验证登录验证码、封禁提示、日夜主题下设置页渲染及权限菜单。未在实际浏览器中完成端到端点击验证。
- 使用本机内置 x86_64 Agent 检查安装下载、配对和心跳。使用临时证书和本地 TLS 代理检查 WSS 断线、HTTPS 回退、重连和迁移。三种 Linux 架构的内置包均校验文件及清单，未在 ARM 实机运行。
- 本次验证没有连接生产环境。systemd、Windows 计划任务和内置 Caddy 的管理测试使用模拟服务。公网证书、生产反代实际传递的客户端 IP 和跨主机隧道仍需部署后核对。

全套本地回归命令为 `bash scripts/test.sh`。另可执行 `python3 tests/live_pairing.py` 和 `python3 tests/tls_transport_test.py`。升级和自检步骤见 [安全设置与恢复](UPGRADE-v1.0.4.md)。

---

# v1.0.3 验证记录

- 在 Linux x86_64 临时目录安装原版 v1.0.2 面板，创建节点，使用新版升级脚本升级至 v1.0.3。核对原登录会话、节点 ID、地址设置和新字段。
- 使用本地 TLS 代理、测试证书和真实 v1.0.2 Agent 验证迁移。旧入口为 127.0.0.1，新入口为 localhost。排队后修改地址和轮询周期，检查节点领取时使用新设置。确认后阻断旧入口并重启，检查没有访问旧地址。再次改到不可达地址时，原配置继续生效。新版 Agent 也单独通过此测试。
- 同版本模拟文件触发普通升级时无 EasyTier 下载。强制更新时从面板下载一次真实的 x86_64 包，再次普通升级后检查文件未更换。另以实际运行的 v2.6.4 Core 和 CLI 在无 TUN 环境执行 v1.0.2 强制升级，检查新地址、Core 恢复和 TOML 保留。
- 检查版本比较、缺失和损坏文件、较高版本保留、异常地址、同版重装、调度冲突、回退和上报确认。三个 Linux 架构包核对外层及内部 SHA-256、清单、Agent 文件和 WebSocket 组件。前端用 Node.js 执行渲染及点击处理逻辑。
- 以上为本机测试。Linux 系统服务、Windows 计划任务、Windows 文件安装和内置 Caddy 进程使用模拟环境。未对公网证书签发、真实 Windows 或 ARM 设备、跨机隧道进行验证。

从解压目录执行 `bash scripts/test.sh`。额外的本机配对和 HTTPS 测试可运行以下命令。HTTPS 测试需要 OpenSSL，第三行的参数为保留的旧版发行目录中的 Agent 路径，旁边需要有原版 ws.zip。

~~~bash
python3 tests/live_pairing.py
python3 tests/tls_transport_test.py
python3 tests/tls_transport_test.py ../easytier-control-center-v1.0.2/agent/agent.py
~~~

---

# v1.0.2 验证记录

- 使用 v1.0.1 程序创建 SQLite 数据库并启动旧 Agent，切换到 v1.0.2 面板后核对原账号、网络、节点和命令。旧节点可继续执行 Core 重启，自动升级请求被拒绝，队列未新增无效升级任务。
- 在本机用真实面板和 Agent 测试远程升级。覆盖同版本重装、模拟下一补丁版本、损坏文件回退、命令超时、权限、重复任务、手动停止标记和心跳回执。测试进程模拟服务管理器重新启动 Agent。使用真实 Linux x86_64 Core 与 CLI 在无 TUN 环境验证重连、配置与配对令牌保留。
- 前端用 Node.js 运行实际渲染与点击处理逻辑，检查列表入口、详情菜单、旧版提示、确认与取消、权限和命令参数。没有进行浏览器视觉验收。Windows 计划任务和 Linux 系统服务在隔离环境模拟，未在 Windows、ARM 或生产网络部署。
- 受测试盘空间限制，安装与服务用例分批运行，面板安装使用单架构包，服务管理另行隔离测试。三个 Linux 架构包的清单、脚本、Core 和 CLI 摘要均已检查。
- 在完整解压目录执行 `bash scripts/test.sh` 可运行含 `tests/upgrade_test.py` 的回归测试。另可执行 `python3 tests/live_pairing.py` 和 `python3 tests/tls_transport_test.py`。前者按本机架构选择内置包，后者需要 OpenSSL。

---

# v1.0.1 验证记录

在 Linux x86_64 环境运行测试。Python 3.12、系统 Python 3.13 和 Node.js 24。系统级服务、账号和网络管理命令在临时目录中模拟。

| 项目 | 结果和范围 |
|---|---|
| 版本显示 | 核对主控与发行包版本、节点实际 Agent 版本、Core 与 CLI 的完整版本、离线提示、重新配对、缺失字段、特殊字符与刷新。 |
| 安装边界 | 面板手动备份忽略外部路径变量，外部链接触发保护。对比安装、升级、卸载前后的父目录和同级文件的 UID、GID、权限、inode 及文件内容。 |
| 节点目录 | Linux 在测试主机的临时 opt 目录中运行下发脚本的 Python 安装逻辑。下载、解包、校验、重装、启动 Agent 和心跳均使用真实文件。Windows 通过模拟计划任务和 icacls 命令检查授权目标、数据保留和卸载。 |
| 旧数据升级 | 使用 v0.15.0 及文件名为 v0.14.0、内部标记为 v0.13.0 的旧程序和真实 SQLite 数据，连续升级两次。系统服务适配测试环境。核对账号、会话、凭证、网段、地址、TOML、任务、备份和外键完整性。 |
| 旧节点迁移 | 原包 Agent 经 HTTP 领取并执行任务。在原状态目录改用新版 Agent，重新配对并建立 WS，确认旧凭证失效、原手动停止状态保留。 |
| 长连接 | 真实本地面板和 Agent。验证 WS 通知、领取、提交结果、切换轮询、拒绝升级时回退。临时证书与本地 TLS 代理实测 WSS 中断、HTTPS 执行命令和自动重连。 |
| 删除与卸载 | 主控级联清理、错误名称、凭证吊销、重复领取、过期、错误票据、错误节点身份、重复授权和成功回执。Linux 卸载助手连接真实本地面板，系统清理由测试替身代替。 |
| Windows | 从运行中的面板读取安装脚本，执行其中的 Python 引导解析并逐一对照内嵌文件。合成 ZIP 测试文件选择和错误摘要拒绝。未在 Windows 或 PowerShell 上执行。 |
| 原生安装 | 已通过。运行真实的 Bash 安装入口、独立 Python 进程和 SQLite。测试交互回车默认路径、自选中文含空格路径、密码隐藏、实际登录和路径输出 |
| HTTPS 交互 | 已通过。伪终端输入空白、无效选项、y/n 和无效域名，分别走自动与手动分支。代理使用本地替身，确认关闭时回收进程 |
| 面板自启 | 通过隔离测试。模拟 systemctl、自启链接和本机就绪通知传输，执行服务模板中的真实 Python 命令，检查 READY=1、登录、在线自启状态、停机后模拟再次开机、升级、登记失败回滚、服务归属冲突、卸载失败重试与清理 |
| 文件归属与卸载 | 已通过。拒绝非空目录、错误安装标记、未确认卸载。确认卸载会清除面板并保留同级无关文件。手动模式直接删除目录后端口关闭、运行锁释放、模拟代理退出，未重建目录 |
| 运行与数据 | 已通过。检查停止、重复启动、端口占用失败、在线切换端口、定时备份、备份完整性、原生升级、原账号与登录会话保留 |
| 旧版迁移 | 使用模拟 Docker 命令验证容器归属检查、停止与删除 |
| 面板应用 | 已通过。覆盖认证、角色、旧数据库迁移、网络创建、地址分配、节点绑定、配置生成、命令队列、流量、配额和存储清理 |
| 前端 | Node.js 执行实际前端脚本，模拟浏览器 DOM 和本地存储，排序、筛选、手动顺序、用户隔离、亮暗主题渲染和编辑器测试通过 |
| 节点安装和卸载 | 临时目录内验证原生安装、重装、旧数据迁移、数据路径和专属网络状态清理。账号、systemd、ip、nft 和 sysctl 使用模拟系统操作 |
| Agent 与 EasyTier | 三个架构包内容和 SHA-256 核对通过。用真实 x86_64 Agent 和原生面板完成下载、配对及心跳。真实 Core/CLI 无 TUN 测试覆盖 RPC、多实例配额暂停与恢复、部署失败和中断回滚 |

## 复测

从解压目录执行以下命令。测试使用临时目录和回环地址。

~~~bash
bash scripts/test.sh
python3 tests/live_pairing.py
python3 tests/tls_transport_test.py  # 需要 OpenSSL 命令
~~~

另可按 README 运行 tests/real_core_smoke.sh、tests/real_quota.py 与 tests/real_recovery.py。使用匹配当前架构的 Core 和 CLI。

## systemd 主机验收步骤

1. 在隔离的 Linux 测试机运行 `bash install.sh`，记录输出的安装目录和完整服务名。进入安装目录，用 `bash status.sh` 核对运行和自启状态。
2. 将完整服务名赋给变量 `unit`。使用 `systemctl is-enabled "$unit"` 和 `systemctl is-active "$unit"`，预期分别得到 `enabled`、`active`。安排测试机重启后再次验证，并访问实际端口的 `/health`。
3. 对可丢弃的测试实例，在安装目录运行 `bash uninstall.sh` 并输入 `DELETE`。确认安装目录、`/etc/systemd/system/$unit` 和 `/etc/systemd/system/multi-user.target.wants/$unit` 均不存在，原端口已释放。
4. 节点另在节点主机验证 `easytier-agent.service` 和面板心跳。先在节点卸载，再卸载面板。

## 验证边界

未在用户服务器部署。没有实测真实 Docker 容器退役、系统级 systemd 登记、整机重启和清除、虚拟网卡、跨机网络转发和公网证书申请。未实测 Windows 任务、PowerShell、驱动或下载真实 Windows ZIP。未运行 ARM 二进制或在实际手机上验收。升级前应单独保留可恢复的旧安装目录备份，在隔离主机验收上述涉及宿主机的操作。
