'use strict';
// T-199: the hook approval dialog names what each hook reaches from inside its isolation
// (the network, the local ports) before the user approves it.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const base=process.argv[4];
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/setup#guidance');await page.waitForFunction(()=>document.getElementById('name').value);
  await page.locator('a[href="#guidance"]').click();
  const button=page.locator('#hooks-approve');await button.waitFor({state:'visible'});
  await button.focus();await page.keyboard.press('Enter');
  const dialog=page.locator('dialog.modal');await dialog.waitFor({state:'visible'});
  const text=await dialog.textContent();
  assert.match(text,/seed\.py \(로컬 포트 5432·6379 허용, macOS, 격리 밖 서버\)/);
  assert.match(text,/fetch\.py \(네트워크 허용\)/);
  assert.match(text,/plain\.py(?! \()/);
  assert.match(text,/허용한 포트의 서버가 허락하는 일은 격리 밖에서 일어납니다/);
  await page.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
