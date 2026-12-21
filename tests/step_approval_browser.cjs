'use strict';
// T-24 U4 (K5·K6·K7): step approval in the work room, /workflows run tab, unapplied input checks.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:960}}),base=process.argv[4];
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  let posts=0;page.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/workflows/approve'))posts++;});
  const card=node=>page.locator(`#step-panel .step-card[data-node="${node}"]`);
  const dialog=page.locator('dialog.modal');
  const openTask=async(id,node='human')=>{await page.goto(base+'/agent?'+new URLSearchParams({task:id,panel:'steps'}));await card(node).waitFor();};

  // Home's next action and the work-room button lead to the panel, not to /workflows.
  const listed=(await (await page.request.get(base+'/api/agent/tasks')).json()).tasks.find(t=>t.id==='DAG');
  assert.equal(listed.next.id,'step-approval');assert.equal(listed.next.href,'/agent?task=DAG&panel=steps');
  await openTask('DAG');
  assert.equal(await page.evaluate(()=>document.activeElement?.id),'step-heading','panel=steps focuses the panel');
  const facts=await page.locator('#step-panel .step-facts').textContent();
  assert.match(facts,/그래프 버전저장 버전 정보 없음/);assert.match(facts,/실행 기록 digest[0-9a-f]{12}/);
  assert.equal(await page.locator('#primary-action').textContent(),'단계 승인하기');
  assert.equal(await page.locator('#primary-action').isDisabled(),false);
  await page.evaluate(()=>window.scrollTo(0,0));await page.locator('#primary-action').click();
  assert.equal(await page.evaluate(()=>document.activeElement?.id),'step-heading');
  assert.equal(await card('human').locator('input').inputValue(),'user');
  assert.equal(await card('human').locator('input').evaluate(el=>el.readOnly),true,'a node actor is fixed');

  // Confirmation dialog: shows actor and memo; cancel records nothing; one dialog at a time.
  await card('human').locator('textarea').fill('결정: 기본 기간은 7일');
  await card('human').getByRole('button',{name:'승인'}).click();
  await dialog.waitFor();
  assert.match(await dialog.textContent(),/승인자user/);assert.match(await dialog.textContent(),/결정: 기본 기간은 7일/);
  assert.equal(await card('human').getByRole('button',{name:'승인'}).isDisabled(),true,'buttons lock while deciding');
  await dialog.locator('[data-cancel]').click();await dialog.waitFor({state:'detached'});
  assert.equal(posts,0);
  await card('human').getByRole('button',{name:'승인'}).click();await dialog.locator('[data-ok]').click();
  await page.locator('#step-panel [data-action=resume]').waitFor();
  assert.equal(posts,1,'one decision, one request');
  // Approval records only: 이어서 실행 selects task.resume and stops at the confirmation panel.
  // T-93: the 3-second poll may report the task's change while that check is being made. Held here
  // on purpose: the check is asked for again once, with a note, instead of vanishing silently.
  // Each check request gets its own arrival signal and, when listed in `holding`, its own gate.
  let previewCalls=0;const signals=new Map();
  const signal=(kind,n)=>{const key=kind+n;if(!signals.has(key)){let open;const done=new Promise(r=>{open=r;});signals.set(key,{done,open});}return signals.get(key);};
  const holding=new Set([1,3,4]);
  await page.route('**/api/agent/preview',async route=>{const n=++previewCalls;signal('in',n).open();if(holding.has(n))await signal('go',n).done;await route.continue();});
  let marker=0;
  const changeTask=async()=>{  // the next poll reports DAG with a changed note (a state change seen late)
   marker++;const note='T-93 '+marker;
   await page.unroute('**/api/agent/tasks');
   await page.route('**/api/agent/tasks',async route=>{const response=await route.fetch();const body=await response.json();
    for(const t of body.tasks)if(t.id==='DAG'&&t.next)t.next.note=note;
    // A poll still in this handler when the next changeTask unroutes it is let through by Playwright.
    await route.fulfill({response,json:body}).catch(error=>{if(!/already handled/.test(error.message))throw error;});});
   await page.waitForFunction(()=>!pollBusy);await page.evaluate(()=>refresh());
  };
  const toast=text=>page.locator('.toast',{hasText:text}).first().waitFor();
  // The approval itself is a change the poll reports; let the room see it first, so the only
  // change during the held check below is the one this test makes.
  await page.waitForFunction(()=>selectedTask?.next?.id!=='step-approval'&&!pollBusy,null,{timeout:15000});
  await page.locator('#step-panel [data-action=resume]').click();
  await page.waitForFunction(()=>document.getElementById('task-operation').value==='task.resume');
  await signal('in',1).done;  // the first check is out and held
  await changeTask();
  await toast('작업 상태가 바뀌어 다시 확인합니다');
  await signal('in',2).done;
  signal('go',1).open();
  await page.locator('#preview').waitFor();
  await page.waitForFunction(()=>!previewPending);
  assert.equal(previewCalls,2,'asked again once');
  assert.equal(await page.locator('#execute').isEnabled(),true,'nothing runs until 실행 is pressed');
  assert.equal(await page.locator('#task-operation').inputValue(),'task.resume');
  // T-116: the check for a run says where today's pay-per-use spend stands against the daily cap.
  assert.match(await page.locator('#preview-summary').textContent(),/하루 상한/);
  for(const width of [1440,1024,768,390]){await page.setViewportSize({width,height:960});
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth),`no overflow at ${width}`);}
  await page.setViewportSize({width:1440,height:960});
  // A second change while the asked-again check is still out: no third request, the check button is shown.
  await page.locator('#preview-cancel').click();
  await page.locator('#step-panel [data-action=resume]').click();
  await signal('in',3).done;
  await changeTask();  // asks again once (a new check by the user starts a new allowance)
  await signal('in',4).done;
  await changeTask();
  await toast('입력·범위 확인을 다시 눌러주세요');
  signal('go',3).open();signal('go',4).open();
  await page.waitForFunction(()=>!previewPending&&!document.getElementById('preview-button').disabled);
  assert.equal(previewCalls,4,'one ask-again per check');
  assert.equal(await page.locator('#operation-editor').isVisible(),true);
  assert.equal(await page.locator('#preview').isHidden(),true);
  await page.unroute('**/api/agent/preview');await page.unroute('**/api/agent/tasks');

  // A failed request (network) keeps the memo when the same step still waits.
  await openTask('DAG2');
  await page.route('**/api/workflows/approve',route=>route.abort());
  await card('human').locator('textarea').fill('다시 보낼 메모');
  await card('human').getByRole('button',{name:'승인'}).click();await dialog.locator('[data-ok]').click();
  await page.locator('#step-panel .step-banner .notice.error').waitFor();
  assert.equal(await card('human').locator('textarea').inputValue(),'다시 보낼 메모');
  await page.unroute('**/api/workflows/approve');
  // Request and the following read both fail: the memo comes back once the read works again.
  await page.route('**/api/workflows/approve',route=>route.abort());
  const down=url=>url.pathname.endsWith('/api/workflows/executionstate');let readsDown=false;
  await page.route(down,route=>readsDown?route.abort():route.continue());
  await card('human').locator('textarea').fill('복구 뒤 메모');
  await card('human').getByRole('button',{name:'승인'}).click();await dialog.waitFor();readsDown=true;await dialog.locator('[data-ok]').click();
  await card('human').waitFor({state:'detached'});
  assert.equal(await page.locator('#step-panel .notice.error').count(),1,'the failed read leaves an error, not a stale card');
  readsDown=false;await page.unroute('**/api/workflows/approve');
  await page.evaluate(()=>steps.load('DAG2'));await card('human').waitFor();
  assert.equal(await card('human').locator('textarea').inputValue(),'복구 뒤 메모');
  await page.unroute(down);

  // 409 from the server: latest state and a notice.
  await openTask('DAG2');
  await page.route('**/api/workflows/approve',route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:'STALE_VERSION',message:'승인할 단계의 버전이나 회차가 바뀌었습니다. 화면을 새로고침한 뒤 다시 승인하세요.'})}));
  await card('human').getByRole('button',{name:'승인'}).click();await dialog.locator('[data-ok]').click();
  await page.locator('#step-panel .step-banner .notice').filter({hasText:'다른 곳에서 먼저 결정'}).waitFor();
  await page.unroute('**/api/workflows/approve');
  // Decided elsewhere between the dialog and the confirmation: no request, latest state shown.
  const before=posts;
  await card('human').getByRole('button',{name:'승인'}).click();await dialog.waitFor();
  const decided=await page.evaluate(async()=>{const token=(await (await fetch('/api/workflows/bootstrap')).json()).token;const state=await (await fetch('/api/workflows/executionstate?task_id=DAG2')).json();
   const r=await fetch('/api/workflows/approve',{method:'POST',headers:{'Content-Type':'application/json','X-Workflow-Token':token},body:JSON.stringify({task_id:'DAG2',node_id:'human',actor:'user',decision:'approved',expected_version:state.nodes.human.version})});return r.status;});
  assert.equal(decided,200);
  const sent=posts;
  await dialog.locator('[data-ok]').click();
  await page.locator('#step-panel .step-banner .notice').filter({hasText:'그 사이'}).waitFor();
  assert.equal(posts,sent,'the stale decision is not sent');assert.ok(sent===before+1);
  assert.equal(await card('human').count(),0);

  // Rejection keeps the task blocked and says so; no 이어서 실행.
  await openTask('DAG3');
  await card('human').getByRole('button',{name:'반려'}).click();await dialog.locator('[data-ok]').click();
  await page.locator('#step-panel .notice').filter({hasText:'반려를 기록'}).waitFor();
  assert.equal(await page.locator('#step-panel [data-action=resume]').count(),0);
  assert.match(await page.locator('#step-panel').textContent(),/반려된 단계\(human\)가 있어/);

  // Races on a fresh page (no Workflow token yet): double click, a poll answering while typing,
  // and switching tasks while the token loads.
  {const p2=await browser.newPage({viewport:{width:1440,height:960}});let posts2=0;
   p2.on('request',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/workflows/approve'))posts2++;});
   const c2=node=>p2.locator(`#step-panel .step-card[data-node="${node}"]`),d2=p2.locator('dialog.modal');
   await p2.goto(base+'/agent?task=DAG4&panel=steps');await c2('human').waitFor();
   await p2.evaluate(()=>{window.__dialogs=0;new MutationObserver(m=>{for(const r of m)for(const n of r.addedNodes)if(n.tagName==='DIALOG')window.__dialogs++;}).observe(document.body,{childList:true});});
   await c2('human').getByRole('button',{name:'승인'}).dblclick();await p2.waitForTimeout(300);
   assert.ok(await p2.evaluate(()=>window.__dialogs)<=1,'a double click opens at most one dialog');
   if(await d2.count())await d2.locator('[data-cancel]').click();
   await d2.waitFor({state:'detached'});
   assert.equal(posts2,0,'a double click records nothing by itself');
   assert.equal(await c2('human').getByRole('button',{name:'승인'}).isDisabled(),false,'and leaves the panel usable');
   const stateUrl=url=>url.pathname.endsWith('/api/workflows/executionstate');
   let release;const gate=new Promise(r=>release=r);
   await p2.route(stateUrl,async route=>{await gate;await route.continue();});
   await p2.evaluate(()=>{window.__poll=steps.poll();});
   await c2('human').locator('textarea').fill('입력 중인 메모');
   release();await p2.evaluate(()=>window.__poll);
   assert.equal(await c2('human').locator('textarea').inputValue(),'입력 중인 메모','a poll that answers while typing keeps the memo');
   await p2.locator('#step-panel [data-action=reload]').waitFor();
   await p2.unroute(stateUrl);
   let tokenRelease;const tokenGate=new Promise(r=>tokenRelease=r);
   await p2.route('**/api/workflows/bootstrap',async route=>{await tokenGate;await route.continue();});
   await c2('human').getByRole('button',{name:'승인'}).click();await d2.locator('[data-ok]').click();
   await p2.waitForTimeout(200);
   await p2.evaluate(()=>selectTask(taskRows.find(t=>t.id==='T'),false));
   tokenRelease();await p2.waitForTimeout(500);
   assert.equal(posts2,0,'switching tasks while the token loads sends nothing for the old task');
   await p2.unroute('**/api/workflows/bootstrap');
   // A poll that fails while typing keeps the memo too.
   await p2.goto(base+'/agent?task=DAG4&panel=steps');await c2('human').waitFor();
   let failRelease;const failGate=new Promise(r=>failRelease=r);
   await p2.route(stateUrl,async route=>{await failGate;await route.abort();});
   await p2.evaluate(()=>{window.__poll=steps.poll();});
   await c2('human').locator('textarea').fill('실패해도 남는 메모');
   failRelease();await p2.evaluate(()=>window.__poll);
   assert.equal(await c2('human').locator('textarea').inputValue(),'실패해도 남는 메모');
   await p2.unroute(stateUrl);
   // Approve A, switch to B while A's state reloads, type in B: A's late answer leaves B alone.
   await p2.goto(base+'/agent?task=DAG5&panel=steps');await c2('human').waitFor();
   let armed=false,reloadRelease;const reloadGate=new Promise(r=>reloadRelease=r);
   const approvedA=p2.waitForEvent('requestfinished',{predicate:r=>r.method()==='POST'&&r.url().endsWith('/api/workflows/approve')});
   p2.on('requestfinished',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/workflows/approve'))armed=true;});
   await p2.route(url=>url.pathname.endsWith('/api/workflows/executionstate')&&url.searchParams.get('task_id')==='DAG5',async route=>{if(armed)await reloadGate;await route.continue();});
   await c2('human').getByRole('button',{name:'승인'}).click();await d2.locator('[data-ok]').click();
   await approvedA;
   assert.ok(armed,'the approval was sent');
   await p2.evaluate(()=>selectTask(taskRows.find(t=>t.id==='DAG4'),false));
   await p2.waitForFunction(()=>steps.data?.task_id==='DAG4');await c2('human').locator('textarea').fill('B 메모');
   reloadRelease();await p2.waitForTimeout(500);
   assert.equal(await p2.locator('#selected-id').textContent(),'DAG4');
   assert.equal(await c2('human').locator('textarea').inputValue(),'B 메모','the late reload of A does not redraw B');
   // A→B→A while A's reload is late: the newer A screen is not redrawn by the old answer.
   {let armed6=false,release6;const gate6=new Promise(r=>release6=r);
    p2.on('requestfinished',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/workflows/approve')&&r.postData()?.includes('DAG6'))armed6=true;});
    const late6=url=>url.pathname.endsWith('/api/workflows/executionstate')&&url.searchParams.get('task_id')==='DAG6';
    let held=0;await p2.route(late6,async route=>{if(armed6&&!held++){await gate6;}await route.continue();});
    await p2.goto(base+'/agent?task=DAG6&panel=steps');await c2('human').waitFor();
    await c2('human').getByRole('button',{name:'승인'}).click();await d2.locator('[data-ok]').click();
    await p2.waitForFunction(()=>true);await p2.waitForTimeout(300);assert.ok(armed6);
    await p2.evaluate(()=>selectTask(taskRows.find(t=>t.id==='DAG4'),false));await p2.waitForFunction(()=>steps.data?.task_id==='DAG4');
    await p2.evaluate(()=>selectTask(taskRows.find(t=>t.id==='DAG6'),false));await p2.waitForFunction(()=>steps.data?.task_id==='DAG6');
    release6();await p2.waitForTimeout(800);
    // The old decision's result (이어서 실행) is not drawn over the newer A screen; normal polling may redraw.
    assert.equal(await p2.locator('#step-panel [data-action=resume]').count(),0,'the old reload does not draw its outcome on the newer screen');
    assert.equal(await p2.evaluate(()=>steps.data?.task_id),'DAG6');
    await p2.unroute(late6);}
   // A reload that fails after a recorded approval keeps its error notice.
   {let armed7=false;p2.on('requestfinished',r=>{if(r.method()==='POST'&&r.url().endsWith('/api/workflows/approve')&&r.postData()?.includes('DAG7'))armed7=true;});
    const fail7=url=>url.pathname.endsWith('/api/workflows/executionstate')&&url.searchParams.get('task_id')==='DAG7';
    await p2.route(fail7,async route=>{if(armed7)await route.fulfill({status:500,contentType:'application/json',body:JSON.stringify({error:'INTERNAL',message:'상태를 읽지 못했습니다.'})});else await route.continue();});
    await p2.goto(base+'/agent?task=DAG7&panel=steps');await c2('human').waitFor();
    await c2('human').getByRole('button',{name:'승인'}).click();await d2.locator('[data-ok]').click();
    await p2.locator('#step-panel .notice.error').filter({hasText:'상태를 읽지 못했습니다'}).waitFor();
    await p2.waitForTimeout(300);
    assert.equal(await p2.locator('#step-panel .notice.error').count(),1,'the error notice stays');
    await p2.unroute(fail7);}
   await p2.close();}

  // The re-read before recording checks the run itself: a new generation or a cancelled task sends nothing.
  for(const change of [d=>{d.generation+=1;},d=>{d.state='cancelled';}]){
   await openTask('DAG4');let armed=false;
   const late=url=>url.pathname.endsWith('/api/workflows/executionstate')&&url.searchParams.get('task_id')==='DAG4';
   await page.route(late,async route=>{if(!armed)return route.continue();armed=false;const response=await route.fetch(),json=await response.json();change(json);await route.fulfill({response,json});});
   const sent=posts;
   await card('human').getByRole('button',{name:'승인'}).click();await dialog.waitFor();armed=true;await dialog.locator('[data-ok]').click();
   await page.locator('#step-panel .step-banner .notice').filter({hasText:'그 사이'}).waitFor();
   assert.equal(posts,sent,'nothing is recorded for a changed run');
   await page.unroute(late);
  }

  // Two approvals (the runner stops at the first, so the second is added to the answer): deciding one
  // leaves the other with no 이어서 실행; a rejection shows even while another approval waits.
  let second={state:'rejected',version:1,result:{}};
  const eight=url=>url.pathname.endsWith('/api/workflows/executionstate')&&url.searchParams.get('task_id')==='DAG8';
  // A poll still inside this handler when the test removes it (page.unroute below) is let through by
  // Playwright; the late fulfill then throws "Route is already handled", which is not a failure of
  // what this test checks.
  await page.route(eight,async route=>{const response=await route.fetch(),json=await response.json();json.nodes.a2=second;await route.fulfill({response,json}).catch(error=>{if(!/already handled/.test(error.message))throw error;});});
  await openTask('DAG8','a1');
  assert.match(await page.locator('#step-panel').textContent(),/반려된 단계\(a2\)/,'a rejection shows while another approval waits');
  second={state:'awaiting_approval',version:0,result:{}};
  await page.evaluate(()=>steps.load('DAG8'));await card('a2').waitFor();
  await card('a1').getByRole('button',{name:'승인'}).click();await dialog.locator('[data-ok]').click();
  await page.locator('#step-panel .notice').filter({hasText:'남은 승인 대기 1개'}).waitFor();
  assert.equal(await page.locator('#step-panel [data-action=resume]').count(),0);
  second={state:'rejected',version:1,result:{}};
  await page.evaluate(()=>steps.load('DAG8'));
  await page.locator('#step-panel .notice').filter({hasText:'반려된 단계(a2)'}).waitFor();
  await page.unroute(eight);

  // Preparation mode turned on after an approval: 이어서 실행 is refused with the reason.
  await openTask('DAG9');
  await card('human').getByRole('button',{name:'승인'}).click();await dialog.locator('[data-ok]').click();
  await page.locator('#step-panel [data-action=resume]').waitFor();
  await page.route('**/api/agent/tasks',async route=>{const response=await route.fetch(),json=await response.json();json.preparation_mode=true;await route.fulfill({response,json});});
  await page.evaluate(()=>refresh());await page.waitForFunction(()=>/준비 모드$/.test(document.getElementById('workspace').textContent));
  const operation=await page.locator('#task-operation').inputValue();
  if(await page.locator('#step-panel [data-action=resume]').count())await page.locator('#step-panel [data-action=resume]').click();
  else await page.evaluate(()=>startAction('task.resume'));
  await page.locator('.toast, [role=status]').filter({hasText:'준비 모드'}).first().waitFor();
  assert.equal(await page.locator('#task-operation').inputValue(),operation,'resume is not prepared in preparation mode');
  await page.unroute('**/api/agent/tasks');

  // /workflows run tab records approvals the same way and redraws the pinned graph.
  await page.goto(base+'/workflows?task=DAG10');
  const runCard=page.locator('#run-steps .step-card[data-node="human"]');await runCard.waitFor();
  const before10=posts;
  await runCard.getByRole('button',{name:'승인'}).click();await dialog.locator('[data-ok]').click();
  await page.locator('#run-steps [data-action=resume]').waitFor();
  assert.equal(posts,before10+1);
  await page.waitForFunction(()=>/완료/.test(document.querySelector('#exec-graph g[data-node="human"]')?.textContent||''));
  // Two reads in a row, the second answering first: the older answer does not clear the newer graph.
  {let first=true,releaseFirst;const held=new Promise(r=>releaseFirst=r);
   const both=url=>url.pathname.endsWith('/api/workflows/executionstate');
   await page.route(both,async route=>{if(first){first=false;await held;}await route.continue();});
   await page.locator('#execution').click();await page.locator('#execution').click();
   await page.waitForFunction(()=>document.querySelectorAll('#exec-graph g').length>0);
   releaseFirst();await page.waitForTimeout(400);
   assert.ok(await page.locator('#exec-graph g').count()>0,'the newer graph stays');
   await page.unroute(both);}
  // A failed read clears the graph and the step list with the panel (no stale picture).
  const ten=url=>url.pathname.endsWith('/api/workflows/executionstate');
  await page.route(ten,route=>route.fulfill({status:500,contentType:'application/json',body:JSON.stringify({error:'INTERNAL',message:'상태를 읽지 못했습니다.'})}));
  await page.locator('#execution').click();
  await page.locator('#run-steps .notice.error').waitFor();
  assert.equal(await page.locator('#exec-graph g').count(),0);assert.equal(await page.locator('#execution-state .node-state').count(),0);
  await page.unroute(ten);

  // /workflows: ?task= opens the run tab with the pinned graph; an explicit tab wins.
  await page.goto(base+'/workflows?task=DAG');
  await page.locator('#exec-graph g[data-node="human"]').waitFor();
  assert.equal(await page.locator('#tab-run').getAttribute('aria-selected'),'true');
  assert.equal(await page.locator('#define-panel').isHidden(),true);
  assert.match(await page.locator('#execution-state').textContent(),/human · .*완료/);
  await page.locator('#tab-run').focus();await page.keyboard.press('ArrowLeft');
  assert.equal(await page.locator('#tab-define').getAttribute('aria-selected'),'true');
  const url=new URL(page.url());assert.equal(url.searchParams.get('tab'),'define');assert.equal(url.searchParams.get('task'),'DAG');
  await page.reload();await page.waitForFunction(()=>document.getElementById('tab-define').getAttribute('aria-selected')==='true');

  // Unapplied step input: asks before another step replaces it, and blocks save.
  await page.goto(base+'/workflows?tab=define');await page.locator('#nodes li button').first().waitFor();
  await page.locator('#clone').click();await page.waitForFunction(()=>!document.getElementById('save').disabled);
  const steps=page.locator('#nodes li');
  await steps.nth(0).locator('button').first().click();
  const first=await page.locator('#selected-label').textContent();
  await page.locator('#node-fields input').first().fill('changed-id');
  await steps.nth(1).locator('button').first().click();
  await dialog.waitFor();await dialog.locator('[data-cancel]').click();await dialog.waitFor({state:'detached'});
  assert.equal(await page.locator('#selected-label').textContent(),first,'cancel keeps the step');
  assert.equal(await page.locator('#node-fields input').first().inputValue(),'changed-id','and its input');
  await page.locator('#save').click();
  await page.waitForTimeout(300);assert.match(await page.locator('#status').textContent(),/적용하지 않은 단계 입력/);
  await steps.nth(1).locator('button').first().click();await dialog.locator('[data-ok]').click();
  await page.waitForFunction(f=>document.getElementById('selected-label').textContent!==f,first);

  // Every width: no horizontal overflow on both pages.
  for(const width of [1440,1024,768,390]){
   await page.setViewportSize({width,height:900});
   for(const path of ['/agent?task=DAG&panel=steps','/workflows?task=DAG']){
    await page.goto(base+path);await page.waitForLoadState('networkidle');
    const over=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
    assert.ok(over<=1,`${path} overflows at ${width}px by ${over}px`);
   }
  }
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
