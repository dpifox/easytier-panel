"""Network intent, safe TOML edits and previews. All mutations share the deploy transaction."""
import base64
import datetime
import hashlib
import ipaddress
import json
import re
import secrets
import threading
import time
import tomllib
from urllib.parse import urlsplit

import networks

def migrate(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS network_controls (
      network_id TEXT PRIMARY KEY REFERENCES networks(id) ON DELETE CASCADE,
      profile TEXT NOT NULL DEFAULT '{}', acl TEXT NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS instance_controls (
      instance_id TEXT PRIMARY KEY REFERENCES node_instances(id) ON DELETE CASCADE,
      overrides TEXT NOT NULL DEFAULT '{}', portal TEXT NOT NULL DEFAULT '{}', revision INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS node_addresses (
      machine_id TEXT PRIMARY KEY REFERENCES machines(id) ON DELETE CASCADE, address TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS link_history (
      network_id TEXT REFERENCES networks(id) ON DELETE CASCADE, bucket INTEGER, direct INTEGER, total INTEGER,
      PRIMARY KEY(network_id,bucket));
    """)

def settings(db, nid):
    r = db.execute("SELECT profile,acl,revision FROM network_controls WHERE network_id=?",(nid,)).fetchone()
    return (json.loads(r[0]), json.loads(r[1]), r[2]) if r else ({},{},0)

def personal(db, iid):
    r = db.execute("SELECT overrides,portal,revision FROM instance_controls WHERE instance_id=?",(iid,)).fetchone()
    return (json.loads(r[0]), json.loads(r[1]), r[2]) if r else ({},{},0)

def current(db, iid):
    r = db.execute("SELECT toml FROM configs WHERE instance_id=? ORDER BY version DESC LIMIT 1",(iid,)).fetchone()
    return r[0] if r else ''

def fingerprint(db, net):
    rows = list(db.execute("""SELECT i.id,i.config_version,i.bound,i.machine_id,coalesce(c.revision,0),m.core_version
        FROM node_instances i LEFT JOIN instance_controls c ON c.instance_id=i.id JOIN machines m ON m.id=i.machine_id
        WHERE i.network_id=? ORDER BY i.id""",(net['id'],)))
    key = [net['updated_at'],net['network_name'],net['cidr'],net['default_peers'],settings(db,net['id'])[2],*[list(r) for r in rows]]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()

def require(ok, msg):
    if not ok:
        raise ValueError(msg)

# Only rewrite affected top-level sections. Validate by parsing again so an unusual TOML
# layout (including inline tables and multiline strings) can never drop unrelated fields.
def key(k):
    return k if re.fullmatch(r'[a-zA-Z0-9_-]+',k) else json.dumps(k,ensure_ascii=False)

def literal(v):
    if isinstance(v,dict):
        return '{ '+', '.join(key(k)+' = '+literal(x) for k,x in v.items())+' }'
    if isinstance(v,list):
        return '['+', '.join(map(literal,v))+']'
    if isinstance(v,(datetime.date,datetime.time)):
        return v.isoformat()
    return json.dumps(v,ensure_ascii=False,allow_nan=False)

def section(k,v):
    if isinstance(v,dict):
        return '['+key(k)+']\n'+''.join(key(x)+' = '+literal(y)+'\n' for x,y in v.items())
    if isinstance(v,list) and v and all(isinstance(x,dict) for x in v):
        return ''.join('[['+key(k)+']]\n'+''.join(key(x)+' = '+literal(y)+'\n' for x,y in d.items()) for d in v)
    return ''

def rewrite(text, data):
    old=tomllib.loads(text)
    changed={k for k in old.keys()|data.keys() if old.get(k)!=data.get(k)}
    if not changed:
        return text
    keep=[]
    skip=False
    for line in text.splitlines(keepends=True):
        head=re.match(r'^\s*\[\[?\s*([\w-]+)\s*(?:\.|\])',line)
        if head:
            skip=head[1] in changed
        if not skip:
            keep.append(line)
    draft=''.join(keep).rstrip()+'\n'
    for k in sorted(changed & data.keys()):
        draft+='\n'+section(k,data[k])
    try:
        if tomllib.loads(draft)==data:
            return draft
    except ValueError:
        pass
    root, tables=[],[]
    for k,v in data.items():
        s=section(k,v)
        if s: tables.append(s)
        else: root.append(key(k)+' = '+literal(v))
    out='\n'.join(root)+'\n\n'+'\n'.join(tables)
    require(tomllib.loads(out)==data,'无法无损转换此 TOML，请使用专家模式')
    return out

FLAGS=('mtu','disable_p2p','enable_encryption','disable_ipv6','latency_first','lazy_p2p','disable_udp_hole_punching','disable_tcp_hole_punching','multi_thread')
FIELDS=(*FLAGS,'peer','listeners')

def validate_fields(values, personal=False):
    require(isinstance(values,dict) and set(values)<=set(FIELDS),'模板字段无效')
    out={}
    for k,v in values.items():
        if v is None or v=='':
            if personal: out[k]=None
            continue
        if k=='mtu':
            require(type(v)==int and 576<=v<=9000,'MTU 范围为 576–9000')
        elif k in FLAGS:
            require(type(v)==bool,'开关值无效')
        else:
            require(isinstance(v,list) and len(v)<=64,'监听或对端地址最多 64 项')
            for uri in v:
                require(isinstance(uri,str) and len(uri)<=300 and not re.search(r'\s',uri),'地址格式错误')
                u=urlsplit(uri)
                require(u.scheme in ('tcp','udp','wg','ws','wss','quic') and u.hostname and u.port is not None
                        and (u.port or k=='listeners') and u.username is None and not (u.query or u.fragment or u.path),
                        '请检查监听或对端地址的协议、主机和端口')
            v=list(dict.fromkeys(v))
        out[k]=v
    return out

def read_field(data,k):
    if k in FLAGS: return data.get('flags',{}).get(k)
    if k=='peer' and 'peer' in data:
        return [p.get('uri') for p in data[k]]
    return data.get(k)

def apply_fields(data,profile,own,keys):
    for k in sorted(keys):
        v=own.get(k,profile.get(k))
        if read_field(data,k)==v: continue
        target=data.setdefault('flags',{}) if k in FLAGS else data
        if k=='peer':
            require(all(set(p)=={'uri'} for p in data.get('peer',[])),'Peer 含独立参数，请先在专家模式处理')
            if v is not None: v=[{'uri':x} for x in v]
        if v is None: target.pop(k,None)
        else: target[k]=v
    flags=data.get('flags',{})
    require(not(flags.get('disable_p2p') and flags.get('p2p_only')),'禁用 P2P 与仅允许 P2P 冲突')

def validate_acl(a):
    require(isinstance(a,dict) and type(a.get('enabled'))==bool and a.get('default') in ('allow','deny'),'请设置 ACL 默认动作')
    rows=a.get('rules')
    require(isinstance(rows,list) and len(rows)<=200,'每个网络最多 200 条规则')
    rules=[]
    for i,r in enumerate(rows,1):
        msg=f'规则 {i}：'
        require(isinstance(r,dict) and r.get('action') in ('allow','deny') and type(r.get('enabled'))==bool,msg+'请检查动作')
        require(r.get('proto') in ('tcp','udp','icmp','any'),msg+'协议无效')
        name=str(r.get('name','')).strip() or f'rule-{i}'
        require(len(name)<=60 and not re.search(r'[\r\n]',name),msg+'名称无效')
        item=dict(name=name,enabled=r['enabled'],proto=r['proto'],action=r['action'])
        for field in ('src','dst'):
            val=str(r.get(field,'')).strip()
            try: item[field]=str(ipaddress.IPv4Network(val)) if val else ''
            except ValueError: raise ValueError(msg+'请填写 IPv4 或规范网段，留空表示全部')
        p=str(r.get('ports','')).strip()
        ports=[s.strip() for s in p.split(',')] if p else []
        require(not ports or r['proto'] in ('tcp','udp'),msg+'只有 TCP、UDP 可指定端口')
        for port in ports:
            m=re.fullmatch(r'([1-9][0-9]{0,4})(?:-([1-9][0-9]{0,4}))?',port)
            require(m and int(m[1])<=int(m[2] or m[1])<=65535,msg+'请检查端口或范围')
        rules.append(dict(item,ports=','.join(ports)))
    return dict(enabled=a['enabled'],default=a['default'],rules=rules)

def chain(acl):
    actions={'allow':1,'deny':2}
    rules=[]
    for idx,r in enumerate(acl['rules']):
        rules.append(dict(name=f"panel-{idx+1} {r['name']}",priority=60000-idx,enabled=r['enabled'],
            action=actions[r['action']],protocol={'tcp':1,'udp':2,'icmp':3,'any':5}[r['proto']],
            source_ips=[r['src']] if r['src'] else [],destination_ips=[r['dst']] if r['dst'] else [],
            ports=r['ports'].split(',') if r['ports'] else [],stateful=True))
    return dict(acl_v1=dict(chains=[dict(name='panel-inbound',chain_type=1,enabled=True,
                                         default_action=actions[acl['default']],rules=rules)]))

def initial(db, net, text):
    profile,acl,_=settings(db,net['id'])
    data=tomllib.loads(text)
    apply_fields(data,profile,{},set(profile))
    if acl.get('enabled'): data['acl']=chain(acl)
    return rewrite(text,data)

def track_edit(db, inst, data, previous):
    profile,acl,_=settings(db,inst['network_id'])
    if acl.get('enabled'):
        require(data.get('acl')==chain(acl),'请从主网络的 ACL 页面修改统一策略')
    own,portal,_=personal(db,inst['id'])
    if portal:
        require(data.get('vpn_portal_config')==previous.get('vpn_portal_config'),'已由 VPN Portal 管理，请从客户端页面修改')
    for k in set(profile)|set(own):
        if read_field(data,k)!=read_field(previous,k):
            own[k]=read_field(data,k)
    if own:
        db.execute("""INSERT INTO instance_controls(instance_id,overrides) VALUES(?,?)
                   ON CONFLICT(instance_id) DO UPDATE SET overrides=excluded.overrides,revision=revision+1""",
                   (inst['id'],json.dumps(own)))

def diff(a,b):
    def flatten(data,path=''):
        if isinstance(data,dict):
            for k,v in data.items(): yield from flatten(v,path+'.'+k if path else k)
        elif isinstance(data,list) and any(isinstance(v,dict) for v in data):
            for n,v in enumerate(data): yield from flatten(v,f'{path}[{n+1}]')
        else: yield path,data
    old,new=dict(flatten(a)),dict(flatten(b))
    def fmt(d,k):
        if k not in d: return '未设置'
        if re.search('secret|key|password|token|credential|auth|proxy_url',k,re.I): return '••••••'
        if isinstance(d[k],str) and '://' in d[k] and any(c in d[k] for c in '@?#'):return '••••••'
        return str(d[k])[:180]
    return [[k,fmt(old,k),fmt(new,k)] for k in sorted(old.keys()|new.keys()) if old.get(k)!=new.get(k)]

def modern(v):
    return tuple(map(int,re.findall(r'\d+',v or '')[:2])) >= (2,7)

def portal_view(data,record,modern_core):
    cfg=data.get('vpn_portal_config') or {}
    return dict(enabled=bool(cfg) and cfg.get('enabled',True),modern=modern_core,
        listen=cfg.get('wireguard_listen',''),endpoint=record.get('endpoint',''),
        cidr=cfg.get('client_cidr',''),clients=cfg.get('clients',[]) if modern_core else record.get('clients',[]),
        retired=record.get('retired',[]))

def portal_change(db, net, inst, data, form, old, is_new):
    require(isinstance(form,dict) and type(form.get('enabled'))==bool,'VPN Portal 设置无效')
    previous=data.get('vpn_portal_config') or {}
    seen=set()
    clients=[]
    retired=set(old.get('retired',[]))
    before={c['name'] for c in previous.get('clients',[])} if is_new else set()
    rows=form.get('clients')
    require(isinstance(rows,list) and len(rows)<=256,'客户端列表无效或超过 256 项')
    endpoint=str(form.get('endpoint','')).strip()
    if endpoint:
        u=urlsplit('udp://'+endpoint)
        require(re.fullmatch(r'[A-Za-z0-9.:\[\]-]{1,255}',endpoint) and u.hostname and u.port,'公网入口应为域名或 IP 加端口')
    if not form['enabled']:
        data.pop('vpn_portal_config',None)
        return dict(retired=sorted(retired|before),clients=[],endpoint=endpoint)
    listen=str(form.get('listen') or '0.0.0.0:11013').strip()
    lh,sep,lp=listen.rpartition(':')
    require(sep and lp.isdigit() and 0<int(lp)<=65535,'监听端口无效')
    ipaddress.IPv4Address(lh)
    block=networks.subnet(net['cidr'] if is_new else form.get('cidr',''))
    occupied=set()
    for r in db.execute("""SELECT i.id,i.machine_id,i.reserved_ip,c.portal FROM node_instances i
              LEFT JOIN instance_controls c ON c.instance_id=i.id WHERE i.network_id=?""",(net['id'],)):
        if r['reserved_ip']: occupied.add(r['reserved_ip'].split('/')[0])
        if r['id']!=inst['id'] and r['portal']:
            for client in json.loads(r['portal']).get('clients',[]): occupied.add(client['virtual_ip'].split('/')[0])
    if not is_new:
        for r in db.execute("SELECT cidr FROM networks WHERE team_id=? AND cidr<>''",(net['team_id'],)):
            require(not block.overlaps(networks.subnet(r[0])),'旧版 VPN 客户端网段不能与主网络重叠')
    names=set()
    for r in rows:
        name=r.get('name','')
        require(isinstance(name,str) and re.fullmatch(r'[\w.-]{1,64}',name) and name not in names|retired,'名称重复、已停用或格式错误')
        names.add(name)
        addr=networks.address(block,r['virtual_ip'])
        ip=addr.split('/')[0]
        require(ip not in seen and ip not in occupied,'客户端 IP 重复或已被节点保留')
        seen.add(ip)
        client=dict(name=name,virtual_ip=addr)
        if is_new:
            groups=r.get('groups',[])
            require(isinstance(groups,list) and all(isinstance(g,str) and re.fullmatch(r'[\w.-]{1,64}',g) for g in groups),'客户端分组格式错误')
            client['groups']=groups
        clients.append(client)
    cfg=dict(previous,wireguard_listen=listen)
    if is_new:
        cfg.pop('client_cidr',None)
        cfg.update(enabled=True,clients=clients)
        if not cfg.get('wireguard_private_key'):
            cfg['wireguard_private_key']=base64.b64encode(secrets.token_bytes(32)).decode()
        retired.update(before-names)
    else:
        cfg=dict(client_cidr=str(block),wireguard_listen=listen)
    data['vpn_portal_config']=cfg
    return dict(endpoint=endpoint,clients=clients,modern=is_new,retired=sorted(retired))

# Secret-bearing CLI output is one-use, requester-bound and never saved in SQLite.
_replies={}
_lock=threading.Lock()
def replies(key=None, value=None):
    with _lock:
        now=time.monotonic()
        for k in list(_replies):
            if now-_replies[k][0]>90: del _replies[k]
        if key is None: return
        if value is not None:
            if len(_replies)>=64: del _replies[next(iter(_replies))]
            _replies[key]=(now,value)
        else:
            return _replies.pop(key,(None,None))[1]
