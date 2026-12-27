/* Execute the production renderer against the live integration-test API in Node. */
const fs = require("node:fs"), vm = require("node:vm"), assert = require('node:assert/strict');
const source=fs.readFileSync(__dirname+'/../app/static/app.js','utf8');
const app={innerHTML:''}, root={dataset:{}};
const context = {
  document:{querySelector:s=>s==='#app'?app:null,documentElement:root,addEventListener(){}},
  window:{addEventListener(){}},location:{hash:''},localStorage:{getItem:()=>''},
  matchMedia:()=>({matches:false}),setTimeout:()=>0,clearTimeout(){},
  fetch:(url,opts)=>fetch(process.env.TEST_BASE+url,opts), Headers,FormData,console
};
vm.createContext(context);
vm.runInContext(source.slice(0,source.lastIndexOf('(async()=>{'))+
  '\nthis.ui={reload,state,authView,quotaModal,defaults}',context);
const {state,authView,reload,defaults}=context.ui;
(async()=>{
  state.token=process.env.TEST_TOKEN;
  state.me={role:'owner',display_name:'Test',email:'demo@example.test'};
  state.labels={brand:'A < B',nodes:'设备管理'};
  authView();assert.match(app.innerHTML,/A &lt; B/);
  async function check(hash,needle){
    context.location.hash='#'+hash;
    await reload();
    const html=app.innerHTML;
    assert(html.includes(needle),hash+' missing '+needle);
    assert(!/undefined|NaN|\[object Object\]/.test(html),hash);
    assert(html.includes('设备管理'));
    assert(!html.includes('<test>'));
    const ids=[...html.matchAll(/\sid="([^"]+)"/g)].map(m=>m[1]);
    assert.equal(new Set(ids).size,ids.length,hash);
    const stack=[];
    for(const [,close,name] of html.matchAll(/<(\/?)([a-zA-Z0-9-]+)\b[^>]*>/g)){
      if(['input','br','hr','img','path','rect','polyline','circle'].includes(name))continue;
      if(close)assert.equal(stack.pop(),name,hash+' broken tag '+name);
      else stack.push(name);
    }
    assert.equal(stack.length,0,hash);
  }
  await check('home','流量排行');
  const m=state.machines[0].id,n=state.networks[0].id;
  const i=state.instances.find(x=>x.network_id===n).id;
  for(const theme of ['light','dark']){
    root.dataset.theme=theme;
    for(const [hash,needle] of [
      ['nodes','查看详情'],['nodes/'+m,'分网络用量'],['nodes/'+m+'/details','最后心跳'],
      ['nodes/'+m+'/activity','命令记录'],['networks','新建网络'],['networks/'+n,'绑定节点'],
      ['networks/'+n+'/lans','添加网段'],['networks/'+n+'/links','新建方案'],['networks/'+n+'/topology','网络拓扑'],
      ['networks/'+n+'/instance/'+i,'configBuilder'],['networks/'+n+'/instance/'+i+'/traffic','Peer 连接'],
      ['traffic','节点总量'],['settings','界面名称'],['settings/access','本地监听端口'],['networks/topology','全部网段'],['networks/topology/'+n,'全部网段'],['settings/account','更新密码'],
      ['settings/packages','runtimeForm'],['settings/storage','cleanup_percent'],['settings/users','添加成员'],
      ['settings/labels','labelsForm']
    ])await check(hash,needle);
    state.labels={brand:'A < B',nodes:'设备管理'};
  }
  state.me.role='viewer';
  await check('nodes','查看详情');
  assert(!app.innerHTML.includes('data-action="node"'));
  const inputs=Object.fromEntries(['instance_name','ipv4','network_name','network_secret','listeners','peers','disable_p2p'].map(k=>[k,{value:''}]));
  const box={elements:inputs,changed:true},editor={value:'',isConnected:true,dataset:{instance:i}};
  const controls={'#simpleFields':box,'#proFields':{hidden:true},'#configText':editor};
  const button={classList:{toggle(){}},setAttribute(){}};
  context.document.querySelector=s=>controls[s]||(s.startsWith('[data-action')?button:null);
  Object.assign(inputs.instance_name,{value:'test-node'});
  inputs.network_name.value='lab';
  inputs.network_secret.value='test#key"\\';
  inputs.disable_p2p.checked=true;
  inputs.listeners.value='\nudp://0.0.0.0:24399\n';
  const run=code=>vm.runInContext(code,context);
  assert.equal(run("endpoint('udp','0.0.0.0','24399')"),'udp://0.0.0.0:24399');
  assert.equal(run("endpoint('tcp','node.example.net','443')"),'tcp://node.example.net:443');
  assert.throws(()=>run("endpoint('udp','10.0.0.1','70000')"));
  assert(run("ipRange('10.0.0.128/26').valid('10.0.0.190')"));
  assert(!run("ipRange('10.0.0.128/26').valid('10.0.0.191')"));
  assert(!run("ipRange('10.0.0.128/26').valid('10.0.0.192')"));
  await run("editConfig('pro-mode')");
  assert(box.hidden);
  const parsed=await run("send('instances/'+$('#configText').dataset.instance+'/config',{toml:$('#configText').value})");
  assert.deepEqual([...parsed.simple.listeners],['udp://0.0.0.0:24399']);
  assert.equal(parsed.simple.dhcp,true);
  assert.equal(parsed.simple.flags.disable_p2p,true);
  assert.equal(parsed.simple.network_identity.network_secret,inputs.network_secret.value);
  await run("editConfig('simple-mode')");
  assert(!box.hidden);
  inputs.ipv4.value='10.110.110.2';
  inputs.peers.value='udp://example.org:24399\ntcp://example.org:24400';
  inputs.listeners.value='';
  box.changed=true;
  await run("editConfig('pro-mode')");
  assert(!editor.value.includes('listeners')&&!editor.value.includes('dhcp'));
  await run("editConfig('simple-mode')");
  assert.equal(inputs.ipv4.value,'10.110.110.2');
  assert.equal(inputs.peers.value.split('\n').length,2);
  await run("editConfig('pro-mode')");
  editor.value+='no_tun = true\n';
  await assert.rejects(run("editConfig('simple-mode')"),/高级字段/);
  assert(box.hidden&&editor.value.includes('no_tun'));
  console.log('SIMPLE / PROFESSIONAL EDITOR TEST PASSED');
  console.log("UI RENDER TEST PASSED",Object.keys(defaults).length,"labels");
})().catch(err=>{console.error(err);process.exitCode=1});
