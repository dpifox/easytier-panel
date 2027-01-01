"""Authenticated WebSocket delivery over the panel's existing HTTP listener."""
import json
import re
import sys
import threading
import time
from pathlib import Path
from contextlib import closing
import policy

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent/ws.zip"))
from websockets.server import ServerProtocol
from websockets.sync.server import ServerConnection
from websockets.exceptions import ConnectionClosed

DEFAULTS=dict(mode="auto",poll=15,heartbeat=15,traffic=30,topology=30,offline=90,retry=60)
BOUNDS=dict(poll=(2,300),heartbeat=(5,120),traffic=(5,600),topology=(5,600),offline=(30,1800),retry=(10,600))

def config(db,team):
    return {**DEFAULTS,**policy.read(db,'communication:'+team)}

def validate(body):
    if set(body)!=set(DEFAULTS) or body['mode'] not in ('auto','http'):
        raise ValueError('通信设置字段或模式不正确')
    for name,(low,high) in BOUNDS.items():
        if type(body[name]) is not int or not low<=body[name]<=high:
            raise ValueError(f'{name} 应为 {low} 至 {high} 的整数')
    if body['offline'] < 3*body['heartbeat']:
        raise ValueError('离线判定至少为心跳时间的 3 倍')
    for key in ('traffic','topology'):
        if body[key] % body['heartbeat']:
            raise ValueError('流量和拓扑上报间隔应为心跳的整数倍')
    return body

# One batched queue check for all connected clients. Each agent still claims its
# command within the same SQL transaction as an HTTP client.
_lock=threading.Lock()
_snapshot={}
_deadline=0.0
def invalidate():
    global _deadline
    with _lock:
        _deadline=0.0

def snapshot(connect,mid):
    global _deadline,_snapshot
    with _lock:
        if time.monotonic() >= _deadline:
            with closing(connect()) as db:
                _snapshot={row[0]:tuple(row[1:]) for row in db.execute("""
                  SELECT m.id,m.agent_token_hash,s.value,
                  (SELECT id FROM agent_commands c WHERE c.machine_id=m.id AND c.status='pending'
                   ORDER BY c.created_at,c.rowid LIMIT 1)
                  FROM machines m LEFT JOIN schema_meta s ON s.key='communication:'||m.team_id
                  WHERE m.agent_token_hash IS NOT NULL""")}
            _deadline=time.monotonic()+0.75
        return _snapshot.get(mid)

def serve(handler,connect,machine,stop,api_error):
    handler.close_connection=True
    proto=ServerProtocol(max_size=8*1024**2,origins=[None])
    # BaseHTTPRequestHandler consumed the opening request. Feed only the HTTP
    # upgrade headers into the RFC 6455 parser, never user-controlled routes.
    headers=['GET /agent/v1/ws HTTP/1.1']
    for key in ('Host','Connection','Upgrade','Sec-WebSocket-Key','Sec-WebSocket-Version','Origin'):
        for value in handler.headers.get_all(key,[]):
            if '\n' in value or '\r' in value:
                raise api_error(400,'Invalid header')
            headers.append(key+': '+value)
    proto.receive_data(('\r\n'.join(headers)+'\r\n\r\n').encode('latin1'))
    events=proto.events_received()
    if len(events)!=1:raise api_error(400,'Invalid WebSocket handshake')
    ws=ServerConnection(handler.connection,proto,ping_interval=25,ping_timeout=20,close_timeout=2,max_queue=4)
    try:
        ws.process_event(events[0])
        ws.handshake(server_header=None,timeout=4)
        ws.start_keepalive()
        previous=None
        while not stop.is_set():
            info=snapshot(connect,machine['id'])
            if not info or info[0]!=machine['agent_token_hash']:
                ws.close(1008,'revoked')
                return
            if info!=previous:
                previous=info
                ws.send(json.dumps(dict(wake=bool(info[2]),settings={**DEFAULTS,**json.loads(info[1] or '{}')})))
            try: raw=ws.recv(timeout=1)
            except TimeoutError:continue
            req=json.loads(raw)
            if not isinstance(req,dict) or not isinstance(req.get('body',{}),dict):break
            path=req.get('path','')
            if not isinstance(path,str) or not re.fullmatch(r'/agent/v1/(heartbeat|commands/next|commands/[a-f0-9-]{36}/result)',path):break
            response={}
            adapter=object.__new__(type(handler))
            adapter.agent_source=getattr(handler,'agent_source',None)
            adapter.headers={'Authorization':handler.headers['Authorization'],'X-ETCC-Claim':str(req.get('claim',''))}
            adapter.is_ws=True
            adapter.json_body=lambda:req.get('body',{})
            adapter.send_json=lambda code,data:response.update(code=code,data=data)
            try:
                with closing(connect()) as db:
                    adapter.agent_api(db,path,'GET' if path.endswith('/next') else 'POST')
            except api_error as exc:
                response.update(code=exc.status,data={'error':exc.message})
            ws.send(json.dumps(response,separators=(',',':')))
    except (ConnectionClosed,OSError,ValueError,TimeoutError):
        pass
    except Exception as exc:
        handler.log_message('WS closed (%s)',type(exc).__name__)
    finally:
        ws.close()
