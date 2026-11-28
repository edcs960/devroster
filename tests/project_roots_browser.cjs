'use strict';
// T-30 part 3: opening /setup on the home folder shows why it cannot be saved, under the folder field.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const base=process.argv[4];
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/setup#project');
  const message=page.locator('#root-error');
  await message.waitFor({state:'visible'});
  assert.match(await message.textContent(),/홈 폴더/);
  assert.equal(await page.locator('#root').getAttribute('aria-invalid'),'true');
  assert.match(await page.locator('#root').getAttribute('aria-describedby'),/root-error/);
  // Keyboard: the folder field is reachable and announces the reason.
  await page.locator('#root').focus();
  assert.equal(await page.evaluate(()=>document.activeElement.id),'root');
  // Saving anyway is refused by the server with the same reason.
  await page.fill('#name','홈 폴더 프로젝트');
  const response=page.waitForResponse(r=>r.url().endsWith('/api/setup/save'));
  await page.keyboard.press('Tab');
  await page.locator('#save').click();  // first save: the step bars are hidden until a profile exists
  assert.equal((await response).status(),400);
  await page.waitForFunction(()=>/홈 폴더/.test(document.getElementById('notice').textContent));
  for(const width of [1440,1024,768,390]){
   await page.setViewportSize({width,height:900});
   const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
   assert.ok(overflow<=0,`horizontal overflow at ${width}px: ${overflow}`);
   await page.screenshot({path:`${process.argv[5]}/root-${width}.png`});
  }
  // Typing another folder clears the message (the input listener of the form).
  await page.fill('#root',process.argv[6]);
  assert.equal(await message.isHidden(),true);
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
