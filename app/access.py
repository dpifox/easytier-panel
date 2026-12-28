"""Panel access settings and an optional private Caddy process."""
import os,re,subprocess,tempfile,threading,time
from pathlib import Path
from urllib.parse import urlsplit

lock=threading.RLock()
proxy=None
binary=str(Path(__file__).resolve().parents[1]/'caddy')
root=Path(__file__).resolve().parents[1]
path=Path(os.environ.get('ET_CONFIG',Path(os.environ.get("DATABASE_PATH",root/"data/data.db")).parent/'config.env'))
KEYS=('BIND_ADDR','PANEL_DOMAIN','PUBLIC_BASE_URL','TOKEN_TTL_HOURS','BACKUP_HOUR','OLD_AGENT_DOMAIN')

def read(file):
    if not file.is_file(): return {}
    values={}
    for line in file.read_text().splitlines():
        k,sep,v=line.partition('=')
        if sep and re.fullmatch(r'[A-Z_0-9]+',k.strip()):values[k.strip()]=v.strip().strip('"').strip("'")
    return values

def write(file,updates):
    file.parent.mkdir(parents=True,exist_ok=True)
    old=file.read_text() if file.exists() else ''
    lines=[l for l in old.splitlines() if l.partition('=')[0].strip() not in updates]
    with tempfile.NamedTemporaryFile('w',dir=file.parent,delete=False) as f:
        try:
            f.write('\n'.join(lines+[f'{k}={v}' for k,v in updates.items()])+'\n')
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name,file)
        finally: Path(f.name).unlink(missing_ok=True)

def validate(values):
    try:
        port=int(values['port'])
        ttl=int(values['ttl'])
        hour=int(values['backup_hour'])
        if not (1024<=port<=65535 and 1<=ttl<=720 and 0<=hour<=23): raise ValueError
    except (ValueError,KeyError,TypeError):
        raise ValueError('请检查端口、登录有效期和备份时间')
    domain=str(values.get('domain','')).strip().lower().rstrip('.')
    url=str(values.get('url','')).strip().rstrip('/')
    previous=str(values.get('old_domain','')).strip().lower().rstrip('.') if domain else ''
    if previous and previous==domain:
        raise ValueError('新旧域名不能相同')
    for host in filter(None,(domain,previous)):
        if (len(host)>253 or '.' not in host or not host.split('.')[-1][0:1].isalpha()
            or any(not re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',part) for part in host.split('.'))):
            raise ValueError('请输入有效域名，不含协议、路径和端口')
        url=''
    if url:
        try:
            u=urlsplit(url)
            if u.scheme not in ('http','https') or not u.hostname or u.username is not None or u.port==0 or u.query or u.fragment or not re.fullmatch(r'https?://[a-zA-Z0-9.:\[\]-]+(?:/[\w./~-]*)?',url):
                raise ValueError
        except ValueError: raise ValueError('请输入有效的 HTTP 或 HTTPS 外部地址')
    return dict(BIND_ADDR=f'127.0.0.1:{port}',PANEL_DOMAIN=domain,OLD_AGENT_DOMAIN=previous,PUBLIC_BASE_URL=url,TOKEN_TTL_HOURS=str(ttl),BACKUP_HOUR=str(hour))

def config():
    env={**os.environ,**read(path)}
    return {k:env.get(k,v) for k,v in zip(KEYS,['127.0.0.1:8080','','','12','3',''])}

def autostart_enabled():
    unit=os.environ.get("ET_SERVICE_UNIT")
    link=os.environ.get("ET_SERVICE_LINK")
    if not (unit and link):
        return False
    try:
        return Path(link).is_symlink() and Path(link).samefile(unit)
    except OSError:
        return False


def status():
    current=config()
    return dict(port=int(current['BIND_ADDR'].rsplit(':',1)[1]),domain=current['PANEL_DOMAIN'],old_domain=current['OLD_AGENT_DOMAIN'],url=current['PUBLIC_BASE_URL'],
                ttl=int(current['TOKEN_TTL_HOURS']),backup_hour=int(current['BACKUP_HOUR']),
                directory=os.environ.get('ET_DIRECTORY',str(root)),caddy=os.access(binary,os.X_OK),
                https=bool(proxy and proxy.poll() is None),autostart=autostart_enabled())

def stop():
    global proxy
    if proxy and proxy.poll() is None:
        proxy.terminate()
        try: proxy.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proxy.kill()
            proxy.wait()
    proxy=None

def start(cfg):
    global proxy
    if not cfg['PANEL_DOMAIN']:return
    if not os.access(binary,os.X_OK):raise ValueError('请将 Caddy 2 可执行文件保存为面板安装目录下的 caddy 并授予执行权限')
    home=(path.parent/'caddy').absolute()
    home.mkdir(exist_ok=True,mode=0o700)
    # Keep Caddy's writable paths tied to its working directory even during deletion.
    local="/proc/self/cwd" if os.getenv("ET_NATIVE")=="1" else str(home)
    env=dict(HOME=local,TMPDIR=local,XDG_CACHE_HOME=local,XDG_DATA_HOME=local,XDG_CONFIG_HOME=local,XDG_STATE_HOME=local,
             PATH=os.environ.get('PATH','/usr/bin:/bin'),PANEL_DOMAIN=cfg['PANEL_DOMAIN'],BIND_ADDR=cfg['BIND_ADDR'])
    config_file=root/'deploy/Caddyfile'
    if cfg.get('OLD_AGENT_DOMAIN'):
        env['OLD_AGENT_DOMAIN']=cfg['OLD_AGENT_DOMAIN']
        source=config_file.read_text()+'''
https://{$OLD_AGENT_DOMAIN} {
    handle /agent/v1/* {
        reverse_proxy http://{$BIND_ADDR}
    }
    handle {
        respond 404
    }
}
'''
        config_file=home/'Caddyfile.migration'
        with tempfile.NamedTemporaryFile('w',dir=home,delete=False) as file:
            file.write(source)
        os.replace(file.name,config_file)
    proxy=subprocess.Popen([binary,'run','--config',str(config_file),'--adapter','caddyfile'],env=env,cwd=home)
    time.sleep(1)
    if proxy.poll() is not None:raise ValueError("Caddy 启动失败，请检查 80/443 占用及面板日志")

def apply(cfg):
    old=config()
    change=cfg.get('OLD_AGENT_DOMAIN','')!=old['OLD_AGENT_DOMAIN'] or cfg['PANEL_DOMAIN']!=old['PANEL_DOMAIN'] or cfg['BIND_ADDR']!=old['BIND_ADDR'] or (cfg['PANEL_DOMAIN'] and (not proxy or proxy.poll() is not None))
    try:
        if change:
            stop()
            start(cfg)
        write(path,cfg)
    except Exception:
        if change:
            stop()
            start(old)
        raise
