"""Exercise native installation, upgrades, scoped network cleanup and uninstallation offline."""
import hashlib,shlex
import json
import os
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from smoke_test import ROOT
sys.path.insert(0,str(ROOT/'scripts'))
sys.path.insert(0,str(ROOT/'app'))
import node
from server import agent_uninstaller

assert node.DEFAULT==Path('/opt/easytier-agent')
catalog=json.loads((ROOT/'bundle/catalog.json').read_bytes())
assert len(catalog['packages'])==3
template=(ROOT/'deploy/systemd/easytier-agent.service').read_text()
for row in catalog['packages']:
    path=ROOT/'bundle'/(row['sha256']+'.tar.gz')
    assert path.stat().st_size==row['size_bytes']
    assert hashlib.sha256(path.read_bytes()).hexdigest()==row['sha256']
    with tarfile.open(path) as tf:
        content=lambda file:tf.extractfile('easytier-agent/'+file).read()
        assert content('ws.zip')==(ROOT/'agent/ws.zip').read_bytes()
        assert content('agent.py')==(ROOT/'agent/agent.py').read_bytes()
        assert content('systemd/easytier-agent.service').decode()==template
        m=json.loads(content('manifest.json'))
        assert row['version']==m['version'] and row['target']==m['target']
        for name in ('core','cli'):
            assert hashlib.sha256(content('bin/easytier-'+name)).hexdigest()==m[name+'_sha256']

with tempfile.TemporaryDirectory() as tmp:
    tmp=Path(tmp)
    root=tmp/'agent'
    node.UNIT=tmp/'easytier-agent.service'
    node.OLD_ENV=tmp/'etc/agent.env'
    node.OLD_DATA=tmp/'var/lib/agent'
    node.DEFAULT=root
    stage=tmp/'stage'
    source=stage/'unpack'
    (source/'bin').mkdir(parents=True)
    (source/'agent.py').write_bytes((ROOT/'agent/agent.py').read_bytes())
    (stage/'uninstall.sh').write_text(agent_uninstaller())
    (stage/'agent.service').write_text(template)
    for file in ('node.py','agent.py','ws.zip'):
        (stage/file).write_bytes((ROOT/('scripts' if file=='node.py' else 'agent')/file).read_bytes())
    for name in ('agent','core','cli'):
        (source/'bin'/('easytier-'+name)).write_text(name)
    os.environ.update(ET_INSTALL_BASE='https://example.test',ET_INSTALL_TOKEN='test_code',ET_INSTALL_ID='machine-1')
    commands=[]
    account=None
    key=str(uuid.uuid4())
    table='etcc_'+key.replace('-','')[:12]
    def run(*args):
        global account
        commands.append(args)
        if args[0]=='useradd':
            account=SimpleNamespace(pw_uid=200,pw_gid=201,pw_dir=str(root),pw_shell='/usr/sbin/nologin')
        if args[0]=='userdel':account=None
        if args[:3]==('nft','list','tables'):return 'table inet '+table+'\ntable inet other'
        if args[:4]==('ip','-j','route','show'):
            return json.dumps([dict(metric=42760 if args[-1].startswith('10.1.') else 200,dev='et1')])
        return ''
    with patch.object(node,'run',run),patch.object(node,'service_account',lambda:account),patch.object(os,'fchown'),patch.object(node.grp,'getgrnam',side_effect=KeyError):
        marker=dict(path=str(root),format=1)
        node.install(root,marker,None,False,stage)
        assert node.managed_unit()==(root,False)
        assert ("systemctl","enable","--now",node.UNIT.name) in commands
        assert ("systemctl","is-enabled","--quiet",node.UNIT.name) in commands
        link=node.startup_link()
        link.parent.mkdir()
        link.symlink_to(tmp/"unrelated")
        try:node.managed_unit()
        except SystemExit:pass
        else:raise AssertionError("unrelated boot link must be preserved")
        link.unlink()
        link.symlink_to(node.UNIT)
        assert (root/'agent.env').stat().st_mode&0o777==0o600 and '@DIR@' not in node.UNIT.read_text()
        variables=dict(line.split('=',1) for line in (root/'agent.env').read_text().splitlines())
        for variable in ('HOME','TMPDIR','XDG_CACHE_HOME','XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_STATE_HOME','ET_AGENT_STATE_DIR'):
            assert variables[variable]==str(root/'state')
        assert variables['ET_AGENT_CONFIG_DIR']==str(root/'config')
        assert (root/'uninstall.sh').read_text()==agent_uninstaller()
        trigger,helper,enabled=node.removal_units()
        assert trigger.name=="easytier-panel-agent-remove.path"
        assert variables['ET_REMOTE_REMOVE']=='1' and variables['ET_AGENT_POLL_INTERVAL']=='15'
        assert str(root/'state/retire.request') in trigger.read_text()
        assert ('systemctl','enable','--now',trigger.name) in commands
        command=shlex.split(helper.read_text().split('ExecStart=')[1].splitlines()[0])
        assert command[-2:]==['remote','https://example.test'] and 'test_code' not in helper.read_text()
        src=command[command.index('-c')+1]
        compile(src,'remove-command','exec')
        assert hashlib.sha256((root/'remove.py').read_bytes()).hexdigest() in src
        # Reinstall an existing node without renaming its removal units.
        trigger=trigger.rename(trigger.with_name('etcc-agent-remove.path'))
        helper=helper.rename(helper.with_name('etcc-agent-remove.service'))
        assert node.removal_units()[:2]==(trigger,helper)
        (root/'state/agent.token').write_text('token')
        (root/'config/a.toml').write_text('keep')
        node.install(root,marker,node.managed_unit(),False,stage)
        assert (root/'state/agent.token').read_text()=='token'
        assert (root/'config/a.toml').read_text()=='keep'
        with patch.dict(os.environ,ET_INSTALL_ID='other-machine'):
            try:node.install(root,marker,node.managed_unit(),False,stage)
            except SystemExit:pass
            else:raise AssertionError('wrong machine overwrote installation')
        assert (root/'state/agent.token').read_text()=='token'
        state=root/'state/network-links'
        state.mkdir()
        record=state/(key+'.json')
        record.write_text('{}')
        try:node.uninstall(root,marker,node.managed_unit(),False,True)
        except (KeyError,SystemExit):pass
        else:raise AssertionError('must preserve broken link state')
        assert root.exists() and node.UNIT.exists()
        routes=[dict(dev='et1',cidr='10.1.0.0/24'),dict(dev='et1',cidr='10.2.0.0/24')]
        record.write_text(json.dumps(dict(link_id=key,policy='full',nft_table=table,dev_a='et1',dev_b='et2',
             overlay_a_cidr=routes[0]['cidr'],overlay_b_cidr=routes[1]['cidr'],routes_added=routes)))
        (state/'ip_forward.baseline').write_text('0')
        node.uninstall(root,marker,node.managed_unit(),False,True)
        assert not trigger.exists() and not helper.exists() and not enabled.is_symlink()
        assert not root.exists() and not node.UNIT.exists() and not account and not link.is_symlink()
        assert ('sysctl','-w','net.ipv4.ip_forward=0') in commands
        assert [c for c in commands if c[:2]==('nft','delete')]==[('nft','delete','table','inet',table)]
        assert [c for c in commands if c[:3]==('ip','route','del')]==[('ip','route','del','10.1.0.0/24','dev','et1','metric','42760')]
        assert (stage/'uninstall.sh').is_file()
        # The v0.10 layout is recognized by both the service's ExecStart and EnvironmentFile.
        root.mkdir()
        (root/'agent.py').write_text('old')
        node.OLD_ENV.parent.mkdir()
        node.OLD_ENV.write_text('old')
        (node.OLD_DATA/'state').mkdir(parents=True)
        (node.OLD_DATA/'state/agent.token').write_text('previous')
        (node.OLD_DATA/'config').mkdir()
        node.UNIT.write_text('Description=EasyTier Control Center Node Agent\nUser=easytier-agent\nEnvironmentFile='+str(node.OLD_ENV)+'\nExecStart=/usr/bin/python3 /opt/easytier-agent/agent.py\n')
        run('useradd')
        account.pw_dir=str(node.OLD_DATA)
        marker['home']=account.pw_dir
        assert node.managed_unit()==(root,True)
        node.install(root,marker,node.managed_unit(),True,stage)
        assert (root/'state/agent.token').read_text()=='previous' and not node.OLD_DATA.exists() and not node.OLD_ENV.exists()
        node.uninstall(root,marker,node.managed_unit(),False,True)
print('NATIVE NODE LIFECYCLE, LEGACY MIGRATION AND THREE BUNDLE CHECKS PASSED (simulated OS commands)')
