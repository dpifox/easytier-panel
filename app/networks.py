"""Managed address reservations. Call mutations inside BEGIN IMMEDIATE."""
import ipaddress
import json
import secrets
import tomllib

def subnet(value):
    try:
        block = ipaddress.IPv4Network(str(value), strict=True)
        if '/' not in value or not 1 <= block.prefixlen <= 30:
            raise ValueError
        if any(block.overlaps(ipaddress.ip_network(b)) for b in ('0.0.0.0/8','127.0.0.0/8','224.0.0.0/3')):
            raise ValueError
        return block
    except (TypeError,ValueError):
        raise ValueError("请填写有效 IPv4 网络地址和前缀（/1 至 /30），例如 10.110.110.0/24")

def address(block, value):
    try:
        v = str(value).strip()
        iface = ipaddress.IPv4Interface(v if '/' in v else f'{v}/{block.prefixlen}')
        if iface.network != block or iface.ip in (block.network_address,block.broadcast_address):
            raise ValueError
        return str(iface)
    except ValueError:
        raise ValueError(f"请填写 {block} 内的主机 IP，不能使用网络地址、广播地址或其他前缀")

def reserve(con,nid,cidr,requested,exclude=''):
    block = subnet(cidr)
    used = {r[0] for r in con.execute("SELECT reserved_ip FROM node_instances WHERE network_id=? AND id<>?",(nid,exclude))}
    for record, in con.execute("""SELECT c.portal FROM instance_controls c JOIN node_instances i
            ON c.instance_id=i.id WHERE i.network_id=?""",(nid,)):
        portal=json.loads(record)
        if portal.get("modern"):
            used.update(c["virtual_ip"] for c in portal.get("clients",[]))
    if requested:
        ip = address(block, requested)
        if ip in used:
            raise ValueError("该地址已被占用（含已解绑实例的保留地址）")
        return ip
    for ip in block.hosts():
        candidate = str(ip)+'/'+str(block.prefixlen)
        if candidate not in used:
            return candidate
    raise ValueError("此网段已没有可用地址")

def options(con,team,nid,body,tag):
    old = con.execute("SELECT * FROM networks WHERE id=? AND team_id=?",(nid,team)).fetchone()
    cidr = body.get('cidr',old['cidr'] if old else '')
    secret = body.get('network_secret') or (old['network_secret'] if old else '')
    if not isinstance(secret,str) or len(secret)>256 or '\n' in secret or '\r' in secret:
        raise ValueError("密钥最多 256 字符，不能换行")
    if not cidr and old and not old['cidr']:
        return '',secret
    block = subnet(cidr)
    for row in con.execute("SELECT cidr FROM networks WHERE team_id=? AND id<>? AND cidr<>''",(team,nid)):
        if block.overlaps(subnet(row[0])):
            raise ValueError(f"与已有网段 {row[0]} 重叠")
    if old:
        instances = con.execute("SELECT * FROM node_instances WHERE network_id=?",(nid,)).fetchall()
        if instances and old['cidr'] and (old['cidr']!=str(block) or old['network_name']!=tag or secret!=old['network_secret']):
            raise ValueError("已有实例的网段、标识和密钥不能直接替换，请新建网络迁移节点")
        if not old['cidr']:
            for inst in instances:
                row=con.execute("SELECT toml FROM configs WHERE instance_id=? ORDER BY version DESC LIMIT 1",(inst['id'],)).fetchone()
                raw=inst['virtual_ipv4']
                if row:
                    cfg=tomllib.loads(row[0])
                    ident=cfg.get('network_identity',{})
                    if not isinstance(ident,dict) or ident.get('network_name')!=tag or cfg.get('dhcp') or not cfg.get('ipv4'):
                        raise ValueError("旧实例须先配置相同网络标识和网段内静态地址")
                    prior=ident.get('network_secret','')
                    if not prior or (secret and secret!=prior):
                        raise ValueError("请先统一旧实例的网络密钥")
                    secret=prior
                    raw=cfg['ipv4']
                ip=reserve(con,nid,str(block),raw,inst['id'])
                con.execute('UPDATE node_instances SET reserved_ip=?,virtual_ipv4=? WHERE id=?',(ip,ip,inst['id']))
    return str(block),secret or secrets.token_urlsafe(24)

def plans(con,team,nid,ids):
    if ids is None: return
    if not isinstance(ids,list) or not all(isinstance(i,str) for i in ids):
        raise ValueError("请选择需要共享的网络")
    selected=set(ids)
    valid={r[0] for r in con.execute("SELECT id FROM networks WHERE team_id=? AND id<>? AND cidr<>''",(team,nid))}
    if selected-valid:
        raise ValueError("仅能选择本团队其他已配置网段")
    for a,b in con.execute("SELECT a,b FROM share_plans WHERE a=? OR b=?",(nid,nid)):
        if (b if a==nid else a) not in selected:
            if con.execute("SELECT 1 FROM network_links WHERE (network_a_id=? AND network_b_id=?) OR (network_a_id=? AND network_b_id=?)",(a,b,b,a)).fetchone():
                raise ValueError("请先撤销并删除对应互通方案")
            con.execute("DELETE FROM share_plans WHERE a=? AND b=?",(a,b))
    for other in selected:
        con.execute("INSERT OR IGNORE INTO share_plans VALUES(?,?)",sorted([nid,other]))

def initial(net,ip,name,iid):
    q=lambda x:json.dumps(x,ensure_ascii=False)
    entries=''.join('[[peer]]\nuri = '+q(uri)+'\n\n' for uri in json.loads(net['default_peers']))
    return (f'instance_name = {q(name)}\nipv4 = {q(ip)}\n\n[network_identity]\n'
            f'network_name = {q(net["network_name"])}\nnetwork_secret = {q(net["network_secret"])}\n\n'
            f'{entries}[flags]\ndisable_p2p = true\ndev_name = "et{iid[:8]}"\n')

def peers(con,nid,body):
    from urllib.parse import urlsplit
    if 'default_peers' not in body:return
    items=body['default_peers']
    if not isinstance(items,list) or len(items)>64: raise ValueError('请填写不超过 64 个 Peer')
    for item in items:
        if not isinstance(item,str) or len(item)>300 or any(c.isspace() for c in item):raise ValueError('Peer 格式错误')
        try:
            u=urlsplit(item)
            if (not u.hostname or not u.port or u.scheme not in ('udp','tcp','ws','wss','quic','wg')
                or u.username is not None or u.query or u.fragment or u.path): raise ValueError
        except ValueError:raise ValueError('请填写正确的 Peer 协议、IP 或域名及端口')
    con.execute("UPDATE networks SET default_peers=? WHERE id=?",(json.dumps(list(dict.fromkeys(items))),nid))
