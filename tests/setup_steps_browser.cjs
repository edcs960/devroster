'use strict';
// T-24 U8 (K17·K18): /setup saves one step at a time; /ai edits task-based model choice.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const {hold,firstOf}=require('./browser_sync.cjs');
const base=process.argv[4];
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  // A save that must not be sent: whichever comes first, a new message or the request. The
  // message is then checked, so another message (a later check reached) fails by its words.
  const refused=async click=>{
   const before=await page.locator('#notice').textContent();
   const outcome=firstOf({notice:page.waitForFunction(old=>document.getElementById('notice').textContent!==old,before),
    sent:page.waitForRequest(r=>r.method()==='POST'&&r.url().endsWith('/api/setup/save'))});
   await click();return outcome;
  };
  const notice=()=>page.locator('#notice').textContent();
  const saved=async()=>(await (await page.request.get(base+'/api/setup/bootstrap')).json()).settings;
  const before=await saved();
  await page.goto(base+'/setup#project');await page.waitForFunction(()=>document.getElementById('name').value);
  // A draft with an unfinished input in another step does not block, nor ride along with, this save.
  await page.locator('a[href="#development"]').click();
  const gate=page.locator('#gates [data-field=command]').first();await gate.fill('echo "unclosed');
  assert.equal(await page.locator('#development-actions [data-step-state]').textContent(),'변경됨 · 저장 필요');
  await page.locator('a[href="#project"]').click();await page.fill('#name','단계별 저장 이름');
  const response=page.waitForResponse(r=>r.url().endsWith('/api/setup/save'));
  await page.locator('#project-actions [data-step-save]').click();
  assert.equal((await response).status(),200);
  await page.waitForFunction(()=>document.querySelector('#project-actions [data-step-state]').textContent==='저장됨');
  const after=await saved();
  assert.equal(after.name,'단계별 저장 이름');
  assert.deepEqual(after.verification,before.verification,'the other step is stored unchanged');
  assert.equal(await gate.inputValue(),'echo "unclosed','the other draft stays on screen');
  assert.equal(await page.locator('#development-actions [data-step-state]').textContent(),'변경됨 · 저장 필요');
  // Revert puts the saved value back.
  await page.locator('a[href="#development"]').click();await page.locator('#development-actions [data-step-revert]').click();
  assert.notEqual(await page.locator('#gates [data-field=command]').first().inputValue(),'echo "unclosed');
  assert.equal(await page.locator('#development-actions [data-step-state]').textContent(),'저장됨');
  // Saving the broken step points at the field instead of sending.
  await page.locator('#gates [data-field=command]').first().fill('echo "unclosed');
  let posts=0;page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/setup/save'))posts++;});
  assert.equal(await refused(()=>page.locator('#development-actions [data-step-save]').click()),'notice');
  assert.match(await notice(),/따옴표를 닫아/);assert.equal(posts,0);
  await page.locator('#development-actions [data-step-revert]').click();
  // A module change: development alone is refused; the project step asks to save the dependents too.
  await page.locator('a[href="#project"]').click();
  const moduleId=page.locator('#modules [data-field=id]').first();const oldId=await moduleId.inputValue();
  await moduleId.fill(oldId+'-renamed');
  await page.locator('a[href="#development"]').click();await page.locator('#gates [data-field=name]').first().fill('renamed-check');
  assert.equal(await refused(()=>page.locator('#development-actions [data-step-save]').click()),'notice','dependent step alone is not sent');
  assert.match(await notice(),/프로젝트 단계를 먼저 저장/);assert.equal(posts,0);
  await page.locator('a[href="#project"]').click();await page.locator('#project-actions [data-step-save]').click();
  const dialog=page.locator('dialog.modal');await dialog.waitFor();assert.match(await dialog.textContent(),/함께 저장/);
  // The dialog resolves and closes in one step: once it is gone, a cancelled save has stopped.
  await dialog.locator('[data-cancel]').click();await dialog.waitFor({state:'detached'});assert.equal(posts,0);
  assert.doesNotMatch(await page.locator('#notice').textContent(),/다시 고른 뒤 저장/,'a cancelled save goes no further');
  await page.locator('#project-actions [data-step-revert]').click();await page.locator('a[href="#development"]').click();await page.locator('#development-actions [data-step-revert]').click();
  // A conflict keeps the draft and says so.
  await page.locator('a[href="#project"]').click();await page.fill('#name','충돌 뒤에도 남는 이름');
  await page.route('**/api/setup/save',route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:'설정이 다른 곳에서 바뀌었습니다.'})}));
  await page.locator('#project-actions [data-step-save]').click();
  await page.waitForFunction(()=>/다른 곳에서 설정이 바뀌었습니다/.test(document.getElementById('notice').textContent));
  assert.equal(await page.inputValue('#name'),'충돌 뒤에도 남는 이름');
  await page.unroute('**/api/setup/save');
  // Two modules: saving the project step alone keeps another step's unsaved module choice.
  await page.locator('a[href="#project"]').click();await page.locator('#add-module').click();
  const second=page.locator('#modules [data-field=id]').last();await second.fill('web');
  await page.locator('#modules [data-field=path]').last().fill('src');
  await page.locator('#project-actions [data-step-save]').click();await dialog.waitFor();await dialog.locator('[data-ok]').click();
  await page.waitForFunction(()=>document.querySelector('#project-actions [data-step-state]').textContent==='저장됨');
  assert.equal((await saved()).modules.length,2);
  await page.locator('a[href="#development"]').click();
  const gateModule=page.locator('#gates [data-field=module]').first();
  const other=(await gateModule.inputValue())==='web'?(await saved()).modules[0].id:'web';await gateModule.selectOption(other);
  await page.locator('a[href="#project"]').click();await page.fill('#name','두 모듈 이름');await page.locator('#project-actions [data-step-save]').click();
  await page.waitForFunction(()=>document.querySelector('#project-actions [data-step-state]').textContent==='저장됨');
  assert.equal(await gateModule.inputValue(),other,'the unsaved module choice survives the project redraw');
  assert.equal(await page.locator('#development-actions [data-step-state]').textContent(),'변경됨 · 저장 필요');
  await page.locator('a[href="#development"]').click();await page.locator('#development-actions [data-step-revert]').click();
  // Renaming a module never changes another step: the check keeps pointing at it (marked missing),
  // saving asks to choose again, and renaming back or reverting finds it as it was.
  await page.locator('a[href="#development"]').click();await gateModule.selectOption('web');
  await page.locator('#development-actions [data-step-save]').click();
  await page.waitForFunction(()=>document.querySelector('#development-actions [data-step-state]').textContent==='저장됨');
  await page.locator('a[href="#project"]').click();
  const webId=page.locator('#modules [data-field=id]').last();
  await webId.fill('web-tmp');await webId.press('Tab');
  assert.equal(await gateModule.inputValue(),'web','the check keeps its module');
  assert.match(await gateModule.locator('option:checked').textContent(),/없는 모듈/);
  assert.equal(await page.locator('#development-actions [data-step-state]').textContent(),'저장됨','nothing changed in that step');
  posts=0;
  await page.locator('#project-actions [data-step-save]').click();await dialog.waitFor();await dialog.locator('[data-ok]').click();
  await page.waitForFunction(()=>/다시 고른 뒤 저장/.test(document.getElementById('notice').textContent));
  assert.equal(posts,0,'a check on a missing module is chosen again before saving');
  await page.locator('a[href="#project"]').click();await webId.fill('web');await webId.press('Tab');
  assert.equal(await gateModule.inputValue(),'web');
  assert.doesNotMatch(await gateModule.locator('option:checked').textContent(),/없는 모듈/);
  await page.locator('#project-actions [data-step-revert]').click();
  // Redrawing the step while its module is renamed keeps the choice (revert development, then project).
  await page.locator('a[href="#development"]').click();await page.locator('#gates [data-field=name]').first().fill('edited');
  await page.locator('a[href="#project"]').click();await webId.fill('web-tmp');await webId.press('Tab');
  await page.locator('a[href="#development"]').click();await page.locator('#development-actions [data-step-revert]').click();
  assert.equal(await gateModule.inputValue(),'web','the redrawn check still points at web');
  await page.locator('a[href="#project"]').click();await page.locator('#project-actions [data-step-revert]').click();
  assert.equal(await gateModule.inputValue(),'web');
  assert.equal(await page.locator('#development-actions [data-step-state]').textContent(),'저장됨');
  // A saved skill link under a renamed module comes back when the name does.
  await page.locator('a[href="#guidance"]').click();
  const webLink=page.locator('#skill-bundles input[data-bundle][data-module="web"]').first();
  assert.ok(await webLink.count()>0,'web has skill columns');{
   const bundle=await webLink.getAttribute('data-bundle');await webLink.check();
   await page.locator('#guidance-actions [data-step-save]').click();
   await page.waitForFunction(()=>document.querySelector('#guidance-actions [data-step-state]').textContent==='저장됨');
   await page.locator('a[href="#project"]').click();await webId.fill('web-tmp');await webId.press('Tab');await webId.fill('web');await webId.press('Tab');
   await page.locator('a[href="#guidance"]').click();
   assert.equal(await page.locator(`#skill-bundles input[data-bundle="${bundle}"][data-module="web"]`).isChecked(),true,'the link is back with the name');
   await page.locator('a[href="#project"]').click();await page.locator('#project-actions [data-step-revert]').click();
  }
  // #guidance and #roles both open their own step.
  await page.goto(base+'/setup#guidance');await page.waitForFunction(()=>!document.getElementById('guidance').hidden);
  await page.goto(base+'/setup#roles');await page.waitForFunction(()=>!document.getElementById('roles').hidden&&document.getElementById('guidance').hidden);
  // /ai: task-based choice is edited here; three models are required for automatic choice.
  await page.goto(base+'/ai');await page.locator('[data-routing]').first().waitFor({state:'attached'});
  const box=page.locator('[data-routing]').first(),provider=await box.getAttribute('data-routing');
  await box.evaluate(el=>el.closest('details').open=true);
  await box.locator('[data-route=mode]').selectOption('auto');
  await page.locator('#save').click();
  await page.waitForFunction(()=>document.querySelector('[data-routing] [aria-invalid=true]'));
  for(const [tier,model] of [['simple','model-s'],['standard','model-m'],['complex','model-l']])await box.locator(`[data-tier=${tier}][data-part=model]`).fill(model);
  await box.locator('[data-route=max_effort]').selectOption('medium');
  // Efforts this tool does not take are shown under the field, before any request.
  const levels=box.locator('[data-tier=simple][data-part=supported_efforts]');await levels.fill('low, low');
  await page.locator('#save').click();await page.waitForFunction(()=>/두 번/.test(document.querySelector('[data-routing] .field-error')?.textContent||''));
  await levels.fill('');
  // While saving, the order cannot change under the request.
  // The buttons are locked before the request is sent: once it arrives, they must all be off.
  const aiHold=await hold(page,'**/api/settings/ai',{method:'POST'});
  const aiSave=page.waitForResponse(r=>r.url().includes('/api/settings/ai')&&r.request().method()==='POST');aiSave.catch(()=>{});  // awaited below unless an assertion fails first
  try{
   await page.locator('#save').click();await aiHold.hit;
   assert.equal(await page.locator('#ai-form button:not([disabled])').count(),0,'every button waits for the save');
  }finally{aiHold.release();}
  assert.equal((await aiSave).status(),200);await aiHold.stop();
  const tool=(await (await page.request.get(base+'/api/settings/ai')).json()).values.tools[provider];
  assert.equal(tool.routing.mode,'auto');assert.equal(tool.routing.max_effort,'medium');
  assert.deepEqual(['simple','standard','complex'].map(t=>tool.routing.profiles[t].model),['model-s','model-m','model-l']);
  // T-72 / D-31: a first budget turns pausing on, clearing it turns it off, a touched box stays;
  // the daily cap is saved only when set, and a KRW cap needs the exchange rate.
  // The budget box is in the static page; wait for the saved settings (rendered in one pass with the name).
  await page.goto(base+'/setup#development');await page.waitForFunction(()=>document.getElementById('name').value);
  assert.equal(await page.isChecked('#cost-pause'),false);
  await page.fill('#cost-budget','5');assert.equal(await page.isChecked('#cost-pause'),true);
  await page.fill('#cost-budget','');assert.equal(await page.isChecked('#cost-pause'),false);
  await page.fill('#cost-budget','5');await page.uncheck('#cost-pause');await page.fill('#cost-budget','6');
  assert.equal(await page.isChecked('#cost-pause'),false,'a box the user touched is theirs');
  await page.fill('#cost-daily-cap','3');
  const costSave=page.waitForResponse(r=>r.url().endsWith('/api/setup/save'));
  await page.locator('#development-actions [data-step-save]').click();assert.equal((await costSave).status(),200);
  const policy=(await saved()).usage_policy;
  assert.equal(policy.daily_cap,3);assert.equal(policy.estimated_budget,6);assert.equal(policy.pause_at_budget,false);
  await page.selectOption('#cost-currency','KRW');let capPosts=0;
  page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/setup/save'))capPosts++;});
  assert.equal(await refused(()=>page.locator('#development-actions [data-step-save]').click()),'notice');
  assert.match(await notice(),/환율/);assert.equal(capPosts,0);
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
