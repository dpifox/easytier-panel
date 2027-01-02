const $ = (s, r=document) => r.querySelector(s);
const $$ = (s, r=document) => [...r.querySelectorAll(s)];
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = n => { n=Number(n||0); const u=['B','KiB','MiB','GiB','TiB']; let i=0; while(n>=1024&&i<u.length-1){n/=1024;i++} return `${n.toFixed(i?1:0)} ${u[i]}`; };
const state = {token:localStorage.getItem('etcc_token')||'',me:null,panelVersion:"",setup:false,networks:[],machines:[],packages:[],instances:[],selectedNetwork:'',selectedInstance:'',topology:[],lanSegments:[],networkLinks:[],traffic:[],peers:[],users:[],storage:null,runtime:null,usage:[],labels:{}};
async function api(path, opts={}){
  const headers = new Headers(opts.headers||{}); if(state.token) headers.set('Authorization',`Bearer ${state.token}`);
  if(opts.body && !(opts.body instanceof FormData) && !headers.has('Content-Type')) headers.set('Content-Type','application/json');
  const res=await fetch(path,{...opts,headers}); const text=await res.text(); let data={}; try{data=text?JSON.parse(text):{}}catch{}
  if (!res.ok) throw Object.assign(new Error(data.error || `HTTP ${res.status}`), {status: res.status, data});
  if(path==='/api/machines')state.panelVersion=res.headers.get('X-ETCC-Version')||state.panelVersion;
  return data;
}
function toast(msg, error=false){ const el=document.createElement('div'); el.className='toast'+(error?' error':''); el.textContent=msg; ($('dialog[open]')||document.body).append(el); setTimeout(()=>el.remove(),4200); }
function badge(v){const label=({detached:'已解绑',paused:'已暂停',quota_paused:'配额暂停',online:'在线',offline:'离线',unpaired:'未配对',paired:'已配对',running:'运行中',stopped:'已停止',unknown:'未知',ok:'正常',unavailable:'不可用',cli_missing:'缺少 CLI',core_stopped:'Core 已停止',pending:'排队中',applying:'应用中',applied:'已应用',removing:'移除中',removed:'已移除',design_only:'仅设计',error:'需人工检查',succeeded:'成功',failed:'失败'}[v]||v||'未知');return `<span class="status ${esc(v)}">${esc(label)}</span>`}
function panelHead(title,desc,action=''){return `<div class="panel-head"><div><h2>${esc(title)}</h2><p>${esc(desc||'')}</p></div>${action}</div>`}
const architectureNames = {
  'x86_64-unknown-linux-gnu': 'x86_64',
  'aarch64-unknown-linux-gnu': 'ARM64',
  'armv7-unknown-linux-gnueabihf': 'ARMv7',
};
const packageSources = {bundled: '内置', stable: 'GitHub 正式版', preview: 'GitHub 测试版', uploaded: '手动上传'};

function renderRuntimeSettings() {
  const settings = state.runtime;
  if (!settings) return '';
  const {check, channel, enabled, running, interval_hours: interval} = settings;
  let lastRun = '尚未同步当前通道';
  if (check.at) {
    lastRun = `${new Date(check.at * 1000).toLocaleString()} · ${check.error ? '同步失败' : `已检查 ${check.tag}`}`;
  }
  return `<section class="panel" id="runtimeSettings">
    ${panelHead(label("packages"), `开启后每 ${interval} 小时检查 GitHub，下载并校验节点安装包。`)}
    <form id="runtimeForm" class="runtime-form">
      <div class="field"><label for="runtimeChannel">更新通道</label>
        <select id="runtimeChannel" name="channel">
          <option value="stable" ${channel === 'stable' ? 'selected' : ''}>正式版</option>
          <option value="preview" ${channel === 'preview' ? 'selected' : ''}>测试版（预发行）</option>
        </select>
      </div>
      <label class="check-item"><input name="enabled" type="checkbox" ${enabled ? 'checked' : ''}>自动从 GitHub 更新</label>
      <div class="actions"><button class="btn" type="submit">保存更新设置</button>
        <button class="btn secondary" type="button" data-action="sync-runtime" ${running ? 'disabled' : ''}>${running ? '同步中…' : '立即同步'}</button></div>
    </form>
    <p class="hint" aria-live="polite">${esc(running ? '正在下载并校验，当前安装包可继续使用。' : lastRun)}</p>
    ${check.error && !running ? `<p class="runtime-error" role="status">${esc(check.error)}</p>` : ''}
    <p class="hint">同步后，Linux 节点可在「安装/更新」中下发升级。普通升级按版本更新 Core 和 CLI，强制更新会重装当前选用的版本。</p>
  </section>`;
}

function renderPackages() {
  const canUpload = ['owner', 'admin'].includes(state.me?.role);
  const upload = canUpload ? `<details class="package-upload">
    <summary>上传自定义 Agent 包</summary>
    <form id="packageForm" class="form-grid">
      <div class="field"><label for="packageVersion">包版本（与 manifest.json 一致）</label><input id="packageVersion" name="version" value="1.3.0" required></div>
      <div class="field"><label for="packageArch">目标架构</label><select id="packageArch" name="target">
        ${Object.entries(architectureNames).map(([target, label]) => `<option value="${target}">${label}</option>`).join('')}
      </select></div>
      <div class="field span2"><label for="packageFile">安装包（.tar.gz，最多 100 MiB）</label><input id="packageFile" type="file" name="file" accept=".tar.gz,.tgz" required></div>
      <div class="form-actions span2"><button class="btn">上传安装包</button></div>
    </form>
  </details>` : '';
  const rows = state.packages.map(p => `<tr>
    <td><b>${esc(architectureNames[p.target] || p.target)}</b></td>
    <td>${esc(packageSources[p.source] || p.source)}${p.active ? ' · 生效' : ''}</td>
    <td><code>${esc(p.core_version || '—')}</code></td>
    <td>${p.has_core ? 'Core' : '无 Core'} / ${p.has_cli ? 'CLI' : '无 CLI'}</td>
    <td>${fmt(p.size_bytes)}</td>
    <td><code title="${esc(p.sha256)}">${esc(p.sha256.slice(0, 12))}…</code></td>
    <td>${canUpload && p.source === 'uploaded' ? `<button class="btn danger small" data-action="delete-package" data-id="${esc(p.id)}">删除</button>` : ''}</td>
  </tr>`).join('');
  return `<section class="panel">${panelHead('节点安装包', '安装命令会按节点架构下载标记为生效的安装包。')}
    ${rows ? `<div class="table-wrap"><table><thead><tr><th>架构</th><th>来源</th><th>EasyTier 版本</th><th>组件</th><th>大小</th><th>SHA-256</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="empty">暂无可用的 Agent 安装包</p>'}
    ${upload}
  </section>`;
}

function tomlString(value){return JSON.stringify(String(value));}
function textLines(value){return String(value||'').split(/\r?\n/).map(x=>x.trim()).filter(x=>x&&!x.startsWith('#'));}
function buildTomlFromBuilder(form){
 const get=n=>String(form.elements[n]?.value||'').trim();
 const yes=n=>!!form.elements[n]?.checked;
 const arr=(name)=>textLines(get(name));
 const lines=[];
 if(yes('disable_p2p')&&yes('p2p_only'))throw new Error('不能同时禁用 P2P 和选择仅 P2P');
 if(get('ipv4')&&yes('dhcp'))throw new Error('指定静态 IPv4 时请在高级开关中关闭 DHCP');
 const instance=state.instances.find(i=>i.id===state.selectedInstance);
 lines.push(`instance_name = ${tomlString(instance?.instance_name||'easytier-node')}`);
 if(get('hostname'))lines.push(`hostname = ${tomlString(get('hostname'))}`);
 if(get('ipv4'))lines.push(`ipv4 = ${tomlString(get('ipv4'))}`);
 if(get('ipv6'))lines.push(`ipv6 = ${tomlString(get('ipv6'))}`);
 lines.push(`dhcp = ${yes('dhcp')}`);
 const listeners=arr('listeners'); if(listeners.length)lines.push(`listeners = [${listeners.map(tomlString).join(', ')}]`);
 const routes=arr('routes'); if(routes.length)lines.push(`routes = [${routes.map(tomlString).join(', ')}]`);
 const exitNodes=arr('exit_nodes'); if(exitNodes.length)lines.push(`exit_nodes = [${exitNodes.map(tomlString).join(', ')}]`);
 for(const key of ['stun_servers','tcp_stun_servers','stun_servers_v6','tcp_whitelist','udp_whitelist']){
  const values=arr(key); if(values.length)lines.push(`${key} = [${values.map(tomlString).join(', ')}]`);
 }
 if(get('socks5_proxy'))lines.push(`socks5_proxy = ${tomlString(get('socks5_proxy'))}`);
 const mappedListeners=arr('mapped_listeners'); if(mappedListeners.length)lines.push(`mapped_listeners = [${mappedListeners.map(tomlString).join(', ')}]`);
 for(const peerLine of arr('peers')){
  const [uri,key]=peerLine.split('|').map(x=>x.trim());
  if(!uri)continue;
  lines.push('', '[[peer]]', `uri = ${tomlString(uri)}`);
  if(key)lines.push(`peer_public_key = ${tomlString(key)}`);
 }
 for(const proxyLine of arr('proxy_networks')){
  const [cidr,mapped]=proxyLine.split(',').map(x=>x.trim());
  if(!cidr)continue;
  lines.push('', '[[proxy_network]]', `cidr = ${tomlString(cidr)}`);
  if(mapped)lines.push(`mapped_cidr = ${tomlString(mapped)}`);
 }
 lines.push('', '[network_identity]', `network_name = ${tomlString(get('network_name')||instance?.network_name||'')}`);
 if(get('network_secret'))lines.push(`network_secret = ${tomlString(get('network_secret'))}`);
 lines.push('', '[flags]');
 lines.push(`default_protocol = ${tomlString(get('default_protocol')||'udp')}`);
 if(get('ipv6_listener'))lines.push(`ipv6_listener = ${tomlString(get('ipv6_listener'))}`);
 if(get('dev_name'))lines.push(`dev_name = ${tomlString(get('dev_name'))}`);
 const mtu=Number(get('mtu')||1380); if(Number.isInteger(mtu)&&mtu>=576&&mtu<=9000)lines.push(`mtu = ${mtu}`);
 for(const key of ['enable_encryption','disable_ipv6','latency_first','enable_exit_node','no_tun','use_smoltcp','enable_manual_routes','disable_p2p','p2p_only','lazy_p2p','need_p2p','disable_tcp_hole_punching','disable_udp_hole_punching','disable_sym_hole_punching','disable_upnp','enable_udp_fec','enable_udp_fec_kcp','enable_udp_fec_quic','relay_all_peer_rpc','enable_kcp_proxy','disable_kcp_input','enable_quic_proxy','disable_quic_input','proxy_forward_by_system','bind_device','multi_thread'])lines.push(`${key} = ${key==='enable_manual_routes' ? (yes(key)||routes.length>0) : yes(key)}`);
 if(get('multi_thread_count')){const count=Number(get('multi_thread_count'));if(Number.isInteger(count)&&count>=1&&count<=256)lines.push(`multi_thread_count = ${count}`);}
 if(get('socket_mark')){const mark=Number(get('socket_mark'));if(Number.isInteger(mark)&&mark>=0&&mark<=4294967295)lines.push(`socket_mark = ${mark}`);}
 if(get('socks5_server_port')){const port=Number(get('socks5_server_port'));if(Number.isInteger(port)&&port>=1&&port<=65535)lines.push(`socks5 = ${port}`);}
 if(get('relay_network_whitelist'))lines.push(`relay_network_whitelist = ${tomlString(get('relay_network_whitelist'))}`);
 if(get('vpn_wireguard_listen')){
  const cidr=get('vpn_client_cidr');
  if(!cidr)throw new Error('请填写 VPN Portal 客户端网段，如 10.10.0.0/24');
  lines.push('', '[vpn_portal_config]',`client_cidr = ${tomlString(cidr)}`, `wireguard_listen = ${tomlString(get('vpn_wireguard_listen'))}`);
  if(get('vpn_private_key'))lines.push(`wireguard_private_key = ${tomlString(get('vpn_private_key'))}`);
  const clients=arr('vpn_clients').map(x=>{const [name,virtual_ip]=x.split('=').map(v=>v.trim());return name&&virtual_ip?`{ name = ${tomlString(name)}, virtual_ip = ${tomlString(virtual_ip)}, groups = [] }`:''}).filter(Boolean);
  if(clients.length)lines.push(`clients = [${clients.join(', ')}]`);
 }
 return lines.join('\n')+'\n';
}
// Repeated controls keep a single canonical value for TOML serialization.
const repeatTitles={listeners:'监听地址',peers:'Peer 对端',mapped_listeners:'映射监听',proxy_networks:'子网代理',routes:'静态路由',exit_nodes:'出口节点',stun_servers:'STUN 服务器',tcp_stun_servers:'TCP STUN 服务器',vpn_clients:'VPN 客户端',allowed_cidrs:'允许的网段'};
function parseEndpoint(value){
 const m=/^(udp|tcp|ws|wss|quic|wg):\/\/(\[[^\]]+\]|[^:\s/]+):(\d+)(?:\s*\|\s*(.+))?$/.exec(value);
 return m?m.slice(1):value?['raw',value,'','']:['udp','','',''];
}
function endpoint(s,host,port,key){
 if(s==='raw'){if(!host.trim())throw Error('请填写自定义地址');return host.trim()+(key?' | '+key:'')}
 if(!host||/\s|\/|[?#@|]/.test(host)||!/^\d{1,5}$/.test(port)||+port<1||+port>65535)throw Error('请填写有效的 IP 或域名，以及 1–65535 之间的端口');
 if(/^[\d.]+$/.test(host)&&!ipv4Parts(host))throw Error('IPv4 地址格式有误');
 if(host.includes(':')){
   if(!host.startsWith('['))host='['+host+']';
   try{new URL('http://'+host)}catch{throw Error('IPv6 地址格式有误')}
 }
 return s+'://'+host+':'+Number(port)+(key?' | '+key:'');
}
function rowMarkup(name,value='',expert=false){
 const input=(v,p,cls='')=>'<input class="'+cls+'" aria-label="'+p+'" placeholder="'+p+'" value="'+esc(v)+'">';
 const kinds=['udp','tcp','ws','wss','quic','wg','raw'];
 let html;
 if(['peers','listeners','mapped_listeners'].includes(name)){
   const [s,h,p,key]=parseEndpoint(value);
   html='<select aria-label="协议">'+kinds.map(k=>'<option value="'+k+'" '+(k===s?'selected':'')+'>'+(k==='raw'?'自定义':k.toUpperCase())+'</option>').join('')+'</select>'+
    input(h||(!value&&name==='listeners'?'0.0.0.0':''),s==='raw'?'完整 URI':'IP 或域名','addr')+
    '<input class="port" aria-label="端口" type="number" min="1" max="65535" placeholder="端口" value="'+esc(p)+'" '+(s==='raw'?'hidden':'')+'>'+
    (name==='peers'&&(expert||key)?input(key,'公钥（可选）','peer-key'):'');
 }else if(['vpn_clients','proxy_networks'].includes(name)){
   const [a,b]=value.split(name==='vpn_clients'?'=':',');
   html=input(a,name==='vpn_clients'?'名称':'原始网段')+input(b,name==='vpn_clients'?'地址 / CIDR':'映射网段（可选）');
 }else html=input(value,name.includes('stun')?'服务器:端口':name==='exit_nodes'?'IP 地址':'IPv4 网段 / CIDR');
 return '<div class="entry">'+html+btn('remove-entry','移除','','danger small')+'</div>';
}
function makeRows(scope){
 for(const source of $$('textarea[name]',scope)){
   const name=source.name;
   if(!repeatTitles[name])continue;
   let group=source.parentElement;
   if(!group.classList.contains('repeat')){
     const wrap=document.createElement('div');
     wrap.className='repeat field span2';
     if(group.id)wrap.id=group.id;
     wrap.hidden=group.hidden;
     group.replaceWith(wrap);
     wrap.innerHTML='<div class="row"><b>'+repeatTitles[name]+'</b>'+btn('add-entry','添加','','soft small','plus')+'</div><div class="entries"></div>';
     source.hidden=true;wrap.append(source);group=wrap;
   }
   $('.entries',group).innerHTML=textLines(source.value).map(v=>rowMarkup(name,v,!!group.closest('#configBuilder'))).join('');
 }
}
function syncRows(scope){
 if(!scope?.querySelectorAll)return;
 for(const group of $$('.repeat',scope)){
   const source=$('textarea',group);
   source.value=$$('.entry',group).map(row=>{
     const values=$$('select,input',row).map(el=>el.value.trim());
     if($('select',row))return endpoint(...values);
     const [a,b]=values;
     if(!a||source.name==='vpn_clients'&&!b)throw Error('请填完整或移除空白行');
     return a+(b?(source.name==='vpn_clients'?'=':',')+b:'');
   }).join('\n');
 }
}
function ipv4Parts(ip){
 const parts=ip.split('.');
 return parts.length===4&&parts.every(s=>/^(0|[1-9]\d{0,2})$/.test(s)&&+s<=255)?parts.map(Number):null;
}
function ipRange(cidr){
 const [base,len]=cidr.split('/');
 const number=ip=>ipv4Parts(ip)?.reduce((x,v)=>x*256+v,0);
 const low=number(base),high=low+2**(32-Number(len))-1;
 return {low,high,len,number,valid:ip=>number(ip)>low&&number(ip)<high,
   stringify:x=>[24,16,8,0].map(b=>(x>>>b)&255).join('.')};
}
function bindFields(n){
 const opts=state.machines.filter(m=>!state.instances.some(i=>i.network_id===n.id&&i.machine_id===m.id)).map(m=>[m.id,m.name]);
 if(!opts.length)throw Error('没有可绑定的节点，已解绑实例请直接恢复绑定');
 const pick=select('machine_id','选择节点',opts);
 if(!n.cidr)return pick+field('instance_name','实例名称',n.network_name,'required maxlength="128"');
 const pool=ipRange(n.cidr),used=new Set(state.instances.filter(i=>i.network_id===n.id).map(i=>(i.reserved_ip||i.virtual_ipv4||'').split('/')[0]));
 for(const ip of state.control?.reserved||[])used.add(ip.split('/')[0]);
 let ip=pool.low+1;
 while(ip<pool.high&&used.has(pool.stringify(ip)))ip++;
 if(ip>=pool.high)throw Error('该网段已无可用 IP');
 return pick+select('allocation','IP 分配方式',[['auto','自动分配'],['manual','手动指定']])+
 field('virtual_ipv4','虚拟 IP · '+n.cidr,pool.stringify(ip),'required readonly inputmode="decimal"')+
 '<p class="hint">可用范围 '+pool.stringify(pool.low+1)+' – '+pool.stringify(pool.high-1)+'。自动模式以提交时的空闲地址为准。</p>';
}
function sharingFields(n){
 const list=state.networks.filter(x=>x.cidr&&x.id!==n?.id);
 return '<details '+(n?.share_with?.length?'open':'')+'><summary>网段共享与互通</summary><p>选择目标后，在两个网络绑定同一台 Linux 网关，再确认应用互通方案。</p>'+
 (list.map(x=>'<label class="check-item"><input type="checkbox" name="share_with" value="'+esc(x.id)+'" '+(n?.share_with?.includes(x.id)?'checked':'')+'>'+esc(x.name)+' · '+esc(x.cidr)+'</label>').join('')||'<small>创建其他网段后可设置共享</small>')+'</details>';
}
function topologyPage(){
 const selected=state.path.slice(2).filter(id=>network(id));
 const shown=state.topology.filter(n=>!selected.length||selected.includes(n.id));
 const filter='<div class="actions">'+link('networks/topology','全部网段',selected.length?'btn secondary small':'btn small')+
 state.networks.map(n=>{
   const on=selected.includes(n.id),ids=on?selected.filter(x=>x!==n.id):selected.concat(n.id);
   return link(['networks','topology',...ids].join('/'),(on?'✓ ':'')+n.name+' · '+(n.cidr||'旧网络'),on?'btn small':'btn secondary small');
 }).join('')+'</div>';
 const links=state.networkLinks.filter(l=>[l.network_a_id,l.network_b_id].every(id=>shown.some(n=>n.id===id)));
 return crumb(['networks',label('networks')],['networks/topology',label('topology')])+head(label('topology'),'可多选网段。实线为直连，虚线为中继。')+
 '<section class="panel">'+filter+links.map(l=>'<div class="row item">'+esc(l.network_a_name)+' ↔ '+esc(l.network_b_name)+' · '+esc(l.gateway_machine_name)+badge(l.status)+'</div>').join('')+'</section>'+
 (shown.map(t=>'<section class="panel">'+panelHead(t.name,t.cidr||t.network_name,link('networks/'+t.id,'查看网络'))+
 (t.instances.length?topologySvg(t)+t.instances.map(i=>'<div class="item"><b>'+esc(i.instance_name)+'</b> · '+esc(i.virtual_ipv4)+'<p>'+i.peers.map(p=>esc(p.hostname||p.peer_id)+' · '+esc(p.mode)).join('　')+'</p></div>').join(''):empty('等待绑定节点'))+'</section>').join('')||empty('请先添加主网络'));
}
function sourceText(r){
 if(r.hops)return '已通过 X-Forwarded-For 识别来源，核对了 '+r.hops+' 层可信代理。';
 if(r.trusted_peer)return '直连地址属于可信代理，但未收到 X-Forwarded-For。若为直连，请清空可信代理。';
 return r.has_forwarded?'直连地址不在可信代理列表，已忽略转发头。':'当前为直接连接。';
}
async function previewSource(form,add){
 const v={allow_ips:form.elements.allow_ips.value,trusted_proxies:form.elements.trusted_proxies.value},out=$('#sourceResult');
 const revision=form.revision;
 out.textContent='正在检测…';
 let r;
 try{r=await send('system/security/preview',v)}
 catch(e){if(form.revision===revision)out.textContent=e.message;return}
 if(form.revision!==revision||!form.isConnected)return;
 if(add){
   if((r.trusted_peer&&!r.hops)||(!r.trusted_peer&&r.has_forwarded)){
     out.textContent=sourceText(r)+' 请先核实代理配置。';return;
   }
   const box=form.elements.allow_ips;
   if(!box.value.split(/[\s,，]+/).includes(r.client_ip)){
     box.value=[box.value.trim(),r.client_ip].filter(Boolean).join('\n');
     dirty=true;
   }
   return previewSource(form,false);
 }
 out.textContent='待保存规则 · 来源 '+r.client_ip+' · '+(r.allowed?'可保存，当前请求会放行。':'无法保存。'+r.reason+'。')+sourceText(r);
}
let turnstileLoading;
function turnstileAPI(){
 if(window.turnstile?.render)return Promise.resolve(window.turnstile);
 if(turnstileLoading)return turnstileLoading;
 turnstileLoading=new Promise((resolve,reject)=>{
   const script=document.createElement('script');
   const fail=()=>{
     clearTimeout(timer);script.remove();turnstileLoading=null;
     reject(Error('无法加载 Cloudflare 验证，请检查网络后重试'));
   };
   const timer=setTimeout(fail,15000);
   script.src='https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
   script.async=true;
   script.onerror=fail;
   script.onload=()=>{
     if(!window.turnstile?.ready)return fail();
     window.turnstile.ready(()=>{clearTimeout(timer);resolve(window.turnstile)});
   };
   document.head.append(script);
 });
 return turnstileLoading;
}
function removeWidget(box){
 if(!box)return;
 box.challengeRun=null;
 if(box.widgetId!=null){
   try{window.turnstile?.remove(box.widgetId)}catch{}
   box.widgetId=null;
 }
}
async function mountWidget(box,key,action,update){
 removeWidget(box);
 const run=box.challengeRun={};
 const active=()=>box.isConnected&&box.challengeRun===run;
 update('','正在加载 Cloudflare 验证…');
 try{
   const api=await turnstileAPI();
   if(!active())return;
   update('','请完成下方验证');
   const expired=()=>{if(active())update('','验证已过期，请重新验证')};
   box.widgetId=api.render(box,{
     sitekey:key,action,theme:dark()?'dark':'light',language:'zh-cn',
     size:box.clientWidth<310?'compact':'flexible','response-field':false,
     'refresh-expired':'manual',retry:'never',
     callback:token=>{if(active())update(token,'已通过浏览器验证')},
     'expired-callback':expired,'timeout-callback':expired,
     'error-callback':()=>{if(active())update('','Cloudflare 验证失败，请检查域名和网络后重试');return true}
   });
 }catch(error){
   if(active())update('','Cloudflare 加载失败，请检查网络、Site Key 和登录域名后重试');
 }
}
function setupChallenge(siteKey){
 return new Promise(resolve=>{
   showModal('验证 Cloudflare 配置',`<p>完成验证后将核对密钥和域名，通过后保存。取消或验证失败会保留原设置。</p>
     <p role="status" id="cfSetupMessage"></p><div id="cfSetupWidget"></div>
     <div class="form-actions"><button class="btn secondary" type="button" data-action="close">取消</button>
     <button class="btn" id="cfRetry" type="button">重新验证</button></div>`);
   const d=$('dialog[open]'),box=$('#cfSetupWidget',d);
   let result='';
   d.onclose=()=>{removeWidget(box);d.remove();resolve(result)};
   const start=()=>mountWidget(box,siteKey,'panel_setup',(token,msg)=>{
     $('#cfSetupMessage',d).textContent=msg;
     if(token&&d.open){result=token;d.close()}
   });
   $('#cfRetry',d).onclick=start;
   start();
 });
}
function captchaOptions(c){
 const cloud=c.captcha_provider==='turnstile',off=c.captcha_mode==='off';
 const configured=state.security.turnstile_configured;
 const providers=[['local','本地图形验证码'],['turnstile','Cloudflare Turnstile']];
 return `<section class="panel">${panelHead('登录验证','适用于所有新登录。关闭验证码不会关闭临时封禁和来源限制。')}
 <div class="form-grid">
 ${select('captcha_mode','验证策略',[['auto','按失败次数触发（默认）'],['always','强制验证 · 每次登录'],['off','关闭验证码']],c.captcha_mode)}
 <div id="providerBlock" ${off?'hidden':''}>${select('captcha_provider','验证方式',providers,c.captcha_provider)}</div>
 <div id="thresholdBlock" ${c.captcha_mode!=='auto'?'hidden':''}>${field('captcha_after','失败几次后要求验证',c.captcha_after,'type="number" min="1" max="49" step="1" required')}</div>
 </div>
 <p class="hint" id="captchaPolicyInfo">${esc(captchaHint(c.captcha_mode,c.captcha_provider))}</p>
 <div id="cloudOptions" ${cloud&&!off?'':'hidden'}>
 <p>Cloudflare Turnstile · ${configured?'已配置':'未配置'}</p>
 ${owner()?`<div class="form-grid">
 ${field('turnstile_site_key','站点密钥（Site Key）',c.turnstile_site_key,'autocomplete="off" spellcheck="false" maxlength="256"')}
 ${field('turnstile_secret','私密密钥（Secret Key）','','type="password" maxlength="256" autocomplete="new-password" placeholder="'+(configured?'留空保留已保存的密钥':'仅用于服务端验证')+'"')}
 ${field('turnstile_hostname','登录域名',c.turnstile_hostname||location.hostname||'','autocomplete="off" spellcheck="false" maxlength="253" placeholder="panel.example.com"')}
 </div>`:`<p>${configured?'使用 Owner 配置的登录域名 '+esc(c.turnstile_hostname):'请先由 Owner 完成站点密钥配置。'}</p>`}
 <p class="hint">请通过授权域名访问本页。启用或修改验证配置时，先完成一次验证，再由服务器核对密钥和域名。服务不可用时会暂停需要验证的登录。</p>
 </div>
 ${owner()&&configured?`<label class="check-item" id="clearCloud" ${cloud&&!off?'hidden':''}><input type="checkbox" name="clear_turnstile">清除已保存的 Turnstile 密钥和域名</label>`:''}
 </section>`;
}
function captchaHint(mode,provider){
 if(mode==='off')return '当前只校验账号和密码，错误仍会计入封禁次数。';
 return (mode==='always'?'首次登录也必须完成验证。':'达到设定次数后，下次登录需要验证。')+
   (provider==='local'?'五位数字，2 分钟有效，提交后失效。':'验证通过后请及时登录，令牌仅可使用一次。');
}
function updateCaptchaOptions(form){
 const mode=form.elements.captcha_mode.value,provider=form.elements.captcha_provider.value;
 const active=mode!=='off'&&provider==='turnstile';
 $('#providerBlock',form).hidden=mode==='off';
 $('#thresholdBlock',form).hidden=mode!=='auto';
 form.elements.captcha_after.disabled=mode!=='auto';
 $('#captchaPolicyInfo',form).textContent=captchaHint(mode,provider);
 $('#cloudOptions',form).hidden=!active;
 const clear=$('#clearCloud',form);
 if(clear){clear.hidden=active;if(active)form.elements.clear_turnstile.checked=false}
}
async function saveSecurity(f,v){
 const c=state.security.settings,cloud=v.captcha_provider==='turnstile'&&v.captcha_mode!=='off';
 v.captcha_after=v.captcha_mode==='auto'?Number(v.captcha_after):c.captcha_after;
 if(owner()){
    for(const k of ['ban_after','window_minutes','ban_minutes','ttl'])v[k]=Number(v[k]);
    if((v.allow_ips.trim()!==c.allow_ips.split(',').join('\n')||v.trusted_proxies.trim()!==c.trusted_proxies.split(',').join('\n'))&&
       !confirm('来源限制将立即对所有管理会话生效。确认当前出口 IP 和代理设置正确？'))return false;
    if(!cloud){
      for(const k of ['turnstile_site_key','turnstile_secret','turnstile_hostname'])delete v[k];
      if(v.clear_turnstile){
        if(!confirm('确认清除已保存的 Turnstile 密钥和域名？'))return false;
        v.clear_turnstile=true;
      }
    }else{
      v.turnstile_site_key=v.turnstile_site_key.trim();
      v.turnstile_hostname=v.turnstile_hostname.trim().toLowerCase();
      v.turnstile_secret=v.turnstile_secret.trim();
      if(!v.turnstile_site_key||(!v.turnstile_secret&&!state.security.turnstile_configured)||!v.turnstile_hostname)
        throw Error('请填写 Site Key、Secret Key 和登录域名');
    }
 }
 if(v.captcha_mode==='auto'&&v.captcha_after>=(v.ban_after??c.ban_after))throw Error('封禁次数必须大于验证码触发次数');
 if(v.captcha_mode==='off'&&c.captcha_mode!=='off'&&!confirm('确认关闭所有用户的登录验证码？临时封禁和来源限制仍然生效。'))return false;
 if(cloud){
   const siteKey=v.turnstile_site_key||c.turnstile_site_key,host=v.turnstile_hostname||c.turnstile_hostname;
   if(!owner()&&!state.security.turnstile_configured)throw Error('请先联系 Owner 配置 Cloudflare Turnstile');
   if(c.captcha_provider!=='turnstile'||v.captcha_mode!==c.captcha_mode||v.turnstile_secret||siteKey!==c.turnstile_site_key||host!==c.turnstile_hostname){
     if(host!==location.hostname.toLowerCase())throw Error('请使用所填写的登录域名打开面板并验证');
     if(owner())f.elements.turnstile_secret.value='';
     v.turnstile_token=await setupChallenge(siteKey);
     if(!v.turnstile_token||!f.isConnected)return false;
   }
 }
 await send('system/security',v,'PUT');
 return true;
}

function securityPage(){
 const {settings:c,client_ip,peer_ip,blocked}=state.security;
 const limit=(k,t,min,max)=>field(k,t,c[k],`type="number" min="${min}" max="${max}" step="1" required`);
 const ips=(k,t,hint)=>`<label class="field">${t}<textarea name="${k}" rows="3" maxlength="4096" spellcheck="false" placeholder="${hint}">${esc(c[k].split(',').join('\n'))}</textarea></label>`;
 const start='<form id="securityForm">'+captchaOptions(c);
 if(!owner())return start+'<section class="panel"><p>当前累计失败 '+c.ban_after+' 次后封禁。封禁、密钥和管理来源限制由 Owner 管理。</p>'+formEnd('保存登录验证设置')+'</section></form>';
 return start+`<section class="panel">${panelHead('登录会话','有效期只影响新登录。强制登出会立即撤销本团队全部面板会话，包括当前账号，节点配对不受影响。')}
 <div class="form-grid">${field('ttl','单次登录有效期（小时）',state.security.ttl||12,'type="number" required min="1" max="720" step="1"')}
 <div class="actions">${btn('revoke-all','强制登出所有用户','','danger')}</div></div></section>`+'<section class="panel">'+
 panelHead('登录失败保护','按来源 IP 累计，登录成功后清零。共用出口 IP 的用户共用次数。')+
 '<div class="form-grid">'+limit('ban_after','累计失败几次立即封禁',2,50)+
 limit('window_minutes','统计最近多少分钟',1,1440)+limit('ban_minutes','封禁时长（分钟）',1,10080)+'</div>'+
 '<p>密码或验证码错误计为一次失败。验证服务故障不计入失败。封禁只限制新登录。</p></section>'+
 '<section class="panel">'+panelHead('管理入口来源限制',c.allow_ips?'管理 IP 白名单已启用':'白名单为空，当前未限制管理来源')+
 `<div class="source-pair"><div>白名单核对的客户端 IP<strong>${esc(client_ip)}</strong></div><div>直接连接面板的地址<strong>${esc(peer_ip)}</strong></div></div>
 <p>${sourceText(state.security)}</p>
 <div class="form-grid"><div>${ips('trusted_proxies','可信反向代理','留空则忽略转发头')}<p>仅填你控制的代理地址。直连时留空。入口代理须覆盖 X-Forwarded-For，后续代理追加上一跳地址。</p></div>
 <div>${ips('allow_ips','管理 IP 白名单','留空则不限制管理来源')}<p>填写允许访问的客户端或 VPN 出口。留空允许所有来源，加入第一个地址后即开启限制。</p></div></div>
 <p>每行一个 IPv4、IPv6 或 CIDR 网段。白名单保护管理页面和管理 API，节点通信、安装脚本与健康检查不受影响。</p>
 <div class="actions">${btn('add-client','加入当前客户端 IP')}${btn('preview-source','检测待保存规则')}</div>
 <p id="sourceResult" role="status">检测仅模拟本次请求，不会保存设置。</p>`+
 formEnd('保存登录安全设置')+'</section></form>'+
 '<section class="panel">'+panelHead('临时封禁','最多显示 100 条，按解封时间排序。',btn('refresh','刷新'))+
 table(['来源 IP','自动解封时间','操作'],blocked.map(r=>[esc(r.ip),date(r.blocked_until*1000),btn('unblock','解封',r.ip,'secondary small')]),'当前没有封禁的 IP')+'</section>';
}
function accessPage(){
 const a=state.access;
 return '<section class="panel">'+panelHead('访问与域名',a.directory+' · 原生运行 · '+(a.autostart?'开机自启已启用':'开机自启未启用'),badge(a.https?'HTTPS 运行中':a.caddy?'Caddy 可用':'未安装 Caddy'))+
 '<form id="accessForm" class="form-grid">'+select('mode','访问方式',[['manual','自行反代'],['auto','域名与自动 HTTPS']],a.domain?'auto':'manual')+
 field('port','本地监听端口',a.port,'type="number" min="1024" max="65535" required')+
 field('url','外部面板地址（安装和上报）',a.url,'type="url" placeholder="https://panel.example.com"')+
 field('domain','面板域名',a.domain,'placeholder="panel.example.com"')+
 field('old_domain','迁移期间保留的旧域名（可选，仅 Agent）',a.old_domain||'','placeholder="old.example.com"')+
 field('ttl','新登录有效期（小时）',a.ttl,'type="number" min="1" max="720" required')+
 field('backup_hour','每天备份时间（服务器本地整点）',a.backup_hour,'type="number" min="0" max="23" required')+
 '<p class="hint span2">上游地址 127.0.0.1。自动 HTTPS 需 Caddy 2、域名解析及公网 80/443。迁移时请保留旧域名转发。使用自动 HTTPS 时可在上方填入旧域名。保存后向节点下发升级，核对新上报地址后再移除旧入口。</p>'+formEnd('保存并应用')+'</form></section>';
}
function accessMode(){
 const f=$('#accessForm');
 if(!f)return;
 const auto=f.elements.mode.value==='auto';
 for(const key of ['domain','old_domain','url']){
   const el=f.elements[key];
   el.disabled=el.closest('label').hidden=auto!==(key!=='url');
   el.required=auto&&key==='domain';
 }
}

function renderConfig(){
 const selected=state.instances.find(i=>i.id===state.selectedInstance);
 const net=state.networks.find(n=>n.id===selected?.network_id);
 return `<input type="hidden" id="configInstance" value="${selected.id}"><section class="panel">
 <div class="panel-head"><div class="actions">
 <button class="btn" data-action="simple-mode">简单模式</button>
 <button class="btn secondary" data-action="pro-mode">专家模式</button>
 </div><div id="deployState" role="status">正在读取配置…</div></div>
 <fieldset id="simpleFields" class="form-grid" disabled><h3 class="span2">实例与地址</h3>
 ${field('instance_name','实例名称',selected.instance_name,'required maxlength="128"')}
 ${field('ipv4','虚拟 IPv4 / CIDR',selected.virtual_ipv4,'placeholder="留空自动分配，例如 10.110.110.2"')}
 ${field('network_name','网络名称',net?.network_name,'required')}
 ${field('network_secret','网络密钥','','type="password" autocomplete="new-password" placeholder="同一网络使用相同密钥"')}
 <h3 class="span2">连接与监听</h3><label class="field">监听地址 · 每行一个<textarea rows="3" name="listeners" placeholder="udp://0.0.0.0:24399"></textarea></label>
 <label class="field">连接对端 Peer · 每行一个<textarea rows="3" name="peers" placeholder="udp://server.example.com:24399"></textarea></label>
 <label class="check-item span2"><input type="checkbox" name="disable_p2p" checked> 禁用 P2P 直连</label>
 </fieldset>
 <div id="proFields" hidden><p class="hint">完整配置可直接在下方修改。包含高级字段时会保留专家模式。</p><details class="config-builder"><summary><b>模块化配置模板</b><span class="muted">　网络身份、Peer、监听器、子网代理、P2P、VPN Portal</span></summary><form id="configBuilder" class="form-grid" style="margin-top:16px"><div class="field"><label>EasyTier 网络名称</label><input name="network_name" value="${esc(net?.network_name||'')}" required></div><div class="field"><label>网络密钥（可选）</label><input name="network_secret" type="password" autocomplete="new-password" placeholder="留空表示不在此处设置"></div><div class="field"><label>节点主机名</label><input name="hostname" value="${esc(selected.instance_name)}" placeholder="例如：office-gateway"></div><div class="field"><label>虚拟 IPv4 / CIDR</label><input name="ipv4" value="${esc(selected.virtual_ipv4)}" placeholder="例如：10.144.144.10/24"></div><details class="span2"><summary>接口与传输</summary><div class="form-grid"><div class="field"><label>虚拟 IPv6 / CIDR</label><input name="ipv6" placeholder="例如：fd00:2021::10/64"></div><div class="field"><label>IPv6 监听器</label><input name="ipv6_listener" placeholder="tcp://[::]:11010"></div><div class="field"><label>MTU</label><input name="mtu" type="number" min="576" max="9000" value="1380"></div><div class="field"><label>默认协议</label><select name="default_protocol"><option value="udp">UDP</option><option value="tcp">TCP</option></select></div><div class="field"><label>TUN 设备名称</label><input name="dev_name" placeholder="例如：et-office-a"></div></div></details><details class="span2"><summary>连接与监听</summary><div class="form-grid"><div class="field span2"><label>初始 Peer（每行一个 URI；可用 URI | Peer 公钥）</label><textarea name="peers" rows="3" placeholder="tcp://peer.example.com:11010\nudp://1.2.3.4:11010"></textarea></div><div class="field span2"><label>监听地址（每行一个 URI）</label><textarea name="listeners" rows="2" placeholder="tcp://0.0.0.0:11010\nudp://0.0.0.0:11010"></textarea></div></div></details><details class="span2"><summary>子网与路由</summary><div class="form-grid"><div class="field span2"><label>LAN 子网代理（每行 CIDR 或 CIDR,mapped_CIDR）</label><textarea name="proxy_networks" rows="2" placeholder="192.168.10.0/24\n192.168.20.0/24,10.20.0.0/24"></textarea></div><div class="field"><label>静态路由（每行一个 IPv4 CIDR）</label><textarea name="routes" rows="2" placeholder="10.30.0.0/16"></textarea></div><div class="field"><label>出口节点（每行一个 IP）</label><textarea name="exit_nodes" rows="2" placeholder="10.144.144.1"></textarea></div></div></details><details class="span2"><summary>穿透与代理</summary><div class="form-grid"><div class="field"><label>STUN 服务器（每行一个地址）</label><textarea name="stun_servers" rows="2" placeholder="stun.example.com:3478"></textarea></div><div class="field"><label>TCP STUN 服务器</label><textarea name="tcp_stun_servers" rows="2"></textarea></div><div class="field"><label>SOCKS5 代理 URL</label><input name="socks5_proxy" placeholder="socks5://127.0.0.1:1080"></div><div class="field"><label>映射监听地址</label><textarea name="mapped_listeners" rows="2" placeholder="tcp://203.0.113.10:11010"></textarea></div><div class="field"><label>Relay 网络白名单</label><input name="relay_network_whitelist" placeholder="* 或 network-a network-b"></div><div class="field"><label>SOCKS5 服务端端口</label><input name="socks5_server_port" type="number" min="1" max="65535" placeholder="1080"></div><div class="field"><label>多线程数量</label><input name="multi_thread_count" type="number" min="1" max="256" placeholder="留空使用默认值"></div><div class="field"><label>Socket Mark（Linux）</label><input name="socket_mark" type="number" min="0" max="4294967295" placeholder="可选"></div></div></details><details class="span2"><summary>VPN Portal</summary><div class="form-grid"><div class="field"><label>VPN Portal WireGuard 监听</label><input name="vpn_wireguard_listen" placeholder="0.0.0.0:11011"></div><label class="field">客户端网段（启用 VPN Portal 时必填）<input name="vpn_client_cidr" placeholder="10.11.0.1/24"></label><div class="field"><label>VPN Portal 私钥（可选）</label><input name="vpn_private_key" type="password"></div><div class="field span2"><label>VPN Portal 客户端（每行 name=IPv4/CIDR）</label><textarea name="vpn_clients" rows="2" placeholder="alice=10.11.0.2/24"></textarea></div></div></details><details class="span2"><summary>高级开关</summary><div class="form-grid"><div class="field span2"><label>高级开关</label><div class="check-grid">${[['dhcp','DHCP 自动分配',!selected.virtual_ipv4],['enable_manual_routes','启用手动路由',false],['enable_encryption','启用加密',true],['disable_ipv6','禁用 IPv6',false],['latency_first','延迟优先',false],['enable_exit_node','启用出口节点',false],['no_tun','不创建 TUN',false],['use_smoltcp','使用 smoltcp',false],['bind_device','绑定出站网卡',true],['multi_thread','多线程运行时',true],['disable_p2p','禁用普通 P2P',false],['p2p_only','仅 P2P，不允许 Relay',false],['lazy_p2p','按需建立 P2P',false],['need_p2p','要求其他节点主动连接',false],['disable_tcp_hole_punching','禁用 TCP 打洞',false],['disable_udp_hole_punching','禁用 UDP 打洞',false],['disable_sym_hole_punching','禁用对称 NAT 打洞',false],['disable_upnp','禁用 UPnP',false],['enable_udp_fec','启用 UDP FEC',false],['enable_udp_fec_kcp','KCP 使用 UDP FEC',false],['enable_udp_fec_quic','QUIC 使用 UDP FEC',false],['relay_all_peer_rpc','转发所有 Peer RPC',false],['enable_kcp_proxy','启用 KCP 代理',false],['disable_kcp_input','禁用 KCP 输入',false],['enable_quic_proxy','启用 QUIC 代理',false],['disable_quic_input','禁用 QUIC 输入',false],['proxy_forward_by_system','使用系统内核转发子网代理',false]].map(([n,l,d])=>`<label class="check-item"><input type="checkbox" name="${n}" ${d?'checked':''}> ${l}</label>`).join('')}</div></div></div></details><div class="form-actions span2"><button class="btn" type="submit">生成配置并预览</button></div></form><p class="hint">向导使用默认值，不回填已有 TOML。生成操作会替换下方 TOML 编辑器内容。DNS、ACL、Secure Mode、端口转发、托管凭据等更高级配置请在专家模式中编辑。最终配置仍由目标主机上的 easytier-core --check-config 校验。</p></details><details><summary>P2P 快捷设置</summary><div class="form-grid"><div class="field"><label>P2P 模式</label><select id="p2pMode"><option value="auto">自动 P2P / Relay</option><option value="disabled">禁用普通 P2P</option><option value="only">仅 P2P（不允许 Relay）</option></select></div><div class="field"><label>TCP 打洞</label><select id="tcpPunch"><option value="false">允许</option><option value="true">禁止</option></select></div><div class="field"><label>UDP 打洞</label><select id="udpPunch"><option value="false">允许</option><option value="true">禁止</option></select></div><div class="field" style="align-content:end"><button class="btn secondary" data-action="apply-p2p" type="button">应用到 TOML</button></div></div></details><div class="field"><label>EasyTier TOML 编辑器</label>${btn('op-show-toml','展开完整配置（含密钥）','','secondary small')}<textarea hidden id="configText"  class="code-editor" spellcheck="false" placeholder="# TOML 专家模式：可直接编辑 EasyTier 完整配置"></textarea></div></div>
 <p class="hint">保存后自动下发。重启共享 Core 时，本机其他网络会短暂重连。</p>
 <div class="modal-actions">
 <button class="btn secondary" data-action="force-config" disabled>强制下发并启动</button>
 <button class="btn" data-action="save-config" disabled>预览并下发</button>
 </div></section>`;
}
function topologySvg(network){
 const items=network.instances||[];if(!items.length)return '';
 const cols=Math.min(4,Math.max(1,items.length));const rows=Math.ceil(items.length/cols);const width=Math.max(460,cols*190+40),height=Math.max(150,rows*105+55);
 const pos=new Map();items.forEach((item,i)=>{const col=i%cols,row=Math.floor(i/cols);pos.set(item.id,{x:105+col*190,y:45+row*105});});
 const peerToInstance=new Map(items.filter(i=>i.node_peer_id).map(i=>[String(i.node_peer_id),i]));const edges=new Map();
 items.forEach(item=>(item.peers||[]).forEach(peer=>{const other=peerToInstance.get(String(peer.peer_id));if(!other||other.id===item.id)return;const key=[item.id,other.id].sort().join(':');if(!edges.has(key))edges.set(key,{a:item,b:other,mode:peer.mode});}));
 const lines=[...edges.values()].map(edge=>{const a=pos.get(edge.a.id),b=pos.get(edge.b.id);const color=edge.mode==='p2p'?'#65cda8':'#e7ac63';const dash=edge.mode==='p2p'?'':' stroke-dasharray="7 5"';return `<line x1="${a.x}" y1="${a.y+22}" x2="${b.x}" y2="${b.y+22}" stroke="${color}" stroke-width="2.5"${dash}><title>${edge.mode==='p2p'?'P2P':'Relay'}: ${esc(edge.a.instance_name)} ↔ ${esc(edge.b.instance_name)}</title></line>`}).join('');
 const nodes=items.map(item=>{const p=pos.get(item.id);const online=item.observed_state==='running';return `<g><rect x="${p.x-73}" y="${p.y}" width="146" height="46" rx="9" fill="var(--soft)" stroke="${online?'#3d9c7d':'#435565'}" stroke-width="1.4"/><circle cx="${p.x-57}" cy="${p.y+16}" r="4" fill="${online?'#42c49a':'#e6a65a'}"/><text x="${p.x-45}" y="${p.y+19}" fill="var(--ink)" font-size="11" font-weight="600">${esc(item.instance_name).slice(0,18)}</text><text x="${p.x-60}" y="${p.y+34}" fill="var(--muted)" font-size="9">${esc(item.machine_name).slice(0,20)}</text></g>`}).join('');
 return `<div class="topology-graph"><svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(network.name)} network topology">${lines}${nodes}</svg></div>`;
}
function syncP2PControls(text){
  const read=(key)=>{const m=String(text||'').match(new RegExp('^\\s*'+key+'\\s*=\\s*(true|false)','m'));return m?m[1]:'false'};
  const disabled=read('disable_p2p')==='true', only=read('p2p_only')==='true';
  if($('#p2pMode'))$('#p2pMode').value=disabled?'disabled':(only?'only':'auto');
  if($('#tcpPunch'))$('#tcpPunch').value=read('disable_tcp_hole_punching');
  if($('#udpPunch'))$('#udpPunch').value=read('disable_udp_hole_punching');
}
function showConfigMode(simple){
 $('#simpleFields').hidden=!simple;
 $('#proFields').hidden=simple;
 for(const mode of ['simple','pro']){
   const el=$('[data-action="'+mode+'-mode"]');
   const active=(mode==='simple')===simple;
   el.classList.toggle('secondary',!active);
   el.setAttribute('aria-pressed',String(active));
 }
}
function fillSimple(data){
 const box=$('#simpleFields'),fields=box.elements;
 fields.instance_name.value=data.instance_name||state.instances.find(i=>i.id===state.selectedInstance).instance_name;
 fields.ipv4.value=data.ipv4||'';
 fields.network_name.value=data.network_identity.network_name;
 fields.network_secret.value=data.network_identity.network_secret??'';
 fields.listeners.value=(data.listeners||[]).join('\n');
 fields.peers.value=(data.peer||[]).map(p=>p.uri).join('\n');
 fields.disable_p2p.checked=!!data.flags?.disable_p2p;
 box.device=data.flags?.dev_name;
 if(box.querySelectorAll)makeRows(box);
 box.changed=false;
 box.explicitEmpty=data.listeners?.length===0;
}
function simpleText(){
 const box=$('#simpleFields'), f=box.elements;
 if(!box.changed && $('#configText').value)return $('#configText').value;
 syncRows(box);
 const name=f.instance_name.value.trim(),net=f.network_name.value;
 let ip=f.ipv4.value.trim();
 const selected=state.instances.find(x=>x.id===state.selectedInstance);
 const cidr=network(selected?.network_id)?.cidr;
 if(cidr){
   const pool=ipRange(cidr);
   if(!ip.includes('/'))ip+='/'+pool.len;
   if(!pool.valid(ip.split('/')[0])||ip.split('/')[1]!==pool.len)throw Error('请填写 '+cidr+' 内的主机地址');
 }
 if(!name||!net.trim())throw Error('请填写实例名称和网络名称');
 const addresses=field=>field.value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean).map(uri=>{
   if(!/^[a-z][a-z0-9+.-]*:\/\/\S+$/i.test(uri))throw Error('地址需要包含协议，例如 udp://0.0.0.0:24399');
   return uri;
 });
 const listeners=addresses(f.listeners), peers=addresses(f.peers);
 const lines=['instance_name = '+tomlString(name),ip?'ipv4 = '+tomlString(ip):'dhcp = true'];
 if(listeners.length||box.explicitEmpty)lines.push('listeners = '+JSON.stringify(listeners));
 lines.push('','[network_identity]','network_name = '+tomlString(net),'network_secret = '+tomlString(f.network_secret.value));
 for(const uri of peers)lines.push('','[[peer]]','uri = '+tomlString(uri));
 lines.push('','[flags]','disable_p2p = '+f.disable_p2p.checked,'');
 if(box.device)lines.push('dev_name = '+tomlString(box.device),'');
 return lines.join('\n');
}
function deploymentStatus(editor,config){
 if(!editor.isConnected)return;
 const {version,deployment:d}=config, el=$('#deployState');
 if(version!==Number(editor.dataset.version)){el.textContent='已有更新版本，请刷新';return}
 el.innerHTML=version?'v'+version+'　'+(d?badge(d.status):'暂无下发记录'):'待配置';
 if(d?.error)el.append(document.createTextNode(' '+d.error));
 if(['pending','running'].includes(d?.status))setTimeout(async()=>{
   if(!editor.isConnected)return;
   try{deploymentStatus(editor,await api('/api/instances/'+editor.dataset.instance+'/config'))}
   catch{if(editor.isConnected)el.textContent='状态读取失败，请刷新'}
 },4000);
}
async function loadConfig(){
 const editor=$('#configText'),id=$('#configInstance').value;
 editor.disabled=true;
 let config={version:0,toml:''};
 try{config=await api('/api/instances/'+id+'/config')}
 catch(e){
   if(e.status!==404){if(editor.isConnected)$('#deployState').textContent=e.message;return}
 }
 if(!editor.isConnected)return;
 editor.value=config.toml;
 editor.dataset.instance=id;
 editor.dataset.version=config.version;
 editor.disabled=!canEdit();
 $('#simpleFields').disabled=!canEdit();
 if(config.simple){
   fillSimple(config.simple);
   const name=state.instances.find(i=>i.id===id)?.instance_name;
   if(name&&name!==config.simple.instance_name)$('#simpleFields').elements.instance_name.value=name;
 }
 const simple=$('#simpleFields'),builder=$('#configBuilder');
 if(!config.simple)makeRows(simple);
 const inst=state.instances.find(i=>i.id===id),net=network(inst.network_id);
 if(net?.cidr){
   simple.elements.ipv4.placeholder='网段 '+net.cidr;
   for(const f of [builder,simple]){
     for(const key of ['network_name','network_secret'])f.elements[key].readOnly=true;
     f.elements.network_name.value=net.network_name;
     f.elements.network_secret.value=config.identity_secret||'';
     f.elements.ipv4.value=inst.reserved_ip||inst.virtual_ipv4;
   }
   builder.elements.dev_name.value='et'+id.slice(0,8);
   builder.elements.dhcp.checked=false;
   builder.elements.dhcp.disabled=true;
 }
 if(config.simple){
   for(const key of ['listeners','peers','network_secret','network_name'])builder.elements[key].value=simple.elements[key].value;
   builder.elements.disable_p2p.checked=simple.elements.disable_p2p.checked;
 }
 makeRows(builder);
 showConfigMode(!config.version||!!config.simple);
 syncP2PControls(editor.value);
 $('[data-action="save-config"]').disabled=!canEdit();
 $('[data-action="force-config"]').disabled=!canEdit()||!config.version;
 deploymentStatus(editor,config);
}
async function editConfig(a){
 const editor=$('#configText'),target=editor.dataset.instance,box=$('#simpleFields');
 if(!target)throw Error('请等待配置加载完成');
 if(a==='pro-mode'){
   if(!box.hidden){
     if(box.changed||!editor.value)editor.value=simpleText();
     const builder=$('#configBuilder');
     if(builder&&!builder.dataset.modified){
       for(const key of ['listeners','peers','network_secret','network_name','ipv4'])builder.elements[key].value=box.elements[key].value;
       builder.elements.disable_p2p.checked=box.elements.disable_p2p.checked;
       builder.elements.dhcp.checked=!box.elements.ipv4.value;
       makeRows(builder);
     }
     syncP2PControls(editor.value);showConfigMode(false)
   }
   return;
 }
 if(a==='simple-mode'){
   if(!box.hidden)return;
   const toml=editor.value;
   const {simple}=await send('instances/'+target+'/config',{toml});
   if(!editor.isConnected||editor.value!==toml)return;
   if(!simple)throw Error('配置含高级字段或缺少网络名称，请在专家模式编辑，原内容已保留');
   fillSimple(simple);showConfigMode(true);return;
 }
 const force=a==='force-config',base_version=Number(editor.dataset.version);
 if(force&&dirty)throw Error('请先保存修改，强制下发使用主控已保存的配置');
 if(force&&!confirm('重新下发已保存的 v'+base_version+' 并启动共享 Core？手动停机将解除，同一节点的网络会短暂重连。'))return;
 const toml=force?null:(box.hidden?editor.value:simpleText());
 if(!force)return previewChange('edit',toml,target,base_version);
 if(editor.busy)return;
 editor.busy=true;
 const revision=editor.revision;
 try{
   const r=await send('instances/'+target+'/deploy',{base_version});
   if(!editor.isConnected)return;
   editor.dataset.version=r.config_version;
   if(revision===editor.revision){dirty=false;await reload()}
   toast(r.deployment_status==='unchanged'?'配置未变化，无需重启':'v'+r.config_version+' 已排队，等待节点确认');
 }finally{editor.busy=false}
}
function setTomlFlag(text,key,value){
  const lines=String(text||'').split(/\r?\n/);
  let section=-1, end=lines.length;
  for(let i=0;i<lines.length;i++){if(/^\s*\[flags\]\s*(#.*)?$/.test(lines[i])){section=i;break}}
  if(section<0){if(lines.length&&lines[lines.length-1].trim())lines.push('');lines.push('[flags]');section=lines.length-1;end=lines.length}
  else{for(let i=section+1;i<lines.length;i++){if(/^\s*\[\[?[^\]]+\]\]?\s*(#.*)?$/.test(lines[i])){end=i;break}}}
  const re=new RegExp('^\\s*'+key+'\\s*=');
  for(let i=section+1;i<end;i++){if(re.test(lines[i])){lines[i]=`${key} = ${value}`;return lines.join('\n')}}
  lines.splice(end,0,`${key} = ${value}`);return lines.join('\n');
}

const defaults = {
  brand:'easytier-panel',welcome:'欢迎回来',home:'概览',nodes:'节点管理',networks:'主网络',traffic:'流量统计',
  settings:'系统设置',communication:'节点通信设置',access:'访问与域名',security:'登录安全',users:'团队成员',packages:'安装包与更新',storage:'存储与清理',labels:'界面名称',account:'个人账户',
  bind:'绑定节点',config:'节点配置',lans:'内网网段',links:'网络互通',quota:'流量配额',activity:'命令记录',
  topology:'网络拓扑',overview:'网络概况',online:'在线节点',incoming:'累计接收',outgoing:'累计发送',
  total:'累计流量',install:'安装节点',createNetwork:'新建网络',createNode:'添加节点',details:'基本信息',
  events:'流量排行',monitor:'流量趋势'
};
const icons={
 mappings:'M3 7h17l-4-4m4 4-4 4M21 17H4l4 4m-4-4 4-4',
 quality:'M2 12h5l3-7 4 14 3-7h5',
 home:'M3 3h7v9H3zM14 3h7v5h-7zM3 16h7v5H3zM14 12h7v9h-7z',
 nodes:'M3 4h18v6H3zM3 14h18v6H3zM7 7h1m-1 10h1',
 networks:'M9 3h6v5H9zM2 16h7v5H2zM15 16h7v5h-7zM12 8v4m-7 4v-4h14v4',
 traffic:'M3 3v18h18M7 16l4-6 4 3 6-9',
 settings:'M2 6h8m4 0h8M2 18h3m4 0h13M2 12h13m4 0h3M10 4h4v4h-4zM15 10h4v4h-4zM5 16h4v4H5z',
 moon:'M20 15A9 9 0 0 1 9 3a9 9 0 1 0 11 12Z',
 sun:'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0',
 refresh:'M20 10a8 8 0 1 0-1 7M20 4v6h-6',plus:'M5 12h14M12 5v14',arrow:'m9 5 7 7-7 7',
 logout:'M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5',close:'M6 6l12 12M6 18 18 6',
 incoming:'M12 3v17m-7-7 7 7 7-7',outgoing:'M12 21V4m-7 7 7-7 7 7',
 search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
 users:'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21a8 7 0 0 1 16 0',
 packages:'M3 15v5h18v-5M12 3v12m-5-5 5 5 5-5',
 labels:'M4 8V4h16v4M12 4v16m-4 0h8',storage:'M3 6c0-5 18-5 18 0s-18 5-18 0V18c0 5 18 5 18 0V6M3 12c0 5 18 5 18 0',
 edit:'M4 16 17 3l4 4-13 13-5 1zM14 6l4 4',check:'M4 12l5 5L20 6'
};
const icon=k=>`<svg aria-hidden="true" class="icon" viewBox="0 0 24 24"><path d="${icons[k]||icons.settings}"/></svg>`;
const label=k=>k==='mappings'?'端口映射':k==='quality'?'连接质量':state.labels?.[k]||defaults[k]||k;
const L=k=>esc(label(k));
const canEdit=()=>state.me?.role!=='viewer';
const admin=()=>['owner','admin'].includes(state.me?.role);
const owner=()=>state.me?.role==='owner';
const machine=id=>state.machines.find(m=>m.id===id);
const network=id=>state.networks.find(n=>n.id===id);
const usage=(id,nid='')=>state.usage.find(g=>g.machine_id===id&&g.network_id===nid)||{};
const totalRows=()=>state.usage.filter(g=>!g.network_id);
const date=s=>s?new Date(s).toLocaleString('zh-CN',{hour12:false}):'—';
const field=(key,title,value='',props='')=>`<label class="field">${esc(title)}<input name="${key}" value="${esc(value)}" ${props}></label>`;
const select=(key,title,opts,val='')=>`<label class="field">${esc(title)}<select name="${key}" required>${opts.map(([v,t])=>`<option value="${esc(v)}" ${val===v?'selected':''}>${esc(t)}</option>`).join('')}</select></label>`;
const btn=(action,title,id='',kind='secondary',glyph='')=>`<button type="button" class="btn ${kind}" data-action="${action}" data-id="${esc(id)}">${glyph?icon(glyph):''}${esc(title)}</button>`;
const link=(to,title,style='text')=>`<a href="#${to}" class="${style}">${esc(title)}</a>`;
const head=(title,desc='',action='')=>`<div class="head"><div><h1>${esc(title)}</h1>${desc?`<p>${esc(desc)}</p>`:''}</div><div class="actions">${action}</div></div>`;
const empty=(txt,action='')=>`<div class="empty">${icon('networks')}<p>${esc(txt)}</p>${action}</div>`;
const table=(headers,rows,none='暂无记录')=>rows.length?`<div class="table-wrap"><table><thead><tr>${headers.map(t=>`<th>${esc(t)}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(c=>`<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:empty(none);
const tabs=(base,list,active)=>`<div class="tabs">${list.map(([key,t])=>link(base+(key?'/'+key:''),t,key===active?'active':'')).join('')}</div>`;
const crumb=(...items)=>link(items.at(-2)?.[0]||'home','← 返回','text back')+`<div class="crumb">${items.map(([url,t])=>link(url,t)).join(icon('arrow'))}</div>`;
const formEnd=(title='保存')=>`<div class="form-actions span2"><button class="btn">${esc(title)}</button></div>`;
const defaultLogo='/static/logo.svg';
const logoURL=()=>state.logoVersion?'/logo.png?v='+encodeURIComponent(state.logoVersion):defaultLogo;
function setLogo(version){
 state.logoVersion=version||'';
 const link=$('#siteIcon');
 if(link)link.href=logoURL();
}
async function chooseLogo(input){
 const form=input.form,file=input.files[0],preview=$('#logoPreview');
 if(!file)return;
 const task=Symbol();
 form.logoTask=task;
 form.loading=true;
 try{
   if(!['image/png','image/jpeg','image/webp'].includes(file.type)||file.size>5*1024*1024)
     throw Error('请选择不超过 5 MiB 的 PNG、JPEG 或 WebP 图片');
   const image=await createImageBitmap(file).catch(()=>{throw Error('无法读取图片，请检查文件内容')});
   try{
     if(form.logoTask!==task||!form.isConnected)return;
     const canvas=document.createElement('canvas');
     canvas.width=canvas.height=256;
     const ctx=canvas.getContext('2d'),scale=256/Math.max(image.width,image.height);
     const w=image.width*scale,h=image.height*scale;
     ctx.imageSmoothingQuality='high';
     ctx.drawImage(image,(256-w)/2,(256-h)/2,w,h);
     const bytes=ctx.getImageData(0,0,256,256).data;
     let raw='';
     for(let i=0;i<bytes.length;i+=8192)raw+=String.fromCharCode(...bytes.subarray(i,i+8192));
     form.logoPixels=btoa(raw);
     preview.src=canvas.toDataURL('image/png');
     $('#logoStatus').textContent='已预览，保存后生效';
   }finally{image.close()}
 }catch(err){
   if(form.logoTask===task){input.value='';toast(err.message,true)}
 }finally{if(form.logoTask===task)form.loading=false}
}
const logo=()=>`<a class="brand" href="#home"><img src="${logoURL()}" width="33" height="33" alt=""><b>${L('brand')}</b></a>`;
function tool(a,k,tip){return `<button type="button" class="tool" data-action="${a}" title="${tip}" aria-label="${tip}">${icon(k)}</button>`}
const dark=()=>document.documentElement.dataset.theme==='dark';
const themeButton=()=>tool('theme',dark()?'sun':'moon',dark()?'切换浅色主题':'切换深色主题');
document.documentElement.dataset.theme=localStorage.getItem('et_theme')||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light');
function authView(){
  document.title=label('brand');
  $('#app').innerHTML=`<div class="auth-shell"><section class="auth-card">
  <div class="row">${logo()}${themeButton()}</div>
  <h1>${state.setup?'初始化团队':L('welcome')}</h1>
  <form id="authForm">${state.setup?field('team_name','团队名称','我的团队','required')+field('display_name','显示名称','管理员','required'):''}
  ${field('username','用户名或邮箱','','type="text" autocomplete="username" required')}
  ${field('password',state.setup?'密码（至少 12 位）':'密码','',`type="password" autocomplete="${state.setup?'new-password':'current-password'}" minlength="${state.setup?12:1}" required`)}
  <div id="challenge" hidden></div><p id="authMessage" role="alert"></p>
  <button type="submit" class="btn">${state.setup?'创建管理员':'登录'}</button></form></section></div>`;
  if(!state.setup&&$('#authForm'))loadChallenge($('#authForm'));
}
function showChallenge(f,data){
 const box=$('#challenge',f),message=$('#authMessage',f),submit=$('button[type=submit]',f);
 clearTimeout(f.timer);
 f.blocked=false;
 removeWidget($('#cfLoginWidget',f));
 f.cloudToken='';
 const c=data.captcha;
 f.cloud=c?.provider==='turnstile';
 f.waitCloud=!!f.cloud;
 box.hidden=!c;
 if(f.cloud){
   box.innerHTML='<div id="cfLoginWidget"></div><div class="row"><small role="status" id="cfMessage"></small>'+btn('captcha','重新验证','','secondary small')+'</div>';
   message.textContent=data.error||'';
   mountWidget($('#cfLoginWidget',box),c.site_key,c.action,(token,msg)=>{
     f.cloudToken=token;f.waitCloud=!token;
     $('#cfMessage',box).textContent=msg;
     submit.disabled=!!(f.waitCloud||f.blocked||f.loading||f.dataset.sending);
   });
   return;
 }
 box.innerHTML=c?`<div class="row"><img alt="五位数字验证码" width="168" height="52" src="${esc(c.image)}">${btn('captcha','换一张','','secondary small')}</div>
   <input type="hidden" name="captcha_id" value="${esc(c.id)}">
   ${field('captcha','图形验证码（2 分钟有效）','','inputmode="numeric" pattern="[0-9]{5}" maxlength="5" autocomplete="off" required')}`:'';
 message.textContent=data.error||'';
 if(data.retry_after){
   f.blocked=true;
   submit.disabled=true;
   const until=Date.now()+1000*data.retry_after;
   const tick=()=>{
     if(!f.isConnected)return;
     const left=Math.max(0,Math.ceil((until-Date.now())/1000));
     if(!left){f.blocked=false;loadChallenge(f);return}
     message.textContent='此 IP 已临时封禁，'+Math.floor(left/60)+' 分 '+left%60+' 秒后可重试。';
     f.timer=setTimeout(tick,1000);
   };
   tick();
 }
}
async function loadChallenge(f,refresh=false){
 if(f.dataset.sending||f.loading)return;
 f.loading=true;
 const submit=$('button[type=submit]',f);
 submit.disabled=true;
 try{showChallenge(f,await api('/api/auth/challenge'+(refresh?'?refresh=1':'')))}
 catch(error){
   showChallenge(f,error.data||{error:error.message});
   if(!f.blocked&&!error.data?.captcha){
     f.waitCloud=true;
     const box=$('#challenge',f);
     box.hidden=false;
     box.innerHTML=btn('captcha','重新获取登录验证','','secondary small');
   }
 }
 finally{f.loading=false;submit.disabled=!!(f.blocked||f.waitCloud)}
}
function showModal(title,body){
  closeModal();
  const d=document.createElement('dialog');
  d.innerHTML=`<div class="row"><h2>${esc(title)}</h2>${tool('close','close','关闭')}</div>${body}`;
  document.body.append(d);
  d.onclose=()=>d.remove();
  d.showModal();
  $('input:not([type=hidden]),select',d)?.focus();
}
function closeModal(){$('dialog[open]')?.close()}
function metric(k,v,glyph,sub=''){
  return `<div class="metric"><div class="row"><span>${L(k)}</span><i class="${glyph}">${icon(glyph)}</i></div><strong>${esc(v)}</strong>${sub?`<small>${esc(sub)}</small>`:''}</div>`;
}
function gauge(g){
  if(!g.limit_bytes)return '<span class="muted">不限量</span>';
  const pct=g.used/g.limit_bytes*100;
  return `<div class="gauge ${g.exceeded?'hot':''}"><div class="row"><span>${g.cycle==='monthly'?'月':'累计'} · ${fmt(g.limit_bytes)}</span><b>${pct.toFixed(1)}%</b></div><progress value="${Math.min(pct,100)}" max="100"></progress>${g.exceeded?`<small>超额 · ${g.action==='pause'?'暂停策略':'面板提醒'}</small>`:''}</div>`;
}
function plot(samples,rate=false){
  const rx=rate?'rx_rate_bps':'rx',tx=rate?'tx_rate_bps':'tx';
  if(!samples.some(s=>s[rx]!=null)) return empty('等待节点首次上报流量');
  const max=Math.max(1,...samples.map(s=>Math.max(s[rx],s[tx])));
  const fmtY=n=>rate?fmt(n).replace('B','b')+'/s':fmt(n);
  const stamp=s=>new Date(rate?s.sampled_at:s.hour.length===13?s.hour+':00:00Z':s.hour).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false});
  const w=650,step=w/samples.length;
  const series=rate?[rx,tx].map((k,i)=>`<polyline fill="none" stroke="${i?'var(--green)':'var(--blue)'}" stroke-width="2" points="${samples.map((s,j)=>`${78+(j+.5)*step},${188-s[k]*166/max}`).join(' ')}"/>`).join(''):
  samples.map((s,j)=>[rx,tx].map((k,i)=>`<rect x="${78+(j+.15+i*.37)*step}" width="${step*.31}" rx="3" height="${s[k]*166/max}" y="${188-s[k]*166/max}" fill="${i?'var(--green)':'var(--blue)'}"><title>${stamp(s)} · ${fmtY(s[k])}</title></rect>`).join('')).join('');
  return `<svg class="chart" viewBox="0 0 745 222">${[0,.25,.5,.75,1].map(f=>`<path d="M78 ${188-f*166}h650" stroke="var(--line)" stroke-dasharray="4 4"/><text x="0" y="${192-f*166}">${fmtY(f*max)}</text>`).join('')}${series}${samples.map((s,j)=>j%Math.ceil(samples.length/6)?'':`<text x="${78+j*step}" y="214">${stamp(s)}</text>`).join('')}</svg><div class="legend"><b>接收</b><b>发送</b></div>`;
}
function versionText(raw){
 const text=String(raw??'').trim().replace(/^easytier-(?:core|cli|agent)\s+/i,'');
 if(!text||/^(unknown|none|null|n\/a|[-—])$/i.test(text))return '';
 return text.replace(/^v?(?=\d)/i,'v');
}
const panelVersion=()=> '主控版本 '+(versionText(state.panelVersion)||'未知');
function nodeVersions(m){
 if(m.agent_status==='unpaired')return {agent:'',core:'',cli:'',missing:'未配对'};
 const paired=m.agent_status==='paired';
 return {agent:versionText(m.agent_version),core:paired?'':versionText(m.core_version),
         cli:paired?'':versionText(m.cli_version),missing:paired?'等待心跳':'未上报'};
}
function nodeVersionLine(m,v){
 if(m.agent_status==='unpaired')return '<small>节点版本待配对</small>';
 const note=m.agent_status==='offline'?'<span>上次上报</span>':'';
 const core=v.core.replace(/-[a-f0-9]{7,40}$/i,'');
 return '<small class="node-versions">'+note+
   '<span>Agent <b>'+esc(v.agent||v.missing)+'</b></span>'+
   '<span title="'+esc(v.core||v.missing)+'">Core <b>'+esc(core||v.missing)+'</b></span></small>';
}
function dashboard(){
  const rows=totalRows(),online=state.machines.filter(m=>m.agent_status==='online').length;
  const sum=k=>rows.reduce((v,g)=>v+g[k],0);
  const alerts=state.usage.filter(g=>g.exceeded);
  const order=[...rows].sort((a,b)=>b.monthly-a.monthly).slice(0,5);
  const create=canEdit()?btn('node',label('createNode'),'','','plus'):'';
  return head(label('home'),[state.me.team_name,panelVersion()].filter(Boolean).join(' · '),create)+
    (alerts.length?`<div class="notice">${link('traffic',`${alerts.length} 项流量配额已达上限，查看详情 →`)}</div>`:'')+
    `<div class="metrics">${metric('online',online+' / '+rows.length,'nodes')+metric('networks',state.networks.length,'networks')+metric('incoming',fmt(sum('rx')),'incoming')+metric('outgoing',fmt(sum('tx')),'outgoing')}</div>`+
    (rows.length?healthHome():'')+
    (!rows.length?`<section class="panel">${panelHead('开始使用','安装节点后，进入主网络绑定节点并下发配置。')}<div class="steps">${[['nodes','登记并安装节点'],['networks','创建主网络'],['networks','绑定节点与配置']].map(([key,t],i)=>`<a href="#${key}"><i>0${i+1}</i>${t}${icon('arrow')}</a>`).join('')}</div></section>`:'')+
    `<div class="split"><section class="panel">${panelHead(label('monitor'),'最近 24 小时 · 每小时收发量')+plot(state.trend)}</section>
    <section class="panel">${panelHead(label('events'),'本月收发合计',link('traffic','全部'))}
    ${order.map((g,i)=>`<a class="rank" href="#nodes/${g.machine_id}"><span>${i+1}</span><b>${esc(machine(g.machine_id)?.name)}</b><strong>${fmt(g.monthly)}</strong></a>`).join('')||empty('暂无节点')}</section></div>
    <section class="panel">${panelHead(label('overview'),'',link('networks','查看全部'))}
    ${table(['网络','网络标识','绑定节点','运行实例','直连率',label('total')],state.networks.slice(0,6).map(n=>{
      const items=state.instances.filter(i=>i.bound&&i.network_id===n.id);
      return [link('networks/'+n.id,n.name),esc(n.network_name),new Set(items.map(i=>i.machine_id)).size,items.filter(i=>i.observed_state==='running'&&machine(i.machine_id)?.agent_status==='online').length,netRate(n.id),fmt(state.usage.filter(g=>g.network_id===n.id).reduce((s,g)=>s+g.total,0))];
    }),'尚未创建网络')}</section>`;
}
function sortKey(page){return 'etcc_sort_'+state.me.id+'_'+page}
function sortedRows(page){
 const rows=page==='nodes'?state.machines:state.networks;
 let pref;
 try{pref=JSON.parse(localStorage.getItem(sortKey(page)))}catch{}
 const ids=Array.isArray(pref?.order)?pref.order:[];
 const pos=new Map(ids.map((id,i)=>[id,i]));
 return [...rows].sort((a,b)=>(pos.get(a.id)??ids.length)-(pos.get(b.id)??ids.length));
}
function moveItem(page,id,to,visible){
 const all=sortedRows(page).map(r=>r.id);
 const shown=all.filter(k=>visible.includes(k));
 const i=shown.indexOf(id),j=shown.indexOf(to);
 if(i<0||j<0||i===j)return;
 shown.splice(i,1);shown.splice(j,0,id);
 let next=0;
 const order=all.map(k=>visible.includes(k)?shown[next++]:k);
 localStorage.setItem(sortKey(page),JSON.stringify({field:'manual',order}));
 return order;
}
function grip(name){
 return '<button type="button" class="drag-grip" title="拖动排序，也可用方向键调整" aria-label="拖动排序 '+esc(name)+'"><svg width="16" height="20" viewBox="0 0 16 20" aria-hidden="true"><path stroke="currentColor" stroke-width="3.4" stroke-linecap="round" d="M5 4h0m6 0h0M5 10h0m6 0h0M5 16h0m6 0h0"/></svg></button>'
}
let drag=null;
function rearrange(card,target){
 if(!target||card===target||card.parentNode!==target.parentNode)return;
 const items=$$('[data-itemid]',card.parentNode);
 try{
   const order=moveItem(state.path[0],card.dataset.itemid,target.dataset.itemid,items.filter(c=>!c.hidden).map(c=>c.dataset.itemid));
   if(!order)return;
   const index=new Map(items.map(c=>[c.dataset.itemid,c]));
   for(const id of order)card.parentNode.append(index.get(id));
   $('.drag-grip',card).focus({preventScroll:true});
 }catch{toast('无法保存顺序，请允许浏览器使用本地存储',true)}
}
document.addEventListener('pointerdown',e=>{
 const handle=e.target.closest('.drag-grip');
 if(!handle||drag||e.button!==0)return;
 e.preventDefault();
 const card=handle.closest('[data-itemid]');
 drag={card,pointer:e.pointerId};
 handle.setPointerCapture(e.pointerId);
 card.classList.add('dragging');
});
document.addEventListener('pointermove',e=>{
 if(!drag||drag.pointer!==e.pointerId)return;
 if(e.clientY>innerHeight-48||e.clientY<65)window.scrollBy(0,e.clientY<65?-16:16);
 const dest=document.elementFromPoint(e.clientX,e.clientY)?.closest('[data-itemid]');
 drag.target?.classList.remove('drop-here');
 drag.target=dest;
 if(dest&&drag.card!==dest)dest.classList.add('drop-here');
});
function finishDrag(e){
 if(!drag||drag.pointer!==e.pointerId)return;
 const {card,target}=drag;
 drag=null;
 card.classList.remove('dragging');target?.classList.remove('drop-here');
 if(e.type==='pointerup')rearrange(card,target);
}
for(const type of ['pointerup','pointercancel','lostpointercapture'])document.addEventListener(type,finishDrag);
document.addEventListener('keydown',e=>{
 const handle=e.target.closest('.drag-grip');
 if(!handle||!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key))return;
 e.preventDefault();
 const card=handle.closest('[data-itemid]'),cards=$$('[data-itemid]:not([hidden])',card.parentNode);
 rearrange(card,cards[cards.indexOf(card)+(['ArrowUp','ArrowLeft'].includes(e.key)?-1:1)]);
});
function filterCards(){
 const query=$('#find').value.toLowerCase().trim(),st=$('#statusFilter')?.value;
 for(const card of $$('[data-filter]')){
   const m=machine(card.dataset.itemid),id=m?.id;
   const match=st==='unjoined'?!state.instances.some(i=>i.bound&&i.machine_id===id):
     st==='old'?m&&outdated(m):st==='issue'?m&&(m.agent_status==='offline'||Object.values(health().nodes).some(i=>i.machine_id===id&&(i.deployment==='failed'||i.observed_state!=='running'))):
     !st||card.dataset.status===st;
   card.hidden=!card.dataset.filter.toLowerCase().includes(query)||!match;
 }
 $('.no-results').hidden=!!$('[data-filter]:not([hidden])');
}
function filterBar(hint,withStatus=false){
 return `<div class="filters"><div class="search">${icon('search')}<input type="search" placeholder="${hint}" id="find"></div>${withStatus?'<select id="statusFilter" aria-label="按状态筛选"><option value="">全部状态</option><option value="online">在线</option><option value="offline">离线</option><option value="unpaired">未配对</option><option value="paired">已配对</option><option value="unjoined">未加入网络</option><option value="old">可升级</option><option value="issue">运行异常</option></select>':''}<span class="muted">拖动卡片上的手柄调整顺序</span></div>`;
}
function nodeList(){
 return head(label('nodes'),`共 ${state.machines.length} 台节点`,canEdit()?btn('node',label('createNode'),'','','plus'):'')+
 filterBar('搜索节点、IP、网络、主机名、备注或版本',true)+
 `<div class="actions layout-switch">${btn('op-list','卡片','cards','secondary small')+btn('op-list','表格','table','secondary small')}
 ${localStorage.getItem(prefsKey('layout'))==='table'?select('tableOrdering','表格排序',[['manual','手动顺序'],['asc','虚拟 IP 升序'],['desc','虚拟 IP 降序'],['name','名称']],localStorage.getItem(prefsKey('table-order'))||'manual'):''}
 ${admin()?btn('op-upgrade-picker','批量升级','','soft small'):''}</div>`+
 (localStorage.getItem(prefsKey('layout'))==='table'&&state.machines.length?nodeTable():`<div class="cards">${sortedRows('nodes').map(m=>{
   const g=usage(m.id),v=nodeVersions(m);
   return `<section data-itemid="${esc(m.id)}" data-filter="${esc([m.name,m.hostname,m.notes,v.agent,v.core,v.cli,m.address,...state.instances.filter(i=>i.machine_id===m.id&&i.bound).flatMap(i=>[i.virtual_ipv4,network(i.network_id)?.name])].join(' '))}" data-status="${m.agent_status}" class="panel card">
   <div class="row card-id">${grip(m.name)}<a class="row" href="#nodes/${m.id}"><div class="identity"><i>${icon('nodes')}</i><div><h2>${esc(m.name)}</h2><small>${esc(m.hostname||m.notes||'等待接入')}</small></div></div>${badge(m.agent_status)}</a></div>
   <div class="node-meta"><small>${m.upgrading?"升级"+(m.upgrading==="pending"?"排队中":"处理中"):m.retiring?"卸载"+(m.retiring==="pending"?"排队中":"处理中"):m.transport==="ws"?"WebSocket":m.transport==="http"?"HTTP 轮询":"等待通信"}</small>${nodeVersionLine(m,v)}</div>
   <div class="row"><span>${L('total')}</span><strong>${fmt(g.total)}</strong></div>
   <div class="row"><span class="muted">已绑定 ${new Set(state.instances.filter(i=>i.bound&&i.machine_id===m.id).map(i=>i.network_id)).size} 个网络</span>${gauge(g)}</div>
   <footer>${canEdit()?btn('install-link','安装/更新',m.id,'soft'):''}${link('nodes/'+m.id,'查看详情','btn secondary')}${canEdit()?btn('node','编辑',m.id,'secondary'):''}</footer></section>`;
 }).join('')}</div><div class="no-results" ${state.machines.length?'hidden':''}>${empty(state.machines.length?'没有匹配的节点':'添加首台节点后即可生成安装命令')}</div>`);
}
function quotaButton(g){return admin()?btn('quota',label('quota'),g.machine_id+'/'+g.network_id,'soft small'):''}
function nodeDetail(m,tab){
 const base='nodes/'+m.id,g=usage(m.id),v=nodeVersions(m);
 const groups=state.usage.filter(u=>u.machine_id===m.id&&u.network_id);
 const menu=[['',label('traffic')],['connections','连接质量'],['details',label('details')],['activity',label('activity')]];
 if(canEdit())menu.push(['other','其他']);
 return crumb(['nodes',label('nodes')],[base,m.name])+head(m.name,m.notes,canEdit()?link('mappings/node/'+m.id,'端口映射','btn secondary')+btn('node','编辑',m.id,'secondary','edit')+btn('install-link',m.agent_status==='unpaired'?label('install'):'升级 / 重装',m.id,'','packages'):'')+
 tabs(base,menu,tab)+
 (tab==='connections'?deviceLinks(m):tab==='other'&&canEdit()?`<section class="panel node-other">
 ${panelHead('卸载节点','移除主机上的节点程序和数据，保留面板记录与统计。',btn('uninstall-link','卸载节点',m.id,'danger'))}
 ${admin()?panelHead('删除节点','删除面板记录、绑定和统计。可在确认时选择同时卸载。',btn('delete-node','删除节点',m.id,'danger')):''}
 </section>`:
 tab==='details'?`<section class="panel">${panelHead('运行状态',m.agent_status==='offline'?'节点离线，版本为上次心跳上报的结果。':'',badge(m.agent_status))}
 <dl>${[['通信方式',m.transport==='ws'?'WebSocket':m.transport==='http'?'HTTP 轮询':'—'],['Agent 上报地址',m.agent_url||'未上报'],['上报来源 IP',m.address],['主机名',m.hostname],['系统',m.os],['Agent 版本',v.agent||v.missing],['EasyTier Core 版本',v.core||v.missing],['EasyTier CLI 版本',v.cli||v.missing],['最后心跳',date(m.last_seen_at)]].map(([k,v])=>`<dt>${k}</dt><dd>${esc(v||'—')}</dd>`).join('')}</dl>
 ${canEdit()?`<div class="actions">${['启动','重启','停止'].map((t,j)=>btn('core',t+' Core',m.id+'/'+['start','restart','stop'][j],j===2?'danger':'secondary')).join('')}</div>`:''}</section>`:
 tab==='activity'?`<section class="panel">${table(['操作','状态','提交时间','结果'],state.commands.map(c=>[c.command_type==='upgrade_agent'?'升级 Agent':esc(c.command_type),badge(c.status),date(c.created_at),`<details><summary>${c.command_type==='upgrade_agent'?upgradeSummary(c.result_json):'详情'}</summary><pre>${esc(c.result_json)}</pre></details>`]))}</section>`:
 `<div class="metrics">${metric('total',fmt(g.total),'traffic')+metric('incoming',fmt(g.rx),'incoming')+metric('outgoing',fmt(g.tx),'outgoing')}<div class="metric">${panelHead(label('quota'),'',quotaButton(g))}${gauge(g)}</div></div>
 <section class="panel">${panelHead('分网络用量','本月按 UTC 自然月统计，单位为隧道接收与发送字节。')}
 ${usageTable(groups,true)}</section>`);
}
function usageTable(rows,byNet=false){
 return table([byNet?'网络':'节点 / 网络','接收','发送','总量','本月','配额',''],rows.map(g=>[
 (byNet?'':link('nodes/'+g.machine_id,machine(g.machine_id)?.name))+(g.network_id?`<div>${link('networks/'+g.network_id,network(g.network_id)?.name,'muted')}</div>`:''),
 fmt(g.rx),fmt(g.tx),`<b>${fmt(g.total)}</b>`,fmt(g.monthly),gauge(g),quotaButton(g)+(byNet?state.instances.filter(i=>i.bound&&i.machine_id===g.machine_id&&i.network_id===g.network_id)
   .map(i=>link('networks/'+i.network_id+'/instance/'+i.id,'配置 · '+i.instance_name,'btn soft small')).join(''):'')]),'暂无绑定记录');
}
function trafficPage(){
 const groups=state.usage.filter(g=>g.network_id);
 return head(label('traffic'),'EasyTier 隧道收发合计 · 按节点计量，中继流量可能在多台节点上计入。')+
 `<section class="panel">${panelHead('节点总量','每台节点汇总全部网络')+usageTable(totalRows())}</section>
 <section class="panel">${panelHead('分网络用量','同一节点在同一网络内的多个实例合并统计')+usageTable(groups)}</section>`;
}


function networksPage(){
 return head(label('networks'),`共 ${state.networks.length} 个网络`,link('networks/topology',label('topology'),'btn secondary')+(canEdit()?btn('net',label('createNetwork'),'','','plus'):''))+filterBar('搜索名称或网络标识')+
 `<div class="cards">${sortedRows('networks').map(n=>{
   const items=state.instances.filter(i=>i.bound&&i.network_id===n.id);
   return `<section class="panel card" data-itemid="${esc(n.id)}" data-filter="${esc(n.name+' '+n.network_name+' '+n.cidr)}">
    <div class="row card-id">${grip(n.name)}<a class="row" href="#networks/${n.id}"><div class="identity"><i>${icon('networks')}</i><div><h2>${esc(n.name)}</h2><small>${esc(n.network_name)} · ${esc(n.cidr||'待补录网段')}</small></div></div>${icon('arrow')}</a></div>
    <p>${esc(n.description||'暂无描述')}</p><footer><span>${new Set(items.map(i=>i.machine_id)).size} 台节点</span><span>${items.length} 个实例</span></footer></section>`;
 }).join('')}</div><div class="no-results" ${state.networks.length?'hidden':''}>${empty(state.networks.length?'没有匹配的网络':'创建网络后即可绑定节点')}</div>`;
}
function networkDetail(n,tab){
 const base='networks/'+n.id,items=state.instances.filter(i=>i.bound&&i.network_id===n.id);
 const detached=state.instances.filter(i=>!i.bound&&i.network_id===n.id);
 let body='';
 if(tab==='profile'&&admin())body=templateEditor(false);
 else if(tab==='acl'&&admin())body=aclEditor(n);
 else if(tab==='keys'&&canEdit())body=keysEditor(n);
 else if(tab==='batch'&&canEdit()&&n.cidr)body=batchEditor(n);
 else if(tab==='lans'){
   const rows=state.lanSegments.filter(l=>l.network_id===n.id);
   body=panelHead(label('lans'),'登记网关转发的实际网段，可复制对应 TOML 片段。',canEdit()&&items.length?btn('lan','添加网段',n.id,'','plus'):'')+
    table(['名称','网段','映射','网关实例','操作'],rows.map(l=>[esc(l.name),esc(l.cidr),esc(l.mapped_cidr||'—'),esc(l.instance_name),btn('lan-snippet','配置片段',l.id,'soft small')+(canEdit()?btn('delete-lan','删除',l.id,'danger small'):'')]),items.length?'暂未登记内网网段':'请先绑定节点');
 }else if(tab==='links'){
   const rows=state.networkLinks.filter(l=>[l.network_a_id,l.network_b_id].includes(n.id));
   body=panelHead(label('links'),'同一 Linux 节点须绑定两侧网段。默认共享虚拟网段，也会包含网关已登记的 LAN。保存后需点击应用。',canEdit()?btn('new-link','新建方案',n.id,'','plus'):'')+
   (n.share_with||[]).filter(id=>!rows.some(r=>[r.network_a_id,r.network_b_id].includes(id))).map(id=>
     '<div class="row item"><b>'+esc(network(id)?.name)+' · '+esc(network(id)?.cidr)+'</b>待设置共享网关'+(canEdit()?btn('new-link','设置网关',n.id+'/'+id):'')+'</div>').join('')+
   (rows.map(l=>{
     const live=l.status==='applied',busy=['applying','removing','error'].includes(l.status);
     return `<div class="item"><div class="row"><h3>${esc(l.name)}</h3>${badge(l.status)}</div>
      <p>${esc(l.network_a_name)} ↔ ${esc(l.network_b_name)} · ${esc(l.gateway_machine_name)} · ${({full:'双向互通',isolated:'隔离',allowlist:'白名单'})[l.policy]}</p>
      <small>${esc(l.instance_a_name)} / ${esc(l.instance_b_name)}　${esc(l.allowed_cidrs.join(', '))}</small>
      ${l.last_error?`<p class="hot">${esc(l.last_error)}</p>`:''}
      ${canEdit()&&!busy?`<div class="actions">${live?btn('remove-network-link','撤销方案',l.id):btn('apply-network-link','应用方案',l.id,'')+btn('delete-network-link','删除',l.id,'danger')}</div>`:''}</div>`;
   }).join('')||(n.share_with?.length?'':empty('暂无互通方案')));
 }else if(tab==='topology'){
   const topo=state.topology.find(x=>x.id===n.id);
   body=panelHead(label('topology'),'实线表示直连，虚线表示中继。图中只连线已纳管的节点。')+
    (topo?.instances.length?topologySvg(topo)+topo.instances.map(i=>`<div class="item"><b>${esc(i.instance_name)}</b><p>${(i.peers||[]).map(p=>esc(p.hostname||p.peer_id)+' · '+esc(p.mode)).join('　')||'暂无 Peer'}</p></div>`).join(''):empty('等待实例接入'));
 }else{
   body=panelHead('已绑定节点',n.description,canEdit()?'<div class="actions">'+link('mappings/network/'+n.id,'端口映射','btn secondary')+(n.cidr?link(base+'/batch','批量加入','btn secondary'):'')+btn('bind',label('bind'),n.id,'','plus')+'</div>':'')+netRate(n.id)+
   table(['节点 / 实例','虚拟地址','运行状态','配置版本','操作'],items.map(i=>[
    link(base+'/instance/'+i.id,machine(i.machine_id)?.name)+`<small>${esc(i.instance_name)}</small>`,esc(i.virtual_ipv4||'—'),
    badge(machine(i.machine_id)?.agent_status==='online'?i.observed_state:machine(i.machine_id)?.agent_status),
    (i.config_version?'v'+i.config_version:'待配置')+'<small>'+ (state.control?.overridden?.includes(i.id)?'已覆盖':'')+'</small>'+(health().nodes[i.id]?.deployment?badge(health().nodes[i.id].deployment):''),
    `<div class="actions">${link(base+'/instance/'+i.id,label('config'),'btn soft small')+link(base+'/instance/'+i.id+'/traffic','监控','btn secondary small')+(canEdit()?btn('unbind','解绑',i.id,'danger small'):'')}</div>` ]),'还没有绑定节点');
   if(detached.length)body+=`<details><summary>已解绑 · ${detached.length}</summary>${table(['节点','实例','Agent 状态','操作'],detached.map(i=>[esc(machine(i.machine_id)?.name),esc(i.instance_name),badge(i.observed_state),canEdit()?btn('rebind','恢复绑定',i.id):'']))}</details>`;
 }
 return crumb(['networks',label('networks')],[base,n.name])+head(n.name,n.network_name+" · "+(n.cidr||"待补录网段"),canEdit()?btn('net','编辑网络',n.id,'secondary','edit'):'')+
 tabs(base,[['','网络节点'],['topology','拓扑'],...(admin()&&n.cidr?[['profile','配置模板'],['acl','访问控制 ACL']]:[]),...(canEdit()?[['keys','密钥']]:[]),['lans',label('lans')],['links',label('links')]],tab)+`<section class="panel">${body}</section>`;
}
function instancePage(n,i,tab){
 const base='networks/'+n.id,path=base+'/instance/'+i.id;
 const g=usage(i.machine_id,n.id);
 return crumb(['networks',label('networks')],[base,n.name],[path,i.instance_name])+head(i.instance_name,`${machine(i.machine_id)?.name} · ${i.virtual_ipv4||'未分配 IP'} · 配置 v${i.config_version}`,quotaButton(g))+
 tabs(path,[['',label('config')],['traffic',label('traffic')],...(canEdit()?[['overrides','独立覆盖'],['portal','VPN Portal'],['history','历史版本']]:[])],tab)+
 (canEdit()&&['overrides','portal','history'].includes(tab)?'<section class="panel">'+(tab==='overrides'?templateEditor(true):tab==='portal'?portalEditor(n,i):historyEditor())+'</section>':tab==='traffic'?`<section class="panel">${panelHead('实例速率',`最近采集 ${date(i.last_telemetry_at)} · ${state.traffic.length} 个样本`,badge(i.telemetry_status))}
 ${i.telemetry_error?`<p class="hot">${esc(i.telemetry_error)}</p>`:''}${plot(state.traffic,true)}</section>
 <section class="panel">${panelHead('Peer 连接','当前连接的计数器可能在重连后归零。')}
 ${table(['Peer','虚拟 IP','路径 / 下一跳','隧道 / NAT','延迟','丢包率','接收','发送'],state.peers.map(p=>[esc(p.hostname||p.peer_id)+`<small>${esc(p.peer_id)}</small>`,esc(p.ipv4||'—'),esc(p.mode==='p2p'?'P2P':p.mode==='relay'?'中继 · '+(state.instances.find(x=>x.network_id===n.id&&x.node_peer_id===p.next_hop_peer_id&&p.next_hop_peer_id)?.instance_name||state.peers.find(x=>x.peer_id===p.next_hop_peer_id)?.hostname||p.next_hop_peer_id||'未知'):p.mode),esc([p.tunnel_type,p.nat_type].filter(Boolean).join(' / ')),p.latency_ms==null?'—':Number(p.latency_ms).toFixed(1)+' ms',lossText(p.loss_rate),fmt(p.rx_bytes),fmt(p.tx_bytes)]))}</section>`:canEdit()?renderConfig():empty('只读账号可查看监控，配置含密钥，仅向管理人员开放。',link(path+'/traffic','查看监控')));
}
const storageSections=[
 ['清理计划',{interval_minutes:'执行间隔（分钟）',database_mb:'数据库上限（MiB）',cleanup_percent:'提前清理阈值（%）'}],
 ['采样与连接质量',{traffic_days:'流量保留天数',traffic_rows:'流量最大条数',quality_hours:'直连率趋势保留时长（小时）',peer_days:'对端快照保留天数（0 不按天删除）'}],
 ['历史记录',{map_days:'映射访问日志与采样保留天数',map_rows:'映射日志与采样各自最大条数',audit_days:'审计保留天数',audit_rows:'审计最大条数',command_days:'已完成命令保留天数',command_rows:'已完成命令最大条数',revisions:'每个实例的配置版本数（含当前）'}],
 ['安装包与日志',{upload_mb:'上传包上限（MiB）',package_keep:'每种架构保留包数',managed_mb:'GitHub 缓存上限（MiB）',panel_log_mb:'面板单份日志轮换阈值（MiB）',log_mb:'节点 Core 日志清理阈值（MiB，0 关闭）',agent_log_mb:'节点 Agent 日志清理阈值（MiB，0 关闭）'}],
 ['备份',{backup_keep:'备份保留份数',backup_mb:'备份总量（MiB，0 不限）'}],
 ['网络诊断',{node_days:'节点直连率保留天数',node_rows:'节点趋势最大条数',path_days:'普通链路保留天数',path_rows:'普通链路最大条数',focus_days:'关键链路保留天数',focus_rows:'关键链路最大条数',relay_days:'中继负载保留天数',relay_rows:'中继负载最大条数',event_days:'连接事件保留天数',event_rows:'连接事件最大条数'}]
];
function storagePage(){
 const s=state.storage,c=s.settings,r=s.last||{},counts=s.row_counts||{};
 const bar=(t,used,max)=>`<div class="item"><div class="row"><b>${t}</b><span class="${max&&used>max?'hot':''}">${fmt(used)} / ${max?fmt(max):'不限'}</span></div>${max?`<progress value="${Math.min(used,max)}" max="${max}"></progress>`:''}</div>`;
 const names=[['流量采样','traffic_samples','traffic'],['直连率采样','link_history','quality'],['对端快照','peer_snapshots','peers'],['历史及当前配置','configs','configs'],['已完成命令','commands','command'],['审计记录','audit_events','audit'],['映射日志和采样','mapping','mapping'],...['nodes','links','focus','relay','events'].map((key,i)=>[['节点趋势','普通链路','关键链路','中继负载','连接事件'][i],'diag_'+key,'diag_'+key])];
 const last=r.time?date(r.time)+(r.trigger==='manual'?' · 手动':r.trigger==='auto'?' · 自动':''):'尚未执行';
 const pct=s.database_limit_bytes?100*s.used_bytes/s.database_limit_bytes:0;
 return `<div class="split"><section class="panel">${panelHead('空间使用',`磁盘可用 ${fmt(s.database_volume_free_bytes)} · 内置包 ${fmt(s.bundle_bytes)}`,btn('refresh','刷新','','secondary small'))}
 ${bar('数据库有效页 · '+pct.toFixed(1)+'%',s.used_bytes,s.database_limit_bytes)}
 <small>数据库文件 ${fmt(s.database_bytes)} · 可复用 ${fmt(s.reusable_bytes)} · WAL ${fmt(s.wal_bytes)}</small>
 ${bar('上传包',s.package_bytes,s.package_limit_bytes)+bar('GitHub 缓存',s.managed_bytes,c.managed_mb*1048576)+bar(`备份 · ${s.backup_count} 份`,s.backup_bytes,s.backup_limit_bytes)}
 <small>最近备份 ${s.latest_backup?date(s.latest_backup):'暂无'}${s.native?' · 每天 '+String(s.backup_hour).padStart(2,'0')+':00（服务器时间）':''}</small>
 ${s.native?`<p>面板日志 ${fmt(s.panel_log_bytes)} · 单份超过 ${c.panel_log_mb} MiB 时轮换，保留上一份。</p>`:''}
 <p class="hint">SQLite 清理后空闲页可复用，文件不一定立即缩小。保留各架构最新上传包、活动版本和最新备份，空间可能高于目标。</p>
 <p class="hint">本地备份含网络密钥，未加密。目录权限为 0700，文件为 0600，异地保存前请先加密。</p></section>
 <section class="panel">${panelHead(c.auto?'已启用自动清理':'自动清理已关闭','上次执行 · '+last)}
 ${table(['数据类型','当前条数','上次清理'],names.map(([name,k,t])=>[name,counts[k]??'—',r.by_type?r.by_type[t]||0:'—']))}
 <p>排队或执行中的命令 ${counts.active_commands??0} 条。保留当前配置、累计用量、配额和互通恢复数据。</p>
 ${r.time?`<p>上次清理 ${r.rows} 条记录、${r.packages} 个安装包、${r.backups} 份备份、${r.incomplete||0} 个过期备份临时文件。${r.by_type?'其中过期登录记录 '+(r.by_type.login||0)+' 条，托管包 '+r.managed+' 个。':''}</p>`:''}
 <p>${c.auto?'每 '+c.interval_minutes+' 分钟清理。达到 '+c.cleanup_percent+'% 时提前清理旧采样、已完成命令和审计记录。':'手动清理仍按已保存的保留策略执行。请注意备份和历史记录增长。'}</p>
 ${pct>=c.cleanup_percent?'<p class="hot">数据库已达到提前清理阈值，请检查上限和保留策略。</p>':''}
 ${owner()?btn('cleanup','立即清理'):''}</section></div>
 <section class="panel">${panelHead('保留策略','关闭自动清理时，容量限制、面板日志轮换、定时备份和登录保护的过期处理仍然生效。')}
 <form id="storageForm"><fieldset ${owner()?'':'disabled'}><label class="check-item"><input type="checkbox" name="auto" ${c.auto?'checked':''}>自动清理</label>
 ${storageSections.map(([title,fields],i)=>`<details ${i?'':'open'}><summary>${title}</summary><div class="form-grid">${Object.entries(fields).map(([k,t])=>{const [,lo,hi]=s.bounds[k];return field(k,t,c[k],`type="number" required min="${lo}" max="${hi}" step="1" title="允许范围 ${lo}–${hi}"`)}).join('')}</div>
 ${i===1?'<p>趋势按 5 分钟采样，显示所选时长。节点重新上报时会替换对端快照。</p>':''}
 ${i===3?'<p>节点 Core 和 Agent 日志在自动清理开启且各自阈值大于 0 时，由 Agent 在心跳后检查，超限保留末尾 256 KiB。Agent 自身日志需要节点 v1.3.0 及以上。面板日志轮换独立运行。</p>':''}
 ${i===5?'<p>节点趋势、普通链路和中继按 5 分钟汇总，关键链路按 1 分钟汇总，每个观察实例一个时间段算一条。前四项保留天数为 0 时停止采样并在清理时删除对应历史。事件至少保留 1 天。容量或条数上限可能提前淘汰历史。关闭中继采样后停用相关负载告警。</p>':''}
 ${i===4&&owner()?'<p>备份时刻可在 '+link('settings/access','访问与域名 →')+' 中修改。</p>':''}</details>`).join('')}
 ${owner()?formEnd('保存策略'):''}</fieldset></form></section>`;
}
function communicationPage(){
 const c=state.communication;
 const inputs=[['poll','HTTP 指令轮询',2,300],['heartbeat','节点心跳',5,120],['traffic','流量采样',5,600],
   ['topology','拓扑上报',5,600],['offline','离线判定',30,1800],['retry','WebSocket 重试',10,600]];
 return '<section class="panel">'+panelHead('连接与同步','适用于本团队新版节点。已连接节点自动应用，旧节点需升级后生效。')+
   '<form id="communicationForm" class="form-grid">'+select('mode','连接模式',[['auto','自动 · WebSocket 优先，HTTP 备用'],['http','仅 HTTP 轮询']],c.mode)+
   inputs.map(([key,name,min,max])=>field(key,name+'（秒）',c[key],'type="number" required min="'+min+'" max="'+max+'"')).join('')+
   '<p class="hint span2">流量与拓扑间隔需为心跳的整数倍。离线判定至少为心跳的 3 倍。WebSocket 连接正常时，主控会即时通知节点领取指令。</p>'+
   formEnd('保存通信设置')+'</form></section>';
}
function retireDialog(id,remove){
 const m=machine(id);
 const choice=remove?'<p>将删除主控内的节点、绑定、配置、流量和命令记录。仅删除主控记录时，节点上的程序和网络继续运行，面板将失去控制。</p>'+
   '<label class="check-item"><input name="remote" type="checkbox" '+(!m.can_retire||m.retiring?'disabled':'')+'>同时卸载节点并永久删除该机节点目录内的数据</label>':
   '<p>将停止节点的全部网络，删除自启、程序、密钥、配置和本地数据。主控保留节点记录及统计，可重新配对。</p>';
 const note=m.retiring?'卸载'+(m.retiring==='pending'?'已排队，删除主控记录将取消未领取的命令。':'已领取，删除记录不能中止正在执行的卸载。'):
  m.can_retire?'离线节点在 24 小时内上线会执行卸载，逾期未领取自动失效。同步删除会等待成功回执。':'此节点尚未支持远程卸载。请通过 HTTPS 使用新版安装脚本升级并等待心跳。';
 modalForm(remove?'删除节点':'远程卸载',remove?'deleteNodeForm':'uninstallNodeForm',
   '<div class="span2">'+choice+'<p class="hint">'+note+'</p></div>'+field('confirm','输入节点名称确认 · '+m.name,'','required autocomplete="off"'),
   remove?'确认删除':'确认远程卸载',id);
}
function settingsPage(tab){
 const opts=[...(admin()?[['communication','nodes','连接方式、指令轮询、心跳和流量上报']]:[]),['access','settings','域名、反向代理、端口、登录有效期与备份时间'],['security','settings','验证策略、图形验证码与 Cloudflare Turnstile'],['account','users','个人资料与登录密码'],['users','users','团队成员与访问权限'],['packages','packages','Agent、Core、CLI 与更新通道'],['storage','storage','容量、备份与保留策略'],['labels','labels','Logo、品牌、导航与按钮文字']];
 if(!tab)return head(label('settings'),panelVersion())+`<section class="panel menu">${opts.filter(([k])=>k==='security'?admin():!['access','labels'].includes(k)||owner()).map(([k,g,d])=>`<a href="#settings/${k}"><i>${icon(g)}</i><div><h2>${L(k)}</h2><small>${d}</small></div>${icon('arrow')}</a>`).join('')}</section>`;
 let body='';
 if(tab==='communication'&&admin())body=communicationPage();
 else if(tab==='access'&&owner())body=accessPage();
 else if(tab==='security'&&admin())body=securityPage();
 else if(tab==='labels'&&owner()){
   body=`<form id="labelsForm"><section class="panel">
    ${panelHead('界面 Logo','用于左上角、登录页和浏览器标签页。支持 PNG、JPEG、WebP，最大 5 MiB。图片将等比缩放至 256 × 256。')}
    <div class="logo-editor"><img id="logoPreview" width="72" height="72" src="${logoURL()}" alt="Logo 预览">
    <label class="field">上传 Logo<input type="file" id="logoFile" accept="image/png,image/jpeg,image/webp"></label>
    ${btn('reset-logo','恢复默认 Logo')}</div>
    <p id="logoStatus" role="status">预览后请在页面下方保存。</p></section><section class="panel">${panelHead('自定义显示文字','留空使用默认名称。修改对所有成员生效。',btn('reset-labels','恢复默认'))}
    ${[['品牌与导航',0,7],['设置与详情',7,20],['指标和操作',20,Object.keys(defaults).length]].map(([t,a,b],j)=>`<details ${j?'':'open'}><summary>${t}</summary><div class="form-grid">${Object.entries(defaults).slice(a,b).map(([k,v])=>field(k,v,state.labels[k]||'',`placeholder="${v}" maxlength="40"`)).join('')}</div></details>`).join('')}
    ${formEnd('保存名称和 Logo')}</section></form>`;
 }else if(tab==='storage')body=storagePage();
 else if(tab==='packages')body=renderRuntimeSettings()+renderPackages();
 else if(tab==='account')body=`<section class="panel">${panelHead(state.me.display_name,state.me.email+' · '+state.me.role,btn('logout','退出登录','','secondary','logout'))}
 <form class="form-grid" id="profileForm">${field('display_name','显示名称',state.me.display_name,'required maxlength="80"')+(owner()?field('team_name','团队名称',state.me.team_name,'required maxlength="100"'):'')+formEnd('保存资料')}</form>
 <form class="form-grid" id="passwordForm">${field('old_password','原密码','','type="password" autocomplete="current-password" required')+field('new_password','新密码（至少 12 位）','','type="password" autocomplete="new-password" minlength="12" required')+formEnd('更新密码')}</form></section>`;
 else if(tab==='users')body=`<section class="panel">${panelHead(state.me.team_name,'',admin()?btn('user','添加成员','','','plus'):'')+table(['名称','登录账号','角色','创建时间'],state.users.map(u=>[esc(u.display_name),esc(u.email),esc(u.role),date(u.created_at)]))}</section>`;
 else return settingsPage('');
 return crumb(['settings',label('settings')],['settings/'+tab,label(tab)])+head(label(tab))+body;
}


const routes=['home','nodes','networks','mappings','quality','traffic','settings'];
let seq=0, dirty=false, lastHash='', poll;
function render(){
 const [section,id,tab='',iid,sub='']=state.path;
 const m=machine(id),n=network(id),i=state.instances.find(x=>x.bound&&x.id===iid&&x.network_id===id);
 const page=section==='mappings'?mappingPage(id,tab):section==='nodes'?(m?nodeDetail(m,tab):nodeList()):
   section==='networks'?(id==='topology'?topologyPage():n?(i&&tab==='instance'?instancePage(n,i,sub):networkDetail(n,tab)):networksPage()):
   section==='quality'?(id==='diag'?dgPage(tab,iid,sub):qualityPage(id,tab)):section==='traffic'?trafficPage():section==='settings'?settingsPage(id):dashboard();
 document.title=label(section)+' · '+label('brand');
 $('#app').innerHTML=`<header><div class="bar">${logo()}<nav>${routes.map(k=>`<a href="#${k}" class="${section===k?'active':''}">${icon(k)}<span>${L(k)}</span></a>`).join('')}</nav>
 <div class="tools">${tool('refresh','refresh','刷新')+themeButton()}<a class="avatar" href="#settings/account" title="${esc(state.me.display_name)}">${esc(state.me.display_name.slice(0,1).toUpperCase())}</a></div>
 </div></header><main>${page}</main>`;
 dirty=false;
 lastHash=location.hash;
}
async function reload(silent=false){
 const ticket=++seq;
 clearTimeout(poll);
 const path=(location.hash.slice(1)||'home').split('/');
 if(path.some(k=>!/^[a-zA-Z0-9-]*$/.test(k)))path.splice(0,path.length,'home');
 if(!routes.includes(path[0]))path[0]='home';
 const [section,id,tab,iid,sub]=path;
 const requests={machines:'/api/machines',networks:'/api/networks',instances:'/api/instances',usage:'/api/usage'};
 if(silent&&section==='mappings'&&$('[name=mapPick]:checked')){schedule();return}
 if(section==='quality'&&id==='diag')requests.diag=dgRequest(path);
 if(section==='mappings')requests.mappings='/api/mappings'+(id==='detail'&&tab&&admin()?'?id='+encodeURIComponent(tab):'');
 if(section==='home'){requests.mappings='/api/mappings?summary=1';requests.trend='/api/trend';requests.design='/api/network-design'}
 if(['home','nodes','networks','quality'].includes(section))requests.quality='/api/quality';
 if(section==='networks'&&id&&id!=='topology'&&canEdit()&&!['lans','links','topology'].includes(tab))requests.control='/api/networks/'+encodeURIComponent(id)+'/control'+(tab==='instance'&&iid?'?instance='+encodeURIComponent(iid):'');
 if(section==='nodes'&&tab==='activity')requests.commands='/api/machines/'+encodeURIComponent(id)+'/commands';
 if(section==='networks'){
   if(tab==='topology'||id==='topology'){requests.topology='/api/topology';requests.design='/api/network-design'}
   if(tab==='links'||tab==='lans')requests.design='/api/network-design';
   if(tab==='instance'&&sub==='traffic'){
     requests.peers='/api/instances/'+encodeURIComponent(iid)+'/peers';
     requests.traffic='/api/instances/'+encodeURIComponent(iid)+'/traffic';
   }
 }
 if(section==='settings'){
   if(id==='communication'&&admin())requests.communication='/api/system/communication';
   if(id==='access'&&owner())requests.access='/api/system/access';
   if(id==='security'&&admin())requests.security='/api/system/security';
   if(id==='users')requests.users='/api/users';
   if(id==='storage')requests.storage='/api/system/storage';
   if(id==='labels')requests.labels='/api/system/labels';
   if(id==='packages'){
     requests.packages='/api/agent-packages';
     if(owner())requests.runtime='/api/system/easytier';
   }
 }
 const results=await Promise.all(Object.entries(requests).map(async([k,path])=>[k,await api(path)]));
 if(ticket!==seq||!state.me)return;
 if(silent&&section==='quality'&&location.hash===lastHash&&$('#qResults')&&!document.hidden&&!$('dialog[open]')){
   Object.assign(state,Object.fromEntries(results));
   refreshQuality();
   schedule();return;
 }
 if(silent&&(drag||dirty||$('dialog[open]')||document.hidden||$('#find')?.value||$('#statusFilter')?.value||$('main details[open]')||$('main :focus'))){
   schedule();return;
 }
 Object.assign(state,{path,selectedInstance:iid,selectedNetwork:id,runtime:null,control:null},Object.fromEntries(results));
 state.lanSegments=state.design?.lan_segments||[];
 state.networkLinks=state.design?.network_links||[];
 render();
 accessMode();
 if($('#configInstance')){
   await loadConfig();
   if(ticket!==seq)return;
   if(!canEdit())$$('main input,main textarea,main button:not([data-action$="-mode"]),main select').forEach(el=>el.disabled=true);
 }
 schedule();
}
function schedule(){
 clearTimeout(poll);
 const [s,id,t,i,sub]=state.path;
 const runtime=s==='settings'&&id==='packages'&&state.runtime?.running;
 if(runtime||(s!=='settings'&&!['batch','keys','profile','acl'].includes(t)&&(t!=='instance'||sub==='traffic'))){
   poll=setTimeout(()=>reload(true).catch(err=>{handleError(err);if(state.me)schedule()}),runtime?3000:15000);
 }
}
function logout(){
 seq++;clearTimeout(poll);closeModal();dirty=false;
 localStorage.removeItem('etcc_token');
 Object.assign(state,{me:null,token:'',security:null,control:null,quality:null,setup:false,runtime:null,packages:[],usage:[],instances:[],machines:[],networks:[]});
 state.mappings=null;state.diag=null;state.users=[];history.replaceState(null,'',location.pathname);authView();
}
function handleError(err){
 if(err.status===401&&state.me&&err.message!=='当前密码不正确'){logout()}
 toast(err.message||'操作失败',true);
}
function navigate(to){
 closeModal();dirty=false;
 if(location.hash==='#'+to)return reload();
 location.hash=to;
}
window.addEventListener('hashchange',()=>{
 if(!state.me)return;
 if(dirty&&!confirm('离开会放弃未保存的修改，继续吗？')){history.replaceState(null,'',location.pathname+lastHash);return}
 closeModal();dirty=false;window.scrollTo(0,0);
 reload().catch(handleError);
});
window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue=''}});
function modalForm(title,key,body,submit='保存',item=''){
 showModal(title,`<form id="${key}" data-item="${item}">${body}${'<div class="form-actions"><button type="button" class="btn secondary" data-action="close">返回</button><button class="btn">'+esc(submit)+'</button></div>'}</form>`);
}
function newLink(nid,target=''){
 const opts=state.networks.filter(n=>n.id!==nid).map(n=>[n.id,n.name]);
 if(!opts.length)throw Error('请先创建另一个主网络');
 modalForm('新建互通方案','linkForm',field('name','方案名称',target?network(nid).name+' ↔ '+network(target).name:'','required maxlength="120"')+
 select('network_b_id','目标网络',opts,target)+'<div id="pairs"></div>'+select('policy','互通策略',[['isolated','隔离'],['allowlist','仅允许指定网段'],['full','双向互通']],target?'full':'isolated')+
 '<label class="field" id="allow" hidden>允许的 IPv4 CIDR，每行一个<textarea name="allowed_cidrs" rows="3"></textarea></label>','保存方案',nid);
 updatePairs();
 makeRows($('#linkForm'));
}
function updatePairs(){
 const form=$('#linkForm'),nid=form.dataset.item;
 const pairs=state.instances.filter(a=>a.bound&&a.network_id===nid).flatMap(a=>state.instances.filter(b=>b.bound&&b.network_id===form.elements.network_b_id.value&&a.machine_id===b.machine_id).map(b=>[a.id+'/'+b.id,machine(a.machine_id).name+' · '+a.instance_name+' ↔ '+b.instance_name]));
 $('#pairs').innerHTML=pairs.length?select('pair','共享网关节点与实例',pairs):'<p class="notice">两个网络需先绑定同一台 Linux 节点。</p>';
 $('button:not([type=button])',form).disabled=!pairs.length;
}
function quotaModal(id){
 const [mid,nid]=id.split('/'),g=usage(mid,nid);
 const scope=nid?network(nid).name:'全部网络';
 const unit=g.limit_bytes&&g.limit_bytes%1073741824!==0?'MiB':'GiB';
 modalForm(label('quota'),'quotaForm',`<p>${esc(machine(mid).name)} / ${esc(scope)}</p><p class="hint">当前配额已用 ${fmt(g.used)} · 收发合计</p>`+
 field('amount','上限（0 表示不限量）',g.limit_bytes/(unit==='GiB'?1073741824:1048576),'type="number" min="0" step="any" required')+
 select('unit','单位',[['MiB','MiB'],['GiB','GiB'],['TiB','TiB']],unit)+select('cycle','统计周期',[['monthly','自然月（UTC 月初重置）'],['total','累计至手动重置']],g.cycle)+
 select('action','达到上限后',[['warn','仅面板提醒'],['pause',nid?'暂停此节点在该网络的全部实例':'暂停此节点的全部网络']],g.action)+
 `<label class="check-item"><input type="checkbox" name="reset">从现在重新计算配额用量</label><p class="hint">按心跳检查，可能有延迟。暂停和恢复会重启共享 Core，其他网络会短暂重连。解除限制后自动恢复，手动停止的节点除外。</p>`,'保存配额',id);
}
const send=(url,data={},method='POST')=>api('/api/'+url,{method,body:data instanceof FormData?data:JSON.stringify(data)});
function upgradeSummary(raw){
 try{
   const r=JSON.parse(raw);
   const detail=({forced:'已强制重装',updated:'已更新',unchanged:'同版本，已保留',newer:'节点版本较高，已保留',unavailable:'无匹配版本，已跳过'})[r.easytier];
   if(detail)return esc('EasyTier '+detail+' · '+r.panel_url);
 }catch{}
 return '详情';
}
async function upgradeDialog(m){
 const target=versionText(state.panelVersion),current=nodeVersions(m).agent;
 if(m.upgrading||m.retiring)return showModal(m.name,'<p>节点正在升级或卸载，请在命令记录查看进度。</p>');
 let note='',action='',runtime='';
 if(!m.can_upgrade){
   note=m.agent_status==='paired'?'请等待节点首次心跳。':
     '当前节点不支持自动升级。请在原主机手动升级到 v1.0.2 或更高版本，使用 HTTPS 连接后等待心跳。';
 }else if(!admin()){
   note='自动升级需要所有者或管理员权限。';
 }else{
   if(m.os==='win32')runtime='Windows v2.6.4';
   else{
     const packages=(await api('/api/agent-packages')).filter(p=>p.active&&p.has_core&&p.has_cli&&p.core_version&&p.cli_version);
     runtime=packages.map(p=>(architectureNames[p.target]||p.target)+' '+versionText(p.core_version)).join(' · ')||'暂无可用版本';
   }
   note='每次升级都会更新 Agent 文件、上报地址和通信设置，保留配对与网络配置。Core 和 CLI 仅在版本较低或缺失时更新。节点网络会短暂重连。'+
     (m.agent_status==='offline'?'节点离线，24 小时内上线将按领取时的设置执行。':'');
   action=btn('upgrade-agent','下发升级指令',m.id,'','packages')+btn('force-upgrade-agent','强制更新为当前版本',m.id,'secondary');
 }
 const versions=nodeVersions(m);
 showModal('升级 / 重装 · '+m.name,`<p>Agent ${esc(current||'未上报')} → ${esc(target||'未知')}　Core ${esc(versions.core||'—')}　CLI ${esc(versions.cli||'—')}</p>
 ${runtime?'<p>EasyTier 目标版本　'+esc(runtime)+'</p>':''}
 <p>当前上报地址　${esc(m.agent_url||'未上报')}<br>目标上报地址　${esc(m.upgrade_url||'尚未配置')}</p>
 <p>${esc(note)}</p>${action?'<p class="hint">强制更新会重新安装面板当前选用的 EasyTier 版本，即使版本相同或节点版本更高。迁移域名时请保留旧入口，直到新地址心跳确认。</p>':''}
 <div class="actions">${action}${btn('manual-install','手动安装 / 更新',m.id)}</div>`);
}
async function installLink(id){
 const r=await send('machines/'+id+'/install-link');
 showModal(label('install')+' · '+machine(id).name,`<p>同一配对码仅可使用一次，15 分钟内有效。升级请在原主机执行，保留配置与状态。</p><h3>Linux</h3><p>/opt/easytier-agent</p>
 <pre>${esc(r.install_command)}</pre>${btn('copy','复制安装命令','','','packages')}
 <h3>Windows · 管理员 PowerShell</h3><p>需在 Program Files 下为所有用户安装 64 位 Python 3.11+，加入 PATH。安装到 %ProgramFiles%\\EasyTier-Agent。</p>
 <pre>${esc(r.windows_command)}</pre>${btn('copy','复制 Windows 命令','','','packages')}
 <details><summary>仅复制 Linux 安装链接</summary><pre>${esc(r.install_url)}</pre>${btn('copy','复制链接')}</details>`);
}
document.addEventListener('input',e=>{
 if(e.target.closest?.('#dgPick'))return;
 if(state.path?.[0]==='mappings'&&mapInput(e.target))return;
 if(updateOperations(e.target))return;
 if(e.target.id==='find'||e.target.id==='statusFilter'){
   filterCards();
 }else if(e.target.closest('main')){
   dirty=true;
   if(e.target.form?.id==='securityForm'){
     const f=e.target.form;f.revision=(f.revision||0)+1;
     if($('#sourceResult'))$('#sourceResult').textContent='规则已修改，请重新检测。';
   }
   const editor=$('#configText');
   if(editor)editor.revision=(editor.revision||0)+1;
   if(e.target.closest('#configBuilder'))$('#configBuilder').dataset.modified='1';
   if(e.target.closest('#simpleFields'))$('#simpleFields').changed=true;
 }
});
document.addEventListener('change',e=>{
 if(e.target.closest?.('#dgPick')){Promise.resolve(dgChange(e.target)).catch(handleError);return}
 if(e.target.id==='logoFile')return chooseLogo(e.target);
 if(e.target.closest('.entry')&&e.target.tagName==='SELECT'){
    const row=e.target.closest('.entry'),custom=e.target.value==='raw';
    $('.port',row).hidden=custom;$('.addr',row).placeholder=custom?'完整 URI':'IP 或域名';
 }
 if(e.target.form?.id==='securityForm'&&['captcha_mode','captcha_provider'].includes(e.target.name))updateCaptchaOptions(e.target.form);
 if(e.target.name==='mode')accessMode();
 if(e.target.name==='allocation')e.target.form.elements.virtual_ipv4.readOnly=e.target.value==='auto';
 if(e.target.name==='network_b_id')updatePairs();
 if(e.target.name==='policy')$('#allow').hidden=e.target.value!=='allowlist';
 if(e.target.closest('#configBuilder')&&e.target.name==='ipv4'&&e.target.value)$('#configBuilder [name=dhcp]').checked=false;
});
document.addEventListener('click',async e=>{
 const b=e.target.closest('[data-action]');
 if(!b||b.disabled)return;
 const {action:a,id}=b.dataset;
 b.disabled=true;
 try{
   if(a.startsWith('dg-'))return await dgAction(a.slice(3),id);
   if(a.startsWith('map-'))return await mappingAction(a.slice(4),id);
   if(a.startsWith('op-'))return await operations(a,id,b);
   if(a==='add-client'||a==='preview-source')return await previewSource(b.form,a==='add-client');
   if(a==='add-entry'||a==='remove-entry'){
     const group=b.closest('.repeat'),name=$('textarea',group).name;
     if(a==='add-entry'){
       $('.entries',group).insertAdjacentHTML('beforeend',rowMarkup(name,'',!!group.closest('#configBuilder')));
       $('.entry:last-child input',group).focus();
     }else b.closest('.entry').remove();
     if(group.closest('main')){
       dirty=true;
       if(group.closest('#configBuilder'))$('#configBuilder').dataset.modified='1';
       if(group.closest('#simpleFields'))$('#simpleFields').changed=true;
     }
     return;
   }
   if(a==='theme'){
      document.documentElement.dataset.theme=dark()?'light':'dark';
      $('meta[name=theme-color]').content=dark()?'#000000':'#ffffff';
      localStorage.setItem('et_theme',document.documentElement.dataset.theme);b.outerHTML=themeButton();return;
   }
   if(a==='captcha'){await loadChallenge(b.closest('form'),true);return}
   if(a==='revoke-all'){
     if(!confirm('立即登出所有用户（包括当前账号）？未保存的更改将丢失。'))return;
     await send('system/security/logout-all',{confirm:true});logout();toast('所有用户已登出');return;
   }
   if(a==='unblock'){
     if(dirty){toast('请先保存登录安全设置',true);return}
     if(!confirm('确认解除 '+id+' 的登录封禁？'))return;
     await send('system/security/unblock',{ip:id});await reload();toast('已解除封禁');return;
   }
   if(a==='logout')return logout();
   if(a==='close')return closeModal();
   if(a==='refresh'){
     if(dirty&&!confirm('刷新会丢弃未保存的内容，继续吗？'))return;
     state.labels=await api('/api/system/labels');await reload();toast('已刷新');return;
   }
   if(a==='copy'){
     const pre=b.previousElementSibling;
     try{await navigator.clipboard.writeText(pre.textContent)}catch{
       const range=document.createRange();range.selectNodeContents(pre);
       const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
       if(!document.execCommand('copy'))throw Error('已选中内容，请手动复制');
     }
     toast('已复制');return;
   }
   if(a==='node'){
     const m=machine(id);
     return modalForm(m?'编辑节点':label('createNode'),'nodeForm',field('name','节点名称',m?.name,'required maxlength="120"')+field('notes','备注',m?.notes,'maxlength="1000"'),m?'保存':'登记并生成安装命令',id);
   }
   if(a==='delete-node'||a==='remote-remove')return retireDialog(id,a==='delete-node');
   if(a==='uninstall-link'){
     const {command}=await api('/api/agent-uninstall');
     return showModal('卸载节点 · '+machine(id).name,`${admin()&&machine(id).can_retire&&!machine(id).retiring?btn('remote-remove','下发远程卸载命令',id,'danger'):'<p>远程卸载需管理员权限、新版节点和 HTTPS。</p>'}
       <p>手动卸载时，Windows 请以管理员运行安装目录的 uninstall.cmd。Linux 请在节点执行下列命令，输入 DELETE 确认。主控记录与统计保留。</p>
       ${command?'<pre>'+esc(command)+'</pre>'+btn('copy','复制卸载命令'):'<p>配置外部面板地址后即可复制远程命令。也可以下载脚本并传到节点执行。</p>'}
       <p><a class="text" href="/uninstall.sh" download>下载卸载脚本</a></p>
       <p class="hint">面板不可用时，可直接在节点安装目录执行 sudo bash uninstall.sh。</p>`);
   }
   if(a==='install-link'&&machine(id).agent_status!=='unpaired')return await upgradeDialog(machine(id));
   if(a==='install-link'||a==='manual-install'){await installLink(id);return}
   if(a==='upgrade-agent'||a==='force-upgrade-agent'){
     const force=a==='force-upgrade-agent';
     const policy=force?'强制重装当前选用的 Core 和 CLI，可能降级。':'按版本更新 Core 和 CLI，不自动降级。';
     if(!confirm(`确认更新「${machine(id).name}」的 Agent ${versionText(state.panelVersion)} 和通信配置？\n上报地址：${machine(id).upgrade_url||'未配置'}\n${policy}节点网络会短暂重连。`))return;
     await send('machines/'+id+'/actions',{action:'upgrade_agent',version:state.panelVersion,force});
     await navigate('nodes/'+id+'/activity');toast('升级指令已下发，等待节点回执');return;
   }
   if(a==='quota')return quotaModal(id);
   if(a==='core'){
     const [mid,op]=id.split('/');
     if(!confirm(`确认${b.textContent}？操作会影响该节点上的全部网络。`))return;
     await send('machines/'+mid+'/actions',{action:op+'_core'});await navigate('nodes/'+mid+'/activity');toast('命令已排队');return;
   }
   if(a==='net'){
     const n=network(id);
     modalForm(n?'编辑网络':label('createNetwork'),'netForm',field('name','显示名称',n?.name,'required maxlength="120"')+
      field('network_name','EasyTier 网络标识',n?.network_name,'required maxlength="128"')+
      field('cidr','IPv4 网段',n?.cidr,'required placeholder="10.110.110.0/24"')+
      field('network_secret','统一网络密钥','','type="password" autocomplete="new-password" placeholder="'+(n?'留空保持原值':'留空自动生成')+'"')+
      field('description','描述',n?.description,'maxlength="1000"')+
      '<details><summary>默认 Peer · 新绑定节点继承</summary><label><textarea name="peers">'+esc((n?.default_peers||[]).join('\n'))+'</textarea></label><p>可添加可达的引导节点。已有实例的独立配置保持不变。</p></details>'+
      sharingFields(n),n?'保存':'创建网络',id);
     makeRows($('#netForm'));return;
   }
   if(a==='unbind'||a==='rebind'){
     if(!confirm((a==='unbind'?'确认解除绑定？':'确认重新绑定？')+'保留实例配置与历史流量，已部署的实例在新版 Agent 下次心跳时生效，可能短暂重启共享 Core。'))return;
     await send('instances/'+id+'/binding',{bound:a==='rebind'},'PUT');
     await reload();toast('已保存绑定状态');return;
   }
   if(a==='bind'){
     if(!state.machines.length)return showModal(label('bind'),empty('请先登记节点',link('nodes',label('nodes'),'btn')));
     return modalForm(label('bind'),'bindForm',bindFields(network(id)),network(id).cidr?'绑定并下发':'绑定并配置',id);
   }
   if(a==='lan')return modalForm('登记网段','lanForm',field('name','网段名称','','required')+
     select('gateway_instance_id','网关实例',state.instances.filter(i=>i.bound&&i.network_id===id).map(i=>[i.id,machine(i.machine_id).name+' / '+i.instance_name]))+
     field('cidr','LAN CIDR','','required placeholder="192.168.1.0/24"')+field('mapped_cidr','映射 CIDR（可选）')+field('notes','备注'),'保存',id);
   if(a==='new-link')return newLink(...id.split('/'));
   if(a==='lan-snippet'){
      const r=await api('/api/lan-segments/'+id+'/snippet');
      return showModal('子网代理配置',`<pre>${esc(r.toml)}</pre>${btn('copy','复制片段')}`);
   }
   if(a==='user')return modalForm('添加成员','userForm',field('display_name','名称','','required')+field('username','用户名或邮箱','','type="text" required')+
     field('password','初始密码（至少 12 位）','','type="password" minlength="12" required')+
     select('role','角色',[['viewer','只读'],['operator','操作员'],...(owner()?[['admin','管理员']]:[])]));
   if(a==='reset-logo'){
     const form=b.form;form.logoTask=null;form.loading=false;form.logoPixels=null;
     $('#logoFile').value='';$('#logoPreview').src=defaultLogo;dirty=true;
     $('#logoStatus').textContent='保存后恢复默认 Logo';return;
   }
   if(a==='reset-labels'){$$('#labelsForm input[name]').forEach(el=>el.value='');dirty=true;toast('保存后恢复默认名称');return}
   if(a==='apply-p2p'){
     if(!$('#configText').dataset.instance)throw Error('请等待配置加载完成');
     let text=$('#configText').value;
     const mode=$('#p2pMode').value;
     for(const [k,v] of Object.entries({disable_p2p:mode==='disabled',p2p_only:mode==='only',disable_tcp_hole_punching:$('#tcpPunch').value,disable_udp_hole_punching:$('#udpPunch').value}))text=setTomlFlag(text,k,v);
     $('#configText').value=text;dirty=true;toast('已写入编辑器，请保存');return;
   }
   if(['simple-mode','pro-mode','save-config','force-config'].includes(a))return await editConfig(a);
   if(a==='sync-runtime'){
     if(dirty)throw Error('请先保存更新设置');
     await send('system/easytier');await reload();return;
   }
   const ops={
     'delete-package':['agent-packages/'+id,'DELETE','删除此安装包？'],
     'delete-lan':['lan-segments/'+id,'DELETE','删除此网段登记？已下发的配置不会自动修改。'],
     'delete-network-link':['network-links/'+id,'DELETE','删除互通方案？'],
     'apply-network-link':['network-links/'+id+'/apply','POST','确认应用？将修改网关 TOML、重启共享 Core、配置 IPv4 转发和 nftables 规则。'],
     'remove-network-link':['network-links/'+id+'/remove','POST','确认撤销？将恢复原始配置、移除本方案规则并重启 Core。'],
     cleanup:['system/storage/cleanup','POST','按已保存的策略删除过期记录、旧安装包和多余备份，无法撤销。继续吗？']
   };
   if(ops[a]){
     if(dirty)throw Error('请先保存当前修改');
     const [path,method,prompt]=ops[a];if(!confirm(prompt))return;
     const r=await send(path,{},method);await reload();
     toast(a==='cleanup'?`已清理 ${r.rows} 条记录、${r.packages} 个包、${r.backups} 份备份`:method==='DELETE'?'已删除':'命令已排队');return;
   }
 }catch(error){handleError(error)}finally{b.disabled=false}
});


document.addEventListener('invalid',e=>{const group=e.target.closest?.('#storageForm details');if(group)group.open=true},true);
document.addEventListener('submit',async e=>{
 e.preventDefault();
 const f=e.target,fd=new FormData(f),v=Object.fromEntries(fd),id=f.dataset.item,submit=e.submitter;
 if(f.dataset.sending||f.blocked||f.loading||f.waitCloud)return;
 f.dataset.sending='1';if(submit)submit.disabled=true;
 try{
   switch(f.id){
     case 'dgRange':case 'dgSettings':case 'dgWatch':case 'dgCapacity':return await dgSubmit(f,v);
     case 'mapSettings':case 'mapForm':return await mapSubmit(f,fd,v);
     case 'authForm':{
       if(f.cloud){
         if(!f.cloudToken){$('#authMessage',f).textContent='请先完成 Cloudflare 验证';return}
         v.turnstile_token=f.cloudToken;
       }
       const r=await send(state.setup?'bootstrap':'auth/login',v);
       removeWidget($('#cfLoginWidget',f));
       state.token=r.token;localStorage.setItem('etcc_token',r.token);
       if(window.turnstile){location.reload();return}
       state.me=await api('/api/me');state.setup=false;await reload();return;
     }
     case 'nodeForm':{
       if(id){await send('machines/'+id,v,'PUT');break}
       const r=await send('machines',v);closeModal();
       history.pushState(null,'','#nodes/'+r.id);await reload();await installLink(r.id);return;
     }
     case 'communicationForm':{
       const settings=Object.fromEntries(Object.entries(v).map(([k,val])=>[k,k==='mode'?val:Number(val)]));
       await send('system/communication',settings,'PUT');break;
     }
     case 'deleteNodeForm':case 'uninstallNodeForm':{
       const remove=f.id==='deleteNodeForm',uninstall=!remove||fd.has('remote');
       if(uninstall&&!confirm('将永久清除目标主机上的节点程序和数据，确认下发卸载命令？'))return;
       const acknowledge_running=machine(id)?.retiring==='running';
       await send('machines/'+id+(remove?'':'/uninstall'),{confirm:v.confirm,uninstall,acknowledge_running},remove?'DELETE':'POST');
       closeModal();dirty=false;history.pushState(null,'','#nodes');await reload();
       toast(uninstall?'卸载已排队，等待节点回执':'主控记录已删除');return;
     }
     case 'securityForm':{
       if(!await saveSecurity(f,v))return;
       break;
     }
     case 'accessForm':{
       if(v.domain&&state.access.domain&&v.domain!==state.access.domain&&!v.old_domain){
         if(confirm('是否临时保留旧域名 '+state.access.domain+'，供已安装的节点领取升级指令？迁移完成后可在访问设置中清空旧域名。'))v.old_domain=state.access.domain;
       }
       if(!confirm('确认更新访问设置？更改端口或域名后，当前访问地址可能失效。'))return;
       const saved=await send('system/access',v,'PUT');
       state.access=saved;dirty=false;render();accessMode();toast('设置已生效，请核对反向代理和节点连接');return;
     }
     case 'netForm':{
       syncRows(f);v.default_peers=textLines(f.elements.peers.value);delete v.peers;
       v.share_with=fd.getAll('share_with');
       if(id){
         const old=network(id),changes=[];
         for(const [k,t] of Object.entries({name:'名称',network_name:'网络标识',cidr:'网段',description:'说明',default_peers:'新节点默认 Peer',share_with:'共享目标'})){
            if(JSON.stringify(v[k]??'')!==JSON.stringify(old[k]??''))changes.push(t+'：'+(Array.isArray(old[k])?old[k].join('、'):old[k]||'空')+' → '+(Array.isArray(v[k])?v[k].join('、'):v[k]||'空'));
         }
         if(v.network_secret)changes.push('网络密钥将修改');
         if(changes.length&&!confirm(changes.join('\n')+'\n仅更新网络记录，已下发的配置不变。确认保存？'))return;
         await send('networks/'+id,v,'PUT');if(v.share_with.length){await navigate('networks/'+id+'/links');return}break}
       const r=await send('networks',v);
       await navigate('networks/'+r.id+(v.share_with.length?'/links':''));return;
     }
     case 'bindForm':{
       if(v.allocation==='auto')delete v.virtual_ipv4;
       if(v.allocation==='manual'&&!ipRange(network(id).cidr).valid(v.virtual_ipv4))throw Error('IP 超出当前网段或格式无效');
       const r=await send('networks/'+id+'/instances',v);
       if(network(id).cidr){await navigate('networks/'+id);toast('已绑定 '+r.virtual_ipv4+'，配置已排队');return}
       await navigate('networks/'+id+'/instance/'+r.id);return;
     }
     case 'configBuilder':{
       syncRows(f);
       if(!$('#configText').dataset.instance)throw Error('配置尚未加载完成');
       if($('#configText').value&&!confirm('用向导生成的新配置替换编辑器内容？请检查网络密钥及自定义字段。'))return;
       const text=buildTomlFromBuilder(f);
       $('#configText').value=text;syncP2PControls(text);dirty=true;
       f.closest('details').open=false;$('#configText').hidden=false;$('#configText').focus();toast('已生成，请核对并保存');return;
     }
     case 'quotaForm':{
       const [mid,nid]=id.split('/');
       const limit=Math.round(Number(v.amount)*1024**({MiB:2,GiB:3,TiB:4}[v.unit]));
       if(!Number.isSafeInteger(limit)||(Number(v.amount)>0&&limit===0))throw Error('上限超出可设置范围');
       if(limit&&v.action==='pause'&&!confirm(nid?'到达上限后暂停此节点在该网络内的实例，其他实例会短暂重连。确认启用？':'到达上限后将停止该节点上的全部 EasyTier 网络，确认启用？'))return;
       await send('machines/'+mid+'/quota',{network_id:nid,limit_bytes:limit,cycle:v.cycle,action:v.action,reset:fd.has('reset')},'PUT');break;
     }
     case 'lanForm':await send('lan-segments',{...v,network_id:id});break;
     case 'linkForm':{
       if(!v.pair)throw Error('请先绑定共享网关');
       if(v.policy==='allowlist'){syncRows(f);v.allowed_cidrs=f.elements.allowed_cidrs.value}
       const [a,b]=v.pair.split('/');
       await send('network-links',{name:v.name,network_a_id:id,network_b_id:v.network_b_id,gateway_instance_a_id:a,gateway_instance_b_id:b,policy:v.policy,allowed_cidrs:v.policy==='allowlist'?textLines(v.allowed_cidrs):[]});break;
     }
     case 'runtimeForm':await send('system/easytier',{channel:v.channel,enabled:fd.has('enabled')},'PUT');break;
     case 'packageForm':await send('agent-packages',fd);break;
     case 'labelsForm':
       if(f.logoPixels!==undefined)v._logo_rgba=f.logoPixels;
       state.labels=await send('system/labels',v,'PUT');
       setLogo((await api('/api/setup-status')).logo_version);break;
     case 'profileForm':await send('me/profile',v,'PUT');state.me=await api('/api/me');break;
     case 'passwordForm':await send('me/password',v);logout();toast('密码已修改，请重新登录');return;
     case 'userForm':await send('users',v);break;
     case 'storageForm':{
       const settings={auto:fd.has('auto')};
       for(const k of Object.keys(state.storage.bounds))if(fd.has(k))settings[k]=Number(v[k]);
       if(settings.auto&&!confirm('自动清理会按新策略移除超出保留范围的数据。确认保存？'))return;
       await send('system/storage',settings,'PUT');break;
     }
     default:return;
   }
   closeModal();
   if(f.id==='quotaForm'&&$('#configText')){
     state.usage=await api('/api/usage');
   }else{dirty=false;await reload()}
   toast('已保存');
 }catch(error){
   if(f.id==='authForm'&&!state.setup){
     if(!error.data&&f.cloud){f.cloudToken='';f.waitCloud=true;$('#authMessage',f).textContent='登录请求中断，请重新验证';return}
     showChallenge(f,error.data||{error:error.message});
     if(!f.blocked)(f.elements.captcha||f.elements.password).select();
   }else handleError(error);
 }finally{delete f.dataset.sending;if(submit)submit.disabled=!!(f.blocked||f.waitCloud)}
});
// Idle settings tabs also notice session expiry or an Owner's revocation.
if(typeof setInterval==='function')setInterval(async()=>{
 const token=state.token;
 if(!token||!state.me||document.hidden)return;
 try{await api('/api/me')}catch(e){if(e.status===401&&token===state.token)handleError(e)}
},30000);
(async()=>{
 try{
   const setup=await api('/api/setup-status');state.panelVersion=setup.version||'';state.labels=setup.labels||{};state.setup=!setup.initialized;setLogo(setup.logo_version);
   if(!state.token||state.setup)return authView();
   state.me=await api('/api/me');await reload();
 }catch(error){
   if(error.status===401)return logout();
   $('#app').innerHTML=`<div class="auth-shell"><section class="auth-card"><h2>页面加载失败</h2><p>${esc(error.message)}</p><a class="btn" href="/">返回首页</a></section></div>`;
 }
})();

