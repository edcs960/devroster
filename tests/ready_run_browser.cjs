'use strict';
// T-172 PR④: the work room's ready run panel. The plan list and the confirmation are the real
// server's; the start, the run's progress, the stop and the cost acknowledgement are answered here,
// so no run (and no AI) starts.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const {hold,readBy,settleViewport,settled,overflowReport,WAIT}=require('./browser_sync.cjs');
const json=(route,value,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(value)});
const RUNNING={plan_id:'PLAN',run:{run_id:'W1',state:'running',state_label:'실행 중',stop:'',stop_label:'',stop_now:false,current:'A',done:0,total:2,
 spend:{currency:'USD',run_limit:{amount:50,currency:'USD'}},used:1.25,resume_command:null,
 rows:[{task_id:'A',title:'Task A',state:'running',label:'실행 중',code:'',reason:''},{task_id:'B',title:'Task B',state:'queued',label:'대기',code:'',reason:''}]}};
const STOPPED={plan_id:'PLAN',run:{...RUNNING.run,state:'stopped',state_label:'멈춤',stop:'BLOCKED_STREAK',stop_label:'차단이 연속 2번 나옴',current:'',done:2,used:null,
 rows:[{task_id:'A',title:'Task A',state:'blocked',label:'차단',code:'REPEATED_FAILURE',reason:'같은 실패 반복'},{task_id:'B',title:'Task B',state:'pr_ready',label:'게시 준비',code:'',reason:'',drift:'advise'}]}};
async function fresh(browser,width,{motion='no-preference',setup=null,first='Task A'}={}){
 const page=await browser.newPage({viewport:{width,height:900},reducedMotion:motion});
 page.setDefaultTimeout(WAIT);
 if(setup)await setup(page);
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 page.on('console',m=>{if(m.type()==='error'&&!/status of (400|409)/.test(m.text()))errors.push(m.text());});
 const posts=[];page.on('request',r=>{if(r.method()==='POST'&&/\/api\/agent\/ready-run/.test(r.url()))posts.push({url:r.url().split('/api/agent/')[1],body:JSON.parse(r.postData())});});
 await page.goto(process.argv[4]+'/agent');
 await page.locator('#tasks').getByText(first).first().waitFor();
 return {page,errors,posts};
}
async function openPanel(page){
 await page.locator('#ready-run-open').focus();await page.keyboard.press('Enter');
 await page.locator('#ready-run').waitFor();
 assert.equal(await page.evaluate(()=>document.activeElement.id),'ready-run-heading','the heading takes focus');
 await page.waitForFunction(()=>document.querySelector('#ready-run-plan option')?.value==='PLAN');
}
async function check(page){
 await page.locator('#ready-run-check').focus();await page.keyboard.press('Enter');
 await page.locator('#ready-run-start').waitFor();
}
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const shots=process.argv[5];
  for(const width of [1024,768,390,1440]){
   const {page,errors,posts}=await fresh(browser,width);
   await settleViewport(page,width,900);
   // The existing work room is untouched (plan 6.5-41).
   for(const id of ['quick-fix','refresh','task-filter','primary-action','preview','execute','history','all-functions'])assert.equal(await page.locator('#'+id).count(),1,id);
   await openPanel(page);
   assert.equal(await page.locator('#ready-run-plan option').first().textContent(),'PLAN · 대상 2개');
   await check(page);
   const box=page.locator('#ready-run-preview');
   assert.deepEqual(await box.locator('tbody tr td:first-child').allTextContents(),['A','B']);
   const facts=await box.locator('.ready-run-facts').textContent();
   for(const part of ['대상2개','하루 상한$50 중 오늘 $0 사용','이번 실행 한도남은 $50까지 (자정을 넘어도)'])assert.ok(facts.includes(part),part+' in '+facts);
   assert.match(await box.locator('.ready-run-notices').textContent(),/잠자기/,'the impact notice');
   assert.ok(!await page.locator('#ready-run-start').isDisabled());
   await settled(page);
   assert.equal(await overflowReport(page),'',`no overflow at ${width}px`);
   await page.locator('#ready-run').screenshot({path:`${shots}/ready-run-preview-${width}.png`});
   if(width===1440){
    // Keyboard only: the confirmation names what the run does and does not do; Esc sends nothing.
    await page.locator('#ready-run-start').focus();await page.keyboard.press('Enter');
    const dialog=page.locator('dialog.modal');await dialog.waitFor();
    assert.equal(await dialog.locator('h2').textContent(),'준비된 작업 2개를 차례로 실행할까요?');
    const said=await dialog.textContent();
    for(const part of ['게시·완료는 하지 않습니다.','계획 승인과 별도 확인입니다.','이번 실행은 남은 $50까지 씁니다(자정을 넘어도).','하루 상한 $50'])assert.ok(said.includes(part),part);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0,'the dialog fits');
    await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
    assert.equal(posts.filter(p=>p.url==='ready-run-start').length,0);
    assert.equal(await page.evaluate(()=>document.activeElement.id),'ready-run-start','focus goes back');
    // Confirmed: one start with the digest shown, then the run's progress.
    let run={plan_id:'PLAN',run:null};
    await page.route('**/api/agent/ready-run?plan=PLAN',r=>json(r,run));
    await page.route('**/api/agent/ready-run-start',r=>{run=RUNNING;return json(r,{id:'W1',state:'queued'});});
    await page.keyboard.press('Enter');await dialog.waitFor();await dialog.locator('[data-ok]').click();
    await page.getByText('차례 실행을 요청했습니다.',{exact:false}).waitFor();
    const started=posts.find(p=>p.url==='ready-run-start');
    assert.deepEqual(Object.keys(started.body).sort(),['digest','limit','plan_id','request_id']);
    assert.equal(started.body.limit,50);assert.match(started.body.digest,/^[0-9a-f]{16}$/);assert.match(started.body.request_id,/^[A-Za-z0-9]{1,32}$/);
    const progress=page.locator('#ready-run-progress');
    await progress.locator('.ready-run-status',{hasText:'0/2'}).waitFor();
    assert.match(await progress.locator('.ready-run-status').textContent(),/실행 중0\/2지금: A이번 실행 사용 \$1\.25 \/ \$50/);
    assert.ok(await page.locator('#ready-run-preview').isHidden(),'the confirmation closes');
    // The current task opens in the work room.
    await progress.getByRole('button',{name:'지금: A'}).click();
    await page.waitForFunction(()=>document.getElementById('selected-id').textContent==='A');
    // Stop after the task: the request and the toast; stop now asks first and Esc keeps it running.
    await page.route('**/api/agent/ready-run-stop',r=>{const now=JSON.parse(r.request().postData()).now;run={plan_id:'PLAN',run:{...RUNNING.run,state:'stopping',state_label:'멈추는 중',stop_now:now}};return json(r,{state:'stopping'});});
    await page.locator('#ready-run-stop-now').click();await dialog.waitFor();
    assert.match(await dialog.textContent(),/진행 중인 호출 하나는 끝까지 갑니다/);
    await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
    assert.equal(posts.filter(p=>p.url==='ready-run-stop').length,0);
    await page.locator('#ready-run-stop').click();
    await page.getByText('지금 작업이 검증까지 끝나면 멈춥니다.',{exact:false}).waitFor();
    assert.deepEqual(posts.filter(p=>p.url==='ready-run-stop').map(p=>p.body),[{plan_id:'PLAN',now:false}]);
    await progress.locator('.badge',{hasText:'멈추는 중'}).waitFor();
    assert.ok(await page.locator('#ready-run-stop').isDisabled(),'asked already');
    await page.locator('#ready-run-stop-now').click();await dialog.waitFor();await dialog.locator('[data-ok]').click();
    await page.getByText('다음 AI 호출 전에 멈춥니다.',{exact:false}).waitFor();
    // The result: why it stopped, each task's outcome, the blocked one's report link.
    run=STOPPED;
    await progress.getByText('멈춘 이유: 차단이 연속 2번 나옴').waitFor();
    assert.deepEqual(await progress.locator('tbody .badge').allTextContents(),['차단','게시 준비(드리프트 확인 필요)']);
    assert.equal(await page.locator('#ready-run-stop').count(),0,'nothing to stop');
    await progress.getByRole('button',{name:'차단 원인 보기'}).click();
    await page.locator('#action-result').waitFor();
    await page.waitForFunction(()=>document.getElementById('selected-id').textContent==='A');
    await page.locator('#ready-run').screenshot({path:`${shots}/ready-run-result-${width}.png`});
    // Esc closes the panel and focus goes back to its button.
    await page.locator('#ready-run-close').focus();await page.keyboard.press('Escape');
    await page.locator('#ready-run').waitFor({state:'hidden'});
    assert.equal(await page.evaluate(()=>document.activeElement.id),'ready-run-open');
   }
   assert.deepEqual(errors,[]);
   await page.close();
  }
  {// The start's console job fails after it was queued: the panel says so, the next start is a new request.
   const {page,errors,posts}=await fresh(browser,1024);
   let asked='';
   await page.route('**/api/agent/ready-run-start',r=>{asked=JSON.parse(r.request().postData()).request_id;return json(r,{id:asked,state:'queued'});});
   await page.route('**/api/agent/history?limit=20',r=>json(r,{jobs:[{id:asked,operation:'task.run-ready',state:'failed',error:'확인한 뒤 대상이 바뀌어 시작하지 않았습니다.'}]}));
   await openPanel(page);await check(page);
   assert.match(await page.locator('#ready-run-preview tbody tr').first().textContent(),/시도 20회 · 재진입 1회 · AI 시간 2시간 · 한 번 호출 최대 30분/);
   const dialog=page.locator('dialog.modal');
   for(const round of [1,2]){
    await page.locator('#ready-run-start').click();await dialog.waitFor();
    assert.match(await dialog.textContent(),/한 번 호출은 최대 30분까지 걸릴 수 있습니다/);
    await dialog.locator('[data-ok]').click();
    const alert=page.locator('#ready-run-preview [role=alert]');await alert.waitFor();
    assert.match(await alert.textContent(),/차례 실행을 시작하지 못했습니다확인한 뒤 대상이 바뀌어 시작하지 않았습니다\./,`round ${round}`);
    if(round===1)await check(page);
   }
   const starts=posts.filter(p=>p.url==='ready-run-start').map(p=>p.body.request_id);
   assert.equal(starts.length,2);assert.notEqual(starts[0],starts[1],'a failed request id is not reused');
   assert.deepEqual(errors,[]);
   await page.close();
  }
  {// Another plan's buttons never stay; focus stays put across polls; a task past the list opens by ID.
   let hideA=true;
   const drop=async r=>{const res=await r.fetch(),v=await res.json();
    if(hideA&&Array.isArray(v.tasks?.tasks)){v.tasks.tasks=v.tasks.tasks.filter(t=>t.id!=='A');v.tasks.has_next=true;}else if(hideA&&Array.isArray(v.tasks)){v.tasks=v.tasks.filter(t=>t.id!=='A');v.has_next=true;}
    await r.fulfill({response:res,json:v});};
   let used=1.25,broken=false;
   const {page,errors,posts}=await fresh(browser,1440,{first:'Task B',setup:async page=>{
    await page.route('**/api/agent/bootstrap',drop);await page.route('**/api/agent/tasks',drop);
    await page.route('**/api/agent/ready-run-plans',r=>json(r,{plans:[{plan_id:'PLAN',project_id:'P',targets:0,state:'running',state_label:'실행 중'},{plan_id:'PLAN2',project_id:'P',targets:1,state:'',state_label:''}]}));
    await page.route('**/api/agent/ready-run?plan=PLAN',r=>broken?json(r,{error:'잠시 읽지 못함'},409):json(r,{...RUNNING,run:{...RUNNING.run,used}}));
    await page.route('**/api/agent/ready-run?plan=PLAN2',r=>json(r,{plan_id:'PLAN2',run:null}));}});
   assert.equal(await page.locator('#tasks').getByText('Task A').count(),0,'A is past the list');
   await openPanel(page);
   const stop=page.locator('#ready-run-stop');await stop.waitFor();
   await stop.focus();
   const reads=await readBy(page,'ready-run');
   used=2.5;await reads.done();
   await page.locator('#ready-run-progress .ready-run-status',{hasText:'$2.5'}).waitFor();
   assert.equal(await page.evaluate(()=>document.activeElement.id),'ready-run-stop','focus stays on the button a poll redrew');
   // A failed reading keeps the run shown, stop buttons too, and the same answer after it draws again (Codex 2nd).
   broken=true;
   const note=page.locator('#ready-run-progress .ready-run-poll-error');await note.waitFor();
   assert.match(await note.textContent(),/진행을 다시 읽지 못했습니다: 잠시 읽지 못함/);
   assert.equal(await page.locator('#ready-run-stop').count(),1,'the buttons stay');
   broken=false;await note.waitFor({state:'detached'});
   assert.equal(await page.locator('#ready-run-stop').count(),1);
   const held=await hold(page,'**/api/agent/ready-run?plan=PLAN2');
   try{
    await page.locator('#ready-run-plan').selectOption('PLAN2');
    await held.hit;
    assert.equal(await page.locator('#ready-run-stop').count(),0,"the earlier plan's buttons go at once");
   }finally{held.release(r=>json(r,{plan_id:'PLAN2',run:null}));}
   await page.locator('#ready-run-plan').selectOption('PLAN');
   await page.locator('#ready-run-progress').getByRole('button',{name:'A',exact:true}).click();
   await page.waitForFunction(()=>document.getElementById('selected-id').textContent==='A');
   assert.equal(await page.locator('#error').isVisible(),false);
   // The list's next refresh (A still past its first 100) keeps A selected (Codex 2nd).
   const lists=await readBy(page,'tasks');await lists.done();
   assert.equal(await page.locator('#selected-id').textContent(),'A');
   assert.equal(await page.locator('#task-detail').isVisible(),true);
   // In the first 100 for a while, then out again: still selected (Codex 3rd).
   hideA=false;await (await readBy(page,'tasks')).done();
   await page.locator('#tasks').getByText('Task A').first().waitFor();
   hideA=true;await (await readBy(page,'tasks')).done();
   await page.waitForFunction(()=>!document.querySelector('#tasks')?.textContent.includes('Task A'));
   assert.equal(await page.locator('#selected-id').textContent(),'A');
   assert.equal(await page.locator('#task-detail').isVisible(),true);
   assert.equal(posts.filter(p=>p.url==='ready-run-stop').length,0);
   assert.deepEqual(errors,[]);
   await page.close();
  }
  {// A refusal: the banner says why, links the settings and the start stays off (plan 6.5-39).
   for(const code of ['DAILY_CAP_NONE','BILLING_UNKNOWN','PRICE_UNKNOWN']){
    const {page,errors}=await fresh(browser,768,{motion:'reduce'});
    await page.route('**/api/agent/ready-run-preview',async r=>{const res=await r.fetch(),v=await res.json();v.refusal={code,message:'이유 '+code};await r.fulfill({response:res,json:v});});
    await openPanel(page);await check(page);
    const alert=page.locator('#ready-run-preview [role=alert]');
    assert.match(await alert.textContent(),new RegExp('차례 실행을 시작할 수 없습니다이유 '+code));
    assert.equal(await alert.getByRole('link',{name:'프로젝트 설정 열기'}).getAttribute('href'),'/setup#development');
    assert.ok(await page.locator('#ready-run-start').isDisabled());
    assert.match(await page.locator('#ready-run-preview .ready-run-notices').textContent(),/잠자기/);
    assert.deepEqual(errors,[]);
    await page.close();
   }
  }
  {// D52: a drift check without its usage, acknowledged from the panel after a confirmation.
   const {page,errors,posts}=await fresh(browser,390);
   let unsettledLeft=true;
   await page.route('**/api/agent/ready-run-preview',async r=>{const res=await r.fetch(),v=await res.json();
    if(unsettledLeft){v.unsettled_drift=[{task_id:'A',check_id:'DRIFT-1'}];v.refusal={code:'PRICE_UNKNOWN',message:'비용 기록이 빠진 드리프트 검사가 1건(A) 있습니다.'};}
    await r.fulfill({response:res,json:v});});
   await page.route('**/api/agent/ready-run-drift-checked',r=>{unsettledLeft=false;return json(r,{check_id:'DRIFT-1',task_id:'A',state:'acknowledged'});});
   await openPanel(page);await check(page);
   const ack=page.getByRole('button',{name:'A의 드리프트 검사 DRIFT-1 비용 확인함'});
   assert.ok(await page.locator('#ready-run-start').isDisabled());
   assert.equal(await overflowReport(page),'','no overflow at 390px');
   await ack.click();
   const dialog=page.locator('dialog.modal');await dialog.waitFor();
   assert.match(await dialog.textContent(),/하루 상한 합계는 바뀌지 않습니다/);
   await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
   assert.equal(posts.filter(p=>p.url==='ready-run-drift-checked').length,0);
   await ack.click();await dialog.waitFor();await dialog.locator('[data-ok]').click();
   await page.getByText('드리프트 검사 비용을 확인했다고 기록했습니다.').waitFor();
   await page.waitForFunction(()=>!document.querySelector('#ready-run-preview .ready-run-unsettled'));
   assert.ok(!await page.locator('#ready-run-start').isDisabled(),'nothing refuses now');
   assert.deepEqual(posts.filter(p=>p.url==='ready-run-drift-checked').map(p=>p.body),[{check_id:'DRIFT-1'}]);
   await page.locator('#ready-run').screenshot({path:`${shots}/ready-run-drift-390.png`});
   assert.deepEqual(errors,[]);
   await page.close();
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
