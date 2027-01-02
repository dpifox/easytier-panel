'use strict';
// Network health. Keep selected filters across the panel's 15 s refresh.
const health = () => state.quality || {pairs:[],nodes:{},history:[]};
const qualityFilter = {network:'',mode:'',protocol:'',order:'latency',q:'',min:'',loss:'',limit:'25',page:0};
const prefsKey=key=>'panel.'+state.me.id+'.'+key;
const latencyLimit=()=>Number(localStorage.getItem(prefsKey('delay'))) || 200;
const delayText=n=>n==null?'—':Number(n).toFixed(1)+' ms';
const lossText=n=>n==null?'—':(n*100).toFixed(2)+'%';
const bitText=x=>x==null?'—':fmt(x).replace('B','b')+'/s';
const slower=(k,d=-1)=>(a,b)=>a[k]==null?Number(b[k]!=null):b[k]==null?-1:d*(a[k]-b[k]);
const instanceURL=i=>'networks/'+i.network_id+'/instance/'+i.id;
const modeText=p=>p.mode==='p2p'?'直连 · '+(p.tunnel||'P2P'):'中继'+(p.via?' · 经 '+p.via:'');
function rateInfo(pairs){
 const count=pairs.filter(p=>p.mode==='p2p').length;
 const disabled=pairs.filter(p=>p.disabled).length;
 return {value:pairs.length?(count*100/pairs.length).toFixed(1)+'%':'—',count,disabled,
   desc:count+' 直连 · '+(pairs.length-count)+' 中继'};
}
function netRate(id){
 const r=rateInfo(health().pairs.filter(p=>p.network===id));
 return link('quality/'+id,'直连率 '+r.value+' · '+r.desc);
}
function outdated(m){
 const v=x=>String(x||'').match(/\d+\.\d+\.\d+/)?.[0].split('.').map(Number);
 const a=v(m.agent_version),b=v(state.panelVersion);
 return a&&b&&b.some((n,j)=>n>a[j]&&b.slice(0,j).every((y,k)=>y===a[k]));
}
function attention(){
 const list=[],items=Object.values(health().nodes);
 const add=(level,title,note,to,key=title)=>list.push({level,title,note,to,key});
 for(const issue of health().alerts||[]){
   const from=health().nodes[issue.a],to=health().nodes[issue.b];
   if(!from?.fresh||issue.b&&!to?.fresh)continue;
   const where=issue.b?'pair':issue.reason==='load'?'relay':'node';
   add(issue.reason==='gateway'?0:1,from.name+(to?' → '+to.name:'')+' · '+issue.title,issue.detail,
       dgPath(where,issue.a,issue.b||''),'diag-'+issue.a+'-'+(issue.b||'')+'-'+issue.reason);
 }
 for(const rule of state.mappings?.rules||[]){
   if(!rule.enabled||!rule.bound||!state.mappings.nodes?.[rule.machine_id]?.settings.enabled)continue;
   const r=rule.report||{};
   if(r.state==='quota'||r.state==='error'||r.last_error)add(1,rule.name+' · '+(r.state==='quota'?'映射配额耗尽':'映射异常'),r.error||r.last_error||'查看规则状态','mappings/detail/'+rule.id,'mapping-'+rule.id);
 }
 for(const m of state.machines){
   const to='nodes/'+m.id, instances=items.filter(i=>i.machine_id===m.id);
   if(m.agent_status==='offline'&&Date.now()-Date.parse(m.last_seen_at)>86400000)
     add(1,m.name+' · 长期离线','最后心跳 '+date(m.last_seen_at),to+'/details');
   if(m.agent_status==='online'&&!m.core_running&&instances.some(i=>i.desired_state==='running'&&i.observed_state!=='paused'))
     add(0,m.name+' · Core 已停止','核对手动停机或运行异常',to+'/details');
   if(!instances.length&&m.agent_status==='online')add(2,m.name+' · 未加入网络','选择主网络并绑定','networks');
   if(outdated(m)&&!m.upgrading)add(3,m.name+' · Agent 可更新',m.agent_version+' → '+state.panelVersion,to);
 }
 for(const i of items){
   const title=i.name+' / '+(network(i.network_id)?.name||i.instance_name);
   if(i.deployment==='failed')add(0,title+' · 下发失败','查看命令回执并重试',instanceURL(i));
   if(['cli_missing','unavailable'].includes(i.telemetry_status)&&machine(i.machine_id)?.agent_status==='online')
     add(1,title+' · 采集异常','检查 CLI 和实例状态',instanceURL(i)+'/traffic');
 }
 for(const g of state.usage){
   if(g.limit_bytes&&g.used/g.limit_bytes>=.9)
     add(g.exceeded?0:1,(machine(g.machine_id)?.name||'节点')+' · '+(network(g.network_id)?.name||'整机')+' 配额',
        '已用 '+(100*g.used/g.limit_bytes).toFixed(1)+'% · '+(g.action==='pause'?'超额暂停':'超额提醒'),'traffic');
 }
 for(const l of state.networkLinks||[])if(['error','failed'].includes(l.status))
    add(0,l.name+' · 互通异常','核对网关执行结果','networks/'+l.network_a_id+'/links');
 const slow=health().pairs.filter(p=>p.latency!=null&&p.latency>=latencyLimit());
 if(slow.length)add(1,slow.length+' 条高延迟连接','达到 '+latencyLimit()+' ms','quality/all/slow','delay');
 return list.sort((a,b)=>a.level-b.level||a.title.localeCompare(b.title,'zh'));
}
function ignoredAlerts(){
 try{return JSON.parse(localStorage.getItem(prefsKey('mute'))||'{}')}catch{return {}}
}
function healthHome(){
 const h=health(),r=rateInfo(h.pairs),all=attention(),mute=ignoredAlerts();
 const list=all.filter(x=>!(mute[x.key]>Date.now()));
 const row=x=>`<div class="issue"><i class="severity lv${x.level}"></i><a href="#${esc(x.to)}"><b>${esc(x.title)}</b><small>${esc(x.note)}</small></a>${btn('op-mute','忽略 24h',x.key,'secondary small')}</div>`;
 const slow=h.pairs.filter(p=>p.latency!=null).sort(slower('latency')).slice(0,5);
 const updates=state.machines.filter(outdated).length;
 return `<div class="health-grid">
 <section class="panel">${panelHead('连接质量','按网络去重 · 仅统计有新鲜数据的受管节点',link('quality','更多 →'))}
 <a class="rate-panel" href="#quality"><div><small>P2P 直连率</small><strong>${r.value}</strong></div><div><b>${r.desc}</b><small>${r.disabled} 条涉及禁用 P2P 的配置</small></div></a>
 <div class="row"><b>高延迟前五</b><small>按较慢方向排序</small></div>
 ${slow.map((p,j)=>`<a class="issue" href="#${instanceURL(h.nodes[p.a])}/traffic"><span>${j+1}</span><div><b>${esc(h.nodes[p.a].name)} ↔ ${esc(h.nodes[p.b].name)}</b><small>${esc(network(p.network)?.name)} · ${esc(modeText(p))}</small></div><b class="${p.latency>=latencyLimit()?'hot':''}">${delayText(p.latency)}</b></a>`).join('')||'<p class="hint">等待两个在线成员上报连接。</p>'}
 </section><section class="panel">${panelHead('需要关注 · '+list.length,updates+' 台 Agent 可更新',all.length>list.length?btn('op-unmute','恢复提醒','','secondary small'):'')}
 ${list.slice(0,5).map(row).join('')||'<p class="hint">当前没有待处理的提醒。</p>'}
 ${list.length>5?'<details><summary>其余 '+(list.length-5)+' 项</summary>'+list.slice(5).map(row).join('')+'</details>':''}
 </section></div>`;
}
function trendChart(networkId){
 const hours=health().history_hours||24,steps=hours*12,width=864/steps;
 const series=new Map();
 for(const x of health().history){
   if(networkId&&x.network_id!==networkId)continue;
   const v=series.get(x.bucket)||{total:0,direct:0};
   v.total+=x.total;v.direct+=x.direct;series.set(x.bucket,v);
 }
 const now=Math.floor(Date.now()/300000)*300;
 let bars='';
 for(let i=steps-1;i>=0;i--){
   const when=now-i*300,x=series.get(when),v=x?.total?x.direct/x.total*100:null;
   bars+=`<rect x="${(steps-1-i)*width}" y="${v==null?99:99-v*.98}" width="${width-.2}" height="${v==null?1:1+v*.98}" fill="${v==null?'var(--line)':'var(--green)'}"><title>${date(when*1000)} · ${v==null?'无样本':v.toFixed(1)+'%'}</title></rect>`;
 }
 return `<svg class="quality-chart" role="img" aria-label="过去 ${hours} 小时直连率" viewBox="0 0 864 100" preserveAspectRatio="none">${bars}</svg><div class="row muted"><small>${hours} 小时前</small><small>每 5 分钟 · 空白表示无样本</small><small>现在</small></div>`;
}
function qualityPage(nid,flag){
 const f=qualityFilter;
 if(f.route!==location.hash){
    Object.assign(f,{route:location.hash,network:network(nid)?nid:'',min:flag==='slow'?String(latencyLimit()):'',mode:'',protocol:'',q:'',loss:'',page:0,order:'latency'});
 }
 const ts=[...new Set(health().pairs.flatMap(p=>(p.tunnel||'').split(',').filter(Boolean)))].sort();
 const sel=(k,t,o)=>select(k,t,o,f[k]).replace(' required','');
 return head('连接质量','同一网络内每对节点计一次，任一端报告直连即记直连。延迟和丢包取同类报告中较高的读数。',btn('op-limit','告警阈值 · '+latencyLimit()+' ms'))+
 dgNav()+`<section class="panel"><div id="qFilters" class="op-grid">
 ${sel('network','主网络',[['','全部网络'],...state.networks.map(n=>[n.id,n.name])])}
 ${sel('mode','连接方式',[['','全部连接'],['p2p','P2P 直连'],['relay','中继'],['disabled','配置禁用 P2P'],['eligible','排除禁用 P2P']])}
 ${sel('protocol','隧道协议',[['','全部协议'],...ts.map(x=>[x,x])])}
 ${field('q','搜索',f.q,'placeholder="节点、IP、下一跳或 NAT"')}
 ${field('min','延迟下限 (ms)',f.min,'type="number" min="0" placeholder="不限"')}
 ${field('loss','丢包下限 (%)',f.loss,'type="number" min="0" max="100" step=".01" placeholder="不限"')}
 ${sel('order','排名依据',[['latency','延迟从高到低'],['fast','延迟从低到高'],['loss','丢包从高到低'],['relay','中继节点 · 连接数'],['name','按节点名称']])}
 ${sel('limit','每页条数',['5','10','25','50','100'].map(n=>[n,n+' 条']))}
 </div><div id="qResults">${qualityResults()}</div></section>`;
}
function refreshQuality(){
 const results=$('#qResults'),open=$('.trend',results)?.open??true;
 results.innerHTML=qualityResults();
 $('.trend',results).open=open;
}
function qualityResults(){
 const f=qualityFilter,h=health(),ns=h.nodes;
 const base=h.pairs.filter(p=>!f.network||p.network===f.network);
 const rows=base.filter(p=>{
   if(f.mode==='eligible'?p.disabled:f.mode==='disabled'?!p.disabled:f.mode&&f.mode!==p.mode)return false;
   if(f.protocol&&!(p.tunnel||'').split(',').includes(f.protocol))return false;
   if(f.min!==''&&(p.latency==null||p.latency<Number(f.min)))return false;
   if(f.loss!==''&&(p.loss==null||p.loss*100<Number(f.loss)))return false;
   return [p.via,p.via_id,...[ns[p.a],ns[p.b]].flatMap(i=>[i.name,i.virtual_ipv4,i.nat,machine(i.machine_id)?.address])]
     .join(' ').toLowerCase().includes(f.q.trim().toLowerCase());
 });
 const r=rateInfo(base),match=rateInfo(rows),via=new Map();
 rows.sort(f.order==='name'?(a,b)=>ns[a.a].name.localeCompare(ns[b.a].name,'zh'):slower(f.order==='loss'?'loss':'latency',f.order==='fast'?1:-1));
 const endpoint=i=>link('nodes/'+i.machine_id+'/connections',i.name)+'<small>'+esc(i.virtual_ipv4||'—')+' · '+esc(i.nat||'—')+'</small>';
 for(const p of rows)if(p.mode==='relay'&&p.via){
   const k=p.network+'/'+(p.via_id||p.via);
   if(!via.has(k))via.set(k,{network:p.network,name:p.via,n:0,latencies:[]});
   const item=via.get(k);item.n++;if(p.latency!=null)item.latencies.push(p.latency);
 }
 const relays=[...via.values()].sort(slower('n')),relay=f.order==='relay',count=relay?relays.length:rows.length;
 const pages=Math.max(1,Math.ceil(count/Number(f.limit)));
 f.page=Math.max(0,Math.min(pages-1,f.page));
 const start=f.page*Number(f.limit),end=start+Number(f.limit);
 const grid=relay?table(['排名','主网络','下一跳','中继连接数','最高延迟'],relays.slice(start,end).map((x,j)=>[start+j+1,esc(network(x.network)?.name),esc(x.name),x.n,delayText(x.latencies.length?Math.max(...x.latencies):null)]),'没有已知下一跳的中继连接'):
 table(['排名','主网络','节点 A','节点 B','路径 / 协议','延迟','丢包率','详情'],rows.slice(start,end).map((p,j)=>[start+j+1,esc(network(p.network)?.name),endpoint(ns[p.a]),endpoint(ns[p.b]),
 esc(modeText(p))+(p.disabled?'<small>配置禁用 P2P</small>':'')+(p.mixed?'<small>双端报告不同</small>':''),
 `<b class="${p.latency>=latencyLimit()?'hot':''}">${delayText(p.latency)}</b>`,lossText(p.loss),dgLink(p.a,p.b,'历史')+' · '+link(instanceURL(ns[p.a])+'/traffic','监控')]),'没有匹配的连接，请检查筛选条件或等待节点上报');
 return `<div class="rate-panel"><div><small>${f.network?'网络':'全局'}直连率</small><strong>${r.value}</strong></div><div><b>${r.desc}</b><small>筛选后 ${match.value} · ${match.desc}</small></div>${btn('op-reset','清除筛选','','secondary small')}</div>
 <details class="trend" open><summary>直连率趋势 · 随主网络切换</summary>${trendChart(f.network)}</details>
 <p class="hint">${relay?'按观测到的中继连接数统计，无法代表带宽占用。':'未采集的读数显示为 —，按数值排名时排在末尾。'}</p>
 ${grid}<div class="row pagebar"><small>共 ${count} 条</small><div class="actions">${btn('op-page','上一页','-1','secondary small')} ${f.page+1} / ${pages} ${btn('op-page','下一页','1','secondary small')}</div></div>`;
}
function deviceLinks(m){
 const h=health(),items=Object.values(h.nodes).filter(x=>x.machine_id===m.id);
 const selected=items.find(i=>i.id===state.path[3]);
 const instances=selected?[selected]:items;
 const links=h.pairs.filter(p=>instances.some(i=>[p.a,p.b].includes(i.id)));
 const r=rateInfo(links);
 return `<section class="panel">${panelHead('连接与速率',r.desc+' · 直连率 '+r.value+' · 仅统计可识别的在线成员',link('quality','全网排名'))}
 <div class="actions">${link('nodes/'+m.id+'/connections','全部网络',selected?'btn secondary small':'btn small')}${items.map(i=>link('nodes/'+m.id+'/connections/'+i.id,network(i.network_id)?.name,i===selected?'btn small':'btn secondary small')).join('')}</div>
 ${table(['网络','虚拟 IP','本机 NAT（对端上报）','接收 / 秒','发送 / 秒','状态','操作'],instances.map(i=>[esc(network(i.network_id)?.name),esc(i.virtual_ipv4),esc(i.nat||'—'),bitText(i.fresh?i.rx_rate_bps:null),bitText(i.fresh?i.tx_rate_bps:null),badge(i.fresh?'online':i.telemetry_status==='ok'?'offline':i.telemetry_status),link(dgPath('node',i.id),'直连趋势')+' · '+link(instanceURL(i)+'/traffic','全部 Peer')+(canEdit()?' · '+link(instanceURL(i),'配置'):'')]))}
 ${table(['对端','路径','延迟','丢包','更新时间'],links.sort(slower('latency')).map(p=>{
 const other=h.nodes[h.nodes[p.a].machine_id===m.id?p.b:p.a];
 return [link('nodes/'+other.machine_id,other.name),esc(modeText(p))+' · '+dgLink(other.id===p.b?p.a:p.b,other.id,'历史'),delayText(p.latency),lossText(p.loss),date(p.at)]}))}</section>`;
}

// Configuration editors share one preview, concurrency check and command queue.
const controlPath=()=> 'networks/'+state.selectedNetwork+'/control';
const fieldsMap={disable_p2p:'禁用 P2P',enable_encryption:'加密',disable_ipv6:'禁用 IPv6',latency_first:'延迟优先',
 lazy_p2p:'按需建立 P2P',disable_udp_hole_punching:'禁用 UDP 打洞',disable_tcp_hole_punching:'禁用 TCP 打洞',
 multi_thread:'多线程',mtu:'MTU',peer:'对端地址 Peer',listeners:'监听地址'};
const displayOption=v=>v==null?'Core 默认':v===true?'开启':v===false?'关闭':Array.isArray(v)?v.join('、')||'空列表':String(v);
function templateEditor(personal){
 const c=state.control, options=personal?c.overrides:c.profile;
 const intro=personal?'继承会跟随模板变化。选择 Core 默认可移除这一项，即使网络有统一设置。':'未管理的字段保留已有配置。清空原模板字段后，继承节点会移除该项。新节点沿用原有安全默认值，除非模板指定。';
 return panelHead(personal?'节点独立覆盖':'网络配置模板',intro,personal?btn('op-inherit','恢复全部继承'):'')+
 `<div id="templateGrid" class="template-grid">${Object.entries(fieldsMap).map(([k,t])=>{
    const v=options[k],flag=!['mtu','peer','listeners'].includes(k);
    const modes=[[ 'inherit',personal?'继承网络':'未管理' ]];
    if(personal)modes.push(['default','Core 默认']);
    if(flag)modes.push(['true','开启'],['false','关闭']);
    else modes.push(['custom','指定数值']);
    const mode=v===undefined?'inherit':v===null?'default':flag?String(v):'custom';
    const val=flag?'':k==='mtu'?field('value','MTU 值',v??'','type="number" min="576" max="9000" placeholder="留空使用默认值"'):
      `<label class="field">每行一个 URI<textarea name="value" rows="2" placeholder="udp://192.0.2.1:11010">${esc((v||[]).join('\n'))}</textarea></label>`;
    return `<div class="template-item" data-template="${k}">${select('setting',t,modes,mode)}
      <div data-custom ${mode==='custom'?'':'hidden'}>${val}</div>
      ${personal?`<small>网络 · ${esc(c.profile[k]===undefined?'未管理':displayOption(c.profile[k]))}　当前 · ${esc(displayOption(c.effective[k]))}</small>`:''}</div>`;
 }).join('')}</div><p class="hint">MTU 和地址可留空。统一设置会作用于已绑定节点与后续新节点，有独立覆盖的字段除外。</p>
 <div class="actions">${btn('op-template','预览配置影响',personal?'overrides':'profile','')}</div>`;
}
function templateValues(personal){
 const values={};
 for(const el of $$('[data-template]')){
   const mode=$('select',el).value,k=el.dataset.template;
   if(mode==='inherit')continue;
   if(mode==='true'||mode==='false')values[k]=mode==='true';
   else if(mode==='default')values[k]=null;
   else{
     const val=$('[name=value]',el).value.trim();
     if(val)values[k]=k==='mtu'?Number(val):textLines(val);
     else if(personal)values[k]=null;
   }
 }
 return values;
}
function aclRow(r={}){
 return `<div class="acl-rule">
 <div class="row"><label class="check-item"><input type="checkbox" name="enabled" ${r.enabled===false?'':'checked'}> 启用规则</label>
 <div class="actions">${btn('op-up','上移','','secondary small')+btn('op-down','下移','','secondary small')+btn('op-delete','删除','','danger small')}</div></div>
 <div class="op-grid">
 ${field('name','名称',r.name,'maxlength="60" placeholder="可选"')}
 ${select('action','动作',[['allow','允许'],['deny','拒绝']],r.action)}
 ${field('src','来源',r.src,'list="aclHosts" placeholder="全部来源"')}
 ${field('dst','目标',r.dst,'list="aclHosts" placeholder="全部目标"')}
 ${select('proto','协议',[['tcp','TCP'],['udp','UDP'],['icmp','ICMP'],['any','全部协议']],r.proto)}
 ${field('ports','目标端口',r.ports,'placeholder="留空为全部，例 80,443,8000-8100"')}
 </div></div>`;
}
function aclEditor(n){
 const a=state.control.acl;
 return panelHead('入站访问控制','规则自上而下匹配，命中后停止。适用于本网络各节点的 IPv4 入站流量。')+
 `<div class="actions"><label class="check-item"><input id="aclSwitch" type="checkbox" ${a.enabled?'checked':''}> 启用统一 ACL</label>
 ${select('aclDefault','未匹配的流量',[['allow','允许'],['deny','拒绝']],a.default)}
 ${btn('op-rule','添加规则','','soft','plus')}</div>
 <p class="hint">选择节点当前的虚拟 IP，或输入 IP / CIDR。规则按地址生效，改址后请同步检查策略。端口仅用于 TCP、UDP。</p>
 <datalist id="aclHosts">${state.instances.filter(i=>i.network_id===n.id&&i.bound&&i.virtual_ipv4).map(i=>`<option value="${esc(i.virtual_ipv4.split('/')[0]+'/32')}">${esc(machine(i.machine_id)?.name)}</option>`).join('')}</datalist>
 <div id="ruleList">${(a.rules||[]).map(aclRow).join('')}</div>
 <div class="actions">${btn('op-acl','预览策略影响','','')}</div>`;
}
function readAcl(){
 return {enabled:$('#aclSwitch').checked,default:$('[name=aclDefault]').value,rules:$$('.acl-rule').map(row=>
   Object.fromEntries($$('input,select',row).map(el=>[el.name,el.type==='checkbox'?el.checked:el.value.trim()])))};
}
function historyEditor(){
 const rows=state.control.history;
 return panelHead('历史配置','预览旧版本与当前版本的差异。恢复会创建新版本，保留当前主网络密钥、统一 ACL 和受管 VPN Portal。')+
 table(['版本','保存时间','操作人','操作'],rows.map((r,j)=>['v'+r.version,date(r.created_at),esc(r.display_name||'系统'),j?btn('op-restore','比较并恢复',String(r.version),'soft small'):'当前版本']));
}
function keysEditor(n){
 return panelHead('网络密钥','密钥默认隐藏。重新生成后，旧密钥接入的非托管设备需要手动更新。')+
 `<div class="secret-box"><input type="password" id="netSecret" readonly placeholder="••••••••••••••••" autocomplete="off" aria-label="当前网络密钥">
 <div class="actions">${btn('op-secret','显示')+btn('op-copy','复制密钥')+(admin()&&n.cidr?btn('op-rotate','重新生成','','danger'):'')}</div></div>`;
}
async function copyPrivate(value){
 if(!value)throw Error('没有可复制的内容');
 try{await navigator.clipboard.writeText(value)}
 catch{
    const box=document.createElement('textarea');
    box.style.position='fixed'; box.style.opacity='0';box.value=value;
    ($('dialog[open]')||document.body).append(box);
    try{box.select();if(!document.execCommand('copy'))throw Error('请使用 HTTPS 或手动复制')}finally{box.remove()}
 }
 toast('已复制，请妥善保存');
}
async function previewChange(kind,value,iid='',base_version){
 const route=controlPath(),hash=location.hash;
 const body={kind,value,instance:iid,revision:state.control.revision,base_version};
 const {changes}=await send(route+'/preview',body);
 if(location.hash!==hash)return;
 const risks=[];
 if(kind==='portal'&&state.control.portal.modern){
    const gone=state.control.portal.clients.filter(x=>!value.clients.some(y=>x.name===y.name));
    if(gone.length)risks.push('将移除客户端 '+gone.map(c=>c.name).join('、')+'。只有节点成功应用配置后才会生效。');
 }
 if(kind==='rotate')risks.push('旧密钥会失效。离线节点需上线领取配置，外部节点须手动更新。');
 if(kind==='acl'&&value.enabled&&value.default==='deny'&&!value.rules.some(r=>r.enabled&&r.action==='allow'))
   risks.push('默认拒绝且没有启用的允许规则，将拒绝全部匹配范围内的入站流量。');
 if(kind==='portal'&&!value.enabled)risks.push('关闭入口将清除本页客户端记录，已导出的配置可能失效。');
 if(kind==='portal'&&!state.control.portal.modern)risks.push('旧版客户端共用密钥。移除登记不会撤销已导出的配置。');
 if(kind==='restore')risks.push('将根据 v'+value+' 新建版本，节点独立覆盖会随实际修改同步。');
 const details=changes.map(c=>`<details ${changes.length<=3?'open':''}><summary>${esc(c.name)} · v${c.version} · ${c.fields.length} 项差异</summary>
 ${c.others.length?`<p class="hot">同机也会短暂重连 · ${esc(c.others.join('、'))}</p>`:''}
 ${table(['字段','修改前','修改后'],c.fields.map(r=>r.map(esc)),'仅排版或注释变化')}</details>`).join('');
 showModal('确认配置变更',`<p>${changes.length?'涉及 '+changes.length+' 个实例。下发后将重启相应节点的共享 Core，离线节点上线后处理。':'当前无需重启实例。仅保存设置或管理记录。'}</p>
 ${risks.map(x=>`<p class="notice">${esc(x)}</p>`).join('')}${details}
 ${risks.length?'<label class="check-item"><input id="ackRisk" type="checkbox"> 我已了解上述影响</label>':''}
 <div class="form-actions">${btn('close','返回编辑')+btn('op-apply','确认并应用','','')}</div>`);
 const d=$('dialog[open]');d.classList.add('wide');
 d.commit=async()=>{
   if(location.hash!==hash)throw Error('页面已切换，请重新预览');
   if(risks.length&&!$('#ackRisk',d).checked)throw Error('请确认变更影响');
   const result=await send(route+'/apply',body);
   d.close();dirty=false;await reload();
   toast(result.changes.length?result.changes.length+' 个实例已排队，请查看下发状态':'设置已保存');
 };
}
function batchEditor(n){
 const list=sortedRows('nodes').filter(m=>!state.instances.some(i=>i.network_id===n.id&&i.machine_id===m.id));
 return panelHead('批量加入网络',n.cidr+' · 按勾选列表的顺序连续分配空闲地址，保留已解绑节点的地址。')+
 (list.length?`<div id="batch"><div class="actions">${btn('op-all','全选 / 取消')+btn('op-plan','预览地址分配','','')}</div>
 <div class="batch-nodes">${list.map(m=>`<label class="check-item"><input type="checkbox" value="${esc(m.id)}"> ${esc(m.name)} ${badge(m.agent_status)}</label>`).join('')}</div>
 <div id="batchPlan"></div></div>`:empty('暂无可加入的节点'));
}
function planBatch(){
 const n=network(state.selectedNetwork),pool=ipRange(n.cidr),ids=$$('#batch input:checked').map(x=>x.value);
 if(!ids.length)throw Error('请至少选择一个节点');
 const occupied=new Set([...state.instances.filter(i=>i.network_id===n.id).map(i=>i.reserved_ip||i.virtual_ipv4||''),...state.control.reserved].map(ip=>ip.split('/')[0]));
 let addr=pool.low;
 const jobs=ids.map(id=>{
   do{addr++}while(addr<pool.high&&occupied.has(pool.stringify(addr)));
   if(addr>=pool.high)throw Error('可用地址不足，请减少选择');
   return {id,ip:pool.stringify(addr),name:machine(id).name};
 });
 const plan=$('#batchPlan');plan.jobs=jobs;
 renderJobs(plan);
}
function renderJobs(plan){
 plan.innerHTML=table(['节点','分配地址','提交结果','同机网络'],plan.jobs.map(x=>[
   esc(x.name),esc(x.ip),x.done?link('nodes/'+x.id+'/activity','已排队 · 查看回执'):esc(x.error||'待提交'),
   esc(state.instances.filter(i=>i.bound&&i.machine_id===x.id).map(i=>network(i.network_id)?.name).join('、')||'—')]))+
 '<p class="hint">逐台创建并排队，已绑定网络可能短暂重连。地址被占用时该节点会单独报错，成功项不会重复提交。</p>'+
 (plan.jobs.some(j=>!j.done)?btn('op-join',plan.jobs.some(j=>j.error)?'仅重试失败项':'确认加入并下发','',''):link('networks/'+state.selectedNetwork,'查看网络节点','btn'));
}
async function joinBatch(){
 const plan=$('#batchPlan'),n=network(state.selectedNetwork);
 for(const el of $$('#batch button,#batch input'))el.disabled=true;
 try{
   for(const [idx,x] of plan.jobs.entries()){
     if(!plan.isConnected)break;
     if(x.done)continue;
     const cell=$$('tbody tr',plan)[idx].cells[2];
     cell.textContent='提交中…';
     try{
       const result=await send('networks/'+n.id+'/instances',{machine_id:x.id,virtual_ipv4:x.ip});
       x.done=result.id;cell.textContent='已排队';
     }catch(e){x.error=e.message;cell.textContent=x.error}
   }
 }finally{
   dirty=false;
   if(plan.isConnected)renderJobs(plan);
 }
}

function portalRow(c={},saved=false){
 const modern=state.control.portal.modern;
 return `<div class="portal-row op-grid">
 ${field('client','客户端名称',c.name,'maxlength="64" '+(saved?'readonly':''))}
 ${field('ip','虚拟 IP / 前缀',c.virtual_ip,'required')}
 ${modern?field('groups','分组（逗号分隔）',(c.groups||[]).join(','),'placeholder="可留空"'):''}
 <div class="actions"><small class="vpn-state">${saved?'未读取':'待保存'}</small>
 ${saved?btn('op-export','导出',c.name,'soft small'):''}${btn('op-delete','移除','','danger small')}</div></div>`;
}
function portalEditor(n,i){
 const v=state.control.portal,m=machine(i.machine_id);
 if(!m.core_version)return empty('等待节点上报 Core 版本');
 return panelHead('VPN Portal · WireGuard',v.modern?'独立客户端 · 虚拟 IP 必须在 '+n.cidr+' 内，已移除的客户端名称不可重复使用。':'共享配置 · 旧版 Core 的名称和地址仅供登记，无法单独吊销。移除地址记录不会使已导出的配置失效。')+
 `<label class="check-item"><input id="vpnEnabled" type="checkbox" ${v.enabled?'checked':''}> 启用 VPN Portal</label>
 <div class="op-grid" id="vpnFields">
 ${field('listen','监听地址',v.listen||'0.0.0.0:11013')}
 ${field('endpoint','客户端访问入口',v.endpoint,'placeholder="vpn.example.com:11013"')}
 ${v.modern?'':field('cidr','客户端独立网段',v.cidr||'10.240.0.0/24')}
 </div>
 <p class="hint">入口允许稍后填写，导出前请设置手机可访问的域名或 IP 及 UDP 端口。状态读取和导出需要在线的 v1.1.0 或更高版本 Agent。</p>
 <div class="row"><h3>客户端</h3><div class="actions">${btn('op-status','刷新连接状态')+btn('op-client','添加客户端','','soft','plus')}</div></div>
 <p id="portalStatus" role="status"></p><div id="vpnList">${v.clients.map(c=>portalRow(c,true)).join('')}</div>
 ${btn('op-vpn','预览配置影响','','')}`;
}
function vpnForm(){
 const value=k=>$('#vpnFields [name='+k+']')?.value.trim()||'';
 return {enabled:$('#vpnEnabled').checked,listen:value('listen'),endpoint:value('endpoint'),cidr:value('cidr'),
    clients:$$('.portal-row').map(row=>({name:$('[name=client]',row).value.trim(),virtual_ip:$('[name=ip]',row).value.trim(),
       groups:($('[name=groups]',row)?.value||'').split(',').map(s=>s.trim()).filter(Boolean)}))};
}
function addClient(){
 const form=vpnForm(),c=state.control,net=network(state.selectedNetwork);
 const cidr=c.portal.modern?net.cidr:form.cidr;
 if(!/^\d+\.\d+\.\d+\.\d+\/\d+$/.test(cidr))throw Error('请填写客户端网段');
 const pool=ipRange(cidr);
 const used=new Set([...state.instances.filter(i=>i.network_id===net.id).map(i=>i.reserved_ip||''),...c.reserved,
    ...form.clients.map(v=>v.virtual_ip)].map(x=>x.split('/')[0]));
 let i=pool.low+1;
 while(i<pool.high&&used.has(pool.stringify(i)))i++;
 if(!Number.isFinite(i)||i>=pool.high)throw Error('没有可用 IP，请检查网段');
 const name='client-'+crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(8,'0');
 $('#vpnList').insertAdjacentHTML('beforeend',portalRow({name,virtual_ip:pool.stringify(i)+'/'+pool.len}));
 $('#vpnEnabled').checked=true;dirty=true;
}
async function readPortal(client){
 if(dirty)throw Error('请先保存设置后再读取');
 const route=controlPath(),instance=state.selectedInstance,status=$('#portalStatus'),p=state.control.portal;
 const current=p.clients.find(c=>c.name===client);
 if(health().nodes[instance]?.deployment && health().nodes[instance].deployment!=='succeeded'){
    const record=await api('/api/instances/'+instance+'/config');
    if(record.deployment&&record.deployment.status!=='succeeded')throw Error('请等待当前配置下发成功，再读取客户端信息');
 }
 if(client&&!p.endpoint)throw Error('请先填写并保存客户端访问入口');
 if(machine(state.instances.find(i=>i.id===instance).machine_id)?.agent_status!=='online')throw Error('节点离线，请稍后再试');
 status.textContent='等待 Agent 返回本机 CLI 结果…';
 const {id}=await send(route+'/portal',{instance,client});
 for(let n=0;n<45;n++){
   await new Promise(r=>setTimeout(r,1500));
   if(!status.isConnected)return;
   const r=await api('/api/'+route+'/reply?id='+id);
   if(!status.isConnected)return;
   if(r.status==='failed'||r.status==='succeeded'&&!r.result){status.textContent='未获得数据，请检查 Portal 是否已启动，或重新读取。';return}
   if(!r.result)continue;
   const data=r.result;
   status.textContent=p.modern?'状态更新于 '+date(Date.now()):'旧版 CLI 报告 '+(data.connected||[]).length+' 个连接，无法按名称区分。';
   $$('.portal-row').forEach(row=>{
     const name=$('[name=client]',row).value;
     $('.vpn-state',row).textContent=p.modern?(['未知','离线','连接中','在线','异常'][data.states?.[name]]||'未知'):'共享';
   });
   if(!client)return;
   if(!current||!data.config||!data.config.includes('[Interface]')||!data.config.includes('[Peer]'))throw Error('CLI 未返回可用配置，请核对客户端是否已下发');
   if(p.modern&&data.ip&&data.ip.split('/')[0]!==current.virtual_ip.split('/')[0])throw Error('运行地址与保存的地址不符，请等待下发完成');
   let conf=data.config.trim().replace(/^[ \t]*Endpoint\s*=.*$/mi,'Endpoint = '+p.endpoint);
   if(!/^Endpoint\s*=/mi.test(conf))conf+='\nEndpoint = '+p.endpoint;
   if(!p.modern)conf=conf.replace(/^[ \t]*Address\s*=.*$/mi,'Address = '+current.virtual_ip.split('/')[0]+'/32');
   if(!/^Address\s*=/mi.test(conf))throw Error('配置缺少客户端地址');
   showModal('导出 · '+client,`<p class="notice">包含 WireGuard 私钥，请勿分享或截图。</p>
   <div class="actions">${btn('op-save-file','下载 .conf','','')+btn('op-copy-file','复制配置')+btn('op-qr','显示二维码')}</div><div id="localQr"></div>`);
   const d=$('dialog[open]');d.conf=conf+'\n';d.filename=client.replace(/[^A-Za-z0-9_-]/g,'_').slice(0,15)+'.conf';
   return;
 }
 status.textContent='读取超时，请确认 Agent 和 CLI 正常后重试。';
}
function localCode(d){
 const el=$('#localQr');
 if(el.firstChild){el.replaceChildren();return}
 const qr=new PanelQR(-1,1);
 qr.addData(d.conf);qr.make();
 const n=qr.getModuleCount(),cv=document.createElement('canvas');cv.width=cv.height=5*(n+8);
 const ctx=cv.getContext('2d');ctx.fillStyle='#fff';ctx.fillRect(0,0,cv.width,cv.height);ctx.fillStyle='#111';
 for(let y=0;y<n;y++)for(let x=0;x<n;x++)if(qr.isDark(y,x))ctx.fillRect(5*(x+4),5*(y+4),5,5);
 el.append(cv);
}
function updateOperations(t){
 if(t.name==='tableOrdering'){
   localStorage.setItem(prefsKey('table-order'),t.value);render();return true;
 }
 if(t.closest('#qFilters')){
   qualityFilter[t.name]=t.value;qualityFilter.page=0;
   refreshQuality();return true;
 }
 if(t.closest('[data-template]')&&t.name==='setting')$('[data-custom]',t.closest('[data-template]')).hidden=t.value!=='custom';
 if(t.closest('#batch')){$('#batchPlan').innerHTML='';return true}
 return false;
}
async function operations(a,id,b){
 const d=b.closest('dialog'),iid=state.selectedInstance;
 if(a==='op-page'){qualityFilter.page+=Number(id);refreshQuality()}
 if(a==='op-reset'){qualityFilter.route=null;history.replaceState(null,'','#quality');await reload()}
 if(a==='op-limit'){
   const v=prompt('延迟告警阈值（1–60000 ms，保存在当前浏览器）',latencyLimit());
   if(v===null)return;
   if(!Number.isInteger(+v)||+v<1||+v>60000)throw Error('请输入 1–60000 的整数');
   localStorage.setItem(prefsKey('delay'),v);await reload();
 }
 if(a==='op-mute'||a==='op-unmute'){
    const m=a==='op-unmute'?{}:{...ignoredAlerts(),[id]:Date.now()+86400000};
    localStorage.setItem(prefsKey('mute'),JSON.stringify(m));render();
 }
 if(a==='op-all'){
    const boxes=$$('#batch input'),checked=boxes.some(x=>!x.checked);
    boxes.forEach(x=>x.checked=checked);$('#batchPlan').innerHTML='';
 }
 if(a==='op-plan')planBatch();
 if(a==='op-join')await joinBatch();
 if(a==='op-inherit'){
    $$('[data-template] select').forEach(x=>x.value='inherit');
    $$('[data-custom]').forEach(x=>x.hidden=true);dirty=true;
 }
 if(a==='op-rule'){$('#ruleList').insertAdjacentHTML('beforeend',aclRow());dirty=true}
 if(['op-up','op-down','op-delete'].includes(a)){
    const el=b.closest('.acl-rule,.portal-row');
    if(a==='op-delete'){
      if(!confirm('从草稿移除此项？确认应用后生效。'))return;
      el.remove();
    }else if(a==='op-up')el.previousElementSibling?.before(el);
    else el.nextElementSibling?.after(el);
    dirty=true;
 }
 if(a==='op-secret'||a==='op-copy'){
    const input=$('#netSecret');
    if(a==='op-secret'&&input.type==='text'){input.value='';input.type='password';b.textContent='显示';return}
    const {secret}=await api('/api/'+controlPath()+'/secret');
    if(!input.isConnected)return;
    if(a==='op-copy')return copyPrivate(secret);
    input.type='text';input.value=secret;b.textContent='隐藏';
    setTimeout(()=>{input.type='password';input.value='';b.textContent='显示'},30000);
 }
 if(a==='op-rotate')return previewChange('rotate',null);
 if(a==='op-template')return previewChange(id,templateValues(id==='overrides'),iid);
 if(a==='op-acl')return previewChange('acl',readAcl());
 if(a==='op-restore')return previewChange('restore',Number(id),iid);
 if(a==='op-apply')return d.commit();
 if(a==='op-client')addClient();
 if(a==='op-vpn')return previewChange('portal',vpnForm(),iid);
 if(a==='op-status'||a==='op-export')return readPortal(id);
 if(a==='op-copy-file')return copyPrivate(d.conf);
 if(a==='op-qr')localCode(d);
 if(a==='op-save-file'){
    const el=document.createElement('a');
    el.href=URL.createObjectURL(new Blob([d.conf],{type:'text/plain'}));el.download=d.filename;el.click();
    setTimeout(()=>URL.revokeObjectURL(el.href),5000);
 }
 if(a==='op-show-toml'){
    const editor=$('#configText');editor.hidden=!editor.hidden;
    b.textContent=editor.hidden?'展开完整配置（含密钥）':'隐藏完整配置';
 }
 if(a==='op-upgrade-picker')return upgradePicker();
 if(a==='op-upgrades')return upgradeSelected(d);
 if(a==='op-list'){
    localStorage.setItem(prefsKey('layout'),id);render();
 }
}
function nodeTable(){
 const rows=tableOrder().map(m=>{
   const v=nodeVersions(m),ins=state.instances.filter(i=>i.bound&&i.machine_id===m.id);
   const ips=ins.map(i=>i.virtual_ipv4).filter(Boolean);
   return `<tr data-itemid="${esc(m.id)}" data-filter="${esc([m.name,m.address,m.hostname,m.notes,v.agent,v.core,v.cli,...ips,...ins.map(i=>network(i.network_id)?.name)].join(' '))}" data-status="${esc(m.agent_status)}">
     <td>${link('nodes/'+m.id,m.name)}<small>${esc(m.hostname)}</small></td><td>${badge(m.agent_status)}</td><td>${esc(m.address||'—')}</td>
     <td>${ips.map(esc).join('<br>')||'—'}</td><td>${esc(v.agent||'—')} / ${esc(v.core||'—')}</td><td>${fmt(usage(m.id).total)}</td>
     <td>${link('nodes/'+m.id+'/connections','连接')} · ${link('nodes/'+m.id,'查看详情')}</td></tr>`;
 });
 return `<div class="table-wrap"><table><thead><tr>${['节点','状态','上报来源','虚拟地址','Agent / Core','流量','操作'].map(t=>'<th>'+t+'</th>').join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div><div class="no-results" hidden>没有匹配的节点</div>`;
}

// Manual order remains untouched when switching to numeric IP sorting.
function tableOrder(){
 const order=localStorage.getItem(prefsKey('table-order'))||'manual',list=sortedRows('nodes');
 if(order==='manual')return list;
 const ip=m=>{
   const ips=state.instances.filter(i=>i.machine_id===m.id&&i.bound&&i.virtual_ipv4)
     .map(i=>i.virtual_ipv4.split('/')[0].split('.').reduce((n,b)=>n*256+Number(b),0)).filter(Number.isFinite);
   return ips.length?Math.min(...ips):null;
 };
 const scores=new Map(list.map(m=>[m.id,ip(m)]));
 return list.sort((a,b)=>{
   if(order==='name')return a.name.localeCompare(b.name,'zh',{numeric:true});
   const x=scores.get(a.id),y=scores.get(b.id);
   return x==null?Number(y!=null):y==null?-1:(x-y)*(order==='asc'?1:-1);
 });
}
function upgradePicker(){
 const choices=state.machines.filter(m=>m.agent_status==='online'&&m.can_upgrade&&!m.upgrading&&!m.retiring&&outdated(m));
 if(!choices.length){toast('当前没有可自动升级的在线旧版 Agent');return}
 showModal('批量升级 Agent',`<p>目标版本 v${esc(state.panelVersion)}。按节点分别提交普通升级，保留配对并更新上报地址。Core 与 CLI 仅在版本较低或缺失时更新，可能同时短暂重连。</p>
 <div id="upgradeList">${choices.map(m=>`<label class="check-item"><input type="checkbox" value="${esc(m.id)}"> ${esc(m.name)} · ${esc(m.agent_version)}</label>`).join('')}</div>
 <div class="form-actions">${btn('close','取消')+btn('op-upgrades','确认所选节点','','')}</div>`);
}
async function upgradeSelected(d){
 const items=$$('#upgradeList input:checked',d).map(el=>machine(el.value));
 if(!items.length)throw Error('请先勾选节点');
 if(!confirm(items.map(m=>m.name+' → '+(m.upgrade_url||'未配置')).join('\n')+'\n确认下发 '+items.length+' 台升级？'))return;
 const box=$('#upgradeList',d);
 box.innerHTML=table(['节点','提交状态'],items.map(m=>[esc(m.name),'等待提交']));
 $('[data-action=op-upgrades]',d).remove();
 for(const [j,m] of items.entries()){
   if(!d.open)break;
   const cell=$$('tbody tr',box)[j].cells[1];cell.textContent='提交中';
   try{
      await send('machines/'+m.id+'/actions',{action:'upgrade_agent',version:state.panelVersion,force:false});
      cell.innerHTML=link('nodes/'+m.id+'/activity','已提交 · 查看回执');
   }catch(e){cell.textContent=e.message}
 }
}

