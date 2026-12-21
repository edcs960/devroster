'use strict';
// T-176 PR③: the work room takes a person's note for a blocked task, confirms it, prepares it and shows its state.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const NOTE='src/a.py 대신 src/b.py의 검사부터 고쳐보세요. <b>굵게</b>';
const KEPT='메모가 준비된 채 남았습니다. 어느 이어서 실행(작업실·CLI·메신저)으로도 메모와 함께 실행됩니다.';
async function openReport(page){
 await page.waitForFunction(()=>document.getElementById('primary-action')?.textContent==='차단 원인 보기');
 await page.locator('#primary-action').focus();await page.keyboard.press('Enter');
 await page.locator('#action-result .blocked-report').first().waitFor();
}
async function fresh(browser,width,base,setup){
 const page=await browser.newPage({viewport:{width,height:900}});
 if(setup)await setup(page);
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 page.on('console',m=>{if(m.type()==='error'&&!/status of (400|409)/.test(m.text()))errors.push(m.text());});
 const posts=[];page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/workflows/resume-note'))posts.push(JSON.parse(r.postData()));});
 await page.goto(base+'/agent?task=DAG');
 return {page,errors,posts};
}
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const base=process.argv[4],shots=process.argv[5];
  {// A stop that takes no note shows why instead of the box.
   const {page,errors}=await fresh(browser,1024,base);
   const why='승인한 실행 조건이 바뀌어 메모를 붙일 수 없습니다.';
   await page.route('**/api/agent/execution?**',async r=>{const res=await r.fetch(),v=await res.json();
    if(v.blocked_report){delete v.blocked_report.note_target;v.blocked_report.note_refusal=why;}await r.fulfill({response:res,json:v});});
   await openReport(page);
   await page.locator('#action-result p.hint',{hasText:why}).waitFor();
   assert.equal(await page.locator('#action-result .blocked-report-note').count(),0);
   assert.deepEqual(errors,[]);
   await page.close();
  }
  {// While a run goes on there is no reason to list, and the note's state still shows.
   const {page,errors}=await fresh(browser,1024,base);
   await page.route('**/api/agent/execution?**',async r=>{const res=await r.fetch(),v=await res.json();
    v.next_actions=[];v.resume_note={status:'delivered',target:'developer',note_text:'n'};await r.fulfill({response:res,json:v});});
   await openReport(page);
   assert.match(await page.locator('#action-result .blocked-report-note-status').textContent(),/developer 단계의 AI에 전달되었습니다/);
   assert.deepEqual(errors,[]);
   await page.close();
  }
  {// Preparation mode cannot resume: the box gives way to the reason, nothing to send.
   const prep=async r=>{const res=await r.fetch(),v=await res.json();if(v.context)v.context.preparation_mode=true;if('tasks' in v)v.preparation_mode=true;await r.fulfill({response:res,json:v});};
   const {page,errors}=await fresh(browser,1024,base,async p=>{await p.route('**/api/agent/bootstrap',prep);await p.route('**/api/agent/tasks',prep);});
   await openReport(page);
   await page.locator('#action-result p.hint',{hasText:'준비 모드에서는 AI 실행을 할 수 없습니다'}).waitFor();
   assert.equal(await page.locator('#action-result .blocked-report-note').count(),0);
   assert.deepEqual(errors,[]);
   await page.close();
  }
  // The real note is prepared at the last width, so the box is checked at every width first.
  for(const width of [1024,768,390,1440]){
   const {page,errors,posts}=await fresh(browser,width,base);
   await openReport(page);
   const box=page.locator('#action-result .blocked-report-note');
   await box.waitFor();
   assert.equal(await box.locator('h3').textContent(),'사람 메모로 한 번 더 시도');
   const text=box.locator('textarea'),button=box.getByRole('button',{name:'메모 준비 후 이어서 실행'});
   // The label names the field and the help names the target step.
   assert.equal(await page.getByLabel('이어서 실행할 때 AI에 줄 메모').count(),1);
   assert.match(await box.textContent(),/developer 단계의 다음 한 번 시도에만 전달됩니다/);
   assert.equal(await text.getAttribute('maxlength'),'2000');
   assert.ok(await button.isDisabled(),'nothing to prepare yet');
   assert.match(await box.textContent(),/0\/2000/);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0,`no overflow at ${width}px`);
   await box.screenshot({path:`${shots}/resume-note-box-${width}.png`});
   if(width===1440){
    // Keyboard only: Tab from the field reaches the button, a blank note stays disabled.
    await text.focus();await page.keyboard.type('   ');assert.ok(await button.isDisabled(),'blank is empty');
    await text.fill('😀');assert.match(await box.textContent(),/ 1\/2000|^1\/2000|[^0-9]1\/2000/,'one character, as the server counts');
    await text.fill(NOTE);assert.ok(!await button.isDisabled());
    assert.match(await box.textContent(),new RegExp(`${NOTE.length}/2000`));
    await page.keyboard.press('Tab');assert.equal(await page.evaluate(()=>document.activeElement.textContent),'메모 준비 후 이어서 실행');
    // The confirmation names the steps, the limits kept, and shows the note as text.
    await page.keyboard.press('Enter');
    const dialog=page.locator('dialog.modal');await dialog.waitFor();
    assert.match(await dialog.locator('h2').textContent(),/메모를 준비하고 이어서 실행할까요/);
    const said=await dialog.textContent();
    for(const part of ['developer 단계와 그 뒤 단계 2개','AI 호출이 생길 수 있습니다','재진입 한도','고칠 수 없고','메모 미리보기(앞 200자)','<b>굵게</b>'])assert.ok(said.includes(part),part);
    assert.match(said,/실행 횟수\(남은 \d+회\)/,'the attempts left are counted');
    assert.ok(!said.includes('재진입 한도를 이미 다 썼습니다'),'budget left: no spent warning');
    assert.equal(await dialog.locator('b').count(),0,'the note is text, never markup');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0,'the dialog fits');
    await dialog.evaluate(d=>Promise.all(d.getAnimations({subtree:true}).map(a=>a.finished)));
    await page.screenshot({path:`${shots}/resume-note-confirm-${width}.png`});
    // Esc cancels: nothing is sent and focus goes back to the button.
    await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
    assert.equal(posts.length,0);
    assert.equal(await page.evaluate(()=>document.activeElement.textContent),'메모 준비 후 이어서 실행');
    // A refused note: the message sits under the field and the note stays.
    await page.route('**/api/workflows/resume-note',r=>r.fulfill({status:400,contentType:'application/json',body:JSON.stringify({error:'VALIDATION',message:'메모가 너무 깁니다.'})}));
    await button.click();await dialog.locator('[data-ok]').click();
    const alert=box.locator('[role=alert]');await alert.waitFor();
    assert.equal(await alert.textContent(),'메모가 너무 깁니다.');
    assert.equal(await page.evaluate(()=>document.activeElement.tagName),'TEXTAREA','focus goes back to the note');
    assert.equal(await text.inputValue(),NOTE);
    // The same note sent again reuses its request id; an edit makes a new one.
    await button.click();await dialog.locator('[data-ok]').click();await page.waitForFunction(n=>n===2,posts.length).catch(()=>{});
    await page.waitForTimeout(100);
    assert.equal(posts.length,2);assert.equal(posts[0].request_id,posts[1].request_id);
    assert.deepEqual(Object.keys(posts[0]).sort(),['block_version','note','request_id','task_id','task_version']);
    assert.equal(posts[0].task_id,'DAG');assert.equal(posts[0].note,NOTE);
    // A changed block: the report is loaded again instead of sending the note.
    await page.unroute('**/api/workflows/resume-note');
    await page.route('**/api/workflows/resume-note',r=>r.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:'STALE',message:'바뀜'})}));
    await text.fill(NOTE+' ');await button.click();await dialog.locator('[data-ok]').click();
    await page.getByText('막힘 상태가 바뀌어 메모를 적용하지 않았습니다.',{exact:false}).waitFor();
    assert.notEqual(posts[2].request_id,posts[0].request_id);
    // The reloaded box keeps what was written.
    await page.waitForFunction(n=>document.querySelector('#action-result .blocked-report-note textarea')?.value===n,NOTE+' ');
    await page.locator('#action-result .blocked-report-note textarea').fill('');
    await page.unroute('**/api/workflows/resume-note');
    // States the real run here does not reach, and a spent budget's warning in the confirmation.
    const states=await page.evaluate(()=>{const B=globalThis.DevRosterBlockedReport;
     return {...Object.fromEntries(['delivered','used','not_delivered'].map(k=>[k,B.noteStatus({status:k,target:'qa',note_text:'n'}).textContent])),
      none:B.noteStatus({status:'gone'}),empty:B.noteStatus(null),box:B.note({cause:'repeat_stop'})};});
    assert.match(states.delivered,/사람 메모가 qa 단계의 AI에 전달되었습니다/);
    assert.match(states.used,/다시 막혔다면 새 메모를 붙일 수 있습니다/);
    assert.match(states.not_delivered,/전달되지 않았습니다/);
    assert.equal(states.none,null);assert.equal(states.empty,null);assert.equal(states.box,null);
    await page.evaluate(()=>{const s=globalThis.DevRosterBlockedReport.note({cause:'repeat_stop',note_beyond_limit:true,note_target:'qa',note_phases:['qa']},{taskId:'X'});s.id='spent-box';document.body.append(s);});
    await page.locator('#spent-box textarea').fill('x');await page.locator('#spent-box button').click();
    await dialog.waitFor();
    assert.match(await dialog.textContent(),/재진입 한도를 이미 다 썼습니다/);
    assert.match(await dialog.textContent(),/qa 단계와 그 뒤 단계 0개를 다시 실행합니다.*실행 횟수\(남은 횟수\)/);
    await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
    await page.evaluate(()=>document.getElementById('spent-box').remove());
    assert.equal(posts.length,3);
    // The real note: prepared, then the resume confirmation opens; cancelling it keeps the note.
    const again=page.locator('#action-result .blocked-report-note textarea');
    await again.fill(NOTE);
    await page.locator('#action-result .blocked-report-note button').click();await dialog.locator('[data-ok]').click();
    await page.getByText('메모를 준비했습니다.').waitFor();
    await page.locator('#preview').waitFor();
    assert.equal(posts.length,4);
    // Every toast shown from here: a new one, or a repeat of one still on screen (×2).
    await page.evaluate(()=>{globalThis.toasts=[];new MutationObserver(list=>{for(const m of list){
     for(const n of m.addedNodes)if(n.classList?.contains('toast'))globalThis.toasts.push(n.querySelector('.t-body').firstChild.textContent);
     if(m.target.classList?.contains('t-repeat')&&!m.target.hidden)globalThis.toasts.push('repeat '+m.target.textContent);}})
     .observe(document.body,{childList:true,subtree:true,characterData:true,attributes:true,attributeFilter:['hidden']});});
    await page.locator('#preview-cancel').click();
    await page.getByText(KEPT).waitFor();
    // Only that panel keeps the note: resume opened again from the menu and cancelled says nothing.
    await page.locator('#more-actions').click();await page.getByRole('menuitem',{name:'이어서 실행'}).click();
    await page.locator('#preview:not([hidden])').waitFor();
    await page.locator('#preview-cancel').click();
    assert.deepEqual(await page.evaluate(()=>globalThis.toasts),[KEPT]);
    // The report now shows the note's state and its text, read only; no second box.
    await openReport(page);
    const status=page.locator('#action-result .blocked-report-note-status');
    await status.waitFor();
    assert.match(await status.textContent(),/사람 메모가 준비되어 있습니다\. 이어서 실행하면 developer 단계부터 메모와 함께 다시 실행합니다/);
    assert.ok((await status.textContent()).includes('<b>굵게</b>'));
    assert.equal(await status.locator('b').count(),0);
    assert.equal(await page.locator('#action-result .blocked-report-note').count(),0);
    assert.equal(await page.locator('#action-result textarea').count(),0);
   }
   await page.screenshot({path:`${shots}/resume-note-${width}.png`,fullPage:true});
   assert.deepEqual(errors,[]);
   await page.close();
  }
  // Every width shows the prepared note without sideways scrolling.
  for(const width of [1024,768,390]){
   const {page,errors}=await fresh(browser,width,base);
   await page.waitForFunction(()=>document.getElementById('primary-action')?.textContent);
   const label=await page.locator('#primary-action').textContent();
   if(label==='차단 원인 보기'){await openReport(page);}
   else{await page.locator('#more-actions').click();await page.getByRole('menuitem',{name:/차단 원인|상태와 대기 이유/}).click();}
   const status=page.locator('#action-result .blocked-report-note-status');await status.waitFor();
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0,`no overflow at ${width}px`);
   await status.screenshot({path:`${shots}/resume-note-status-${width}.png`});
   assert.deepEqual(errors,[]);
   await page.close();
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
