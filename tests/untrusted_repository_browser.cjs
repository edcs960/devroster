'use strict';
// T-30 part 4 (D-32): the "untrusted repository" checkbox on /setup saves with its step;
// T-160 D1: so does "run the repository's hooks on publish".
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const base=process.argv[4];
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const saved=async()=>(await (await page.request.get(base+'/api/setup/bootstrap')).json()).settings;
  await page.goto(base+'/setup#development');await page.waitForFunction(()=>document.getElementById('name').value);
  await page.locator('a[href="#development"]').click();
  const box=page.locator('#untrusted-repository');
  assert.equal(await box.isChecked(),false);
  // Keyboard: focus and Space toggle it; the step then asks to be saved.
  await box.focus();await page.keyboard.press('Space');
  assert.equal(await box.isChecked(),true);
  assert.equal(await page.locator('#development-actions [data-step-state]').textContent(),'변경됨 · 저장 필요');
  const hooks=page.locator('#repository-hooks');
  assert.equal(await hooks.isChecked(),false);
  assert.match(await page.locator('#repository-hooks-help').textContent(),/격리 없이/);
  await hooks.focus();await page.keyboard.press('Space');
  assert.equal(await hooks.isChecked(),true);
  const response=page.waitForResponse(r=>r.url().endsWith('/api/setup/save'));
  await page.locator('#development-actions [data-step-save]').click();
  assert.equal((await response).status(),200);
  assert.equal((await saved()).untrusted_repository,true);
  assert.equal((await saved()).repository_hooks,true);
  await page.reload();await page.waitForFunction(()=>document.getElementById('name').value);
  await page.locator('a[href="#development"]').click();
  assert.equal(await page.locator('#untrusted-repository').isChecked(),true);
  assert.equal(await page.locator('#repository-hooks').isChecked(),true);
  for(const width of [1440,1024,768,390]){
   await page.setViewportSize({width,height:900});
   const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
   assert.ok(overflow<=0,`horizontal overflow at ${width}px: ${overflow}`);
   await page.locator('#repository-hooks').scrollIntoViewIfNeeded();
   await page.screenshot({path:`${process.argv[5]}/untrusted-${width}.png`});
  }
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
