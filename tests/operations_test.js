// Exercise actual production renderers and data aggregation against the local HTTP service.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {TEST_BASE:base,TEST_TOKEN:token,TEST_NET:n,TEST_INSTANCE:i,TEST_MACHINE:m}=process.env;
const read=f=>fs.readFileSync(__dirname+'/../app/static/'+f+'.js','utf8');
const app={},fake={'#app':app},events={},storage=new Map();
const ctx=vm.createContext({
 document:{documentElement:{dataset:{}},addEventListener:(type,cb)=>events[type]=cb,querySelector:s=>fake[s]||null,querySelectorAll:()=>[]},
 window:{addEventListener(){}},location:{hash:'#home'},matchMedia:()=>({matches:false}),Headers,FormData,
 setTimeout:()=>0,clearTimeout(){},localStorage:{getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v)},
 fetch:(url,opts)=>fetch(base+url,opts),crypto:require('node:crypto').webcrypto,
 console
});
const run=s=>vm.runInContext(s,ctx);
for(const file of ['qr','operations'])run(read(file));
const src=read('app');
run(src.slice(0,src.lastIndexOf('(async()=>{')));
const state=run('state');
state.token=token;
async function page(hash,needle){
 ctx.location.hash='#'+hash;
 await run('reload()');
 const h=app.innerHTML;
 assert(h.includes(needle),hash+' missing '+needle);
 assert(!/undefined|NaN|\[object Object\]|TEST-PRIVATE-KEY/.test(h),hash);
 const ids=Array.from(h.matchAll(/\sid="([^"]+)"/g),r=>r[1]);
 assert.equal(new Set(ids).size,ids.length,hash+' duplicate IDs');
 const stack=[];
 for(const [,close,tag,end] of h.matchAll(/<(\/?)([a-zA-Z][\w-]*)\b[^>]*?(\/?)>/g)){
    if(end||['img','input','br','hr','path','rect','polyline','circle'].includes(tag))continue;
    if(close)assert.equal(stack.pop(),tag,hash+' tag '+tag);
    else stack.push(tag);
 }
 assert.equal(stack.length,0,hash);
 return h;
}
(async()=>{
 state.me=await run("api('/api/me')");
 const net='networks/'+n,inst=net+'/instance/'+i;
 for(const theme of ['light','dark']){
   ctx.document.documentElement.dataset.theme=theme;
   await page('home','33.3%');
   assert.match(app.innerHTML,/需要关注/);
   await page('quality','220.0 ms');
   const f=run('qualityFilter');
   const rows=()=>run('qualityResults()');
   assert(rows().indexOf('220.0 ms')<rows().indexOf('85.0 ms'));
   f.mode='relay';assert(!rows().includes('19.0 ms'));
   f.min=150;assert(!rows().includes('85.0 ms'));
   f.order='relay';assert(rows().includes('中继连接数'));
   Object.assign(f,{mode:'',order:'loss',min:'',loss:'0.5'});
   assert.match(rows(),/0.70%/);assert(!rows().includes('220.0 ms'));
   Object.assign(f,{mode:'',order:'latency',loss:'',q:'10.17.0.1'});
   assert(rows().includes('共 2 条'));f.q='';
   await page('nodes/'+m+'/connections','本机 NAT');
   await page('nodes/'+m+'/details','上报来源 IP');
   await page(net,'批量加入');
   await page(net+'/acl','仅允许内网');
   await page(net+'/profile','1310');
   await page(net+'/keys','重新生成');
   await page(net+'/batch','预览地址分配');
   await page(inst,'展开完整配置');
   await page(inst+'/history','比较并恢复');
   await page(inst+'/portal','handset');
   await page(inst+'/overrides','恢复全部继承');
   await page(inst+'/traffic','丢包率');
 }
 assert(run("(()=>{let qr=new PanelQR(-1,1);qr.addData('wg'.repeat(210));qr.make();return qr.getModuleCount()})()")>21);
 const plan={isConnected:true},boxes=state.machines.filter(x=>!state.instances.some(i=>i.machine_id===x.id)).map(x=>({value:x.id,checked:true}));
 await page(net+'/batch','批量加入网络');
 fake['#batchPlan']=plan;fake['#batch']={};
 ctx.document.querySelectorAll=s=>s==='#batch input:checked'?boxes:[];
 plan.querySelectorAll=()=>boxes.map(()=>({cells:[{},{},{}]}));
 run('planBatch()');
 assert.equal(plan.jobs[0].ip,'10.17.0.5');
 assert.equal(plan.jobs[1].ip,'10.17.0.6');
 await run('joinBatch()');assert(plan.jobs.every(job=>job.done));
 assert.equal((await run("api('/api/instances')")).length,5);
 console.log('PRODUCTION UI RENDERERS: 28 routes, data filters, QR encoding, virtual address preview and live batch submissions passed');
})().catch(e=>{console.error(e);process.exitCode=1});
