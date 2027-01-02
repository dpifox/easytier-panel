"""Directional path history. All keys are managed instance IDs, scoped by team and network."""
import ipaddress
import json
import math
import re
import time
import tomllib
import uuid
import zlib

import policy
import transport

# Each row holds one observer's aggregate for a time bucket, not a row per packet/peer.
TABLES = ('diag_nodes','diag_links','diag_focus','diag_relay','diag_events')
LIMITS = dict(drop=(30,100), switches=(3,1000), relay=(15,1440), factor=(2,20),
              delay=(200,60000), loss=(3,100), duration=(5,120), load=(85,100), gateway=(1,1))
DEFAULTS = {k:v[0] for k,v in LIMITS.items()}
REASONS = {'drop':'直连率下降','switches':'路径频繁切换','relay':'持续中继','delay':'持续高延迟',
           'loss':'持续丢包','gateway':'关键链路转为中继','load':'中继节点出口高负载'}
def migrate(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS diag_live(
      a TEXT PRIMARY KEY REFERENCES node_instances(id) ON DELETE CASCADE, stamp INTEGER, data BLOB);
    CREATE TABLE IF NOT EXISTS diag_watch(
      a TEXT REFERENCES node_instances(id) ON DELETE CASCADE,
      b TEXT REFERENCES node_instances(id) ON DELETE CASCADE,
      delay INTEGER, loss INTEGER, mute INTEGER, PRIMARY KEY(a,b));
    CREATE TABLE IF NOT EXISTS diag_capacity(
      mid TEXT PRIMARY KEY REFERENCES machines(id) ON DELETE CASCADE, mbps INTEGER);
    CREATE TABLE IF NOT EXISTS diag_events(
      id INTEGER PRIMARY KEY, a TEXT REFERENCES node_instances(id) ON DELETE CASCADE,
      b TEXT REFERENCES node_instances(id) ON DELETE CASCADE, stamp INTEGER,
      kind TEXT, description TEXT);
    CREATE INDEX IF NOT EXISTS diag_events_pair ON diag_events(a,b,stamp);
    CREATE INDEX IF NOT EXISTS diag_events_observer ON diag_events(a,stamp);
    CREATE INDEX IF NOT EXISTS diag_events_time ON diag_events(stamp);
    """)
    for table in TABLES[:-1]:
        db.executescript(f"""CREATE TABLE IF NOT EXISTS {table}(
           a TEXT REFERENCES node_instances(id) ON DELETE CASCADE,
           stamp INTEGER, data BLOB, PRIMARY KEY(a,stamp));
           CREATE INDEX IF NOT EXISTS idx_{table}_stamp ON {table}(stamp);""")

def pack(data):
    return zlib.compress(json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode(),2)

def unpack(data):
    return json.loads(zlib.decompress(data))

def load(db,table,a,t=None):
    item=db.execute(f"SELECT data FROM {table} WHERE a=?"+(" AND stamp=?" if t is not None else ""),
                    (a,t) if t is not None else (a,)).fetchone()
    return unpack(item[0]) if item else {}

def save(db,table,a,t,value):
    db.execute(f"INSERT OR REPLACE INTO {table} VALUES(?,?,?)",(a,t,pack(value)))

def params(db,team):
    return {**DEFAULTS,**policy.read(db,'diag:'+team)}

def number(x,maximum):
    return round(x,4) if type(x) in (int,float) and 0<=x<=maximum else None

def gap(comm):
    return max(comm['offline'],2*comm['topology']+comm['heartbeat'])

def event(db,a,b,t,kind,text):
    db.execute("INSERT INTO diag_events(a,b,stamp,kind,description) VALUES(?,?,?,?,?)",
               (a,b,t,kind,text[:240]))

def gateways(db,team):
    result={}
    for r in db.execute("SELECT gateway_instance_id,cidr,mapped_cidr FROM lan_segments WHERE team_id=?",(team,)):
        result.setdefault(r[0],[]).append(r[2] or r[1])
    for r in db.execute("""SELECT gateway_instance_a_id,gateway_instance_b_id,name,status
            FROM network_links WHERE team_id=?""",(team,)):
        for a in r[:2]:
            result.setdefault(a,[]).append(f"{r[2]} · {r[3]}")
    return result

def watchlist(db,team):
    return {(r['a'],r['b']):dict(r) for r in db.execute("""SELECT w.* FROM diag_watch w
        JOIN node_instances i ON w.a=i.id JOIN node_instances j ON w.b=j.id
        WHERE i.team_id=? AND j.team_id=? AND i.network_id=j.network_id AND i.bound AND j.bound""",(team,team))}

def population(db,team,network=None):
    rows=db.execute("""SELECT i.id,i.node_peer_id,i.network_id,i.machine_id,i.reserved_ip,i.instance_name,
        m.agent_version,m.name,m.core_running,i.observed_state,i.telemetry_status,c.toml,
        CAST(strftime('%s',i.last_telemetry_at) AS INTEGER) last,
        CAST(strftime('%s',m.last_seen_at) AS INTEGER) seen
        FROM node_instances i JOIN machines m ON m.id=i.machine_id
        LEFT JOIN configs c ON c.instance_id=i.id AND c.version=i.config_version
        WHERE i.team_id=? AND i.bound=1"""+(" AND i.network_id=?" if network else ""),
        (team,network) if network else (team,))
    nodes={}
    for row in rows:
        obj=dict(row)
        try:obj['disabled']=bool(tomllib.loads(obj.pop('toml') or '').get('flags',{}).get('disable_p2p'))
        except (ValueError,AttributeError):obj['disabled']=False
        nodes[obj['id']]=obj
    return nodes

def fresh(i,t,comm):
    return i and i['observed_state']=='running' and i['telemetry_status']=='ok' and i['core_running'] and (
        t-(i['last'] or 0)<gap(comm) and t-(i['seen'] or 0)<comm['offline'])

def alarm(db,a,b,t,obj,key,trigger,detail,wait=0):
    """Only persist transitions. A missing measurement breaks the consecutive run."""
    since=obj.setdefault('since',{})
    active=obj.setdefault('raised',{})
    if trigger:
        since.setdefault(key,t)
        if t-since[key]>=wait:
            if key not in active:event(db,a,b,t,'alert',REASONS[key]+' · '+detail)
            active[key]=[since[key],detail]
    else:
        since.pop(key,None)
        if active.pop(key,None):
            event(db,a,b,t,'recover',REASONS[key]+' · '+('数据中断，停止判定' if trigger is None else '告警解除'))

def speed(prev,curr,elapsed):
    if not elapsed or elapsed<0 or prev is None or curr is None or curr<prev:return None
    return round((curr-prev)*8/elapsed,1)

def accumulate(rows,b,cur,prev,t,changed):
    row=rows.setdefault(b,dict(d=0,n=0,sw=0,lat=[],loss=[],rx=[],tx=[],first=t))
    if cur['mode'] in ('relay','p2p'):
        row['d']+=int(cur['mode']=='p2p')
        row['n']+=1
    for key in ('lat','loss','rx','tx'):
        if cur.get(key) is not None and len(row[key])<64:row[key].append(cur[key])
    row.update(at=t,mode=cur['mode'],via=cur.get('via'),disabled=cur.get('disabled',False))
    row['sw']+=int(changed)
    row['relay_at']=cur.get('relay_at',t)
    if cur['mode']=='relay':
        row['longest']=max(row.get('longest',0),t-row['relay_at'])
    # Keep a short list of actual mode changes inside the bucket, including short reversals.
    paths=row.setdefault('paths',[])
    if not paths or paths[-1][1:]!=[cur['mode'],cur.get('via')]:
        if len(paths)<64:paths.append([t,cur['mode'],cur.get('via')])

def path_name(x):
    if x.get('mode')=='p2p':return '直连'
    if x.get('mode')=='relay':return '中继 · '+(x.get('via') or '下一跳未知')
    return '未见路由'

def observe(db,team,a,peers,t):
    """Called only on complete topology reports. No data is inferred from traffic-only beats."""
    network=db.execute("SELECT network_id FROM node_instances WHERE id=? AND team_id=? AND bound=1",(a,team)).fetchone()
    if not network:return
    comm=transport.config(db,team)
    nodes=population(db,team,network[0])
    if not fresh(nodes.get(a),t,comm):return
    ids={}
    for key,i in nodes.items():
        if not fresh(i,t,comm) or not i['node_peer_id']:continue
        num=i['node_peer_id']
        ids[num]=key if num not in ids else None
    if ids.get(nodes[a]['node_peer_id'])!=a:return
    cfg=policy.settings(db)
    rules=params(db,team)
    gw=gateways(db,team)
    tracked=watchlist(db,team)
    old=load(db,'diag_live',a)
    if t-old.get('at',0)>gap(comm) or t<old.get('at',0):old={}
    prior=old.get('peers',{})
    seen={ids[str(p.get('peer_id'))]:p for p in peers[:1000] if ids.get(str(p.get('peer_id'))) not in (None,a)}
    current={}
    five=t//300*300
    minute=t//60*60
    links=load(db,'diag_links',a,five) if cfg['path_days'] else {}
    focus=load(db,'diag_focus',a,minute) if cfg['focus_days'] else {}
    direct=total=eligible=good=switches=0
    for b in (seen.keys()|prior.keys()):
        if b not in nodes:continue
        p=seen.get(b,{})
        prev=prior.get(b,{})
        mode=p.get('mode')
        if mode not in ('p2p','relay'):
            if not prev or prev.get('missing',t)<t-3600:continue
            mode='missing'
        peer=nodes[b]
        if not fresh(peer,t,comm):continue
        hop=str(p.get('next_hop_peer_id') or '')[:60] if mode=='relay' else ''
        via=ids.get(hop)
        label=nodes[via]['name'] if via else hop
        watch=tracked.get(tuple(sorted((a,b))))
        important=bool(watch or a in gw or b in gw)
        disabled=nodes[a]['disabled'] or peer['disabled']
        cur=dict(mode=mode,via=label,via_id=via,hop=hop,at=t,important=important,disabled=disabled,
                 lat=number(p.get('latency_ms'),3600000),loss=number(p.get('loss_rate'),1),
                 nat=str(p.get('nat_type') or '')[:48],tunnel=str(p.get('tunnel_type') or '')[:80])
        if mode=='missing':cur['missing']=prev.get('missing',t)
        elapsed=t-prev.get('at',t)
        for k in ('rx','tx'):
            key=k+'_bytes'
            cur[key]=number(p.get(key),2**63-1) if mode=='p2p' else None
            cur[k]=speed(prev.get(key),cur[key],elapsed)
        changed=prev.get('mode') in ('p2p','relay') and mode!='missing' and (
            prev['mode']!=mode or (mode=='relay' and hop and prev.get('hop') and prev['hop']!=hop))
        changed=bool(changed)
        if changed or prev and prev['mode']!=mode:
            kind='path' if changed else ('lost' if mode=='missing' else 'return')
            event(db,a,b,t,kind,path_name(prev)+' → '+path_name(cur))
        if cur['nat'] and prev.get('nat') and prev['nat']!=cur['nat']:
            event(db,a,b,t,'nat','对端 NAT · '+prev['nat']+' → '+cur['nat'])
        if mode!='missing':
            total+=1
            direct+=int(mode=='p2p')
            if not disabled:
                eligible+=1
                good+=int(mode=='p2p')
        switches+=int(changed)
        changes=[s for s in prev.get('changes',[]) if s>t-600]
        if changed:changes.append(t)
        cur.update(changes=changes[-130:],since=prev.get('since',{}),raised=prev.get('raised',{}))
        cur['direct_seen']=mode=='p2p' or prev.get('direct_seen',False)
        cur['relay_at']=prev.get('relay_at',t) if mode=='relay' and prev.get('mode')=='relay' else t
        if cur['direct_seen'] and mode=='relay':cur['relay_for']=t-cur['relay_at']
        baseline=prev.get('base')
        lat=cur['lat']
        loss=cur['loss']
        opts=watch or {}
        absolute=opts.get('delay') if opts.get('delay') is not None else rules['delay']
        pct=opts.get('loss') if opts.get('loss') is not None else rules['loss']
        exceeded=(lat is not None and ((absolute and lat>=absolute) or
                  (rules['factor'] and baseline and lat>=max(5,baseline*rules['factor']))))
        if lat is not None and not exceeded:
            baseline=lat if baseline is None else round(.9*baseline+.1*lat,3)
        cur['base']=baseline
        muted=opts.get('mute')
        routing=not disabled and not muted
        wait=rules['duration']*60
        alarm(db,a,b,t,cur,'switches',routing and rules['switches'] and len(changes)>=rules['switches'],f'10 分钟内 {len(changes)} 次')
        alarm(db,a,b,t,cur,'relay',routing and rules['relay'] and mode=='relay' and cur['direct_seen'],path_name(cur),rules['relay']*60)
        alarm(db,a,b,t,cur,'gateway',routing and important and rules['gateway'] and mode=='relay' and cur['direct_seen'],path_name(cur))
        alarm(db,a,b,t,cur,'delay',None if lat is None else not muted and bool(exceeded),f'{lat} ms',wait)
        alarm(db,a,b,t,cur,'loss',None if loss is None else not muted and pct and loss*100>=pct,f'{(loss or 0)*100:.2f}%',wait)
        if important and cfg['focus_days']:
            # Rolling 24-hour counters only for key links. Each block is one five-minute sum.
            day=[v for v in prev.get('day',[]) if v[0]>t-86400]
            if not day or day[-1][0]!=five:day.append([five,0,0,0])
            day[-1][1]+=int(mode=='p2p')
            day[-1][2]+=int(mode!='missing')
            day[-1][3]+=int(changed)
            cur['day']=day
        current[b]=cur
        if cfg['path_days']:accumulate(links,b,cur,prev,t,changed)
        if cfg['focus_days'] and important:accumulate(focus,b,cur,prev,t,changed)
    if links:save(db,'diag_links',a,five,links)
    if focus:save(db,'diag_focus',a,minute,focus)
    if cfg['node_days']:
        row=load(db,'diag_nodes',a,five)
        save(db,'diag_nodes',a,five,dict(at=t,d=direct,n=total,sw=row.get('sw',0)+switches,
             excluded=total-eligible,sd=row.get('sd',0)+direct,sn=row.get('sn',0)+total))
    # Compare stable membership only. A new member joining is not a path failure.
    group=sorted(k for k,c in current.items() if c['mode']!='missing' and not c['disabled'])
    trail=[v for v in old.get('trail',[]) if v[0]>t-600] if group==old.get('group') else []
    live=dict(at=t,peers=current,group=group,trail=trail,since=old.get('since',{}),raised=old.get('raised',{}))
    drop=0
    if eligible:
        rate=100*good/eligible
        trail.append([t,round(rate,2)])
        drop=max(v[1] for v in trail)-rate
    alarm(db,a,None,t,live,'drop',rules['drop'] and drop>=rules['drop'],f'10 分钟内下降 {drop:.1f} 个百分点')
    save(db,'diag_live',a,t,live)


def relays(db,team,snapshot,t):
    """5 minute snapshots. Shown rates are total managed overlay bps, not relay bytes."""
    caps=dict(db.execute("""SELECT mid,mbps FROM diag_capacity JOIN machines ON id=mid WHERE team_id=?""",(team,)))
    rules=params(db,team)
    enabled=policy.settings(db)['relay_days']
    comm=transport.config(db,team)
    counts={}
    rates={}
    ages=dict(db.execute("""SELECT b.instance_id,CAST(strftime('%s',b.sampled_at) AS INTEGER)
          FROM meters b JOIN node_instances i ON i.id=b.instance_id WHERE i.team_id=?""",(team,)))
    ids={}
    for a,i in snapshot['nodes'].items():
        if not i['fresh']:continue
        if i['node_peer_id']:ids[i['network_id'],i['node_peer_id']]=a
        mid=i['machine_id']
        if i['tx_rate_bps'] is not None and t-(ages.get(a) or 0)<max(comm['offline'],2*comm['traffic']+comm['heartbeat']):
            values=rates.setdefault(mid,[0,0])
            values[0]+=i['rx_rate_bps'] or 0
            values[1]+=i['tx_rate_bps'] or 0
    for p in snapshot['pairs']:
        if p['mode']=='relay':
            a=ids.get((p['network'],p['via_id']))
            if a:counts[a]=counts.get(a,0)+1
    if not enabled:return
    for a,i in snapshot['nodes'].items():
        mid=i['machine_id']
        if not i['fresh']:continue
        rx,tx=rates.get(mid,(None,None))
        capacity=caps.get(mid)
        pct=round(tx/10000/capacity,1) if capacity and tx is not None else None
        bucket=t//300*300
        prev=load(db,'diag_relay',a,bucket) or load(db,'diag_relay',a,bucket-300)
        data=dict(at=t,n=counts.get(a,0),rx=rx,tx=tx,pct=pct)
        if t-prev.get('at',0)<150:
            data.update(raised=prev.get('raised',{}),since=prev.get('since',{}))
        if enabled:
            alarm(db,a,None,t,data,'load',data['n'] and pct is not None and rules['load'] and pct>=rules['load'],
                  f'受管实例发送速率约占设定出口 {pct}%',rules['duration']*60)
            save(db,'diag_relay',a,bucket,data)

def notifications(db,team,t):
    comm=transport.config(db,team)
    result=[]
    for table,cut in [('diag_live',t-gap(comm)),('diag_relay',t//300*300-300)]:
        if table=='diag_relay' and not policy.settings(db)['relay_days']:continue
        rows=db.execute(f"""SELECT q.a,q.data FROM {table} q JOIN node_instances i ON i.id=q.a
                    JOIN machines m ON m.id=i.machine_id WHERE i.team_id=? AND i.bound AND q.stamp>=?
                    AND m.core_running=1 AND i.observed_state='running'
                    AND CAST(strftime('%s',m.last_seen_at) AS INTEGER)>? ORDER BY q.stamp DESC""",
                    (team,cut,t-comm['offline']))
        done=set()
        for a,data in rows:
            if a in done:continue
            done.add(a)
            obj=unpack(data)
            if table=='diag_relay' and t-obj['at']>145:continue
            for b,row in [(None,obj),*obj.get('peers',{}).items()]:
                for k,v in row.get('raised',{}).items():
                    result.append(dict(a=a,b=b,since=v[0],reason=k,title=REASONS[k],detail=v[1]))
    return sorted(result,key=lambda x:x['since'],reverse=True)[:100]

def machine_change(db,machine,source,running,t):
    old=db.execute('SELECT address FROM node_addresses WHERE machine_id=?',(machine['id'],)).fetchone()
    events=[]
    if machine['last_seen_at']:
        from datetime import datetime
        try:elapsed=t-int(datetime.fromisoformat(machine['last_seen_at']).timestamp())
        except (ValueError,OverflowError):elapsed=0
        if elapsed>=transport.config(db,machine['team_id'])['offline']:
            events.append(('gap',f'心跳恢复 · 上报间隔 {elapsed} 秒，缺失时段的路径未知'))
            db.execute("DELETE FROM diag_live WHERE a IN (SELECT id FROM node_instances WHERE machine_id=?)",(machine['id'],))
    if old and source and str(source)!=old[0]:events.append(('ip','Agent 上报来源 IP 已变化'))
    if machine['last_seen_at'] and bool(machine['core_running'])!=bool(running):
        events.append(('core','Core 已启动' if running else 'Core 已停止'))
    if events:
        for a, in db.execute('SELECT id FROM node_instances WHERE machine_id=? AND bound=1',(machine['id'],)):
            for k,msg in events:event(db,a,None,t,k,msg)

def validate_pair(nodes,a,b):
    if not nodes.get(a) or not nodes.get(b) or a==b or nodes[a]['network_id']!=nodes[b]['network_id']:
        raise ValueError('请选择同一主网络内两个不同的已绑定实例')

def integer(v,hi,lo=0):
    if type(v) is not int or not lo<=v<=hi:raise ValueError(f'需要 {lo} 到 {hi} 之间的整数')
    return v

def change(db,team,user,body,now):
    op=body['op']
    if op=='settings':
        data=body['settings']
        if set(data)!=set(LIMITS):raise ValueError('请完整填写阈值')
        for k,(_,high) in LIMITS.items():integer(data[k],high,1 if k=='duration' else 0)
        policy.write(db,'diag:'+team,data)
        return {}
    nodes=population(db,team)
    a,b=body.get('a',''),body.get('b','')
    if a not in nodes:raise ValueError('找不到该实例')
    src=nodes[a]
    if op=='capacity':
        value=integer(body['mbps'],1000000)
        db.execute("INSERT OR REPLACE INTO diag_capacity VALUES(?,?)",(src['machine_id'],value))
        return {}
    validate_pair(nodes,a,b)
    if op=='watch':
        opts=[None if body.get(k) is None else integer(body[k],LIMITS[k][1]) for k in ('delay','loss')]
        mute=body.get('mute',False)
        if type(mute)!=bool:raise ValueError('忽略设置无效')
        db.execute("INSERT OR REPLACE INTO diag_watch VALUES(?,?,?,?,?)",(*sorted([a,b]),*opts,int(mute)))
        return {}
    if op=='remove':
        db.execute('DELETE FROM diag_watch WHERE a=? AND b=?',sorted([a,b]))
        return {}
    if op!='probe':raise ValueError('未知操作')
    t=int(time.time())
    comm=transport.config(db,team)
    if not all(fresh(nodes[k],t,comm) for k in (a,b)):raise ValueError('请等待两端健康上报')
    if tuple(map(int,re.findall(r'\d+',src['agent_version'] or '')[:3]))<(1,3,0):
        raise ValueError('主动检测需要源节点 Agent v1.3.0 或更高版本')
    srcip,dstip=(ipaddress.IPv4Interface(nodes[k]['reserved_ip'] or '') for k in (a,b))
    if srcip.network!=dstip.network or dstip.ip==srcip.ip:raise ValueError('两端需要同一网段内的独立固定地址')
    if db.execute("""SELECT 1 FROM agent_commands WHERE machine_id=? AND command_type='diag_ping'
         AND CAST(strftime('%s',created_at) AS INTEGER)>?""",(src['machine_id'],t-30)).fetchone():
        raise ValueError('同一源节点每 30 秒可检测一次')
    cid=str(uuid.uuid4())
    data=dict(instance_id=a,target_id=b,source=str(srcip),target=str(dstip.ip),expires=t+120)
    db.execute("""INSERT INTO agent_commands(id,team_id,machine_id,instance_id,command_type,payload_json,status,created_by,created_at)
                    VALUES(?,?,?,?,'diag_ping',?,'pending',?,?)""",(cid,team,src['machine_id'],a,json.dumps(data),user,now))
    return dict(id=cid)

def probe_result(db,row,status,result,t):
    a=row['instance_id']
    b=json.loads(row['payload_json'])['target_id']
    if not db.execute("SELECT 1 FROM node_instances WHERE id=? AND team_id=?",(b,row['team_id'])).fetchone():return
    if status=='succeeded':
        times=[number(v,60000) for v in result.get('ms',[])[:5]] if isinstance(result.get('ms'),list) else []
        ok=[x for x in times if x is not None]
        text=f'ICMP 回应 {len(ok)}/5'
        if ok:
            text+=f' · 平均 {sum(ok)/len(ok):.1f} ms · 最低 {min(ok):.1f} · 最高 {max(ok):.1f}'
            if len(ok)>1:text+=f' · 相邻波动 {sum(abs(x-y) for x,y in zip(ok,ok[1:]))/(len(ok)-1):.1f} ms'
        else:text+=' · 也可能是 ICMP 被限制'
    else:text='检测失败 · '+str(result.get('error','请检查 Agent 日志、ping 工具与网卡权限'))[:120]
    event(db,a,b,t,'probe',text)

def stream(db,table,a,start,end):
    for row in db.execute(f'SELECT stamp,data FROM {table} WHERE a=? AND stamp BETWEEN ? AND ? ORDER BY stamp',
                          (a,start,end)):
        yield row[0],unpack(row[1])

def samples(db,a,b,start,end):
    # Prefer minute data inside a covered 5-minute bucket. Never count both.
    fast=list((s,r[b]) for s,r in stream(db,'diag_focus',a,start,end) if b in r)
    covered={}
    for s,row in fast:
        # A watch can be created or removed halfway through a five-minute slot.
        # Fall back to the complete coarse bucket if it has more observations.
        slot=s//300
        count=covered.setdefault(slot,[0,0])
        count[0]+=row['n']
        count[1]+=row['sw']
    rows=[]
    replace=set()
    for s,batch in stream(db,'diag_links',a,start,end):
        if b not in batch:continue
        r=batch[b]
        part=covered.get(s//300)
        if not part or part[0]<r['n'] or part[1]<r['sw']:
            replace.add(s//300)
            rows.append((s,r))
    return sorted(rows+[(s,r) for s,r in fast if s//300 not in replace])

def mean(v):
    return round(sum(v)/len(v),4) if v else None

def summarize(rows,interval):
    lat=[];loss=[];series=[];delta=[];paths=[]
    direct=count=changes=longest=0
    relay_start=last=last_lat=None
    for s,r in rows:
        direct+=r['d'];count+=r['n'];changes+=r['sw']
        longest=max(longest,min(r.get('longest',0),max(0,r['at']-rows[0][0])))
        for when,mode,via in r.get('paths',[[r['first'],r['mode'],r.get('via')]]):
            if paths and paths[-1]['mode']==mode and paths[-1]['via']==via and when-paths[-1]['at']<=interval:
                paths[-1]['at']=when
            else:paths.append(dict(t=when,mode=mode,via=via,at=when))
        paths[-1]['at']=r['at']
        if last is not None and r['first']-last>interval:
            relay_start=last_lat=None
        if r['mode']=='relay':
            if relay_start is None or r['sw']:relay_start=max(rows[0][0],r.get('relay_at',r['at']))
            longest=max(longest,r['at']-relay_start)
        else:relay_start=None
        last=r['at']
        for x in r['lat']:
            if last_lat is not None:delta.append(abs(x-last_lat))
            last_lat=x
        if not r['lat']:last_lat=None
        lat.extend(r['lat']);loss.extend(r['loss'])
        series.append(dict(t=s,at=r['at'],mode=r['mode'],via=r.get('via'),lat=mean(r['lat']),
                           loss=mean(r['loss']),rx=mean(r['rx']),tx=mean(r['tx']),sw=r['sw'],disabled=r.get('disabled')))
    return dict(series=series,paths=paths,stats=dict(mean=mean(lat),min=min(lat,default=None),max=max(lat,default=None),
                p95=sorted(lat)[math.ceil(.95*len(lat))-1] if lat else None,jitter=mean(delta),loss=mean(loss),
                n=count,d=direct,sw=changes,longest=longest,measurements=len(lat)))

def history_events(db,team,a,b,nid,start,end,kind,page):
    conditions=['i.team_id=?','e.stamp BETWEEN ? AND ?']
    args=[team,start,end]
    if nid:conditions.append('i.network_id=?');args.append(nid)
    if a:conditions.append("e.a=?");args.append(a)
    if b:conditions.append("(e.b=? OR e.b IS NULL)");args.append(b)
    if kind:conditions.append("e.kind=?");args.append(kind)
    sql="""SELECT e.* FROM diag_events e JOIN node_instances i ON e.a=i.id WHERE """+' AND '.join(conditions)
    return [dict(row) for row in db.execute(sql+" ORDER BY e.stamp DESC,e.id DESC LIMIT 51 OFFSET ?",(*args,page*50))]

def read(db,team,q):
    get=lambda key,default='':q.get(key,[default])[0]
    t=int(time.time())
    page=integer(int(get('page',0)),100000)
    end=integer(int(get('end',t)),t+60)
    start=integer(int(get('start',end-86400)),end-1,max(0,end-31*86400))
    view=get('view','watch')
    if view not in ('watch','node','pair','events','relay','matrix'):raise ValueError('不支持的诊断页面')
    a,b,nid=get('a'),get('b'),get('network')
    nodes=population(db,team)
    if a and a not in nodes:raise ValueError('该节点已解绑或不可用')
    if b:validate_pair(nodes,a,b)
    if nid and not any(i['network_id']==nid for i in nodes.values()):
        if not db.execute("SELECT id FROM networks WHERE team_id=? AND id=?",(team,nid)).fetchone():raise ValueError('网络不可用')
    comm=transport.config(db,team)
    options=params(db,team)
    watches=watchlist(db,team)
    gw=gateways(db,team)
    out=dict(start=start,end=end,interval=gap(comm),settings=options,watch=list(watches.values()),gateways=gw,
             capacity=dict(db.execute("""SELECT mid,mbps FROM diag_capacity JOIN machines ON id=mid WHERE team_id=?""",(team,))))
    if view in ('events','node','pair'):
        out['events']=history_events(db,team,a,b,nid,start,end,get('kind'),page)
    if view in ('node','pair','relay') and a:
        if view=='node':
            out['series']=[dict(r,t=s) for s,r in stream(db,'diag_nodes',a,start,end)]
            if get('point'):
                point=integer(int(get('point')),end,start)
                out['point']={k:dict(mode=v['mode'],via=v.get('via'),lat=mean(v['lat']),loss=mean(v['loss']))
                    for k,v in load(db,'diag_links',a,point).items() if k in nodes}
        if view=='relay':
            out['series']=[dict(t=s,n=r['n'],rx=r['rx'],tx=r['tx'],pct=r['pct']) for s,r in stream(db,'diag_relay',a,start,end)]
        if view=='pair' and b:
            data=samples(db,a,b,start,end)
            out.update(summarize(data,gap(comm)))
            for job in db.execute("""SELECT status,created_at,payload_json FROM agent_commands WHERE instance_id=?
               AND command_type='diag_ping' ORDER BY rowid DESC LIMIT 20""",(a,)):
                payload=json.loads(job['payload_json'])
                if payload.get('target_id')==b:
                    out['probe']=dict(status=('expired' if job['status'] in ('pending','running') and payload['expires']<t
                                             else job['status']),at=job['created_at'])
                    break
    if view in ('node','pair','matrix','watch','relay'):
        live={}
        for row in db.execute("""SELECT l.* FROM diag_live l JOIN node_instances i ON i.id=l.a
                    WHERE i.team_id=? AND i.bound AND l.stamp>?""",(team,t-gap(comm))):
            x=row['a']
            if x not in nodes or (nid and nodes[x]['network_id']!=nid) or not fresh(nodes[x],t,comm):continue
            if view in ('node','pair') and x!=a:continue
            peers=unpack(row['data']).get('peers',{})
            for y,v in peers.items():
                if not fresh(nodes.get(y),t,comm) or view=='pair' and y!=b:continue
                if view=='watch' and not (x in gw or y in gw or tuple(sorted([x,y])) in watches):continue
                if view=='relay' and v['mode']!='relay':continue
                entry={k:v.get(k) for k in ('lat','loss','mode','via','via_id','at','disabled','nat','tunnel','relay_at')}
                if view=='watch' and v.get('day'):
                    entry['day']=[sum(point[k] for point in v['day'] if point[0]>t-86400) for k in (1,2,3)]
                live.setdefault(x,{})[y]=entry
        out['live']=live
    if view=='matrix' and nid and get('metric') in ('rate','switches'):
        matrix={}
        keys=[k for k in nodes if nodes[k]['network_id']==nid]
        for x in keys[page*20:page*20+20]:
            target=matrix.setdefault(x,{})
            for _,batch in stream(db,'diag_links',x,t-86400,t):
                for y,r in batch.items():
                    if y not in nodes:continue
                    agg=target.setdefault(y,[0,0,0])
                    agg[0]+=r['d'];agg[1]+=r['n'];agg[2]+=r['sw']
        out.update(matrix=matrix,rows=keys[page*20:page*20+20])
    return out

