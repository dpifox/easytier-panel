'use strict';
// A diagnostic view always describes traffic from one observer to one peer.
const dg={route:'',hours:24,start:0,end:0,kind:'',page:0,metric:'mode',point:0};
const dgTabs=[['','实时排名'],['node','节点趋势'],['pair','链路详情'],['events','切换日志'],['watch','关键链路'],['matrix','连接矩阵'],['relay','中继负载']];
const dgPath=(v,a='',b='')=>'quality'+(v?'/diag/'+v:'')+(a?'/'+a:'')+(b?'/'+b:'');
const dgName=a=>health().nodes[a]?.name||'已解绑';
const dgTime=t=>date(t*1000);
const dgPct=(n,total)=>total?(n*100/total).toFixed(1)+'%':'—';
const dgBtn=(k,t,id='',style='secondary small')=>btn('dg-'+k,t,id,style);
const dgMode=c=>!c?'暂无上报':c.mode==='relay'?'中继'+(c.via?' · '+c.via:''):c.mode==='p2p'?'直连':'未见路由';
const dgTag=c=>`<span class="dg-tag ${c?.mode==='p2p'?'dg-ok':c?.mode==='relay'?'dg-warn':''}">${esc(dgMode(c))}</span>`;
const dgLink=(a,b,text='链路详情')=>link(dgPath('pair',a,b),text);
const dgChoices=()=>Object.values(health().nodes);
const dgLabel=i=>[i.name,i.virtual_ipv4||'未分配',network(i.network_id)?.name].join(' · ');
const dgOptions=items=>items.map(i=>[i.id,dgLabel(i)]);
const dgSelect=(key,t,opts,val)=>select(key,t,opts,val).replace(' required','');
const dgMinutes=n=>n==null?'—':n<60?n+' 秒':n<3600?(n/60).toFixed(1)+' 分钟':(n/3600).toFixed(1)+' 小时';
function dgNav(v='',a='',b=''){
 const items=dgChoices(),src=health().nodes[a],id=src?.id||items[0]?.id;
 const target=b||items.find(i=>i.id!==id&&i.network_id===health().nodes[id]?.network_id)?.id;
 return '<div class="tabs dg-tabs">'+dgTabs.map(([key,title])=>{
   const first=['node','pair','relay','events'].includes(key)?id:key==='matrix'?(src?.network_id||state.networks[0]?.id):'';
   const base=key==='events'&&!a?'':first;
   return link(dgPath(key,base,key==='pair'?target:key==='events'?b:''),title,key===v?'active':'');
 }).join('')+'</div>';
}
function dgRequest(path){
 const [, ,view,a='',b='']=path;
 const route=path.join('/');
 if(dg.route!==route)Object.assign(dg,{route,kind:'',page:0,point:0});
 const now=Math.floor(Date.now()/1000);
 const args={view,metric:dg.metric,kind:dg.kind,page:dg.page};
 if(view==='matrix')args.network=a;
 else Object.assign(args,{a,b});
 if(dg.hours)args.start=now-dg.hours*3600;
 else Object.assign(args,{start:dg.start,end:dg.end});
 if(dg.point&&dg.point>=Number(args.start))args.point=dg.point;else dg.point=0;
 return '/api/diagnostics?'+Object.entries(args).map(([k,v])=>k+'='+encodeURIComponent(v)).join('&');
}
function dgPicker(view,a,b){
 const choices=dgChoices(),source=health().nodes[a],time=['node','pair','events','relay'].includes(view);
 const opts=dgOptions(choices),targets=dgOptions(choices.filter(x=>x.network_id===source?.network_id&&x.id!==a));
 let html='';
 if(time){
    html+=dgSelect('a','观察节点',[[ '',view==='events'?'全部节点':'请选择节点'],...opts],a);
    if(view==='events'||view==='pair')html+=dgSelect('b','目标节点',[['',view==='events'?'全部对端':'请选择对端'],...targets],b);
 }
 if(view==='matrix')html=dgSelect('network','主网络',state.networks.map(n=>[n.id,n.name]),a)+dgSelect('metric','显示内容',
    [['mode','当前路径'],['lat','当前延迟'],['loss','当前丢包'],['rate','24 小时直连保持率'],['switches','24 小时路径切换次数']],dg.metric);
 if(time){
    html+=dgSelect('hours','时间范围',[[1,'最近 1 小时'],[6,'最近 6 小时'],[24,'最近 24 小时'],[168,'最近 7 天'],[720,'最近 30 天'],[0,'自定义']].map(([k,t])=>[String(k),t]),String(dg.hours));
    if(!dg.hours)html+=dgBtn('range','选择时间');
 }
 if(view==='events')html+=dgSelect('kind','事件类别',Object.entries({'':'全部类别',path:'路径切换',lost:'路由消失',return:'路由恢复',nat:'NAT 变化',ip:'上报 IP 变化',gap:'心跳恢复',config:'配置下发',core:'Core 状态',alert:'异常',recover:'恢复',probe:'主动检测'}),dg.kind);
 if(view==='pair'&&a&&b)html+=link(dgPath('pair',b,a),'交换方向','btn secondary small');
 return html?'<div id="dgPick" class="dg-pick">'+html+'</div>':'';
}
function dgChart(title,rows,key,format,limit=0,point=false){
 const valid=rows.filter(x=>x[key]!=null),d=state.diag;
 if(!valid.length)return '<div class="dg-plot"><b>'+esc(title)+'</b><p class="hint">所选时段暂无有效测量</p></div>';
 const h=94,w=940,max=limit||Math.max(.01,...valid.map(x=>x[key])),span=d.end-d.start;
 const period=key==='rate'||key==='n'||key==='pct'?300:rows.some((r,i)=>i&&r.t-rows[i-1].t<300)?60:300;
 const bars=new Map();
 for(const r of valid){
   const x=Math.min(w-2,Math.max(0,Math.floor((r.t-d.start)*w/span)));
   const last=bars.get(x);
   if(!last||(key==='rate'?r[key]<last[key]:r[key]>last[key]))bars.set(x,r);
 }
 const pretty=r=>[dgTime(r.at||r.t),format(r[key]),r.mode?dgMode(r):'',key==='rate'?r.d+' 直连 / '+r.n+' 有效对端':''].filter(Boolean).join(' · ');
 const body=[...bars].map(([x,r])=>{
    const size=Math.min(w-x,Math.max(1,period*w/span*.9));
    const amplitude=Math.max(2,Math.min(h,r[key]*h/max)),hint=esc(pretty(r));
    const attrs=point?' data-action="dg-point" data-id="'+r.t+'"':'';
    return `<g${attrs} data-msg="${hint}"><title>${hint}</title><rect class="dg-bar ${r.mode==='relay'?'dg-amber':''}" x="${x}" y="${h-amplitude}" width="${size}" height="${amplitude}"/><rect fill="transparent" x="${x}" width="${Math.max(2,size)}" height="${h}"/></g>`;
 }).join('');
 return `<div class="dg-plot"><div class="row"><b>${esc(title)}</b><small>上限 ${esc(format(max))}</small></div>
 <svg role="img" aria-label="${esc(title)}" viewBox="0 0 940 96" preserveAspectRatio="none"><path d="M0 47H940M0 94H940" stroke="var(--line)" stroke-dasharray="4 4"/>${body}</svg>
 <div class="row"><small>${esc(dgTime(d.start))}</small><small>${esc(dgTime(d.end))}</small></div>
 <small class="dg-hover">${esc(pretty(valid.at(-1)))}</small></div>`;
}
function dgTimeline(rows){
 const d=state.diag,span=d.end-d.start;
 if(!rows.length)return '';
 const blocks=[];
 for(const r of rows){
   const last=blocks.at(-1);
   if(last&&last.mode===r.mode&&last.via===r.via&&r.t-last.until<=d.interval)Object.assign(last,{t:r.t,until:r.at});
   else blocks.push({...r,from:r.t,until:r.at});
 }
 return `<div class="dg-plot"><b>路径时间轴</b><svg class="dg-strip" viewBox="0 0 940 20" preserveAspectRatio="none">${blocks.map(r=>{
 const msg=esc(dgTime(r.from)+' — '+dgTime(r.until)+' · '+dgMode(r));
 return `<rect data-msg="${msg}" x="${Math.max(0,940*(r.from-d.start)/span)}" y="2" height="16" width="${Math.max(1,940*(r.until-r.from)/span)}" fill="${r.mode==='p2p'?'var(--green)':r.mode==='relay'?'#e29a32':'var(--muted)'}"><title>${msg}</title></rect>`;
 }).join('')}</svg><small class="dg-hover">绿为直连，橙为中继，灰为未见路由，空白表示缺少采样。记录每次拓扑上报观察到的变化。</small></div>`;
}
function dgEvents(full=false){
 const list=state.diag.events||[];
 return '<section class="panel">'+panelHead('连接事件','按观察节点记录，时间为面板收到上报的时间。',full?'':link(dgPath('events',state.path[3],state.path[4]),'更多 →'))+
 table(['时间','观察节点','目标节点','变化'],list.slice(0,full?50:8).map(e=>[
   esc(dgTime(e.stamp)),link(dgPath('node',e.a),dgName(e.a)),e.b?dgLink(e.a,e.b,dgName(e.b)):'本机',
   e.kind==='alert'?'<span class="hot">'+esc(e.description)+'</span>':esc(e.description)]),'这段时间没有记录到变化')+
 (full?dgPager(list.length>50):'')+'</section>';
}
function dgPager(more){
 return '<div class="actions pagebar">'+(dg.page?dgBtn('prev','上一页'):'')+'第 '+(dg.page+1)+' 页'+(more?dgBtn('next','下一页'):'')+'</div>';
}
function dgAlerts(a,b){
 const rows=(health().alerts||[]).filter(x=>(!a||a===x.a)&&(!b||!x.b||x.b===b));
 if(!rows.length)return '';
 const hints={delay:'对比下一跳和以往延迟，检查线路绕行或带宽占用。',loss:'对照主动检测和同时段流量，检查出口拥塞。',drop:'检查源节点的出口、NAT 和配置变更记录。',load:'检查共用的出口带宽及涉及的连接。',switches:'核对 NAT 变化、打洞策略和两端重启记录。',relay:'核对双方的 NAT、自动打洞设置及中继路径。',gateway:'优先确认下方受影响的网段能否正常访问。'};
 return '<section class="panel">'+panelHead('当前异常','根据连续样本提示排查方向，需结合实际线路确认。')+
 table(['开始','链路','异常','建议'],rows.map(x=>[esc(dgTime(x.since)),x.b?dgLink(x.a,x.b,dgName(x.a)+' → '+dgName(x.b)):link(dgPath(x.reason==='load'?'relay':'node',x.a),dgName(x.a)),esc(x.title+' · '+x.detail),esc(hints[x.reason])]))+'</section>';
}
function dgNode(a){
 if(!a)return empty('请选择已绑定网络的节点');
 const d=state.diag,rows=d.series.map(x=>({...x,rate:x.n?x.d*100/x.n:null})),valid=rows.filter(x=>x.n);
 const sum=k=>rows.reduce((n,x)=>n+x[k],0),items=Object.entries(d.live[a]||{});
 const active=items.filter(([,c])=>c.mode!=='missing'),direct=active.filter(([,c])=>c.mode==='p2p').length;
 const metrics=metric('当前直连率',dgPct(direct,active.length),'quality',direct+' 直连 / '+active.length+' 有效对端')+
 metric('区间直连率',dgPct(sum('sd'),sum('sn')),'activity','按有效对端样本加权')+
 metric('最低直连率',valid.length?Math.min(...valid.map(x=>x.rate)).toFixed(1)+'%':'—','traffic','按 5 分钟末次有效快照')+
 metric('路径切换',valid.length?sum('sw'):'—','networks','含中继下一跳改变');
 return '<div class="metrics">'+metrics+'</div>'+dgAlerts(a)+
 '<section class="panel">'+panelHead('直连率趋势','仅统计本实例观测到的有效受管对端。点击柱形可回看当时的路径。',link(dgPath('relay',a),'中继负载 →'))+
 dgChart('直连 / 有效对端',rows,'rate',x=>x.toFixed(1)+'%',100,true)+
 (health().nodes[a]?.disabled?'<p class="hint">本实例已配置禁用自动 P2P，保留实际路径统计，停用相关直连告警。</p>':'')+
 (dg.point?panelHead('历史快照 · '+dgTime(dg.point),'仅显示仍在本网络的受管对端。',dgBtn('point','回到当前','0')):panelHead('当前对端','点击查看指定方向的历史与测量'))+
 table(['节点','路径','延迟','丢包率','操作'],(dg.point?Object.entries(d.point||{}):items).map(([b,c])=>[
   esc(dgName(b)),dgTag(c)+(c.disabled?'<small>配置禁用 P2P</small>':''),delayText(c.lat),lossText(c.loss),dgLink(a,b)]),dg.point?'对应的详细路径采样已过期或未开启':'等待有效拓扑上报')+'</section>'+dgEvents();
}
function dgPair(a,b){
 if(!a||!b)return empty('请选择同一主网络中的观察节点和目标节点');
 const d=state.diag,s=d.stats,rows=d.series,c=d.live[a]?.[b];
 const w=d.watch.find(r=>[r.a,r.b].includes(a)&&[r.a,r.b].includes(b));
 const actions=admin()?'<div class="actions">'+dgBtn('watch',w?'编辑监控':'加入关键链路',a+'/'+b)+(w?dgBtn('remove','取消标记',a+'/'+b):'')+dgBtn('probe','主动检测',a+'/'+b,'small')+'</div>':'';
 return '<section class="panel">'+panelHead(dgName(a)+' → '+dgName(b),[dgMode(c),c?.tunnel,c?.disabled?'配置禁用 P2P':'',c?.nat?'对端 NAT '+c.nat:''].filter(Boolean).join(' · '),actions)+
 (d.probe?'<p>最近一次检测 '+esc(date(d.probe.at))+' · '+badge(d.probe.status==='expired'?'已过期':d.probe.status)+'，结果见连接事件。</p>':'')+
 '<p class="hint">受管对端由所在主网络和 Peer ID 确认。'+esc([...(d.gateways[a]||[]),...(d.gateways[b]||[])].join('、'))+'</p></section>'+
 '<div class="metrics">'+metric('直连保持率',dgPct(s.d,s.n),'quality',s.n+' 次有效采样 · 切换 '+s.sw+' 次')+
 metric('平均延迟',delayText(s.mean),'activity','最低 '+delayText(s.min)+' · 最高 '+delayText(s.max))+
 metric('P95 延迟',delayText(s.p95),'traffic','相邻波动 '+delayText(s.jitter))+
 metric('平均丢包',lossText(s.loss),'networks','最长连续中继 '+dgMinutes(s.n?s.longest:null))+'</div>'+dgAlerts(a,b)+
 '<section class="panel">'+panelHead('历史连接质量','延迟波动为相邻有效上报的平均绝对差。普通链路每 5 分钟聚合，重点链路每分钟聚合。')+
 dgTimeline(d.paths||rows)+'<div class="dg-charts">'+dgChart('平均延迟',rows,'lat',delayText)+dgChart('平均丢包率',rows,'loss',lossText)+
 dgChart('直连接收速率',rows,'rx',bitText)+dgChart('直连发送速率',rows,'tx',bitText)+'</div><p class="hint">中继缺少独立业务流量或丢包读数时留空，速率按相邻直连计数差估算。</p></section>'+dgEvents();
}

function dgWatch(){
 const d=state.diag,keys=new Map(),manual=new Set();
 const add=(a,b)=>keys.set(a+'/'+b,[a,b]);
 for(const r of d.watch)for(const [a,b] of [[r.a,r.b],[r.b,r.a]]){add(a,b);manual.add(a+'/'+b)}
 for(const [a,rows] of Object.entries(d.live))for(const b of Object.keys(rows))add(a,b);
 return dgAlerts()+'<section class="panel">'+panelHead('关键链路','自动识别网关路径。24h 统计从加入监控开始，仅计算连续有效上报期间的样本。',admin()?dgBtn('watch','添加监控','',''):'')+
 table(['观察节点','目标节点','来源','当前路径','延迟','丢包','24h 直连 / 切换','操作'],[...keys.values()].map(([a,b])=>{
    const c=d.live[a]?.[b],set=manual.has(a+'/'+b);
    const w=d.watch.find(x=>[x.a,x.b].includes(a)&&[x.a,x.b].includes(b));
    return [esc(dgName(a)),esc(dgName(b)),(set?'手动':'网关')+(w?.mute?' · 忽略告警':''),dgTag(c),delayText(c?.lat),lossText(c?.loss),c?.day?dgPct(c.day[0],c.day[1])+' · '+c.day[2]+' 次':'—',
       dgLink(a,b)+(admin()?' '+dgBtn('watch',set?'编辑':'标记',a+'/'+b)+(set?' '+dgBtn('remove','取消标记',a+'/'+b):''):'')];
 }),'尚未标记关键链路，也未发现网关相关路径')+'</section><section class="panel">'+panelHead('互通网关与网段','跨主网络的两个网关实例可能属于同一台设备。按各自所在网络查看链路。')+
 table(['网关实例','主网络','网段或方案','状态'],Object.entries(d.gateways).filter(([id])=>health().nodes[id]).map(([id,info])=>[link(dgPath('node',id),dgName(id)),esc(network(health().nodes[id].network_id)?.name),esc(info.join('、')),badge(health().nodes[id].fresh?'online':'offline')]))+'</section>';
}
function dgMatrix(nid){
 const d=state.diag,all=dgChoices().filter(i=>i.network_id===nid);
 if(!all.length)return empty('该网络尚无已绑定实例');
 const rows=d.rows?.map(id=>health().nodes[id]).filter(Boolean)||all.slice(dg.page*20,dg.page*20+20);
 return '<section class="panel">'+panelHead('节点连接矩阵','从行节点观察列节点。绿色为直连，橙色为中继，灰色为未见路由，横线表示无有效数据。点击格子查看链路。')+
 '<div class="dg-matrix">'+table(['源 ↓ / 目标 →',...all.map(x=>x.name)],rows.map(x=>[
    link(dgPath('node',x.id),x.name),...all.map(y=>{
       if(x.id===y.id)return '·';
       const c=d.live[x.id]?.[y.id],m=d.matrix?.[x.id]?.[y.id];
       const value=({mode:!c?'—':c.mode==='relay'?'中继':c.mode==='p2p'?'直连':'未见路由',lat:delayText(c?.lat),loss:lossText(c?.loss),
       rate:m?dgPct(m[0],m[1]):'—',switches:m?.[2]??'—'})[dg.metric];
       const caption=x.name+' → '+y.name+' · '+dgMode(c)+' · '+delayText(c?.lat);
       return `<a href="#${dgPath('pair',x.id,y.id)}" title="${esc(caption)}" class="dg-tag ${c?.mode==='p2p'?'dg-ok':c?.mode==='relay'?'dg-warn':''}">${esc(value)}</a>`;
    })]))+'</div>'+dgPager(all.length>(dg.page+1)*20)+'</section>';
}
function dgRelay(a){
 const d=state.diag,items=dgChoices(),rates={},affected=[];
 for(const x of items){
   const e=rates[x.machine_id]??={rx:0,tx:0,seen:false};
   if(x.fresh&&x.tx_rate_bps!=null){e.seen=true;e.rx+=x.rx_rate_bps||0;e.tx+=x.tx_rate_bps}
 }
 const counts={};
 for(const p of health().pairs.filter(p=>p.mode==='relay')){
   const via=items.find(i=>i.network_id===p.network&&i.node_peer_id===p.via_id);
   if(via)counts[via.id]=(counts[via.id]||0)+1;
 }
 for(const [x,peers] of Object.entries(d.live))for(const [y,c] of Object.entries(peers))if(c.via_id===a)affected.push([dgLink(x,y,dgName(x)+' → '+dgName(y)),delayText(c.lat),lossText(c.loss)]);
 const body=items.filter(i=>counts[i.id]||i.id===a||d.capacity[i.machine_id]).sort((x,y)=>(counts[y.id]||0)-(counts[x.id]||0)).map(i=>{
   const m=rates[i.machine_id],cap=d.capacity[i.machine_id];
   return [link(dgPath('relay',i.id),i.name),esc(network(i.network_id)?.name),counts[i.id]||0,bitText(m.seen?m.rx:null),bitText(m.seen?m.tx:null),
     (cap?cap+' Mbps':'未设置')+(admin()?' '+dgBtn('capacity','设置',i.id):''),cap&&m.seen?(m.tx/10000/cap).toFixed(1)+'%':'—'];
 });
 return '<section class="panel">'+panelHead('中继关系与出口负载','按当前去重后的下一跳连接数排名。速率汇总同机全部受管实例，包含自身业务，不能代表纯中继流量。')+
 table(['中继节点','主网络','涉及连接','总接收','总发送','出口带宽','发送占比'],body,'暂无已识别的中继节点')+'</section>'+
 (a?'<section class="panel">'+panelHead(dgName(a)+' · 历史负载','每 5 分钟记录一次，发送占比按采样时设置的带宽计算。')+'<div class="dg-charts">'+
 dgChart('涉及连接',d.series,'n',x=>x+' 条')+dgChart('出口发送占比',d.series,'pct',x=>x.toFixed(1)+'%')+
 dgChart('总接收',d.series,'rx',bitText)+dgChart('总发送',d.series,'tx',bitText)+'</div>'+
 panelHead('当前涉及的方向','两端可能选用不同的下一跳。')+table(['方向','延迟','丢包'],affected,'目前没有观测到经此节点的路径')+'</section>':'');
}
function dgPage(view,a='',b=''){
 const route=dgTabs.find(x=>x[0]===view);
 const renderers={node:dgNode,pair:dgPair,events:()=>dgEvents(true),watch:dgWatch,matrix:dgMatrix,relay:dgRelay};
 if(!route||!view)return qualityPage();
 return '<div class="dg">'+head('连接质量','按主网络和实例区分同名设备。采样从本版升级后开始，缺失的测量留空。',admin()?dgBtn('settings','诊断告警设置','','secondary'):'')+
 dgNav(view,view==='matrix'?'':a,b)+dgPicker(view,a,b)+renderers[view](a,b)+'</div>';
}
function dgRange(){
 const d=state.diag;
 function input(t){const x=new Date(t*1000);return new Date(x-x.getTimezoneOffset()*60000).toISOString().slice(0,16)}
 modalForm('自定义时间范围','dgRange',field('start','开始',input(d.start),'type="datetime-local" required')+
 field('end','结束',input(d.end),'type="datetime-local" required')+'<p class="hint">本地时间，最长 31 天。</p>','应用');
}
function dgChange(el){
 const [,,v,a,b]=state.path;
 const key=el.name,value=el.value;
 dg.page=0;dg.point=0;
 if(key==='network'||key==='a')return navigate(dgPath(v,value));
 if(key==='b')return navigate(dgPath(v,a,value));
 if(key==='hours'){
    if(value==='0'){el.value=String(dg.hours);return dgRange()}
    dg.hours=Number(value);
 }else if(key==='metric'||key==='kind')dg[key]=value;
 return reload();
}
const dgNum=(k,t,v,max,min=0,required=true)=>field(k,t,v??'',`type="number" min="${min}" max="${max}" step="1" ${required?'required':''}`);
async function dgAction(op,id){
 const [a,b]=id.split('/'),d=state.diag;
 if(op==='point'){dg.point=Number(id);return reload()}
 if(op==='range')return dgRange();
 if(op==='next'||op==='prev'){dg.page+=op==='next'?1:-1;return reload()}
 if(op==='capacity')return modalForm('节点出口带宽 · '+dgName(a),'dgCapacity',
  dgNum('mbps','出口带宽 Mbps，0 表示不计算占比',d.capacity[health().nodes[a].machine_id]||0,1000000),'保存',a);
 if(op==='settings')return modalForm('诊断告警设置','dgSettings','<p>团队共用。填 0 关闭对应条件。已禁用 P2P 的链路不会触发直连和路径告警。修改后从下轮采样开始判定。</p><div class="form-grid">'+
 [['drop','10 分钟内直连率降幅（百分点）',100],['switches','10 分钟内切换次数',1000],['relay','持续中继（分钟）',1440],['delay','延迟上限（ms）',60000],['factor','相对正常延迟的倍数',20],['loss','丢包率上限（%）',100],['load','出口发送占比（%）',100],['duration','延迟、丢包、负载持续分钟数',120,1]].map(([k,t,max,min])=>dgNum(k,t,d.settings[k],max,min)).join('')+
 '</div>'+mapCheck('gateway','关键链路从直连转为中继时立即提醒',d.settings.gateway));
 if(op==='watch'){
   const nodes=dgChoices(),src=health().nodes[a]||nodes[0];
   if(!src)throw Error('请先绑定网络成员');
   const w=d.watch.find(r=>[r.a,r.b].includes(a)&&[r.a,r.b].includes(b));
   const targets=k=>dgOptions(nodes.filter(n=>n.id!==k&&n.network_id===health().nodes[k]?.network_id));
   modalForm(w?'编辑关键链路':'添加关键链路','dgWatch',
    select('a','观察节点',dgOptions(w?[src]:nodes),src.id)+select('b','目标节点',[['','请选择'],...targets(src.id).filter(([k])=>!w||k===b)],b)+
    '<p>两个方向同时生效。留空沿用团队设置，填 0 关闭对应绝对阈值。</p><div class="form-grid">'+
    dgNum('delay','延迟上限（ms）',w?.delay,60000,0,false)+dgNum('loss','丢包上限（%）',w?.loss,100,0,false)+'</div>'+mapCheck('mute','忽略该链路的质量和路径告警',w?.mute));
   const f=$('#dgWatch');
   f.elements.a.onchange=()=>f.elements.b.innerHTML='<option value="">请选择</option>'+targets(f.elements.a.value).map(([key,t])=>`<option value="${esc(key)}">${esc(t)}</option>`).join('');
   return;
 }
 if(op==='probe'&&!confirm('在源节点向该受管目标的虚拟 IP 发送 5 次 ICMP 请求？检测结果写入连接事件。'))return;
 if(op==='remove'&&!confirm('移除该链路的手动监控和阈值？网关相关链路仍会自动识别。'))return;
 await send('diagnostics',{op,a,b});await reload();toast(op==='probe'?'已申请检测，等待节点回报':'已移除手动标记');
}
async function dgSubmit(f,v){
 if(f.id==='dgRange'){
   const start=new Date(v.start).getTime()/1000,end=new Date(v.end).getTime()/1000;
   if(!(end>start&&end-start<=31*86400&&end<=Date.now()/1000+1))throw Error('请使用不超过 31 天且结束时间不晚于当前的有效范围');
   Object.assign(dg,{start,end,hours:0,page:0,point:0});
 }else{
   let obj;
   if(f.id==='dgWatch')obj={op:'watch',a:v.a,b:v.b,delay:v.delay===''?null:Number(v.delay),loss:v.loss===''?null:Number(v.loss),mute:!!v.mute};
   if(f.id==='dgCapacity')obj={op:'capacity',a:f.dataset.item,mbps:Number(v.mbps)};
   if(f.id==='dgSettings')obj={op:'settings',settings:{...Object.fromEntries(Object.entries(v).map(([k,x])=>[k,Number(x)])),gateway:v.gateway?1:0}};
   await send('diagnostics',obj);toast('诊断设置已更新');
 }
 closeModal();dirty=false;await reload();
}
document.addEventListener('pointerover',e=>{
 const bar=e.target.closest?.('[data-msg]');
 if(bar)bar.closest('.dg-plot').querySelector('.dg-hover').textContent=bar.dataset.msg;
});

