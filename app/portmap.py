"""Owner-controlled service forwarding. Rules travel in authenticated heartbeats."""
import ipaddress as ip
import json
import re
import time
import tomllib
import uuid
from urllib.parse import urlsplit

import control

DEFAULT = dict(enabled=False, public=False, local=False, lan=False, external=True,
               max_rules=64, max_connections=256)
LIMITS = dict(count=(1,64,1), connections=(1,4096,64), timeout=(1,60,8),
              idle=(5,86400,300), up_kib=(0,1048576,0), down_kib=(0,1048576,0),
              quota_mib=(0,100000000,0), opens=(1,10000,120))
PRIVATE = tuple(map(ip.ip_network,('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')))
PUBLIC = ('both','public')
VPN = ('both','vpn')
METERS = ('up','down','month_up','month_down','day_up','day_down','peak','accepted','denied')

class Conflict(Exception):
    pass

def check(ok, message):
    if not ok:
        raise ValueError(message)

def dump(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),sort_keys=True)

def migrate(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS mapping_nodes(
      mid TEXT PRIMARY KEY REFERENCES machines(id) ON DELETE CASCADE, revision INTEGER DEFAULT 0,
      config TEXT DEFAULT '{}', inventory TEXT DEFAULT '[]', seen INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS mapping_rules(
      id TEXT PRIMARY KEY, mid TEXT REFERENCES machines(id) ON DELETE CASCADE,
      iid TEXT REFERENCES node_instances(id) ON DELETE CASCADE,
      spec TEXT NOT NULL, probe TEXT DEFAULT '', report TEXT DEFAULT '{}', updated TEXT);
    CREATE INDEX IF NOT EXISTS mappings_mid ON mapping_rules(mid);
    CREATE INDEX IF NOT EXISTS mappings_iid ON mapping_rules(iid);
    CREATE TABLE IF NOT EXISTS mapping_events(
      rid TEXT REFERENCES mapping_rules(id) ON DELETE CASCADE, key TEXT,
      stamp INTEGER, source TEXT, action TEXT, UNIQUE(rid,key));
    CREATE INDEX IF NOT EXISTS events_time ON mapping_events(stamp);
    CREATE TABLE IF NOT EXISTS mapping_samples(
      rid TEXT REFERENCES mapping_rules(id) ON DELETE CASCADE, stamp INTEGER,
      up INTEGER, down INTEGER, active INTEGER, PRIMARY KEY(rid,stamp));
    CREATE INDEX IF NOT EXISTS samples_time ON mapping_samples(stamp);
    """)

def number(value,low,high,name):
    check(type(value) is int and low<=value<=high,f'{name} 需要 {low}–{high} 之间的整数')
    return value

def text(value,n):
    check(isinstance(value,str) and len(value)<=n and all(c.isprintable() for c in value),'文字长度超出限制或含有控制字符')
    return value.strip()

def address(value):
    try:
        return ip.IPv4Address(str(value))
    except ValueError:
        raise ValueError("需要有效的 IPv4 地址") from None

def dangerous(addr):
    return (addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified
            or int(addr)<2**24 or str(addr) in ('100.100.100.200','168.63.129.16','192.0.0.192'))

def protected(panel_port,url):
    ports={panel_port,15888}
    parsed=urlsplit(url)
    if parsed.port: ports.add(parsed.port)
    return ports, parsed.hostname or ''

def instances(db,team):
    rows=db.execute("""SELECT i.id,i.machine_id,i.bound,i.network_id,i.reserved_ip,n.cidr,c.toml
            FROM node_instances i JOIN networks n ON n.id=i.network_id
            LEFT JOIN configs c ON c.instance_id=i.id AND c.version=i.config_version WHERE i.team_id=?""",(team,))
    return {row['id']:row for row in rows}

def host(row):
    return (row['reserved_ip'] or '').split('/')[0]

def binding(row):
    check(row and row['bound'] and row['cidr'] and host(row),'需要已绑定并分配固定地址的托管实例')
    cfg=tomllib.loads(row['toml'] or '')
    flags=cfg.get('flags',{})
    dev=flags.get('dev_name','')
    check(not flags.get('no_tun') and not cfg.get('dhcp') and cfg.get('ipv4')==row['reserved_ip']
          and re.fullmatch(r'[a-zA-Z0-9_.-]{1,15}',dev) and dev!='lo','请使用固定虚拟 IP、独立 TUN 网卡和有效的 dev_name')
    return dict(ip=host(row),dev=dev,cidr=row['cidr'])

def normalize(raw,mid,all_inst,node,ports,panel_host):
    f={k:number(raw.get(k) if raw.get(k) is not None else default,lo,hi,k)
       for k,(lo,hi,default) in LIMITS.items()}
    f.update(iid=text(raw['iid'],40),name=text(raw['name'],60),note=text(raw.get('note',''),240),
             kind=raw['kind'],scope=raw.get('scope','vpn'),proto=raw.get('proto','tcp'),
             enabled=raw.get('enabled',True),target=text(raw['target'],253).lower().rstrip('.'))
    check(f['name'] and type(f['enabled']) is bool and f['proto'] in ('tcp','udp','both'),'请填写名称并选择有效协议')
    check(f['kind'] in ('virtual','external','local','lan') and f['scope'] in ('vpn','lan','local','public','both'),'映射类型或入口错误')
    row=all_inst.get(f['iid'])
    check(row and row['machine_id']==mid,'实例与节点不匹配')
    info=binding(row)
    f['ip']=info['ip']
    f['network']=row['network_id']
    f['port']=number(raw['port'],1,65536-f['count'],'监听端口')
    f['dest']=number(raw['dest'],1,65536-f['count'],'目标端口')
    f['outer']=number(raw.get('outer') or f['port'],1,65536-f['count'],'公网端口') if f['scope'] in PUBLIC else f['port']
    f['bind']=''
    if f['scope'] in (*PUBLIC,'lan'):
        addr=address(raw['bind'])
        check(not dangerous(addr) and not addr.is_loopback and not any(
              x['cidr'] and addr in ip.ip_network(x['cidr']) for x in all_inst.values()),'必须指定独立的物理网卡 IPv4 地址')
        if f['scope']=='lan':
            check(any(addr in net for net in PRIVATE),'局域网入口必须使用私有地址')
        f['bind']=str(addr)
    f['sources']=[]
    for key in ('sources','peers','outside'):
        items=raw.get(key,[])
        check(isinstance(items,list) and len(items)<=64,'每个白名单至多 64 项')
        if key=='peers':
            check(not items or f['scope'] in VPN,'仅虚拟网络入口可指定节点')
            f[key]=[]
            for i in items:
                peer=all_inst.get(i)
                check(peer and peer['bound'] and peer['network_id']==f['network'] and host(peer) and i!=f['iid'],'来源节点不在当前网络')
                f[key].append(i)
        else:
            try: nets=list(dict.fromkeys(str(ip.IPv4Network(text(c,19))) for c in items))
            except ValueError: raise ValueError("请检查来源 IPv4 或 CIDR") from None
            if key=='sources' and f['scope'] in VPN:
                check(all(ip.ip_network(c).subnet_of(ip.ip_network(info['cidr'])) for c in nets),'内网白名单必须属于当前虚拟网络')
            f[key]=nets
    check(not f['peers'] or not f['sources'],'请使用指定成员或自定义网段中的一种')
    if f['scope']=='lan': check(f['sources'] and all(any(ip.ip_network(c).subnet_of(n) for n in PRIVATE) for c in f['sources']),'局域网入口需明确指定私有来源网段')
    check(not (f['scope']=='public' and f['sources']),'公网白名单请填入公网来源栏')
    if f['kind']=='virtual':
        peer=all_inst.get(raw.get('target_id'))
        check(peer and peer['bound'] and peer['network_id']==f['network'] and host(peer)
              and peer['machine_id']!=mid,'请选择当前网络中另一台已绑定的目标设备')
        f.update(target_id=peer['id'],target=host(peer))
    else:
        check(f['target'] and (f['kind']=='local' or f['target']!=panel_host),'请勿将管理入口作为目标')
        try: a=ip.IPv4Address(f['target'])
        except ValueError:
            labels=f['target'].split('.')
            check(f['kind'] in ('external','lan') and len(labels)>1 and labels[-1].isalpha() and
                  all(re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',x) for x in labels),
                  '请输入 IPv4 或完整域名，不包含协议和端口')
        else:
            check(not dangerous(a),'不允许访问保留或元数据地址')
            is_lan=any(a in net for net in PRIVATE)
            check({'local':a.is_loopback,'lan':is_lan,'external':a.is_global}[f['kind']],'目标与所选地址类型不符')
            check(not any(x['cidr'] and a in ip.ip_network(x['cidr']) for x in all_inst.values()),'虚拟 IP 请使用虚拟节点类型')
    if f['kind'] in ('local','lan','virtual'):
        check(not ports.intersection(range(f['dest'],f['dest']+f['count'])),'不允许转发管理或 RPC 端口')
    for _,addr,p,_ in endpoints(f):
        check(p not in ports,'监听端口与管理或 RPC 端口冲突')
    return f

def endpoints(f):
    for offset in range(f['count']):
        for proto in (('tcp','udp') if f['proto']=='both' else (f['proto'],)):
            if f['scope'] in VPN:
                yield proto,f['ip'],f['port']+offset,offset
            if f['scope'] in PUBLIC:
                yield proto,f['bind'],f['outer']+offset,offset
            if f['scope'] in ('lan','local'):
                yield proto,f['bind'] or '127.0.0.1',f['port']+offset,offset

def privileged(f):
    return f['scope']!='vpn' or f['kind']!='external'

def allowed(f,cfg):
    return ((f['scope'] not in PUBLIC or cfg['public']) and
            (f['scope']!='lan' or cfg['lan']) and (f['scope']!='local' or cfg['local']) and
            (f['kind']=='virtual' or cfg[f['kind']]))

def validate_graph(db,team,mid,cfg,updated):
    taken=set()
    local_targets=set()
    edges={}
    total=0
    count=0
    for r in db.execute("""SELECT r.mid,r.id,r.spec FROM mapping_rules r JOIN machines m ON r.mid=m.id WHERE team_id=?""",(team,)):
        f=json.loads(r['spec'])
        if r['mid']==mid:
            count+=1
            if f['enabled'] and r['id'] in updated:
                check(allowed(f,cfg),'请先开启节点对应的公网、局域网、本机或外部服务权限')
        if not f['enabled']: continue
        for proto,addr,p,off in endpoints(f):
            key=(r['mid'],proto,addr,p)
            if r['mid']==mid:
                check(key not in taken,f'监听冲突 {proto} {addr}:{p}')
                taken.add(key)
                total+=1
                if f['kind']=='local':
                    local_targets.add((mid,proto,f['target'],f['dest']+off))
            if addr==f['ip'] and f['kind']=='virtual':
                edges[(f['network'],proto,addr,p)]=(f['network'],proto,f['target'],f['dest']+off)
    check(not local_targets.intersection(taken),'本机目标与映射入口冲突')
    check(count<=cfg['max_rules'] and total<=384,'规则数量超限或监听套接字超过 384 个')
    done=set()
    for start in edges:
        path=set()
        while start in edges and start not in done:
            check(start not in path,'映射存在循环')
            path.add(start)
            start=edges[start]
        done.update(path)

def change(db,team,body,owner,now,panel_port,url):
    mid=body['machine_id']
    op=body['op']
    machine=db.execute('SELECT * FROM machines WHERE id=? AND team_id=?',(mid,team)).fetchone()
    check(machine,'找不到此节点')
    row=db.execute('SELECT * FROM mapping_nodes WHERE mid=?',(mid,)).fetchone()
    check(row,'请升级到 v1.2.0 或更高版本 Agent 并等待首次心跳')
    if body.get('revision')!=row['revision']:
        raise Conflict('规则已经变更，请刷新后重试')
    cfg=dict(DEFAULT,**json.loads(row['config']))
    updated=[]
    def guard(f):
        if not owner and privileged(f):
            raise PermissionError('仅 Owner 可管理非虚拟入口、本机、局域网和虚拟目标')
        if f['scope'] in PUBLIC: check(body.get('confirm_public') is True,'请确认公网开放范围')
    if op=='settings':
        if not owner: raise PermissionError('仅 Owner 可修改节点开关')
        config=body['settings']
        check(not config.keys()-DEFAULT.keys(),'节点设置含有未知字段')
        cfg.update(config)
        for k in ('enabled','public','lan','external','local'):
            check(type(cfg[k]) is bool,'开关值无效')
        number(cfg['max_rules'],1,128,'规则数量')
        number(cfg['max_connections'],1,4096,'节点并发')
        if cfg['public']:check(body.get('confirm_public') is True,'请确认公网入口')
        db.execute('UPDATE mapping_nodes SET config=? WHERE mid=?',(dump(cfg),mid))
    elif op=='save':
        items=body['rules']
        check(isinstance(items,list) and 0<len(items)<=64,'每次提交 1–64 条规则')
        inst=instances(db,team)
        for raw in items:
            data=normalize(raw,mid,inst,cfg,*protected(panel_port,url))
            guard(data)
            if raw.get('id'):
                rid=raw['id']
                old=db.execute('SELECT * FROM mapping_rules WHERE mid=? AND id=?',(mid,rid)).fetchone()
                check(old and old['iid']==data['iid'] and rid not in updated,'编辑时不能更换实例或重复提交')
                if not owner and privileged(json.loads(old['spec'])): raise PermissionError('仅 Owner 可修改此规则')
                db.execute("UPDATE mapping_rules SET spec=?,updated=?,probe='' WHERE id=?",(dump(data),now,rid))
            else:
                rid=str(uuid.uuid4())
                db.execute('INSERT INTO mapping_rules(id,mid,iid,spec,updated) VALUES(?,?,?,?,?)',(rid,mid,data['iid'],dump(data),now))
            updated.append(rid)
    elif op in ('delete','enable','disable','probe'):
        ids=body['ids']
        check(isinstance(ids,list) and 1<=len(ids)<=128 and len(set(ids))==len(ids),'请选择有效的规则')
        for rid in ids:
            row2=db.execute('SELECT * FROM mapping_rules WHERE mid=? AND id=?',(mid,rid)).fetchone()
            check(row2,'规则不存在或不属于此节点')
            f=json.loads(row2['spec'])
            if not owner and privileged(f):raise PermissionError('仅 Owner 可管理此映射')
            if op=='delete':
                db.execute('DELETE FROM mapping_rules WHERE id=?',(rid,))
            elif op=='probe':
                check(len(ids)==1 and cfg['enabled'] and allowed(f,cfg) and f['enabled'],'仅允许测试已启用的规则')
                db.execute('UPDATE mapping_rules SET probe=? WHERE id=?',(uuid.uuid4().hex,rid))
            else:
                f['enabled']=op=='enable'
                if f['enabled']:guard(f)
                db.execute('UPDATE mapping_rules SET spec=?,updated=? WHERE id=?',(dump(f),now,rid))
            updated.append(rid)
    else:
        raise ValueError('不支持的映射操作')
    validate_graph(db,team,mid,cfg,updated)
    db.execute("UPDATE mapping_nodes SET revision=revision+1 WHERE mid=?",(mid,))
    return dict(ids=updated,revision=row['revision']+1,public=cfg['public'],enabled=cfg['enabled'])

def safe_int(value):
    return max(0,min(value,2**62)) if type(value) is int else 0

def meters(data):
    return {**{k:safe_int(data.get(k)) for k in METERS},'day':str(data.get('day',''))[:10]}

def record(db,row,item,stamp):
    rid=row['id']
    previous=json.loads(row['report'])
    data=meters(item)
    for k in ('up','down','peak','accepted','denied','day_up','day_down','month_up','month_down'):
        if k.startswith('day_') and data['day']!=previous.get('day'): continue
        if k.startswith('month_') and data['day'][:7]!=previous.get('day','')[:7]: continue
        data[k]=max(data[k],previous.get(k,0))
    for k in ('up_rate','down_rate','active','revision'):
        data[k]=safe_int(item.get(k))
    for k in ('error','test','state','last_error'):
        data[k]=str(item.get(k,''))[:180]
    elapsed=stamp-previous.get('last_seen',stamp)
    if elapsed>0:
        for name in ('up','down'):
            data[name+'_rate']=max(0,data[name]-previous.get(name,0))//elapsed
    data['last_seen']=stamp
    data['clients']=[str(c)[:80] for c in item.get('clients',[])[:20]]
    if row['probe'] and item.get('probe')==row['probe']:
        db.execute("UPDATE mapping_rules SET probe='' WHERE id=?",(rid,))
    # The rolling event ring is resent even after pruning. Keep just its IDs.
    recent=previous.get('_events',[])
    for event in item.get('events',[])[:12]:
        if not isinstance(event,dict): continue
        key=str(event.get('id',''))[:48]
        if not key or key in recent:continue
        recent.append(key)
        event_time=min(stamp,safe_int(event.get('at')) or stamp)
        db.execute("INSERT OR IGNORE INTO mapping_events VALUES(?,?,?,?,?)",
                   (rid,key,event_time,str(event.get('source'))[:60],str(event.get('action'))[:88]))
    data['_events']=recent[-12:]
    db.execute('UPDATE mapping_rules SET report=? WHERE id=?',(dump(data),rid))
    if data['active'] or data['up']!=previous.get('up',0) or data['down']!=previous.get('down',0):
        db.execute('INSERT OR REPLACE INTO mapping_samples VALUES(?,?,?,?,?)',
                   (rid,stamp//300*300,data['up'],data['down'],data['active']))
    return data

def sync(db,machine,incoming,blocked,comm,now,panel_port,url):
    mid,team=machine['id'],machine['team_id']
    stamp=int(time.time())
    check(isinstance(incoming,dict),'未收到模块信息')
    inventory=[str(address(x)) for x in incoming.get('interfaces',[])[:64]]
    db.execute("""INSERT INTO mapping_nodes(mid,inventory,seen) VALUES(?,?,?)
        ON CONFLICT(mid) DO UPDATE SET inventory=excluded.inventory,seen=excluded.seen""",(mid,dump(inventory),stamp))
    node=db.execute('SELECT * FROM mapping_nodes WHERE mid=?',(mid,)).fetchone()
    cfg=dict(DEFAULT,**json.loads(node['config']))
    result=dict(enabled=cfg["enabled"],revision=node['revision'],connections=cfg['max_connections'],ttl=min(390,comm['heartbeat']*3+10),
                rules=[],networks={},protected=sorted(protected(panel_port,url)[0]),panel=protected(panel_port,url)[1])
    rows=db.execute('SELECT * FROM mapping_rules WHERE mid=?',(mid,)).fetchall()
    if not rows: return result
    inst=instances(db,team)
    result['overlays']=sorted(set(x['cidr'] for x in inst.values() if x['cidr']))
    reports={x.get('id'):x for x in incoming.get('rules',[])[:128] if isinstance(x,dict)}
    for r in rows:
        rid=r['id']
        data=record(db,r,reports[rid],stamp) if rid in reports else json.loads(r['report'])
        f=json.loads(r['spec'])
        rule=dict(f,id=rid,probe=r['probe'],meters=meters(data))
        result['rules'].append(rule)
        obj=inst.get(r['iid'])
        reason=''
        try:
            if not cfg['enabled'] or not f['enabled']: reason='已停用'
            elif not allowed(f,cfg): reason='节点权限关闭'
            elif not obj or not obj['bound']: reason='实例已解绑'
            elif blocked['all'] or r['iid'] in blocked['instances']: reason='配额暂停'
            elif not machine['core_running']: reason='Core 已停止'
            if reason:
                rule['pause']=reason
                continue
            b=binding(obj)
            check(f['ip']==b['ip'] and f['network']==obj['network_id'],'虚拟地址已变更，请重新保存规则')
            peers=[]
            for i in dict.fromkeys(f['peers']+([f['target_id']] if f['kind']=='virtual' else [])):
                peer=inst.get(i)
                check(peer and peer['bound'] and peer['network_id']==f['network'] and host(peer),'目标或指定来源已解绑')
                if i==f.get("target_id"):check(host(peer)==f["target"],"目标地址已改变")
                if i in f["peers"]: peers.append(host(peer)+"/32")
            rule['sources']=peers or f['sources']
            if r['iid'] not in result['networks']:
                acl=control.settings(db,f['network'])[1]
                result['networks'][r['iid']]=dict(b,acl=acl if acl.get('enabled') else {})
        except (ValueError,TypeError,AttributeError) as exc:
            rule['pause']=str(exc)[:100]
    return result

def view(db,team,detail,summary,admin):
    nodes={}
    for n in db.execute("""SELECT a.* FROM mapping_nodes a JOIN machines m ON a.mid=m.id WHERE m.team_id=?""",(team,)):
        nodes[n['mid']]=dict(settings=dict(DEFAULT,**json.loads(n['config'])),revision=n['revision'],
                             interfaces=json.loads(n['inventory']) if admin and not summary else [],seen=n['seen'])
    if summary:
        nodes={key:dict(settings=dict(enabled=n['settings']['enabled'])) for key,n in nodes.items()}
    result=dict(nodes=nodes,rules=[],events=[],samples=[])
    for r in db.execute("""SELECT r.*,i.bound FROM mapping_rules r JOIN machines m ON r.mid=m.id
            JOIN node_instances i ON r.iid=i.id WHERE m.team_id=? ORDER BY r.rowid DESC""",(team,)):
        data=json.loads(r['report'])
        data.pop('_events',None)
        f=json.loads(r['spec'])
        if summary and (not f['enabled'] or not r['bound'] or not nodes.get(r['mid'],{}).get('settings',{}).get('enabled')
                        or data.get('state') not in ('quota','error') and not data.get('last_error')):
            continue
        if r['id']!=detail or not admin:data.pop('clients',None)
        if not admin:
            f={k:f[k] for k in ('iid','network','name','port','ip','scope','proto','enabled','count')}
            for k in ('last_error','test','error'):data.pop(k,None)
        if summary:
            f={k:f[k] for k in ('name','enabled','network')}
            data={k:data[k] for k in ('state','last_error','error','last_seen') if k in data}
        result['rules'].append(dict(f,id=r['id'],machine_id=r['mid'],bound=bool(r['bound']),
                                    pending=bool(r['probe']),report=data,updated=r['updated']))
        if r['id']==detail and admin:
            result['events']=[dict(x) for x in db.execute('SELECT stamp,source,action FROM mapping_events WHERE rid=? ORDER BY rowid DESC LIMIT 80',(detail,))]
            result['samples']=[dict(x) for x in db.execute('SELECT stamp,up,down,active FROM mapping_samples WHERE rid=? ORDER BY stamp DESC LIMIT 288',(detail,))]
    return result
