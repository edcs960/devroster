'use strict';
// T-170 PR②: the work room shows the stop report of a blocked task as a table.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const base=process.argv[4];
  for(const width of [1440,1024,768,390]){
   const page=await browser.newPage({viewport:{width,height:900}});
   const errors=[];page.on('pageerror',e=>errors.push(e.message));
   page.on('console',m=>{if(m.type()==='error')errors.push(m.text());});
   let dialogs=0;page.on('dialog',d=>{dialogs++;d.dismiss();});
   await page.goto(base+'/agent?task=DAG');
   const primary=page.locator('#primary-action');
   await page.waitForFunction(()=>document.getElementById('primary-action')?.textContent==='차단 원인 보기');
   // Keyboard only: focus the button and press Enter.
   await primary.focus();await page.keyboard.press('Enter');
   const report=page.locator('#action-result .blocked-report:not(.blocked-report-note)');  // T-176: the note box follows the table
   await report.waitFor();
   assert.equal(await page.locator('#action-result-title').textContent(),'차단 원인');
   assert.match(await report.locator('h3').textContent(),/시도별 기록/);
   assert.match(await report.textContent(),/같은 실패가 반복되어 멈췄습니다 · 대상 단계 developer · 확인한 단계 verify/);
   const rows=report.locator('tbody tr:not(.blocked-report-ai-row)');
   assert.equal(await rows.count(),3);
   // The note retry's AI report sits on its own full-width row under the third try.
   const ai=report.locator('tbody tr.blocked-report-ai-row');
   assert.equal(await ai.count(),1);
   assert.equal(await ai.locator('td').getAttribute('colspan'),'4');
   assert.ok(await ai.evaluate(r=>r.previousElementSibling.textContent.includes('3번째')));
   // Every column fits without sideways scrolling from 768px up.
   if(width>=768)assert.ok(await report.locator('.table-wrap').evaluate(el=>el.scrollWidth<=el.clientWidth),`table fits at ${width}px`);
   assert.deepEqual(await report.locator('thead th').allTextContents(),['시도','실패한 검사','결과','바뀐 파일']);
   assert.match(await rows.nth(0).textContent(),/1번째처음 실행/);assert.doesNotMatch(await rows.nth(0).textContent(),/직전과/,'nothing to compare the first try with');
   assert.match(await rows.nth(2).textContent(),/재진입 2회 뒤/);
   assert.match(await rows.nth(0).textContent(),/:src\/source\.txt/);
   assert.match(await rows.nth(1).textContent(),/직전과 같은 실패/);
   assert.match(await rows.nth(2).textContent(),/다른 방법 메모를 받은 시도/);
   assert.doesNotMatch(await rows.nth(0).textContent(),/다른 방법 메모/);
   const said=await ai.textContent();
   assert.match(said,/AI 보고\(검증 안 됨\)/);
   // The AI's report is text: the markup in it is shown, never parsed into elements.
   assert.match(said,/<img src=x onerror=alert\(1\)>/);
   assert.equal(await report.locator('img').count(),0);
   // No page-wide horizontal scroll: a narrow screen scrolls the table inside its own box.
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0,`no overflow at ${width}px`);
   if(width===390){
    const wrap=report.locator('.table-wrap');
    assert.ok(await wrap.evaluate(el=>el.scrollWidth>el.clientWidth),'the table scrolls inside its box');
    // Tab reaches the scrolling box so a keyboard user can scroll it too.
    assert.equal(await wrap.getAttribute('tabindex'),'0');
    // The AI report stays readable: no wider than the scrolling box, still in view when scrolled.
    const ai=report.locator('.blocked-report-ai');
    await wrap.evaluate(el=>{el.scrollLeft=el.scrollWidth;});
    const [box,view]=await Promise.all([ai.boundingBox(),wrap.boundingBox()]);
    assert.ok(box.width<=view.width&&box.x>=view.x-1&&box.x+box.width<=view.x+view.width+1,JSON.stringify([box,view]));
   }
   if(width===1440){
    // Edge rows the real run does not make: an uncomparable failure, a lower-bound count, no try.
    const edge=await page.evaluate(()=>{const s=globalThis.DevRosterBlockedReport.render({cause:'reentry_spent',rows_total:12,rows:[
     {generation:1,attempt_id:'a',attempt_no:2,failed_checks:['slow'],verdict:'retry',outcome:'reentered',same_failure:false,
      files_known:true,files:['a:x'],count:5,count_exact:false,files_scope:'unknown',declared_files:['y'],declared_count:2,declared_hidden:2},
     {generation:2,applied_files:['a:z'],applied_count:4,files_known:false,issue_type:'bug'}]});
     return {text:s.textContent,none:globalThis.DevRosterBlockedReport.render({rows:[]})};});
    for(const said of ['직전과 같은 실패로 확인되지 않음','외 최소 4개','바뀐 파일 5개 이상','훅 실행 여부는 알 수 없음','표시하지 않은 경로 2개',
     '이 단계의 시도 기록을 확인할 수 없음','수정안으로 적용한 파일','외 3개','외 1개','AI 검토 지적: bug','전체 12회 중 최근 2회만']) assert.ok(edge.text.includes(said),said);
    assert.ok(!edge.text.includes('직전과 다른')&&!edge.text.includes('undefined'),edge.text);
    assert.equal(edge.none,null);
   }
   await page.screenshot({path:`${process.argv[5]}/blocked-report-${width}.png`,fullPage:true});
   assert.equal(dialogs,0);
   assert.deepEqual(errors,[]);
   await page.close();
  }
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
