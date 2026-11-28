'use strict';
// T-24 U3 (K3·K4): home and the work room show one next action; failed gates read as 실패.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:960}}),base=process.argv[4];
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const tasks=(await (await page.request.get(base+'/api/agent/tasks')).json()).tasks;
  const listed=tasks.find(t=>t.id==='T');
  assert.ok(listed&&listed.next&&listed.label,'the task list carries label and next');

  // Home task table: the row's next link is the work-room next action.
  await page.goto(base+'/home');await page.waitForSelector('#tasks-list tr');
  const row=page.locator('#tasks-list tr').filter({has:page.locator('strong',{hasText:/^T$/})}).first();
  const go=row.locator('a.row-link');
  assert.equal((await go.textContent()).trim(),listed.next.button,'home row button text is the shared next action');
  assert.equal(await go.getAttribute('href'),listed.next.href,'home row link is the shared next action');
  await go.click();await page.waitForURL(/\/agent\?/);await page.waitForSelector('.task-choice');
  await page.waitForFunction(id=>document.getElementById('selected-id').textContent===id,'T');
  assert.equal(await page.locator('#task-operation').inputValue(),listed.next.id,'the work room opens on the same operation');
  assert.equal((await page.locator('#selected-state').textContent()).trim(),listed.label,'the badge uses the shared wording');

  // Work room primary button = the server's next action (no deep link query).
  await page.goto(base+'/agent');await page.waitForSelector('.task-choice');
  await page.locator('.task-choice').filter({has:page.locator('small',{hasText:/^T$/})}).click();
  await page.waitForFunction(id=>document.getElementById('selected-id').textContent===id,'T');
  assert.equal((await page.locator('#primary-action').textContent()).trim(),listed.next.button);

  // A failed gate shows its name and 실패, not 대기.
  const failed=page.locator('.overview-checks .overview-row').filter({hasText:'단위 테스트'});
  await failed.first().waitFor();
  assert.equal((await failed.first().locator('.badge').textContent()).trim(),'실패');

  // Completed and cancelled are separate groups, as on the usage page and dashboard.
  const chips=await page.locator('#task-state-filter button').allTextContents();
  assert.ok(chips.some(t=>t.startsWith('완료'))&&chips.some(t=>t.startsWith('취소됨')),chips.join('|'));

  // Same state, new next action (a publish with its input): the poll redraws and fills the field.
  const publish={id:'task.publish',button:'게시',label:'변경 게시하기',href:'/agent?operation=task.publish&task_id=T&repository=source',fields:{repository:'source'},note:''};
  await page.route('**/api/agent/tasks',async route=>{const response=await route.fetch(),data=await response.json();data.tasks.find(t=>t.id==='T').next=publish;data.preparation_mode=true;await route.fulfill({response,json:data});});
  await page.evaluate(()=>refresh());
  await page.waitForFunction(()=>document.getElementById('primary-action').textContent==='게시');
  assert.equal(await page.locator('#task-operation').inputValue(),'task.publish');
  assert.equal(await page.locator('#field-repository').inputValue(),'source','next.fields fill the input');
  // The poll also carries the preparation mode, so the run block follows the setup page.
  assert.match(await page.locator('#workspace').textContent(),/준비 모드$/);
  await page.unroute('**/api/agent/tasks');
  await page.evaluate(()=>refresh());
  await page.waitForFunction(()=>!/준비 모드$/.test(document.getElementById('workspace').textContent));

  // A pinned run keeps its inputs, but its button follows the mode in both directions.
  await page.goto(base+'/agent?operation=task.run&task_id=T');await page.waitForSelector('.task-choice');
  await page.waitForFunction(()=>document.getElementById('task-operation').value==='task.run');
  assert.equal(await page.locator('#preview-button').isDisabled(),false);
  await page.route('**/api/agent/tasks',async route=>{const response=await route.fetch(),data=await response.json();data.preparation_mode=true;await route.fulfill({response,json:data});});
  await page.evaluate(()=>refresh());
  await page.waitForFunction(()=>document.getElementById('preview-button').disabled);
  assert.equal(await page.locator('#task-operation').inputValue(),'task.run','the pinned function stays');
  assert.match(await page.locator('#description').textContent(),/준비 모드/);
  await page.unroute('**/api/agent/tasks');
  await page.evaluate(()=>refresh());
  await page.waitForFunction(()=>!document.getElementById('preview-button').disabled);
  assert.doesNotMatch(await page.locator('#description').textContent(),/준비 모드/);
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
