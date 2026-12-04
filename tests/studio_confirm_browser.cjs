'use strict';
// T-71 (D-09): a Studio check that only replaces unsaved input (or saves a new version) is not a
// dangerous one, so Ctrl+Enter confirms it; leaving unsaved changes behind still needs the button.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const [base,project]=process.argv.slice(4);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>{errors.push('native '+d.message());d.dismiss();});
  await page.goto(base+'/studio?project_id='+project+'&step=brief');
  await page.waitForFunction(()=>!document.getElementById('brief-panel').hidden);
  await page.fill('#brief','지금 쓰는 기획 메모');
  await page.click('#use-template');
  const dialog=page.locator('dialog[open]');await dialog.waitFor();
  assert.equal(await dialog.locator('[data-ok]').evaluate(b=>b.classList.contains('danger')),false,'not shown as dangerous');
  assert.equal(await page.evaluate(()=>document.activeElement.hasAttribute('data-ok')),true,'focus starts on the confirm button');
  await page.keyboard.press('Control+Enter');
  await page.waitForFunction(()=>!document.querySelector('dialog[open]'));
  assert.notEqual(await page.inputValue('#brief'),'지금 쓰는 기획 메모','Ctrl+Enter replaced the brief with the template');
  // Leaving with unsaved changes is still dangerous: Ctrl+Enter does nothing there.
  await page.click('#new-project');
  await dialog.waitFor();
  assert.equal(await dialog.locator('[data-ok]').evaluate(b=>b.classList.contains('danger')),true);
  await page.keyboard.press('Control+Enter');
  assert.equal(await page.locator('dialog[open]').count(),1,'a dangerous check needs its button');
  await dialog.locator('[data-cancel]').click();
  await page.waitForFunction(()=>!document.querySelector('dialog[open]'));
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
