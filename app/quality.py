"""A link is counted once per network. Never turn missing measurements into zeroes."""
import time
import tomllib
import transport
import policy
import diagnostics

def snapshot(db,team,history=True):
    cfg=transport.config(db,team)
    offline=cfg['offline']
    freshness=max(offline,2*cfg['topology']+cfg['heartbeat'])
    nodes={}
    ids={}
    for r in db.execute("""SELECT i.id,i.network_id,i.machine_id,m.name,i.instance_name,i.virtual_ipv4,
        i.node_peer_id,i.telemetry_status,i.observed_state,i.desired_state,c.toml,
        (julianday('now')-julianday(i.last_telemetry_at))*86400 age,
        (julianday('now')-julianday(m.last_seen_at))*86400 heartbeat,
        (SELECT status FROM agent_commands WHERE instance_id=i.id AND command_type='deploy_config' ORDER BY rowid DESC LIMIT 1) deployment,
        (julianday('now')-julianday(t.sampled_at))*86400 traffic_age,
        t.rx_rate_bps,t.tx_rate_bps FROM node_instances i JOIN machines m ON i.machine_id=m.id
        LEFT JOIN configs c ON c.instance_id=i.id AND c.version=i.config_version
        LEFT JOIN traffic_samples t ON t.id=(SELECT id FROM traffic_samples WHERE instance_id=i.id ORDER BY id DESC LIMIT 1)
        WHERE i.team_id=? AND i.bound=1""",(team,)):
        i=dict(r)
        try: i['disabled']=bool(tomllib.loads(i.pop('toml') or '').get('flags',{}).get('disable_p2p'))
        except (ValueError,AttributeError): i['disabled']=False
        i['fresh']=bool(i['heartbeat'] is not None and i['heartbeat']<offline and i['age'] is not None
            and i['age']<freshness and i['telemetry_status']=='ok' and i['observed_state']=='running')
        traffic_age=i.pop('traffic_age')
        if traffic_age is None or traffic_age>max(offline,2*cfg['traffic']+cfg['heartbeat']):
            i['rx_rate_bps']=i['tx_rate_bps']=None
        nodes[i['id']]=i
        if i['fresh'] and i['node_peer_id']:
            key=(i['network_id'],i['node_peer_id'])
            ids[key]=i if key not in ids else None
    reports={}
    nat={}
    for r in db.execute("""SELECT p.* FROM peer_snapshots p JOIN node_instances i ON i.id=p.instance_id
            WHERE i.team_id=? AND i.bound=1 AND (julianday('now')-julianday(p.observed_at))*86400<?""",(team,freshness)):
        a=nodes.get(r['instance_id'])
        if not a or not a['fresh'] or not ids.get((a['network_id'],a['node_peer_id'])): continue
        n=a['network_id']
        b=ids.get((n,r['peer_id']))
        if not b or a==b or r['mode'] not in ('p2p','relay'): continue
        if r['nat_type']: nat[b['id']]=r['nat_type']
        hop=ids.get((n,r['next_hop_peer_id']))
        key=(n,*sorted([a['id'],b['id']]))
        item=dict(network=n,a=a['id'],b=b['id'],mode=r['mode'],latency=r['latency_ms'],
                  loss=r['loss_rate'],tunnel=r['tunnel_type'],via_id=r['next_hop_peer_id'],via=hop['name'] if hop else r['next_hop_peer_id'],
                  disabled=a['disabled'] or b['disabled'],at=r['observed_at'])
        reports.setdefault(key,[]).append(item)
    pairs=[]
    for key,rows in sorted(reports.items()):
        direct=any(x['mode']=='p2p' for x in rows)
        relevant=[x for x in rows if (x['mode']=='p2p')==direct]
        winner=max(relevant,key=lambda x:(x['latency'] if x['latency'] is not None else -1,x['a']))
        winner['loss']=max((x['loss'] for x in relevant if x['loss'] is not None),default=None)
        winner['mixed']=len(relevant)!=len(rows)
        pairs.append(winner)
    for i in nodes.values(): i['nat']=nat.get(i['id'])
    series=[]
    hours=policy.settings(db)["quality_hours"] if history else 24
    if history:
        series=[dict(r) for r in db.execute("""SELECT h.* FROM link_history h JOIN networks n ON h.network_id=n.id
                    WHERE n.team_id=? AND bucket>? ORDER BY bucket""",(team,int(time.time())-hours*3600))]
    return dict(nodes=nodes,pairs=pairs,history=series,history_hours=hours)

def sample(db):
    bucket=int(time.time())//300*300
    for team, in db.execute("SELECT id FROM teams"):
        counts={r[0]:[0,0] for r in db.execute("SELECT id FROM networks WHERE team_id=?",(team,))}
        current=snapshot(db,team,False)
        for p in current['pairs']:
            counts[p['network']][0]+=int(p['mode']=='p2p')
            counts[p['network']][1]+=1
        with db:
            diagnostics.relays(db,team,current,int(time.time()))
            db.executemany('INSERT OR REPLACE INTO link_history VALUES(?,?,?,?)',
                           [(k,bucket,*v) for k,v in counts.items()])
