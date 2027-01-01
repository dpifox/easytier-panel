const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const source=fs.readFileSync(__dirname+'/../app/static/operations.js','utf8')+'\n'+fs.readFileSync(__dirname+'/../app/static/app.js','utf8');
const store=new Map(),events={},app={},dom={documentElement:{dataset:{}},addEventListener:(ev,fn)=>events[ev]=fn,
 querySelector:s=>s==='#app'?app:null,querySelectorAll:()=>[]};
const ctx={document:dom,window:{addEventListener(){}},matchMedia:()=>({matches:false}),location:{hash:'#nodes'},
 localStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)}};
vm.createContext(ctx);
vm.runInContext(source.slice(0,source.lastIndexOf('(async()=>{'))+'\nthis.x={state,sortedRows,moveItem,render,sortKey}',ctx);
const {state,sortedRows,moveItem,render,sortKey}=ctx.x;
Object.assign(state,{me:{role:'admin',id:'X',display_name:'test'},path:['nodes'],
 machines:[{id:'a',name:'A'},{id:'b',name:'B'},{id:'c',name:'C'}],networks:[{id:'n'},{id:'m'}]});
const order=p=>sortedRows(p).map(x=>x.id).join('');
render();
assert(app.innerHTML.includes('drag-grip')&&!app.innerHTML.includes('delete-node')&&app.innerHTML.includes('安装/更新')&&!app.innerHTML.includes('sortField'));
assert.equal(order('nodes'),'abc');
moveItem('nodes','a','c',['a','c']);
assert.equal(order('nodes'),'cba');
state.machines.push({id:'d'});
assert.equal(order('nodes'),'cbad');
state.path=['networks'];render();
assert(app.innerHTML.includes('drag-grip'));
assert.equal(order('networks'),'nm');
const parent={append(){}};
const mocks=['n','m'].map(itemid=>({dataset:{itemid},parentNode:parent,classList:{add(){},remove(){}},closest(){return this}}));
parent.querySelectorAll=()=>mocks;
parent.append=c=>{c.querySelector=()=>({focus(){}})};
const handle={closest:s=>s==='.drag-grip'?handle:mocks[0],setPointerCapture(){}};
dom.elementFromPoint=()=>mocks[1];ctx.innerHeight=700;
const ev={target:handle,preventDefault(){},pointerId:4,button:0,clientY:200};
events.pointerdown(ev);events.pointermove(ev);events.pointerup({...ev,type:'pointerup'});
assert.equal(order('networks'),'mn');
assert.equal(order('nodes'),'cbad');
state.me.id='Y';assert.equal(order('nodes'),'abcd');
state.me.role='viewer';state.path=['nodes'];render();assert(!app.innerHTML.includes('delete-node'));
console.log('DRAG, FILTERED POSITIONS, NEW ROWS AND ACCOUNT ISOLATION PASSED');
