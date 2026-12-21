'use strict';
// T-199 PR②: the settings screen's "allowed local ports" field (checked like the server checks it,
// warnings under it, off while the network is allowed) and the hook rows' badges, at four widths.
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[2]);
const {settled,settleViewport,overflowReport}=require('./browser_sync.cjs');
const base=process.argv[4];
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[3],headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  const saved=async()=>(await (await page.request.get(base+'/api/setup/bootstrap')).json()).settings;
  await page.goto(base+'/setup#development');await page.waitForFunction(()=>document.getElementById('name').value);
  await page.locator('a[href="#development"]').click();
  const card=page.locator('#gates .card').first();
  await card.locator('details.gate-advanced summary').click();
  assert.match(await card.locator('details.gate-advanced summary').textContent(),/필수 검증·네트워크$/);
  const ports=card.locator('[data-field=local_ports]'),net=card.locator('[data-field=network]');
  const warning=card.locator('.port-warning');
  // Keyboard: the port field follows the network checkbox.
  await net.focus();await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(()=>document.activeElement.dataset.field),'local_ports');
  // Each refused value: a message under the field once it changes, and the save is not sent.
  const errorBox=async()=>page.locator('#'+(await ports.getAttribute('id'))+'-error');
  for(const [value,words] of [['70000',/1~49151 사이 숫자/],['abc',/1~49151 사이 숫자/],['8768',/화면·디버그 포트/],['50051',/자동으로 나눠 주는 범위\(49152~65535\)/]]){
   await ports.fill(value);await ports.press('Tab');
   const box=await errorBox();await box.waitFor({state:'visible'});
   assert.match(await box.textContent(),words);
   assert.equal(await ports.evaluate(el=>el.checkValidity()),false);
  }
  let sent=false;const watch=r=>{if(r.method()==='POST'&&r.url().endsWith('/api/setup/save'))sent=true;};
  page.on('request',watch);
  await page.locator('#development-actions [data-step-save]').click();
  await page.waitForFunction(()=>document.getElementById('notice').textContent.startsWith('입력 확인'));
  page.off('request',watch);assert.equal(sent,false,'an invalid port is not sent');
  // A risky port is warned, not refused; the value round-trips sorted and without duplicates.
  await ports.fill('5432, 5037 5432');await ports.press('Tab');
  await warning.waitFor({state:'visible'});assert.match(await warning.textContent(),/주의 5037: adb/);
  const response=page.waitForResponse(r=>r.url().endsWith('/api/setup/save'));
  await page.locator('#development-actions [data-step-save]').click();
  assert.equal((await response).status(),200);
  await page.waitForFunction(()=>document.querySelector('#development-actions [data-step-state]').textContent==='저장됨');
  assert.deepEqual((await saved()).verification[0].local_ports,[5037,5432]);
  // The network allowed: the field is off (also after a save turns every input back on) and its list goes.
  const again=page.locator('#gates .card').first();
  await again.locator('details.gate-advanced summary').click();
  const ports2=again.locator('[data-field=local_ports]');
  assert.equal(await ports2.inputValue(),'5037, 5432');
  await again.locator('[data-field=network]').check();
  assert.equal(await ports2.isDisabled(),true);
  assert.match(await again.locator('.port-warning').textContent(),/저장하면 이 포트 목록은 지워집니다/);
  const second=page.waitForResponse(r=>r.url().endsWith('/api/setup/save'));
  await page.locator('#development-actions [data-step-save]').click();
  assert.equal((await second).status(),200);
  await page.waitForFunction(()=>document.querySelector('#development-actions [data-step-state]').textContent==='저장됨');
  const row=(await saved()).verification[0];
  assert.equal(row.network,true);assert.equal('local_ports' in row,false);
  const third=page.locator('#gates .card').first();
  assert.equal(await third.locator('[data-field=local_ports]').isDisabled(),true,'still off after the save');
  await third.locator('details.gate-advanced summary').click();
  await third.locator('[data-field=network]').uncheck();
  assert.equal(await third.locator('[data-field=local_ports]').isDisabled(),false);
  // A port a preview service also uses is warned under the command's field.
  await third.locator('[data-field=local_ports]').fill('6379');
  await page.locator('#add-preview').click();
  await page.locator('#preview-services .card').last().locator('[data-field=port]').fill('6379');
  await third.locator('.port-warning').waitFor({state:'visible'});
  assert.match(await third.locator('.port-warning').textContent(),/미리보기 서비스·허용 origin도 6379 포트를 씁니다/);
  // Four widths: nothing wider than the screen with the advanced settings open.
  for(const width of [1440,1024,768,390]){
   await settleViewport(page,width,900);
   assert.equal(await overflowReport(page),'',`development at ${width}px`);
  }
  // Hook rows: what each hook reaches, and what an approved port means here.
  await settleViewport(page,1440,1000);
  await page.locator('a[href="#guidance"]').click();
  const seed=page.locator('#ai-hooks-list li',{hasText:'seed.py'});await seed.waitFor({state:'visible'});
  assert.equal(await seed.locator('.badge',{hasText:'로컬 포트 5432·6379'}).count(),1);
  assert.notEqual((await seed.locator('.hint').last().textContent()).trim(),'');
  assert.equal(await page.locator('#ai-hooks-list li',{hasText:'fetch.py'}).locator('.badge',{hasText:'네트워크 허용'}).count(),1);
  assert.equal(await page.locator('#ai-hooks-list li',{hasText:'plain.py'}).locator('.badge').count(),1,'only its moment');
  for(const width of [1440,1024,768,390]){
   await settleViewport(page,width,900);
   assert.equal(await overflowReport(page),'',`hooks at ${width}px`);
  }
  await settled(page);
  assert.deepEqual(errors,[]);
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1);});
