'use strict';
// T-24 U7 (K13·K14·K15): Studio step in the address, back/forward, the three spec columns, and the
// handoff panel showing the server's source conditions. Mode `blocked`: an open high finding.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const [base,first,second,mode]=process.argv.slice(4);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const q=()=>new URL(page.url()).searchParams;
  const shown=step=>page.waitForFunction(s=>!document.getElementById(s+'-panel').hidden,step);
  if(mode==='blocked'){
   await page.goto(base+'/studio?project_id='+first+'&step=handoff');await shown('handoff');
   await page.locator('#handoff-status [data-condition=review]').waitFor();
   assert.match(await page.locator('#handoff-status [data-condition=review]').textContent(),/○ 독립 검토 심각 지적 없음 · 열린 심각한 지적 1건/);
   assert.equal(await page.locator('#download-handoff').isDisabled(),true,'the ZIP follows the server rule');
   assert.equal(await page.locator('#prepare-development').isDisabled(),true);
   assert.deepEqual(errors,[]);return;
  }
  // K13: the step and the open document are in the address; reload and back restore them.
  await page.goto(base+'/studio?project_id='+first+'&step=spec');await shown('spec');
  await page.waitForFunction(()=>new URL(location.href).searchParams.get('view'));
  const doc=q().get('view');assert.ok(doc);
  const before=await page.evaluate(()=>history.length);
  await page.locator('#steps button[data-step=mock]').click();await shown('mock');
  assert.equal(q().get('step'),'mock');assert.ok(q().get('view'),'the open screen is in the address');
  assert.equal(await page.evaluate(()=>history.length),before+1,'a chosen step is a history entry');
  await page.goBack();await shown('spec');assert.equal(q().get('step'),'spec');assert.equal(q().get('view'),doc);
  await page.goForward();await shown('mock');
  await page.reload();await shown('mock');assert.equal(q().get('project_id'),first);
  await page.goto(base+'/studio?project_id='+first+'&step=nowhere');await shown('brief');await page.waitForFunction(()=>new URL(location.href).searchParams.get('step')==='brief');
  // K14: the three spec columns do not overlap and the bottom controls stay inside the frame.
  for(const [width,height] of [[1440,900],[1024,700]]){
   await page.setViewportSize({width,height});
   await page.goto(base+'/studio?project_id='+first+'&step=spec');await shown('spec');
   const boxes=await page.evaluate(()=>{const r=s=>document.querySelector(s).getBoundingClientRect();return{frame:r('.spec-layout'),docs:r('.doc-column'),editor:r('.document-editor'),side:r('.spec-inspector'),bottom:r('.document-regenerate')};});
   assert.ok(boxes.docs.right<=boxes.editor.left+1&&boxes.editor.right<=boxes.side.left+1,`columns overlap at ${width}x${height}`);
   assert.ok(boxes.bottom.bottom<=boxes.frame.bottom+1,`the regenerate controls are cut off at ${width}x${height}`);
   const scrolls=await page.evaluate(()=>{const area=document.getElementById('document-body');area.value='줄\n'.repeat(400);return area.scrollHeight>area.clientHeight&&getComputedStyle(area).overflowY!=='visible';});
   assert.ok(scrolls,'the editor scrolls inside its column');
  }
  await page.setViewportSize({width:1440,height:900});
  // K15: the handoff panel shows the server's conditions and the five steps.
  await page.goto(base+'/studio?project_id='+first+'&step=handoff');await shown('handoff');
  await page.locator('#handoff-status [data-condition=review]').waitFor();
  assert.equal(await page.locator('#handoff-status .check-row:not(.done)').count(),0);
  assert.equal(await page.locator('#download-handoff').isDisabled(),false);
  assert.equal(await page.locator('#handoff-steps li').count(),5);
  // Two more entries of the first project in this document, so back steps stay in the page.
  await page.locator('#steps button[data-step=spec]').click();await shown('spec');
  await page.locator('#steps button[data-step=mock]').click();await shown('mock');
  // Another project: the address follows; unsaved input asks before going back, cancel keeps it.
  await page.locator('#projects').selectOption(second);
  await page.waitForFunction(p=>new URL(location.href).searchParams.get('project_id')===p,second);
  await page.locator('#steps button[data-step=brief]').click();await shown('brief');
  await page.fill('#brief','저장하지 않은 기획 내용');
  // One step back stays in this project (no question); two steps back reach the first project.
  await page.goBack();await shown('mock');assert.equal(q().get('project_id'),second);
  assert.equal(await page.inputValue('#brief'),'저장하지 않은 기획 내용','a step change keeps the draft');
  await page.goBack({waitUntil:'commit'}).catch(()=>{});
  const dialog=page.locator('dialog.modal');await dialog.waitFor();
  await dialog.locator('[data-cancel]').click();await dialog.waitFor({state:'detached'});
  await page.waitForFunction(p=>new URL(location.href).searchParams.get('project_id')===p,second);
  assert.equal(await page.inputValue('#brief'),'저장하지 않은 기획 내용','cancel keeps the typing');
  // Back again while the question is open: still one question; cancel returns to the project on
  // screen, and the next back asks again (nothing is left suppressed).
  await page.goBack({waitUntil:'commit'}).catch(()=>{});await dialog.waitFor();
  await page.evaluate(()=>history.back());await page.waitForTimeout(300);
  assert.equal(await page.locator('dialog.modal').count(),1);
  await dialog.locator('[data-cancel]').click();await dialog.waitFor({state:'detached'});
  await page.waitForFunction(p=>new URL(location.href).searchParams.get('project_id')===p,second);
  assert.equal(await page.inputValue('#brief'),'저장하지 않은 기획 내용');
  await page.goBack({waitUntil:'commit'}).catch(()=>{});await dialog.waitFor();await dialog.locator('[data-ok]').click();
  await page.waitForFunction(p=>new URL(location.href).searchParams.get('project_id')===p,first);
  await page.waitForFunction(p=>document.getElementById('projects').value===p,first);
  // Forward to the second project, back while the first one's load is held, forward again: the
  // late answer of the first project does not replace the second one on screen.
  await page.goForward();await page.waitForFunction(p=>document.getElementById('projects').value===p,second);
  let release;const held=new Promise(r=>release=r),slow=url=>url.pathname==='/api/studio/project'&&url.searchParams.get('id')===first;
  await page.route(slow,async route=>{await held;await route.continue();});
  await page.goBack({waitUntil:'commit'}).catch(()=>{});await page.waitForTimeout(200);
  await page.goForward({waitUntil:'commit'}).catch(()=>{});await page.waitForTimeout(200);
  release();await page.waitForTimeout(500);await page.unroute(slow);
  assert.equal(q().get('project_id'),second);
  assert.equal(await page.inputValue('#projects'),second,'the second project stays on screen');
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
