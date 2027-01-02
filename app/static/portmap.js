'use strict';
// Port mapping uses the existing UI components, with an independent filter state.
const mapScopes={vpn:'仅当前虚拟网络',both:'虚拟网络和公网',public:'仅公网入口',lan:'仅物理局域网',local:'仅本机'};
const mapKinds={external:'外部服务',virtual:'同网络的虚拟节点',lan:'物理局域网服务',local:'本机回环服务'};
const mapProto={tcp:'TCP',udp:'UDP',both:'TCP + UDP'};
const mapStates={running:'运行中',pending:'等待同步',paused:'已停用',quota:'配额暂停',error:'异常',offline:'节点离线'};
const mapFilters={network:'',machine:'',q:'',state:'',scope:'',proto:'',sort:'latest',page:0};
let mapPageKey=null;
const mapRules=()=>state.mappings?.rules||[];
const mapNode=id=>state.mappings?.nodes?.[id];
const mapFind=id=>mapRules().find(x=>x.id===id);
const mapPublic=f=>['both','public'].includes(f.scope);
const mapWrite=f=>owner()||(admin()&&f.scope==='vpn'&&f.kind==='external');
const mapTotal=(f,p='')=>(f.report[p+'up']||0)+(f.report[p+'down']||0);
const mapRange=(n,count)=>String(n)+(count>1?'–'+(Number(n)+count-1):'');
function mapStatus(f){
 const m=machine(f.machine_id),n=mapNode(f.machine_id),r=f.report;
 if(!m||m.agent_status!=='online')return 'offline';
 if(!f.bound||!n?.settings.enabled||!f.enabled)return 'paused';
 if(r.revision!==n.revision||!r.last_seen)return 'pending';
 return r.state==='running'&&r.last_error?'error':r.state||'pending';
}
function mapEntry(f){
 const a=[];
 if(['vpn','both'].includes(f.scope))a.push(f.ip+':'+mapRange(f.port,f.count));
 if(mapPublic(f))a.push((f.bind||'公网入口')+':'+mapRange(f.outer||f.port,f.count));
 if(f.scope==='local'||f.scope==='lan')a.push((f.scope==='local'?'127.0.0.1':f.bind||'局域网入口')+':'+mapRange(f.port,f.count));
 return a;
}
const mapDest=f=>f.target?f.target+':'+mapRange(f.dest,f.count):'仅管理员可见';
const mapBtn=(id,t,arg='',cls='secondary small')=>btn('map-'+id,t,arg,cls);
const mapCheck=(k,t,on=false)=>`<label class="check-item"><input type="checkbox" name="${k}" ${on?'checked':''}>${esc(t)}</label>`;
const mapNum=(k,labelText,val,min,max,placeholder='',required=false)=>field(k,labelText,val??'',`type="number" step="1" min="${min}" max="${max}" placeholder="${esc(placeholder)}" ${required?'required':''}`);
function mapTools(f){
 const tools=[];
 if(admin())tools.push(mapBtn('address','复制地址',f.id));
 if(mapWrite(f))tools.push(mapBtn('edit','编辑',f.id,'soft small'),mapBtn('clone','复制规则',f.id),
   mapBtn(f.enabled?'disable':'enable',f.enabled?'停用':'启用',f.id),mapBtn('delete','删除',f.id,'danger small'));
 return `<div class="actions">${tools.join('')}</div>`;
}
function mappingPage(sub,key){
 if(sub==='detail')return mapDetail(mapFind(key));
 const scope=(sub||'')+'/'+(key||'');
 if(mapPageKey!==scope){
    Object.assign(mapFilters,{machine:sub==='node'?key:'',network:sub==='network'?key:'',q:'',scope:'',proto:'',state:'',page:0});
    mapPageKey=scope;
 }
 const f=mapFilters;
 const filter=(k,t,items)=>select(k,t,[['','全部'],...items],f[k]).replace(' required','');
 const tools=admin()?((owner()?mapBtn('settings','节点权限','','secondary'):'')+mapBtn('batch','批量添加','','secondary')+mapBtn('new','新增映射','','')):'';
 return head('端口映射','在转发节点上运行。保存后经心跳同步，不重启 EasyTier Core。',tools)+
 `<div id="mapMetrics">${mapMetrics()}</div>
 <section class="panel">
 <div class="map-filters" id="mapFilters">
 ${field('q','搜索',f.q,'placeholder="名称、IP、端口或域名" autocomplete="off"')}
 ${filter('network','主网络',state.networks.map(x=>[x.id,x.name]))}
 ${filter('machine','转发节点',state.machines.map(x=>[x.id,x.name]))}
 ${filter('proto','协议',Object.entries(mapProto))}
 ${filter('scope','访问范围',[['exposed','所有含公网入口的规则'],...Object.entries(mapScopes)])}
 ${filter('state','运行状态',Object.entries(mapStates))}
 ${select('sort','排序',[['latest','最近添加'],['name','名称'],['port','监听端口'],['active','当前连接数 ↓'],['total','累计流量 ↓'],['month','本月流量 ↓'],['rate','实时速率 ↓']],f.sort)}
 <div class="actions">${mapBtn('clear','重置')+mapBtn('exposed','公网入口')}</div></div>
 <div id="mapRows">${mapRows()}</div></section>`;
}
function mapMetrics(){
 const list=mapRules(),count=s=>list.filter(r=>mapStatus(r)===s).length;
 return `<div class="metrics">${metric('映射规则',list.length,'mappings',Object.keys(state.mappings.nodes).length+' 台节点已上报能力')+
 metric('运行中',count('running'),'online','当前连接 '+list.reduce((n,r)=>n+(mapStatus(r)==='running'?r.report.active||0:0),0))+
 metric('需要关注',count('error')+count('quota')+count('offline'),'activity','异常、离线或配额暂停')+
 metric('含公网入口',list.filter(mapPublic).length,'networks','含停用的规则')}</div>`;
}
function mapRows(){
 const f=mapFilters;
 const list=mapRules().filter(r=>{
    const q=f.q.trim().toLowerCase();
    return (!f.network||r.network===f.network)&&(!f.machine||r.machine_id===f.machine)&&
      (!f.scope||(f.scope==='exposed'?mapPublic(r):f.scope===r.scope))&&
      (!f.state||mapStatus(r)===f.state)&&(!f.proto||r.proto===f.proto||(r.proto==='both'&&f.proto!=='both'))&&
      (!q||[r.name,r.note,machine(r.machine_id)?.name,network(r.network)?.name,...mapEntry(r),mapDest(r)].join(' ').toLowerCase().includes(q));
 });
 const value=r=>({total:mapTotal(r),month:mapTotal(r,'month_'),port:-r.port,active:r.report.active,rate:(r.report.up_rate||0)+(r.report.down_rate||0)})[f.sort]||0;
 if(f.sort!=='latest')list.sort((a,b)=>f.sort==='name'?a.name.localeCompare(b.name,'zh-CN',{numeric:true}):value(b)-value(a));
 const pages=Math.max(1,Math.ceil(list.length/25));
 f.page=Math.max(0,Math.min(pages-1,f.page));
 const node=mapNode(f.machine),settings=node?.settings;
 const hint=f.machine?(!node?'节点尚未上报能力，请升级 Agent 至 v1.2.0 后等待心跳。':(settings.enabled?'转发已启用':'转发已关闭')+' · '+(settings.public?'允许公网入口':'禁止公网入口')+' · 上限 '+settings.max_rules+' 条'):'默认禁止公网。首次使用请由 Owner 在「节点权限」开启转发。';
 const batch=admin()?mapBtn('bulk-enable','启用')+mapBtn('bulk-disable','停用')+mapBtn('bulk-clone','批量复制')+mapBtn('bulk-delete','批量删除','','danger small'):'';
 return `<p class="hint">${esc(hint)}</p><div class="row"><div class="actions">${batch?mapCheck('mapAll','选择本页')+batch:''}</div>
 <div class="actions">共 ${list.length} 条 · ${f.page+1}/${pages} ${pages>1?mapBtn('prev','上一页')+mapBtn('next','下一页'):''}</div></div>`+
 table(['映射 / 网络','入口 / 协议','实际目标','访问范围','状态','连接 / 本月','操作'],list.slice(f.page*25,f.page*25+25).map(r=>{
   const s=mapStatus(r),v=r.report;
   return [
    `<div class="actions">${mapWrite(r)?'<input type="checkbox" name="mapPick" aria-label="选择规则" value="'+esc(r.id)+'">':''}${link('mappings/detail/'+r.id,r.name)}</div><small>${esc(network(r.network)?.name)} · ${esc(machine(r.machine_id)?.name)}</small>`,
    mapEntry(r).map(esc).join('<br>')+'<small>'+esc(mapProto[r.proto])+'</small>',esc(mapDest(r)),
    `<span class="${mapPublic(r)?'hot':''}">${esc(mapScopes[r.scope])}</span>`,
    badge(mapStates[s])+`<small class="hot">${esc(v.error||v.last_error||'')}</small>`,
    `${s==='running'?v.active||0:'—'} · ${fmt(mapTotal(r,'month_'))}<small>↑ ${fmt(v.up_rate)}/s　↓ ${fmt(v.down_rate)}/s</small>`,
    mapTools(r)];
 }),'未找到映射。请检查筛选条件，或通过「节点权限」启用后添加。');
}
function mapDetail(f){
 if(!f)return empty('该映射已删除或不可用',link('mappings','返回列表'));
 const r=f.report,s=mapStatus(f);
 const samples=state.mappings.samples||[],rows=[];
 for(let i=0;i<samples.length-1;i++){
    const a=samples[i],b=samples[i+1];
    rows.push({hour:new Date(a.stamp*1000).toISOString(),rx:Math.max(0,a.down-b.down),tx:Math.max(0,a.up-b.up)});
 }
 const allowed=[...(f.sources||[]),...(f.peers||[]).map(id=>state.instances.find(x=>x.id===id&&x.bound)?.reserved_ip||'已解绑')].join('、');
 return crumb(['mappings','端口映射'],['mappings/detail/'+f.id,f.name])+head(f.name,machine(f.machine_id)?.name+' · '+network(f.network)?.name,mapTools(f))+
 `<div class="metrics">${metric('当前连接',s==='running'?r.active||0:'—','online','历史峰值 '+(r.peak||0))+metric('今日流量',fmt(mapTotal(f,'day_')),'traffic','UTC 计量')+
 metric('本月流量',fmt(mapTotal(f,'month_')),'networks',f.quota_mib?'上限 '+fmt(f.quota_mib*1048576):'')+metric('累计流量',fmt(mapTotal(f)),'incoming','接入 '+(r.accepted||0)+' · 拒绝 '+(r.denied||0))}</div>
 <div class="split"><section class="panel">${panelHead('转发路径',mapStates[s],badge(mapProto[f.proto]))}
 <p>${esc(mapEntry(f).join(' / '))} → ${esc(mapDest(f))}</p><p>${esc(mapScopes[f.scope])} · ${esc(f.note)}</p>
 ${admin()?'<p>内网来源 '+esc(allowed||'默认')+' · 公网来源 '+esc((f.outside||[]).join('、')||'未指定')+'</p>':''}
 <p class="hot">${esc(r.error||r.last_error||'')}</p><div class="actions">${mapWrite(f)&&f.enabled?mapBtn('probe','检测目标',f.id):''} ${esc(f.pending?'等待节点检测':r.test||'')}</div>
 <small>检测端口段的首个端口。UDP 只核对路由，双协议检测 TCP。最近上报 ${r.last_seen?date(r.last_seen*1000):'—'}</small></section>
 <section class="panel">${panelHead('实时连接','↑ '+fmt(r.up_rate)+'/s　↓ '+fmt(r.down_rate)+'/s · 最近一次心跳，最多显示 20 条')}
 ${(r.clients||[]).map(c=>'<p>'+esc(c)+'</p>').join('')||'<p>暂无可显示的连接</p>'}</section></div>
 ${admin()?'<section class="panel">'+panelHead('流量趋势','每五分钟保留最新活动采样，展示最近 288 个采样间隔，独立于隧道统计。')+plot(rows.reverse(),false)+'</section><section class="panel">'+panelHead('访问记录','最近 80 条采样事件，不记录业务内容。')+table(['时间','来源','事件'],(state.mappings.events||[]).map(x=>[date(x.stamp*1000),esc(x.source||'—'),esc(x.action)]))+'</section>':''}`;
}


function mappingSettings(mid){
 const machines=state.machines.filter(m=>mapNode(m.id));
 if(!machines.length)throw Error('尚无支持端口映射的节点，请升级 Agent 并等待首次心跳');
 const id=machines.find(m=>m.id===mid)?.id||machines[0].id;
 const n=mapNode(id),c=n.settings;
 modalForm('节点权限','mapSettings',
 select('mid','转发节点',machines.map(m=>[m.id,m.name]),id)+
 `<p>关闭总开关或收回一项授权后，相关监听和连接将在同步时关闭。修改权限不会删除规则。</p>
 <div class="check-grid">${[['enabled','启用端口映射'],['public','允许公网入口'],['external','允许外部目标'],['lan','允许物理局域网'],['local','允许本机服务']].map(([k,t])=>mapCheck(k,t,c[k])).join('')}</div>
 <div class="form-grid">${mapNum('max_rules','最多规则',c.max_rules,1,128,'',true)+mapNum('max_connections','节点总并发',c.max_connections,1,4096,'',true)}</div>
 <p class="hint">请仅授权可信服务。公网入口需要自行检查安全组和主机防火墙，面板不会自动放行。外部目标也需要独立保护。</p>`,'保存权限',id);
 $('dialog[open] #mapSettings').elements.mid.onchange=e=>mappingSettings(e.target.value);
}
function mapPeers(i){
 return state.instances.filter(x=>x.id!==i.id&&x.network_id===i.network_id&&x.bound&&x.reserved_ip)
   .map(x=>[x.id,(machine(x.machine_id)?.name||x.instance_name)+' · '+x.reserved_ip.split('/')[0]]);
}
function mapEditor(original=null,clone=false,batch=false,iid=''){
 const r=original||{},edit=!!original&&!clone;
 const all=state.instances.filter(x=>x.bound&&x.reserved_ip&&mapNode(x.machine_id));
 const opts=all.map(x=>[x.id,[network(x.network_id)?.name,machine(x.machine_id)?.name,x.reserved_ip.split('/')[0]].join(' · ')]);
 const i=all.find(x=>x.id===(iid||r.iid))||all.find(x=>(!mapFilters.machine||x.machine_id===mapFilters.machine)&&(!mapFilters.network||x.network_id===mapFilters.network))||all[0];
 if(!i||edit&&i.id!==r.iid)throw Error('请先升级节点 Agent，绑定固定虚拟 IP 并等待首次心跳');
 const node=mapNode(i.machine_id),peers=mapPeers(i);
 for(const stale of r.peers||[])if(!peers.some(([key])=>key===stale))peers.push([stale,'已解绑 · 请重新选择或明确移除']);
 const list=(name,title,values,placeholder)=>`<label class="field">${title}<textarea name="${name}" rows="2" placeholder="${placeholder}">${esc((values||[]).join('\n'))}</textarea></label>`;
 const kind=r.kind||'external',scope=r.scope||'vpn';
 const single=field('name','名称',clone?r.name+' 副本':r.name,'required maxlength="60"')+
  select('proto','协议',Object.entries(mapProto),r.proto||'tcp')+
  mapNum('port','监听起始端口',clone?'':r.port,1,65535,'例如 2222',true)+mapNum('dest','目标起始端口',r.dest,1,65535,'例如 22',true)+
  mapNum('count','连续端口数量',r.count,1,64,'默认 1，最多 64')+
  `<div data-map="host">${field('target','目标 IPv4 或域名',kind==='virtual'?'':r.target,'required maxlength="253" placeholder="service.example.com"')}</div>
    <div data-map="peer">${select('target_id','目标成员',[['','请选择'],...peers],r.target_id||'')}</div>`;
 const multi=`<label class="field span2">每行一条，按顺序填写名称、协议、监听端口、目标地址、目标端口、端口数量（选填）<textarea name="rows" rows="5" required placeholder="站点 A,tcp,8080,service.example.com,80&#10;站点 B,udp,9000,service.example.com,9000,3"></textarea></label>`;
 const scoped=Object.entries(mapScopes).filter(([v])=>owner()||v==='vpn');
 const kinds=Object.entries(mapKinds).filter(([v])=>(owner()||v==='external')&&(!batch||v!=='virtual'));
 modalForm(batch?'批量添加':edit?'编辑映射':clone?'复制规则':'新增映射','mapForm',
 `<div class="form-grid"><div class="span2">${select('iid','主网络 · 转发节点 · 虚拟 IP',edit?opts.filter(x=>x[0]===i.id):opts,i.id)}</div>
  ${select('scope','访问范围',scoped,scope)+select('kind','目标类型',kinds,kind)}
  ${batch?multi:single}
  <div data-map="bind">${field('bind','物理网卡 IPv4',r.bind,'list="mapAddresses" placeholder="请选择或输入本机网卡地址" required')}
  <datalist id="mapAddresses">${node.interfaces.map(a=>'<option value="'+esc(a)+'"></option>').join('')}</datalist></div>
  ${!batch?'<div data-map="outer">'+mapNum('outer','公网入口起始端口',clone?'':r.outer,1,65535,'留空与监听端口相同')+'</div>':''}
  <div data-map="sources" class="span2">${list('sources','内网来源白名单',r.sources,'每行一个 IP 或 CIDR，虚拟网络留空允许本网，物理局域网必填')}</div>
  <div data-map="members" class="span2"><details ${r.peers?.length?'open':''}><summary>仅允许指定成员 · 与内网来源白名单二选一</summary>
  ${peers.map(([id,t])=>`<label class="check-item"><input type="checkbox" name="peers" value="${esc(id)}" ${r.peers?.includes(id)?'checked':''}>${esc(t)}</label>`).join('')||'<p>请先添加其他网络成员。</p>'}</details></div>
  <div data-map="outside" class="span2">${list('outside','公网来源白名单',r.outside,'每行一个 IP 或 CIDR，留空允许所有可达来源')}
  <p class="hot">将通过指定物理网卡提供服务。云服务器请填写实际网卡地址，必要时另行配置 NAT 和安全组。</p></div>
  <div class="span2">${field('note','备注（可空）',r.note,'maxlength="240"')}</div></div>
  <details><summary>连接、限速及流量配额</summary><div class="form-grid">${[
    ['connections','最大并发',1,4096,64],['opens','每分钟新连接',1,10000,120],['timeout','连接超时（秒）',1,60,8],['idle','空闲超时（秒）',5,86400,300],
    ['up_kib','上行 KiB/s',0,1048576,'不限'],['down_kib','下行 KiB/s',0,1048576,'不限'],['quota_mib','月度双向配额 MiB',0,100000000,'不限']
  ].map(([k,t,low,hi,def])=>mapNum(k,t,r[k],low,hi,'默认 '+def)).join('')}</div><p>上行指客户端发往服务端的数据。每条规则的多个端口共享限额，配额用尽时暂停，次月 UTC 自动恢复。</p></details>
  ${mapCheck('enabled','启用规则',r.enabled??true)}
  <p class="hint">${node.settings.enabled?'端口段按偏移一一对应。保存时将检查地址、端口和授权。':'此节点总开关已关闭，请由 Owner 在「节点权限」启用。'}</p>`,
  '预览并保存',edit?r.id:'');
 const form=$('dialog[open] #mapForm'),el=form.elements;
 const update=()=>{
   const s=el.scope.value,k=el.kind.value;
   const vpn=['vpn','both'].includes(s),external=['public','both'].includes(s);
   const display={bind:s==='lan'||external,host:k!=='virtual',peer:k==='virtual',outer:s==='both',outside:external,members:vpn,sources:vpn||s==='lan'};
   for(const block of $$('[data-map]',form)){
     block.hidden=!display[block.dataset.map];
     for(const x of $$('input,select,textarea',block))x.disabled=block.hidden;
   }
 };
 el.kind.onchange=el.scope.onchange=update;
 el.iid.onchange=()=>{
   const inst=state.instances.find(x=>x.id===el.iid.value);
   const names=mapPeers(inst);
   if(el.target_id)el.target_id.innerHTML='<option value="">请选择</option>'+names.map(([id,t])=>`<option value="${esc(id)}">${esc(t)}</option>`).join('');
   $('[data-map="members"] details',form).innerHTML='<summary>仅允许指定成员</summary>'+names.map(([id,t])=>`<label class="check-item"><input type="checkbox" name="peers" value="${esc(id)}">${esc(t)}</label>`).join('');
   $('#mapAddresses',form).innerHTML=mapNode(inst.machine_id).interfaces.map(a=>'<option value="'+esc(a)+'"></option>').join('');
   for(const name of ['sources','outside','bind'])el[name].value='';
   update();
 };
 update();
}
function mapPreview(list){
 const lines=list.map(x=>x.name+' · '+mapProto[x.proto]+' · '+mapScopes[x.scope]+' · '+mapEntry(x).join(' / ')+' → '+mapDest(x));
 return confirm('将保存 '+list.length+' 条映射，修改的监听会断开现有连接。\n'+lines.join('\n'));
}
async function mapCommit(machine_id,op,values,publicRisk=false){
 const node=mapNode(machine_id);
 if(!node)throw Error('节点能力已变化，请刷新页面');
 if(publicRisk&&!confirm('此操作涉及公网入口，可能向互联网开放服务。确认已核对监听网卡、端口、来源白名单和目标权限？'))return false;
 await send('mappings',{machine_id,revision:node.revision,op,confirm_public:!!publicRisk,...values});
 closeModal();dirty=false;
 if(op==='delete'&&state.path[1]==='detail')navigate('mappings');
 else await reload();
 toast('已保存，等待节点心跳确认');
 return true;
}
async function mapSubmit(form,fd,v){
 if(form.id==='mapSettings'){
   const settings={};
   for(const k of ['enabled','public','external','lan','local'])settings[k]=fd.has(k);
   for(const k of ['max_connections','max_rules'])settings[k]=Number(v[k]);
   return mapCommit(v.mid,'settings',{settings},settings.public);
 }
 const i=state.instances.find(x=>x.id===v.iid);
 const old=mapFind(form.dataset.item);
 if(old&&(old.peers.length||old.sources.length)&&!fd.has('peers')&&!(v.sources||'').trim()&&['vpn','both','lan'].includes(v.scope)&&
    !confirm('当前将移除内网来源白名单。确认允许整个虚拟网络访问？'))return;
 const parse=s=>(s||'').trim().split(/[\s,，]+/).filter(Boolean);
 const common={iid:i.id,ip:i.reserved_ip.split('/')[0],scope:v.scope,kind:v.kind,bind:v.bind||'',target_id:v.target_id,
    enabled:fd.has('enabled'),note:v.note,peers:fd.getAll('peers'),sources:parse(v.sources),outside:parse(v.outside)};
 for(const k of ['connections','opens','timeout','idle','down_kib','up_kib','quota_mib'])if(v[k])common[k]=Number(v[k]);
 let rules;
 if(v.rows!=null){
    rules=v.rows.split(/\r?\n/).map(s=>s.trim()).filter(Boolean).map((s,j)=>{
      const a=s.split(/[,，]/).map(c=>c.trim());
      if(a.length<5||a.length>6)throw Error('第 '+(j+1)+' 行格式错误');
      return {...common,name:a[0],proto:a[1].toLowerCase(),port:Number(a[2]),target:a[3],dest:Number(a[4]),count:Number(a[5]||1)};
    });
 }else{
   const target=v.kind==='virtual'?state.instances.find(x=>x.id===v.target_id)?.reserved_ip.split('/')[0]:v.target;
   rules=[{...common,id:form.dataset.item||undefined,name:v.name,proto:v.proto,port:Number(v.port),outer:Number(v.outer||v.port),
      dest:Number(v.dest),count:Number(v.count||1),target}];
 }
 if(!rules.length||rules.length>64)throw Error('每次提交 1 至 64 条规则');
 if(mapPreview(rules))await mapCommit(i.machine_id,'save',{rules},rules.some(mapPublic));
}
async function mappingAction(a,id){
 if(a==='settings')return mappingSettings(mapFilters.machine);
 if(a==='new'||a==='batch')return mapEditor(null,false,a==='batch');
 if(a==='clear'||a==='exposed'){
   mapPageKey=null;
   if(state.path[1]){mapPageKey='/';navigate('mappings')}
   Object.assign(mapFilters,{machine:'',network:'',q:'',scope:a==='exposed'?'exposed':'',proto:'',state:'',sort:'latest',page:0});
   if(!state.path[1]){mapPageKey='/';render()}
   return;
 }
 if(a==='next'||a==='prev'){mapFilters.page+=a==='next'?1:-1;$('#mapRows').innerHTML=mapRows();return}
 const r=mapFind(id);
 if(a==='edit'||a==='clone')return mapEditor(r,a==='clone');
 if(a==='address')return copyPrivate(mapEntry(r).join('\n'));
 const list=a.startsWith('bulk-')?$$('[name="mapPick"]:checked').map(el=>mapFind(el.value)):[r];
 a=a.replace('bulk-','');
 if(!list.length||list.some(x=>!x))throw Error('请先选择本页规则');
 const mid=list[0].machine_id;
 if(list.some(x=>x.machine_id!==mid))throw Error('批量操作请选择同一节点的规则');
 if(a==='clone'){
   const offset=prompt('复制到相同节点，新的监听端口增加多少？例如 1000','1000');
   if(offset===null)return;
   if(!/^-?[1-9]\d{0,4}$/.test(offset))throw Error('请输入非零整数');
   const rules=list.map(x=>({...x,id:undefined,port:x.port+Number(offset),outer:x.outer+Number(offset),name:x.name+' 副本'}));
   if(mapPreview(rules))await mapCommit(mid,'save',{rules},rules.some(mapPublic));
   return;
 }
 if(a==='delete'&&!confirm('永久删除 '+list.length+' 条规则及其统计和日志？'))return;
 if(a==='enable'&&!mapPreview(list))return;
 await mapCommit(mid,a,{ids:list.map(x=>x.id)},a==='enable'&&list.some(mapPublic));
}
function mapInput(el){
 if(el.closest?.('#mapFilters')){
    mapFilters[el.name]=el.value;mapFilters.page=0;
    $('#mapRows').innerHTML=mapRows();return true;
 }
 if(el.name==='mapAll'){
    for(const input of $$('[name="mapPick"]'))input.checked=el.checked;
    return true;
 }
 return el.name==='mapPick';
}

