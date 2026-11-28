'use strict';
// T-24 K11·K12: the source viewer says it shows the current working copy; its tabs use the shared helper.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1280,height:900}}),base=process.argv[4];
  const errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('console',m=>{if(m.type()==='error'&&/Content Security Policy/.test(m.text()))errors.push(m.text());});
  let graphLoads=0;page.on('request',r=>{if(/\/api\/source\/graph/.test(r.url()))graphLoads++;});
  await page.goto(base+'/source?module=source&path=src/source.txt&line=1');
  const badge=page.locator('#viewer-badge .viewer-badge');await badge.waitFor();
  assert.equal(await badge.getAttribute('data-kind'),'current');
  const text=await badge.textContent();
  assert.ok(text.includes('현재 원문')&&text.includes('src/source.txt')&&/해시 [0-9a-f]{12}/.test(text),text);
  // A file that cannot be read clears the previous badge.
  await page.route('**/api/source/file**',route=>route.fulfill({status:500,contentType:'application/json',body:JSON.stringify({error:'INTERNAL',message:'읽지 못했습니다.'})}));
  await page.evaluate(()=>file('src/source.txt',1).catch(()=>{}));
  await page.waitForFunction(()=>!document.querySelector('#viewer-badge .viewer-badge'));
  await page.unroute('**/api/source/file**');
  // Shared tabs: one Tab stop, arrows switch; the graph loads once per switch to it.
  assert.deepEqual(await page.locator('#source-tabs [role=tab]').evaluateAll(t=>t.map(x=>[x.id,x.tabIndex])),[['files-tab',0],['graph-tab',-1]]);
  await page.locator('#files-tab').focus();await page.keyboard.press('ArrowRight');
  assert.equal(await page.locator('#graph-tab').getAttribute('aria-selected'),'true');
  assert.equal(await page.locator('#graph-panel').isHidden(),false);assert.equal(await page.locator('#files-panel').isHidden(),true);
  await page.waitForTimeout(300);assert.equal(graphLoads,1,'one graph load for one switch');
  await page.keyboard.press('Home');assert.equal(await page.locator('#files-panel').isHidden(),false);
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exit(1);});
