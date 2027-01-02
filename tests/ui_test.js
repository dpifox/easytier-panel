/* Execute the production renderer against the live integration-test API in Node. */
const fs = require("node:fs"), vm = require("node:vm"), assert = require('node:assert/strict');
const source=fs.readFileSync(__dirname+'/../app/static/diagnostics.js','utf8')+'\n'+fs.readFileSync(__dirname+'/../app/static/portmap.js','utf8')+'\n'+fs.readFileSync(__dirname+'/../app/static/operations.js','utf8')+'\n'+fs.readFileSync(__dirname+'/../app/static/app.js','utf8');
const events={};
const app={innerHTML:''}, root={dataset:{}};
const context = {
  document:{querySelector:s=>s==='#app'?app:null,documentElement:root,addEventListener(k,fn){events[k]=fn}},
  window:{addEventListener(){}},location:{hash:''},localStorage:{getItem:()=>''},
  matchMedia:()=>({matches:false}),setTimeout:()=>0,clearTimeout(){},
  fetch:(url,opts)=>fetch(process.env.TEST_BASE+url,opts), Headers,FormData,console
};
vm.createContext(context);
vm.runInContext(source.slice(0,source.lastIndexOf('(async()=>{'))+
  '\nthis.ui={reload,state,authView,showChallenge,quotaModal,defaults,nodeList,nodeDetail}',context);
const {state,authView,reload,defaults}=context.ui;
(async()=>{
  authView();
  assert.equal(context.document.title,'easytier-panel');
  assert(app.innerHTML.includes('<b>easytier-panel</b>'));
  const preview={},status={},favicon={},logoForm={isConnected:true};
  const file={form:logoForm,id:'logoFile',files:[{type:'image/png',size:100}]};
  const originalQuery=context.document.querySelector;
  context.document.querySelector=s=>({'#logoPreview':preview,'#logoStatus':status,'#siteIcon':favicon,'#logoFile':file})[s]||originalQuery(s);
  context.createImageBitmap=async()=>({width:800,height:400,close(){}});
  context.btoa=btoa;
  let draw;
  context.document.createElement=()=>({getContext:()=>({
    drawImage(img,...args){draw=args},
    getImageData:()=>({data:new Uint8ClampedArray(256*256*4).fill(255)})
  }),toDataURL:()=>'data:image/png;base64,preview'});
  await events.change({target:file});
  assert.deepEqual(draw,[0,64,256,128]);
  assert.equal(logoForm.logoPixels.length,349528);
  assert.match(preview.src,/^data:image/);
  vm.runInContext("setLogo('test123')",context);
  authView();
  assert.equal(favicon.href,'/logo.png?v=test123');
  assert(app.innerHTML.includes(favicon.href));
  await events.click({target:{closest:()=>({dataset:{action:'reset-logo'},form:logoForm})}});
  assert.equal(logoForm.logoPixels,null);
  assert.equal(preview.src,'/static/logo.svg');
  vm.runInContext("setLogo(''); dirty=false",context);
  assert.equal(favicon.href,preview.src);
  context.document.querySelector=originalQuery;
  delete context.document.createElement;
  state.token=process.env.TEST_TOKEN;
  state.me={role:'owner',display_name:'Test',email:'demo@example.test'};
  state.labels={brand:'A < B',nodes:'设备管理'};
  authView();assert.match(app.innerHTML,/A &lt; B/);
  const captchaBox={},message={},submit={};
  const form={isConnected:true,querySelector:s=>({'#challenge':captchaBox,'#authMessage':message,'button[type=submit]':submit})[s]};
  context.ui.showChallenge(form,{captcha:{image:'data:image/png;base64,iVBOR',id:'test'},error:'密码错误'});
  assert.match(captchaBox.innerHTML,/name="captcha_id" value="test"/);
  assert.match(captchaBox.innerHTML,/name="captcha"/);
  assert.match(captchaBox.innerHTML,/换一张/);
  assert.equal(message.textContent,'密码错误');
  context.ui.showChallenge(form,{retry_after:125});
  assert(captchaBox.hidden && submit.disabled && form.blocked);
  assert.match(message.textContent,/封禁/);
  context.ui.showChallenge(form,{});
  assert(!form.blocked && captchaBox.hidden && !message.textContent);
  // Run the production widget lifecycle with local callbacks, no third-party script.
  const widget={isConnected:true,clientWidth:340},notice={};
  let options,removed=0;
  form.dataset={};
  const originalFormQuery=form.querySelector;
  form.querySelector=s=>s==='#cfLoginWidget'?widget:originalFormQuery(s);
  captchaBox.querySelector=s=>({'#cfLoginWidget':widget,'#cfMessage':notice})[s];
  context.window.turnstile={
    render(box,opts){assert.equal(box,widget);options=opts;return 'widget-1'},
    remove(id){assert.equal(id,'widget-1');removed++}
  };
  const cloud={captcha:{provider:'turnstile',site_key:'site-example',action:'panel_login'}};
  context.ui.showChallenge(form,cloud);
  assert(submit.disabled && form.waitCloud);
  await new Promise(setImmediate);
  assert.equal(options.action,'panel_login');
  assert.equal(options.sitekey,'site-example');
  options.callback('first');
  assert(!submit.disabled && form.cloudToken==='first');
  options['expired-callback']();
  assert(submit.disabled&&!form.cloudToken);
  const stale=options.callback;
  context.ui.showChallenge(form,cloud);
  await new Promise(setImmediate);
  stale('stale');
  assert(!form.cloudToken && removed===1);
  options['error-callback']();
  assert(submit.disabled&&!form.cloudToken);
  context.ui.showChallenge(form,{});
  assert.equal(removed,2);
  assert(captchaBox.hidden&&!form.waitCloud);
  delete context.window.turnstile;
  console.log('TURNSTILE WIDGET CALLBACKS, EXPIRY, ERRORS AND RETRY PASSED');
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
  assert.match(app.innerHTML,/href="#quality"[^>]*>更多 →/);
  assert(!app.innerHTML.includes('排名与筛选 →'));
  const version=(await (await fetch(process.env.TEST_BASE+'/health')).json()).version;
  assert.equal(version,fs.readFileSync(__dirname+'/../VERSION','utf8').split('\n')[0].trim().split(/\s+/).at(-1).slice(1));
  assert(app.innerHTML.includes('主控版本 v'+version));
  state.panelVersion='0.0.1';
  await check('settings','主控版本 v'+version);
  await check('nodes','Agent <b>v0.9.0</b>');
  assert(app.innerHTML.includes('Core <b>v2.6.4</b>'));
  const m=state.machines[0].id,n=state.networks[0].id;
  await check('nodes/'+m+'/details','v2.6.4-8428a89d');
  assert(app.innerHTML.includes('EasyTier CLI 版本</dt><dd>v2.6.3'));
  const original=state.machines[0];
  assert(!/delete-node|uninstall-link/.test(app.innerHTML));
  assert.match(app.innerHTML,/命令记录<\/a><a [^>]+>其他<\/a>/);
  await check('nodes/'+m+'/other','删除节点');
  assert.match(app.innerHTML,/data-action="uninstall-link"/);
  assert(!context.ui.nodeList().includes('delete-node'));
  assert(context.ui.nodeList().includes('安装/更新'));
  const click=action=>events.click({target:{closest:()=>({dataset:{action,id:m}})}});
  let modal,post;
  vm.runInContext("showModal=(title,body)=>capture(body);toast=()=>{};",Object.assign(context,{capture:html=>modal=html}));
  await click('install-link');
  assert(modal.includes('手动升级')&&!modal.includes('upgrade-agent'));
  state.machines[0]={...original,can_upgrade:1,agent_version:version};
  await click('install-link');
  assert(modal.includes('upgrade-agent')&&modal.includes('force-upgrade-agent')&&modal.includes('manual-install'));
  assert(modal.includes('目标上报地址')&&modal.includes('EasyTier 目标版本'));
  const fetchReal=context.fetch;
  context.fetch=async(url,opts)=>{post=[url,JSON.parse(opts.body)];return {ok:true,text:async()=>'{}'}};
  context.confirm=()=>false;
  await click('upgrade-agent');
  assert(!post);
  context.confirm=()=>true;
  await click('upgrade-agent');
  assert.deepEqual(post,['/api/machines/'+m+'/actions',{action:'upgrade_agent',version,force:false}]);
  await click('force-upgrade-agent');
  assert.deepEqual(post,['/api/machines/'+m+'/actions',{action:'upgrade_agent',version,force:true}]);
  assert.equal(context.location.hash,'nodes/'+m+'/activity');
  context.fetch=fetchReal;
  state.me.role='operator';
  await click('install-link');
  assert(!modal.includes('upgrade-agent')&&modal.includes('manual-install'));
  assert(!context.ui.nodeDetail(original,'other').includes('delete-node'));
  state.me.role='viewer';
  assert(!/delete-node|uninstall-link|install-link|>其他</.test(context.ui.nodeDetail(original,'other')));
  state.me.role='owner';
  console.log('NODE ACTION PLACEMENT, LEGACY PROMPT, UPGRADE CONFIRMATION AND ROLES PASSED');
  state.machines[0]={...original,agent_status:'offline'};
  assert(context.ui.nodeList().includes('上次上报'));
  assert(context.ui.nodeDetail(state.machines[0],'details').includes('上次心跳'));
  state.machines[0]={...original,agent_status:'unpaired'};
  assert(!context.ui.nodeList().includes('v0.9.0'));
  assert(!context.ui.nodeDetail(state.machines[0],'details').includes('v2.6.4'));
  state.machines[0]={...original,agent_status:'paired',agent_version:'v1.0.0'};
  assert(context.ui.nodeList().includes('Agent <b>v1.0.0</b>')&&context.ui.nodeList().includes('等待心跳'));
  state.machines[0]={...original,agent_version:'<test>',core_version:'',cli_version:null};
  assert(context.ui.nodeList().includes('&lt;test&gt;')&&!context.ui.nodeList().includes('<test>'));
  assert(context.ui.nodeList().includes('未上报'));
  state.machines[0]=original;
  console.log('VERSION DISPLAY, REFRESH, OFFLINE, PAIRING AND ESCAPING PASSED');
  const i=state.instances.find(x=>x.network_id===n).id;
  for(const theme of ['light','dark']){
    root.dataset.theme=theme;
    for(const [hash,needle] of [
      ['nodes','查看详情'],['nodes/'+m,'分网络用量'],['nodes/'+m+'/details','最后心跳'],
      ['nodes/'+m+'/activity','命令记录'],['networks','新建网络'],['networks/'+n,'绑定节点'],
      ['networks/'+n+'/lans','添加网段'],['networks/'+n+'/links','新建方案'],['networks/'+n+'/topology','网络拓扑'],
      ['networks/'+n+'/instance/'+i,'configBuilder'],['networks/'+n+'/instance/'+i+'/traffic','Peer 连接'],
      ['traffic','节点总量'],['settings','界面名称'],['settings/access','本地监听端口'],['networks/topology','全部网段'],['networks/topology/'+n,'全部网段'],['settings/account','更新密码'],
      ['settings/security','captcha_after'],['settings/communication','communicationForm'],['settings/packages','runtimeForm'],['settings/storage','cleanup_percent'],['settings/users','添加成员'],
      ['settings/labels','labelsForm'],['settings/labels','logoFile'],['settings/security','preview-source']
    ])await check(hash,needle);
    state.labels={brand:'A < B',nodes:'设备管理'};
  }
  await check('settings/storage','peer_days');
  for(const key of Object.keys(state.storage.settings)){
    assert.equal(app.innerHTML.split('name="'+key+'"').length,2,key+' missing or duplicated');
  }
  await check('settings/security','强制验证');
  assert.match(app.innerHTML,/name="turnstile_secret" value="" type="password"/);
  assert.match(app.innerHTML,/Cloudflare Turnstile/);
  assert.match(app.innerHTML,/关闭验证码/);
  state.me.role='admin';
  await check('settings/security','captcha_mode');
  assert(!app.innerHTML.includes('name="turnstile_secret"')&&!app.innerHTML.includes('name="allow_ips"'));
  state.me.role='viewer';
  await check('settings','个人账户');
  assert(!app.innerHTML.includes('settings/security'));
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
