// Reuse the shipped renderer, input/change and button handlers without a browser dependency.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(__dirname+'/../app/static/app.js','utf8');
const memory=new Map(),events={},cards=[{dataset:{filter:'Node 2',status:'online'}},{dataset:{filter:'Node 10',status:'offline'}}];
const app={},find={value:'Node'},status={value:'online'},none={};
const document={
  documentElement:{dataset:{}},addEventListener:(event,cb)=>events[event]=cb,
  querySelector:sel=>({'#app':app,'#find':find,'#statusFilter':status,'.no-results':none,'[data-filter]:not([hidden])':cards.find(c=>!c.hidden)})[sel],
  querySelectorAll:sel=>sel==='[data-filter]'?cards:sel==='#reorderList li'?['b','c','a'].map(item=>({dataset:{item}})):[]
};
const ctx={document,window:{addEventListener(){}},location:{hash:'#nodes'},matchMedia:()=>({matches:false}),
 localStorage:{getItem:k=>memory.get(k),setItem:(k,v)=>memory.set(k,v)},console};
vm.createContext(ctx);
vm.runInContext(source.slice(0,source.lastIndexOf('(async()=>{'))+'\nthis.ui={state,preference,sortedRows,render,sortKey}',ctx);
const {state,preference,sortedRows,render,sortKey}=ctx.ui;
Object.assign(state,{me:{id:'user1',role:'viewer',display_name:'test'},path:['nodes'],
 machines:[
   {id:'a',name:'Node 10',created_at:'2026-01-03',agent_status:'offline',last_seen_at:'2026-01-02'},
   {id:'b',name:'Node 2',created_at:'2026-01-02',agent_status:'online',last_seen_at:'2026-01-04'},
   {id:'c',name:'Node 5',created_at:'2026-01-01',agent_status:'unpaired'}
 ],
 networks:[{id:'x',name:'主网10',network_name:'a',cidr:'10.10.0.0/24'},{id:'y',name:'主网2',network_name:'b',cidr:'10.2.0.0/24'}],
 instances:[{machine_id:'a',network_id:'y',bound:1},{machine_id:'b',network_id:'y',bound:1},{machine_id:'b',network_id:'x',bound:1},{machine_id:'a',network_id:'x',bound:0}],
 usage:[{machine_id:'a',network_id:'',total:10},{machine_id:'c',network_id:'',total:100},{machine_id:'b',network_id:'x',total:1000}]});
const order=(page,field,desc=false)=>sortedRows(page,field?{field,desc,order:[]}:undefined).map(r=>r.id).join('');
for(const [key,desc,expected] of [['created',true,'abc'],['name',false,'bca'],['seen',true,'bac'],['seen',false,'abc'],
 ['count',true,'bac'],['bytes',true,'cab'],['status',false,'bac']])assert.equal(order('nodes',key,desc),expected,key);
for(const [key,desc,expected] of [['cidr',false,'yx'],['count',true,'yx'],['instances',true,'yx'],['identity',false,'xy'],['name',false,'yx']])
 assert.equal(order('networks',key,desc),expected,key);
assert.equal(state.machines[0].id,'a');
render();
assert(app.innerHTML.includes('手动排序'));
events.change({target:{id:'sortField',value:'name'}});
assert(!cards[0].hidden && cards[1].hidden && none.hidden);
assert.equal(order('nodes'),'bca');
const click=action=>events.click({target:{closest:()=>({dataset:{action}})}});
(async()=>{
 await click('direction');
 assert.equal(order('nodes'),'acb');
 await click('save-order');
 render();
 assert.equal(order('nodes'),'bca');
 assert.equal(preference('nodes').field,'manual');
 state.machines.unshift({id:'d',name:'New'});
 assert.equal(order('nodes'),'bcad');
 assert.equal(preference('networks').field,'created');
 state.me.id='user2';
 assert.equal(preference('nodes').field,'created');
 memory.set(sortKey('nodes'),'invalid');
 assert.equal(preference('nodes').field,'created');
 console.log('SORTING, FILTERS, MANUAL ORDER, NEW ROWS AND LOCAL PREFERENCES PASSED');
})().catch(err=>{console.error(err);process.exitCode=1});
