const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const {TEST_BASE:base,TEST_TOKEN:token,TEST_NET:n,TEST_A:a,TEST_B:b,TEST_C:c,ET_SCREENSHOTS:folder}=process.env;
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||'/usr/bin/chromium',headless:true});
 const page=await browser.newPage({viewport:{width:1376,height:950},locale:'zh-CN'});
 page.setDefaultTimeout(6000);
 const errors=[];
 page.on('response',r=>{if(r.status()>=400)errors.push(r.url()+' '+r.status())});
 page.on('pageerror',err=>errors.push(String(err)));
 page.on('dialog',d=>d.accept());
 await page.addInitScript(t=>localStorage.setItem('etcc_token',t),token);
 const goto=async(route,selector)=>{
   await page.goto(base+'/#quality/diag/'+route);
   await page.waitForSelector(selector);
   assert(!/undefined|NaN|Invalid Date|\[object Object\]/.test(await page.innerText('main')));
 };
 const click=name=>page.locator('[data-action="dg-'+name+'"]').first().click();
 const shot=async key=>{if(folder)await page.screenshot({path:folder+'/'+key+'.png',fullPage:true})};
 try{
   await goto('node/'+a,'.dg-plot');
   await shot('node');
   await page.locator('[data-action=dg-point] rect').last().click({force:true});
   await page.waitForSelector('text=回到当前');
   await page.selectOption('#dgPick [name=hours]','6');
   await page.waitForFunction(()=>document.querySelector('#dgPick [name=hours]').value==='6'&&!document.body.innerText.includes('回到当前'));
   await page.selectOption('#dgPick [name=hours]','0');
   await page.waitForSelector('#dgRange');
   await page.locator('#dgRange [type=button]').first().click();
   await goto('pair/'+a+'/'+b,'.dg-strip');
   await shot('pair');
   await page.getByText('交换方向',{exact:true}).click();
   await page.waitForFunction(x=>location.hash.endsWith(x)&&document.querySelector('main').innerText.includes('Storage → Office laptop'),b+'/'+a);
   await goto('matrix/'+n,'.dg-matrix');
   await page.selectOption('[name=metric]','rate');
   await page.waitForSelector('.dg-matrix a.dg-tag:text("%")');
   await page.locator('.dg-matrix a.dg-tag[href$="'+a+'/'+b+'"]').click();
   await page.waitForSelector('.dg-strip');
   await click('watch');
   await page.fill('#dgWatch [name=delay]','125');
   await page.locator('#dgWatch button:not([type=button])').click();
   await page.waitForSelector('#dgWatch',{state:'detached'});
   await click('watch');
   await page.waitForSelector('#dgWatch');
   assert.equal(await page.inputValue('#dgWatch [name=delay]'),'125');
   await page.keyboard.press('Escape');
   await goto('events/'+a+'/'+b,'main tbody tr');
   await page.selectOption('#dgPick [name=kind]','nat');
   await page.waitForFunction(()=>[...document.querySelectorAll('main tbody tr')].every(row=>row.textContent.includes('NAT')));
   await goto('watch','[data-action=dg-settings]');
   await click('settings');
   await page.fill('#dgSettings [name=drop]','25');
   await page.locator('#dgSettings button:not([type=button])').click();
   await page.waitForSelector('#dgSettings',{state:'detached'});
   await goto('relay/'+c,'[data-action=dg-capacity]');
   await click('capacity');
   await page.waitForSelector('#dgCapacity');
   await page.keyboard.press('Escape');
   await page.setViewportSize({width:390,height:844});
   for(const route of ['node/'+a,'pair/'+a+'/'+b,'matrix/'+n,'relay/'+c,'watch','events']){
     await goto(route,'main .dg .panel');
     assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'overflow '+route);
     if(route.startsWith('pair'))await shot('mobile-pair');
   }
   await page.goto(base+'/#settings/storage');
   await page.locator('#storageForm summary:text("网络诊断")').click();
   assert.equal(await page.inputValue('#storageForm [name=path_days]'),'7');
   assert.deepEqual(errors,[]);
   console.log('CHROMIUM: interactive node, history, events, matrix, thresholds, watch, relay, storage, mobile passed');
 }catch(e){console.error(errors,await page.locator('.toast').allTextContents(),page.url());await shot('error');throw e}
 finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});

