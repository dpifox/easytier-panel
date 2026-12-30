"""Windows Agent installer and scheduled-task supervisor. Requires Python 3.11+."""
import base64
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

ROOT=Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'EasyTier-Agent'
SYSTEM=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32'
TASK='easytier-panel-Agent'
LEGACY_TASK='ETCC-EasyTier-Agent'
STATE=ROOT/'state'
STOP=STATE/'stop.request'
MARK=ROOT/'.etcc-agent'
REQUEST=STATE/'retire.request'
EXES={'easytier-core.exe','easytier-cli.exe'}
ASSETS={
    'AMD64':('x86_64','27af91e270e554709b048bd32327fefd2dfce5062ae1e8701af7550c6f525f84'),
    'ARM64':('arm64','37023f8a3451c9234b17ee2089a03dc344ce90d803b5b359cb6c46682b0549b4'),
}

def task_name():
    if not MARK.is_file():
        return TASK
    name = json.loads(MARK.read_bytes()).get('task',LEGACY_TASK)
    if name not in (TASK,LEGACY_TASK):
        raise RuntimeError('Unexpected Agent task')
    return name

def ps(source):
    code="$ErrorActionPreference='Stop';$name='"+task_name()+"';"+source
    command=base64.b64encode(code.encode('utf-16le')).decode()
    return subprocess.check_output([SYSTEM/'WindowsPowerShell/v1.0/powershell.exe','-NoProfile',
                                    '-NonInteractive','-EncodedCommand',command],timeout=50).strip()

def verify_tree():
    # Reject junctions as well as file symlinks before recursive operations.
    def fail(exc):raise exc
    if getattr(ROOT.lstat(),"st_file_attributes",0)&0x400 or ROOT.is_symlink():
        raise RuntimeError('Invalid Agent root')
    for directory,dirs,files in os.walk(ROOT,topdown=True,followlinks=False,onerror=fail):
        for p in [Path(directory),*(Path(directory)/n for n in dirs+files)]:
            info=p.lstat()
            if getattr(info,'st_file_attributes',0)&0x400 or p.is_symlink() or (p.is_file() and info.st_nlink>1):
                raise RuntimeError('Reparse point in Agent directory: '+str(p))

def owner():
    verify_tree()
    record=json.loads(MARK.read_bytes())
    if record.get('product')!='ETCC' or record.get('root')!=str(ROOT):
        raise RuntimeError('Unexpected Agent directory')
    return record

def task():
    return ps(r"""
$t=Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
if ($t) {
  if ($t.Description -notin @('easytier-panel Agent v1','EasyTier Control Center Agent v1')) {throw 'Task name conflict'}
  if ($t.State -eq 'Running') {'running'} else {'stopped'}
} else {'absent'}
""").decode('ascii')

def stop():
    if task()!='running':return
    STOP.touch()
    for _ in range(120):
        time.sleep(1)
        if task()!='running':return
    raise RuntimeError('Agent is still running; files preserved')

def register():
    def quote(v):return "'"+str(v).replace("'","''")+"'"
    args='-I -B -X utf8 "'+str(ROOT/'windows.py')+'" run'
    ps(f"$py={quote(sys.executable)};$arguments={quote(args)};"+r"""
$a=New-ScheduledTaskAction -Execute $py -Argument $arguments -WorkingDirectory $env:SystemRoot
$t=New-ScheduledTaskTrigger -AtStartup
$s=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 8 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -TaskPath '\' -Description 'easytier-panel Agent v1' -Action $a -Trigger $t -Settings $s -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
Start-ScheduledTask -TaskName $name -TaskPath '\'
""")

def extract_release(raw,sha):
    if hashlib.sha256(raw).hexdigest()!=sha:raise ValueError('Windows release checksum failed')
    assets={}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for member in archive.infolist():
            filename=member.filename.rsplit('/',1)[-1].lower()
            if filename not in EXES and not filename.endswith(('.dll','.sys','.cat','.inf')):continue
            if (not re.fullmatch(r'[a-z0-9._+-]+',filename) or filename in assets or
                 member.file_size>100*1024**2 or len(assets)>50):
                raise ValueError('Invalid Windows release')
            assets[filename]=archive.read(member)
    if not EXES<=assets.keys():raise ValueError('Incomplete Windows release')
    return assets

def download():
    arch,sha=ASSETS[platform.machine().upper()]
    filename=f'easytier-windows-{arch}-v2.6.4.zip'
    cache=Path(os.environ.get('ETCC_WINDOWS_ZIP',''))
    if cache.is_file():raw=cache.read_bytes()
    else:
        url='https://github.com/EasyTier/EasyTier/releases/download/v2.6.4/'+filename
        with urllib.request.urlopen(url,timeout=120) as res:raw=res.read(125*1024**2)
    return extract_release(raw,sha)

def replace(dest,data):
    tmp=dest.with_suffix(dest.suffix+'.update')
    tmp.write_bytes(data)
    os.replace(tmp,dest)

def install(data):
    if sys.maxsize<=2**32 or not Path(sys.executable).resolve().is_relative_to(ROOT.parent.resolve()):
        raise RuntimeError('Use a system-wide Python in Program Files')
    existing=task()
    if ROOT.exists():
        record=owner()
        if REQUEST.exists():raise RuntimeError('Removal in progress')
        if record['id']!=data['id']:raise RuntimeError('Use the original machine record to upgrade')
    elif existing!='absent':raise RuntimeError('Task with no installation marker')
    assets=download()
    files={key:base64.b64decode(data['files'][key]) for key in ('windows.py','agent.py','ws.zip')}
    compile(files['agent.py'],'agent.py','exec')
    with zipfile.ZipFile(io.BytesIO(files['ws.zip'])) as ws:
        if ws.testzip() or 'websockets/sync/client.py' not in ws.namelist():
            raise ValueError('Invalid WebSocket package')
    if not ROOT.exists():
        ROOT.mkdir()
        subprocess.run([SYSTEM/'icacls.exe',ROOT,'/inheritance:r','/grant:r',
                        '*S-1-5-18:(OI)(CI)F','*S-1-5-32-544:(OI)(CI)F'],check=True)
        MARK.write_text(json.dumps(dict(product='ETCC',task=TASK,root=str(ROOT),id=data['id'])))
    if existing!='absent':stop()
    for directory in (STATE,ROOT/'bin',ROOT/'config'):directory.mkdir(exist_ok=True)
    (ROOT/'updates').mkdir(exist_ok=True)
    for name in ('pending.json','trial.json','current.json'):
        (ROOT/'updates'/name).unlink(missing_ok=True)
    STOP.unlink(missing_ok=True)
    for filename,content in assets.items():replace(ROOT/'bin'/filename,content)
    for filename,content in files.items():replace(ROOT/filename,content)
    replace(ROOT/'agent.json',json.dumps(dict(ET_PANEL_URL=data['base'],ET_PANEL_PAIRING_CODE=data['code'])).encode())
    cmd='@echo off\r\ncd /d "%SystemRoot%"\r\n"'+sys.executable+'" -I -B -X utf8 "'+str(ROOT/'windows.py')+'" uninstall\r\n'
    replace(ROOT/'uninstall.cmd',cmd.encode('mbcs'))
    register()
    time.sleep(3)
    if task()!='running':raise RuntimeError('Check '+str(STATE/'agent.log'))
    print('Installed:',ROOT)
    print('Task:',task_name(),' | Log:',STATE/'agent.log')
    print('Uninstall:',ROOT/'uninstall.cmd')

def cleanup(local):
    owner()
    os.chdir(SYSTEM)
    if local:
        if input(f'Delete {ROOT} and all node data? Type DELETE: ')!='DELETE':return
        stop()
    if task()!='absent':ps(r"Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false")
    verify_tree()
    shutil.rmtree(ROOT)

def retire(base):
    data=json.loads(REQUEST.read_bytes())
    REQUEST.unlink()
    if not base.startswith('https://'):raise RuntimeError('HTTPS required')
    mid=owner()['id']
    def receipt(phase):
        for attempt in range(3):
            try:
                body=json.dumps(dict(id=data['id'],ticket=data['ticket'],phase=phase,machine_id=mid)).encode()
                with urllib.request.urlopen(base+'/agent/v1/retire',data=body,timeout=10) as response:
                    if json.load(response)['status']!=phase:raise ValueError('Invalid receipt')
                return
            except OSError:
                if attempt==2:raise
                time.sleep(2)
    receipt('authorize')
    try:cleanup(False)
    except Exception:
        receipt('failed')
        raise
    receipt('complete')

def agent_environment():
    cfg=json.loads((ROOT/'agent.json').read_bytes())
    return dict(os.environ,**cfg,ET_REMOTE_REMOVE='1',ET_DYNAMIC_REMOVE='1',ET_AGENT_UPDATE_DIR=str(ROOT/'updates'),ET_AGENT_CONFIG_DIR=str(ROOT/'config'),
             ET_AGENT_STATE_DIR=str(STATE),ET_EASYTIER_CORE_BIN=str(ROOT/'bin/easytier-core.exe'),
             ET_EASYTIER_CLI_BIN=str(ROOT/'bin/easytier-cli.exe'),HOME=str(STATE),
             APPDATA=str(STATE),LOCALAPPDATA=str(STATE),USERPROFILE=str(STATE),
             XDG_CONFIG_HOME=str(STATE),XDG_DATA_HOME=str(STATE),XDG_CACHE_HOME=str(STATE),
             XDG_STATE_HOME=str(STATE),TEMP=str(STATE),TMP=str(STATE),TMPDIR=str(STATE))

def run():
    owner()
    env=agent_environment()
    while not STOP.exists():
        if REQUEST.is_file():
            current=ROOT/'updates/current.json'
            settings=json.loads(current.read_bytes()).get('settings',{}) if current.is_file() else {}
            retire(settings.get('ET_PANEL_URL',env['ET_PANEL_URL']))
            return
        with (STATE/'agent.log').open('ab',buffering=0) as log:
            proc=subprocess.run([sys.executable,'-I','-B','-u','-X','utf8',ROOT/'agent.py'],
                                env=env,cwd=STATE,stdin=subprocess.DEVNULL,stdout=log,stderr=log)
        if proc.returncode:time.sleep(10)
        elif not REQUEST.is_file():time.sleep(1)

if __name__=='__main__':
    if os.name!='nt' or not ctypes.windll.shell32.IsUserAnAdmin():raise SystemExit('Windows Administrator required')
    if sys.argv[1]=='install':install(bundle)
    elif sys.argv[1]=='run':run()
    elif sys.argv[1]=='uninstall':cleanup(True)
