'use strict';
// T-160 PR-2d: the work room's banner for a Git settings refusal, its dialog and the trust it sends.
// Modes: "another" (another repository's refusal: trusting this one keeps it up), "trust" (a refusal the
// shown settings clear), "moved" (no trust offered), "other" (no banner),
// "exec" (a role start the refusal blocked, read from the task's execution view).
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const base=process.argv[4],shots=process.argv[5],mode=process.argv[6];
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  page.on('console',m=>{if(m.type()==='error'&&/Content Security Policy/.test(m.text()))errors.push(m.text());});
  const check=async()=>(await (await page.request.get(base+'/api/agent/git-check')).json()).repositories[0];
  await page.goto(base+(mode==='exec'?'/agent?task=R':'/agent'));
  const banner=page.locator('#git-trust-banner'),button=page.locator('#git-trust-check');
  if(mode==='other'){
   await page.waitForFunction(()=>document.querySelector('#history .job'));
   assert.equal(await banner.isHidden(),true);
   assert.deepEqual(errors,[]);return;
  }
  await banner.waitFor({state:'visible'});
  if(mode==='exec'){
   assert.match(await page.locator('#git-trust-text').textContent(),/git-trust/);
   assert.equal(await button.isVisible(),true);
   assert.deepEqual(errors,[]);return;
  }
  if(mode==='another'){
   await button.click();const dialog=page.locator('dialog.modal');await dialog.waitFor({state:'visible'});
   assert.match(await dialog.textContent(),/바뀐 항목 \d+개/);
   const trusted=page.waitForResponse(r=>r.url().endsWith('/api/agent/git-trust'));
   await dialog.locator('[data-ok]').click();assert.equal((await trusted).status(),200);
   await page.locator('.toast',{hasText:'신뢰했습니다'}).waitFor();
   assert.equal((await check()).state,'same');
   await page.waitForTimeout(3500);  // past a history refresh
   assert.equal(await banner.isVisible(),true);  // the refusal names another repository's fingerprint
   assert.equal(await page.evaluate(()=>document.activeElement.id),'git-trust-check');  // still shown, so kept
   assert.deepEqual(errors,[]);return;
  }
  if(mode==='moved'){
   assert.match(await page.locator('#git-trust-text').textContent(),/다른 Git 폴더/);
   assert.equal(await button.isHidden(),true);  // trusting would not clear it
   assert.deepEqual(errors,[]);return;
  }
  assert.match(await page.locator('#git-trust-text').textContent(),/git-trust/);
  for(const width of [1440,1024,768,390]){
   await page.setViewportSize({width,height:900});
   const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
   assert.ok(overflow<=0,`horizontal overflow at ${width}px: ${overflow}`);
   await page.screenshot({path:`${shots}/git-trust-banner-${width}.png`});
  }
  // Keyboard: Enter on the button opens the dialog with what changed; the safe choice has the focus.
  await button.focus();await page.keyboard.press('Enter');
  const dialog=page.locator('dialog.modal');await dialog.waitFor({state:'visible'});
  assert.match(await dialog.textContent(),/직접 바꾼 것만 신뢰하세요/);
  assert.match(await dialog.textContent(),/설정 core\.sshcommand/);
  assert.match(await dialog.textContent(),/hooks\/pre-push/);
  // A long name is cut in the middle: what runs stays at its end, fillers show as "?".
  assert.match(await dialog.textContent(),/credential\.https:\/\/github\.com\/a+…a+\.helper/);
  assert.match(await dialog.textContent(),/filter\.lfs\?+…\?+\.smudge/);
  assert.doesNotMatch(await dialog.textContent(),/\u3164/);
  assert.equal(await page.evaluate(()=>document.activeElement.hasAttribute('data-cancel')),true);
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
  assert.ok(overflow<=0,`horizontal overflow with the dialog at 390px: ${overflow}`);
  await page.waitForTimeout(400);  // past the opening animation
  await page.screenshot({path:`${shots}/git-trust-dialog-390.png`});
  // Esc closes it, trusts nothing and gives the focus back.
  await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
  assert.equal(await page.evaluate(()=>document.activeElement.id),'git-trust-check');
  assert.equal((await check()).state,'changed');
  await page.setViewportSize({width:1440,height:1000});
  await button.click();await dialog.waitFor({state:'visible'});
  const trusted=page.waitForResponse(r=>r.url().endsWith('/api/agent/git-trust'));
  await dialog.locator('[data-ok]').click();
  assert.equal((await trusted).status(),200);
  await page.locator('.toast',{hasText:'신뢰했습니다'}).waitFor();
  assert.equal(await banner.isHidden(),true);
  // The button went with the banner: the focus moves to the task, not the page body.
  assert.ok(['primary-action','selected-title'].includes(await page.evaluate(()=>document.activeElement.id)));
  assert.equal((await check()).state,'same');  // the hook change was shown, so it is trusted too
  await page.waitForTimeout(3500);  // the history refresh keeps the banner down for what was trusted
  assert.equal(await banner.isHidden(),true);
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
