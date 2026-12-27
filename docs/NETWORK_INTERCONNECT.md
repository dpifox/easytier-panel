# v0.8 同机跨主网互通：运行前检查与故障排查

## 运行模型

两个 EasyTier 主网各有一个网关实例，但两个实例必须运行在同一台 Linux 主机的共享 Core 进程中。只共享虚拟网段时无需物理 LAN。若要共享实际 LAN，网关必须直连对应网段。对 full/allowlist，控制中心给每个网关配置添加对侧 LAN 和 overlay CIDR 的 `proxy_network`，并打开 `proxy_forward_by_system`；Agent 使用 Linux 内核路由和转发连接两侧。

```text
EasyTier Network A                 EasyTier Network B
      TUN A                              TUN B
        |                                  |
        +---------- Linux kernel ----------+
                     |
           LAN A interface / LAN B interface
```

本功能不是两个独立服务器之间的 VPN 路由器，也不会自动修改物理 LAN 路由器或客户端 DHCP。

## 应用前检查

```bash
ip -br link
ip -4 route
ip -4 route get 192.168.11.1
ip -4 route get 192.168.20.1
nft list ruleset
sysctl net.ipv4.ip_forward
```

两侧 LAN 的 route-get 结果必须是直连设备路由（有 `dev`，没有 `via`），两个 EasyTier TUN 名称必须不同且 UP；一个 Linux 接口不能同时被多个活动互通方案复用。TOML 中需有：

```toml
ipv4 = "10.145.0.1/24"

[flags]
dev_name = "et-office"
```

另一侧使用不同的静态 overlay CIDR 和不同 `dev_name`。`dhcp=true`、`no_tun=true`、`use_smoltcp=true` 不支持。

## 应用后检查

```bash
ip -4 route show exact 10.145.0.0/24
ip -4 route show exact 10.146.0.0/24
nft list tables | grep 'table inet etcc_'
sysctl net.ipv4.ip_forward
tail -n 200 /opt/easytier-agent/state/agent.log
```

Agent 添加的 overlay 路由使用 `metric 42760` 作为项目所有权标识；移除时只删除匹配设备和该 metric 的路由。不会删除其他程序创建的路由。每个互通方案有独立的 inet 表，表名在互通记录的 nft_table 字段中。转发链仅过滤所选接口对。开启全局转发前应检查其他接口的防火墙策略，最后一个转发方案移除时恢复原始转发值。

## 常见失败

- `LAN ... is not directly connected`: LAN 路由经过了 `via` 下一跳，或网关主机没有直连该 LAN；本版本拒绝自动猜测下一跳。
- `TUN interface ... is not ready`: 检查 Core 日志、`dev_name`、TUN 权限和设备是否 UP。
- `Required system tool is missing`: 安装 `iproute2`、`nftables`、`procps`。
- `CIDRs overlap`: 修改 LAN/overlay 网段，避免任何两侧网段重叠。
- Agent 显示已应用但 ping 不通：检查主机现有 nftables/iptables forward 链、LAN 客户端回程路由、网关是否为 LAN 默认路由，以及对端主机防火墙。ETCC 不会覆盖主机原有防火墙。
- `Gateway TOML changed after interconnect apply`: 不会覆盖节点上的手工修改。先检查并备份 Agent 状态目录，再通过面板或人工恢复一致配置。

## 安全恢复

面板移除会恢复应用前的 TOML。若状态异常，先保留以下目录和日志，不要直接删除：

```text
/opt/easytier-agent/state/network-links/
/opt/easytier-agent/config/
/opt/easytier-agent/state/easytier-core.log
```

不要手工执行 `nft flush ruleset` 或 `ip route flush table main`。如果 Agent 状态文件丢失或损坏，停止对该网关继续下发配置，先人工核对 `nft list ruleset`、`ip route` 和两份 TOML。
