(() => {
  'use strict';
  // Readable failure text: network/parse errors become a Korean hint, server messages pass through.
  const errText = error => globalThis.DevRosterUI ? globalThis.DevRosterUI.errorMessage(error) : (error?.message || String(error));
  // The login check follows the visible option only; it is hidden while shared AI tools run.
  const authCheck = () => !$('check-auth-label').hidden && $('check-auth').checked;
  // Shared confirmation dialog (ui-feedback.js); falls back to the browser dialog if it is missing.
  const ask = (title, body, confirm, opts = {}) => globalThis.DevRosterUI ? globalThis.DevRosterUI.confirmAction(title, body, confirm, opts) : Promise.resolve(window.confirm(title + '\n' + body));
  const $ = id => document.getElementById(id);
  const state = {token:'',settings:null,presets:{},catalog:{},providers:{},roleCatalog:[],skillCatalog:{bundles:{}},skills:null,sharedAi:null,aiTools:null,roles:null,dirty:false,pending:false,folderTarget:null,selectedRole:''};
  const make = (tag,text,cls) => {const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el;};
  const hold=(el,prefer)=>globalThis.DevRosterUI?.holdFocus?globalThis.DevRosterUI.holdFocus(el,prefer):()=>{};
  const notice = (text,error=false) => {$('notice').classList.toggle('instruction',text==='설정을 확인하고 저장해주세요.');$('notice').textContent=text;$('notice').classList.toggle('error',error);};
  // Success is a toast (T-24 K27); the status line keeps only what must stay readable: a next step
  // the user still has to take (`next`), progress and failures.
  const done = (text,next='',type='success') => {notice(next);if(globalThis.DevRosterUI)globalThis.DevRosterUI.toast(text,{type});else notice(next?text+' '+next:text);};
  const stepIds=['project','ai','roles','guidance','development','environment','diagnosis'];
  // T-24 K17: changes are tracked per step; `state.dirty` reads "any step changed" and setting it
  // marks the step being edited (the visible one), so the existing handlers keep working.
  const SAVABLE=['project','ai','roles','guidance','development','environment'];
  const dirtySteps=new Set();
  const MISSING=' (없는 모듈 · 다시 선택 필요)';  // a module choice whose module is not in the list
  const visibleStep=()=>{const id=location.hash.slice(1);return stepIds.includes(id)?id:'project';};
  Object.defineProperty(state,'dirty',{configurable:true,get(){return dirtySteps.size>0;},set(value){if(value){const step=visibleStep();if(SAVABLE.includes(step)){dirtySteps.add(step);}}else dirtySteps.clear();syncStepBars();}});
  function syncContext(id=location.hash.slice(1)||'project') {
    const names={project:'프로젝트',ai:'사용할 AI',roles:'개발 역할',guidance:'AI 지침',development:'개발·검증',environment:'환경변수·연동',diagnosis:'준비 상태'};
    const help={project:'프로젝트 폴더와 모듈의 수정 허용 경로를 확인하세요.',ai:'도구·모델 선택은 다음 생성/개발 작업에 사용합니다. 유료 실행은 별도입니다.',roles:'역할 순서 변경은 저장 후 프로젝트 Workflow에 반영됩니다.',guidance:'스킬 선택은 이 단계 저장으로, 규칙·설치·훅 승인은 누르는 즉시 반영됩니다.',development:'검증 명령과 미리보기 서비스는 승인 작업의 기준입니다.',environment:'비밀값은 다시 표시하지 않습니다. 유지·교체·삭제를 구분하세요.',diagnosis:'저장한 설정을 검사합니다. 진단 성공이 실제 AI 실행 성공을 뜻하지 않습니다.'};
    if(!$('setup-context-step'))return;
    $('setup-context-step').textContent=names[id]||names.project;
    $('setup-context-help').textContent=state.settings?.preparation_mode&&id==='ai'?'준비 모드 · 기본 AI를 활성화하고 인증을 확인하면 AI 작업을 실행할 수 있습니다.':help[id]||help.project;
    $('setup-context-name').textContent=$('name').value||'프로젝트 이름 미입력';
    $('setup-context-revision').textContent=state.dirty?'변경됨 · 저장 필요':$('revision').textContent;
    const heading=document.querySelector('.intro h1');if(heading)heading.textContent='설정 / '+(names[id]||names.project);
  }
  function activateStep(id,focus=false,syncUrl=true) {
    if(!stepIds.includes(id))id='project';
    for(const key of stepIds)$(key).hidden=key!==id;
    for(const link of document.querySelectorAll('#setup-steps a')) {
      if(link.hash==='#'+id)link.setAttribute('aria-current','step');else link.removeAttribute('aria-current');
    }
    if(syncUrl&&location.hash!=='#'+id)history.replaceState(null,'','#'+id);
    syncContext(id);
    if(focus){const heading=$(id).querySelector('h2');heading.tabIndex=-1;heading.focus();}
  }
  for(const link of document.querySelectorAll('#setup-steps a'))link.addEventListener('click',event=>{
    event.preventDefault();activateStep(link.hash.slice(1),true);
  });
  window.addEventListener('hashchange',()=>activateStep(location.hash.slice(1),true));
  activateStep(location.hash.slice(1),false,false);
  let invalidTarget=null;
  $('settings-form').addEventListener('click',()=>queueMicrotask(()=>syncContext()));
  const touch=event=>{const step=event.target.closest?.('[data-setup-step]')?.id;if(SAVABLE.includes(step)){dirtySteps.add(step);syncStepBars();}else state.dirty=true;};
  $('settings-form').addEventListener('input',event=>{if(['routing-task','routing-phase'].includes(event.target.id))return;touch(event);syncContext();});
  $('settings-form').addEventListener('change',event=>{if(['routing-task','routing-phase'].includes(event.target.id))return;touch(event);syncContext();if(event.target.dataset.field==='enabled'||event.target.closest('#price-book'))renderBilling();});
  $('settings-form').addEventListener('invalid',event=>{
    event.preventDefault();if(invalidTarget)return;invalidTarget=event.target;
    const panel=invalidTarget.closest('[data-setup-step]');if(panel)activateStep(panel.id);
    let ancestor=invalidTarget.parentElement;while(ancestor){if(ancestor.tagName==='DETAILS')ancestor.open=true;ancestor=ancestor.parentElement;}
    fieldError(invalidTarget,invalidTarget.validationMessage);notice('입력 확인: '+invalidTarget.validationMessage,true);
    requestAnimationFrame(()=>{invalidTarget.focus();invalidTarget=null;});
  },true);
  $('settings-form').addEventListener('input',event=>clearFieldError(event.target));
  // T-199: a port shared with a preview service is warned under the verification command's port field.
  $('preview-services').addEventListener('input',()=>document.querySelectorAll('#gates [data-field=local_ports]').forEach(checkPorts));
  // Input errors under the field (ui rule), linked to it for screen readers.
  function fieldError(input,message) {
    if(!input)return;input.setAttribute('aria-invalid','true');let box=document.getElementById(input.id+'-error');
    if(!box){box=make('p',undefined,'field-error');box.id=input.id+'-error';box.setAttribute('role','alert');input.after(box);input.setAttribute('aria-describedby',[input.getAttribute('aria-describedby'),box.id].filter(Boolean).join(' '));}
    box.textContent=message;box.hidden=false;
  }
  function clearFieldError(input) {
    input.removeAttribute('aria-invalid');const box=input.id&&document.getElementById(input.id+'-error');if(box){box.hidden=true;box.textContent='';}
  }
  function field(parent,label,value,type='text',name='',options=null) {
    const wrap=make('div'),id='field-'+crypto.randomUUID(),lab=make('label',label);
    lab.htmlFor=id;const input=make(options?'select':'input');input.id=id;input.dataset.field=name;if(!options)input.type=type;
    if(options)options.forEach(([val,text])=>{const option=make('option',text);option.value=val;input.append(option);});
    // T-24 K17: a module choice is kept even when that module is not in the list (marked, chosen again on save).
    if(options&&name==='module'&&value&&!options.some(([val])=>val===value)){const option=make('option',value+MISSING);option.value=value;option.dataset.missing='';input.append(option);}
    input.value=value??'';wrap.append(lab,input);parent.append(wrap);return input;
  }
  function removeButton(card) {const b=make('button','삭제','danger');b.type='button';b.addEventListener('click',()=>{card.remove();state.dirty=true;refreshModuleChoices();renderBilling();});return b;}
  async function api(path,payload) {
    const response=await fetch('/api/setup/'+path,{method:payload?'POST':'GET',headers:payload?{'Content-Type':'application/json','X-Setup-Token':state.token}:undefined,body:payload?JSON.stringify(payload):undefined});
    const data=await response.json();if(!response.ok){const error=new Error(data.error||'요청을 처리하지 못했습니다.');error.status=response.status;throw error;}return data;
  }
  function sourceRoot() {return state.settings&&$('root').value===state.settings.root?state.settings.configuration_root:$('root').value;}
  function moduleCard(row) {
    const card=make('div',undefined,'card module-row');card.dataset.kind='module';const header=make('div',undefined,'card-title');header.append(make('h3','소스 모듈'),removeButton(card));card.append(header);
    const cols=make('div',undefined,'columns');const name=field(cols,'모듈 이름 (source/frontend/backend)',row.id,'text','id');
    const preset=field(cols,'기술 프리셋',row.preset,'text','preset',Object.keys(state.presets).map(p=>[p,({generic:'직접 설정',react:'React / npm',python:'Python', 'spring-boot':'Spring Boot / Maven','spring-boot-gradle':'Spring Boot / Gradle'})[p]]));card.append(cols);
    const pathRow=make('div',undefined,'path-row');const path=field(pathRow,'폴더 경로 (상대 경로 또는 절대 경로)',row.path,'text','path');path.parentElement.className='path-field';const browse=make('button','폴더 선택','secondary');browse.type='button';browse.addEventListener('click',()=>openFolders(path));pathRow.append(browse);card.append(pathRow);
    const advanced=make('details',undefined,'module-advanced');advanced.append(make('summary','수정 허용 경로·Git 기준'));card.append(advanced);const allowed=field(advanced,'수정 허용 경로 (모듈 폴더 기준, 쉼표 구분)',row.allowed_paths.join(', '),'text','allowed_paths');
    field(advanced,'Git 기준 ref',row.base_ref||'HEAD','text','base_ref');advanced.append(make('p','예: src, tests, package.json. 전체 폴더(.)는 허용하지 않습니다.','hint'));
    preset.addEventListener('change',()=>{allowed.value=state.presets[preset.value].paths.join(', ');});name.addEventListener('change',refreshModuleChoices);
    $('modules').append(card);refreshModuleChoices();
  }
  let restoringModules=false;  // set while a step re-renders all module cards at once
  // Steps changed only because the module list changed (no own edit): reverting the project step
  // puts them back too.
  // A step the user already changed keeps its draft, so only the values a module edit moved are
  // remembered and put back when the project step is reverted.
  // T-24 K17: a module edit never changes another step's values. A choice that points at a module no
  // longer in the list stays as it is (marked), and a skill link of such a module is kept hidden, so
  // renaming back or reverting finds everything as it was. Saving asks to choose again instead.
  function refreshModuleChoices() {
    if(restoringModules)return;
    const names=[...$('modules').children].map(card=>card.querySelector('[data-field=id]').value);
    [...document.querySelectorAll('#gates [data-field=module], #preview-services [data-field=module]')].forEach(select=>{const value=select.value;select.replaceChildren();names.forEach(key=>{const opt=make('option',key);opt.value=key;select.append(opt);});
      if(value&&!names.includes(value)){const opt=make('option',value+MISSING);opt.value=value;opt.dataset.missing='';select.append(opt);}select.value=value||names[0]||'';});
    if(state.skills){const onScreen={},columns=new Set();for(const box of $('skill-bundles').querySelectorAll('input[data-bundle][data-module]')){if(!box.dataset.module)continue;columns.add(box.dataset.module);if(box.checked)(onScreen[box.dataset.module]??={bundles:[]}).bundles.push(box.dataset.bundle);}
      const kept=Object.fromEntries(Object.entries(state.skills.repositories||{}).filter(([module])=>!columns.has(module)));
      const shown=collectSkills();state.skills={...state.skills,...shown,repositories:{...kept,...onScreen}};renderSkills();}
  }
  // Choices in the given steps that point at a module that is not in the list (to choose again).
  function missingModules(steps){
    const names=new Set([...$('modules').children].map(card=>card.querySelector('[data-field=id]').value));
    return steps.includes('development')?[...document.querySelectorAll('#gates [data-field=module], #preview-services [data-field=module]')].filter(select=>select.value&&!names.has(select.value)):[];
  }
  function argvText(argv) {return argv.map(x=>/\s|["']/.test(x)?JSON.stringify(x):x).join(' ');}
  function parseArgs(value) {
    const args=[];let word='',quote='',started=false;
    for(let i=0;i<value.length;i++) {const c=value[i];if(c==='\\'&&i+1<value.length&&value[i+1]===quote&&quote){word+=value[++i];started=true;}else if(quote){if(c===quote)quote='';else word+=c;}else if(c==='"'||c==="'"){quote=c;started=true;}else if(/\s/.test(c)){if(started){args.push(word);word='';started=false;}}else{word+=c;started=true;}}
    if(quote)throw new Error('검증 명령의 따옴표를 닫아주세요.');if(started)args.push(word);return args;
  }
  function gateCard(row) {
    const card=make('div',undefined,'card');card.dataset.kind='gate';const header=make('div',undefined,'card-title');header.append(make('h3','완료 확인 명령'),removeButton(card));card.append(header);
    const cols=make('div',undefined,'columns');field(cols,'검증 이름',row.name,'text','name');field(cols,'실행할 모듈',row.module,'text','module',[...$('modules').children].map(c=>{const key=c.querySelector('[data-field=id]').value;return [key,key];}));card.append(cols);
    field(card,'명령 (실행파일 + 인수)',argvText(row.command||[]),'text','command');card.append(make('p','예: npm run build / python -m pytest -q. &&, 파이프 등 shell 문법은 사용하지 않습니다.','hint'));
    const advanced=make('details',undefined,'gate-advanced');advanced.append(make('summary','실행 폴더·시간·시험 단계·필수 검증·네트워크'));card.append(advanced);const second=make('div',undefined,'columns');field(second,'실행 폴더 (모듈 기준)',row.cwd||'.','text','cwd');field(second,'제한시간 (초)',row.timeout_seconds||900,'number','timeout_seconds');field(second,'시험 단계',row.level||'','text','level',[['','미분류'],['unit','단위 시험'],['integration','통합 시험'],['system','시스템 시험'],['check','검사(빌드·lint 등)']]);advanced.append(second);
    const label=make('label',undefined,'check'),check=make('input');check.type='checkbox';check.checked=row.required!==false;check.dataset.field='required';label.append(check,document.createTextNode('필수 검증: 실패하면 개발 완료를 차단'));advanced.append(label);const netLabel=make('label',undefined,'check'),net=make('input');net.type='checkbox';net.checked=row.network===true;net.dataset.field='network';netLabel.append(net,document.createTextNode('네트워크 허용: 격리 실행에서도 이 명령은 외부 네트워크와 실행 전부터 떠 있던 로컬 서버(DB 등)에 접속할 수 있음(필요한 명령만)'));advanced.append(netLabel);
    // T-199: local TCP ports this command may reach with the network off (macOS); checked like the server checks them.
    const ports=field(advanced,'허용 로컬 포트 (macOS, 쉼표 구분)',(row.local_ports||[]).join(', '),'text','local_ports');ports.inputMode='numeric';ports.placeholder='예: 5432, 6379';
    const warn=make('p',undefined,'hint port-warning');warn.id=ports.id+'-warning';warn.hidden=true;warn.setAttribute('aria-live','polite');ports.setAttribute('aria-describedby',warn.id);
    advanced.append(make('p','네트워크를 끈 이 명령이 실행 전부터 떠 있던 그 로컬 서버(DB 등)에만 접속합니다. 외부 네트워크와 다른 포트는 계속 막히고, 그 포트를 서버로 열 수는 없습니다. 클라이언트는 localhost 대신 127.0.0.1로 접속하세요. 그 서버가 허락하는 일은 격리 밖에서 일어나니 테스트 전용 서버만 적으세요. Linux에서는 쓰이지 않습니다.','hint'),warn);
    const sync=()=>{ports.dataset.networkOn=String(net.checked);ports.disabled=net.checked||!!state.pending;checkPorts(ports);};
    net.addEventListener('change',sync);ports.addEventListener('input',()=>checkPorts(ports));ports.addEventListener('change',()=>{checkPorts(ports);if(!ports.checkValidity())fieldError(ports,ports.validationMessage);});
    $('gates').append(card);sync();
  }
  function portList(text){return String(text||'').split(/[\s,]+/).map(v=>v.trim()).filter(Boolean);}
  function previewPorts(){const found=new Set();for(const row of cards('preview-services')){if(row.port)found.add(Number(row.port));for(const origin of String(row.allowed_origins||'').split(',')){const m=origin.trim().match(/:(\d+)$/);if(m)found.add(Number(m[1]));}}return found;}
  // The same limits the server applies (bootstrap local_ports): a message under the field on save, warnings below it.
  function checkPorts(input){
    const rules=state.localPorts||{most:16,ephemeral_first:49152,refused:[],risky:{}},top=rules.ephemeral_first-1,raw=portList(input.value),off=input.dataset.networkOn!=='true';let message='';
    if(off){for(const value of raw){const n=Number(value);
      if(!/^\d+$/.test(value)||n<1||n>65535){message=`허용 로컬 포트는 1~${top} 사이 숫자를 쉼표로 구분해 적어주세요: ${value}`;break;}
      if(rules.refused.includes(n)){message=`포트 ${n}은(는) DevRoster 화면·디버그 포트라 허용할 수 없습니다.`;break;}
      if(n>=rules.ephemeral_first){message=`포트 ${n}은(는) macOS가 빈 포트를 자동으로 나눠 주는 범위(${rules.ephemeral_first}~65535)라 허용할 수 없습니다. 서버 포트를 ${top} 이하로 바꿔주세요.`;break;}}
      if(!message&&new Set(raw.map(Number)).size>rules.most)message=`허용 로컬 포트는 ${rules.most}개까지 적을 수 있습니다.`;}
    input.setCustomValidity(message);const warn=document.getElementById(input.id+'-warning');if(!warn)return;const notes=[];
    if(!off&&raw.length)notes.push('네트워크 허용을 켠 명령은 이미 모든 포트에 접속하므로, 저장하면 이 포트 목록은 지워집니다.');
    else if(!message){const nums=[...new Set(raw.map(Number))],shared=previewPorts();
      for(const n of nums)if(rules.risky[String(n)])notes.push(`주의 ${n}: ${rules.risky[String(n)]}`);
      const overlap=nums.filter(n=>shared.has(n));if(overlap.length)notes.push(`미리보기 서비스·허용 origin도 ${overlap.join('·')} 포트를 씁니다. 허용한 포트는 이 작업에서 서버로 열 수 없어 그 미리보기는 시작 전에 멈춥니다.`);}
    warn.textContent=notes.join(' ');warn.hidden=!notes.length;
  }
  function previewCard(row={}) {
    const card=make('div',undefined,'card');card.dataset.kind='preview';const header=make('div',undefined,'card-title');header.append(make('h3','미리보기 서비스'),removeButton(card));card.append(header);
    const cols=make('div',undefined,'columns');field(cols,'서비스 ID (영문 소문자)',row.id||'web','text','id');field(cols,'모듈',row.module||'','text','module',[...$('modules').children].map(c=>{const key=c.querySelector('[data-field=id]').value;return [key,key];}));card.append(cols);
    field(card,'실행 명령 (실행파일 + 인수)',argvText(row.argv||[]),'text','argv');card.append(make('p','예: npm run dev -- --port 5173. 비밀 값은 넣지 말고 환경변수 참조를 사용합니다.','hint'));
    const advanced=make('details',undefined,'gate-advanced');advanced.append(make('summary','실행 폴더·시간·필수 검증'));card.append(advanced);const second=make('div',undefined,'columns');field(second,'실행 폴더 (모듈 기준)',row.cwd||'.','text','cwd');field(second,'포트',row.port||5173,'number','port');field(second,'준비 확인 경로',row.readiness_path||'/','text','readiness_path');field(second,'시작 대기 (초)',row.startup_timeout||30,'number','startup_timeout');card.append(second);
    field(card,'전달할 환경변수 이름 (쉼표 구분)',(row.env_refs||[]).join(', '),'text','env_refs');field(card,'추가 허용 origin (쉼표 구분, 예: http://127.0.0.1:8000)',(row.allowed_origins||[]).join(', '),'text','allowed_origins');
    $('preview-services').append(card);
  }
  const rateText=v=>v===null||v===undefined?'':String(v);
  function priceCard(row={}) {
    const card=make('div',undefined,'card');card.dataset.kind='price';const header=make('div',undefined,'card-title');header.append(make('h3','모델 가격 (100만 토큰당)'),removeButton(card));card.append(header);
    const cols=make('div',undefined,'columns');field(cols,'AI 도구',row.provider||'codex_cli','text','provider',Object.entries(state.providers).map(([p,info])=>[p,info.label]));field(cols,'모델 이름',row.model||'','text','model');field(cols,'적용 시작일 (YYYY-MM-DD)',row.valid_from&&row.valid_from!=='1970-01-01'?row.valid_from:'','text','valid_from');card.append(cols);
    const rates=make('div',undefined,'columns');field(rates,'입력 단가',rateText(row.input_per_million),'number','input_per_million');field(rates,'캐시 입력 단가 (선택)',rateText(row.cached_input_per_million),'number','cached_input_per_million');field(rates,'출력 단가',rateText(row.output_per_million),'number','output_per_million');field(rates,'캐시 생성 단가 (선택)',rateText(row.cache_write_per_million),'number','cache_write_per_million');field(rates,'캐시 생성 단가 1시간 (선택)',rateText(row.cache_write_1h_per_million),'number','cache_write_1h_per_million');rates.querySelectorAll('input').forEach(i=>{i.step='any';i.min='0';});card.append(rates);
    $('price-book').append(card);
  }
  // The automatic price list is in USD; another currency needs the project's own exchange rate.
  function showExchange() {const off=$('cost-currency').value==='USD';$('cost-exchange').hidden=off;$('cost-exchange-hint').hidden=off;}
  $('cost-currency').addEventListener('change',showExchange);
  // D-31: typing a first budget turns 'pause at budget' on (once the user touches it, it is theirs);
  // clearing that budget again turns it back off. A saved budget keeps its saved choice.
  $('cost-budget').addEventListener('input',()=>{if(state.pauseAuto!=='free'&&state.pauseAuto!=='auto')return;const has=$('cost-budget').value.trim()!=='';$('cost-pause').checked=has;state.pauseAuto=has?'auto':'free';});
  $('cost-pause').addEventListener('change',()=>{state.pauseAuto='user';});
  function renderPolicy(policy) {
    $('cost-currency').value=policy?.currency||'USD';$('cost-exchange-rate').value=rateText(policy?.exchange_rate);showExchange();$('cost-budget').value=rateText(policy?.estimated_budget);$('cost-thresholds').value=(policy?.alert_thresholds||[]).map(v=>Math.round(v*10000)/100).join(', ');$('cost-pause').checked=!!policy?.pause_at_budget;$('cost-daily-cap').value=rateText(policy?.daily_cap);
    state.pauseAuto=policy?.estimated_budget==null?'free':'saved';  // D-31: a first budget turns pausing on
    $('price-book').replaceChildren();(policy?.price_book||[]).forEach(priceCard);
    state.billing={...(policy?.billing||{})};
  }
  // Billing kind per tool (D-15): the tools this project runs, plus any tool with a saved choice.
  function billingTools() {
    const tools=new Set();
    if(state.aiTools){for(const p of state.aiTools.selected)if(state.sharedAi?.values?.tools?.[p]?.enabled)tools.add(p);}
    else{for(const card of document.querySelectorAll('#runners [data-provider]'))if(card.querySelector('[data-field=enabled]')?.checked)tools.add(card.dataset.provider);}
    Object.keys(state.billing||{}).forEach(p=>{if(state.providers[p])tools.add(p);});
    return [...tools];
  }
  function defaultBilling(provider) {
    if(state.providers[provider]?.kind==='api'||!provider.endsWith('_cli'))return 'metered';
    const priced=[...$('price-book').children].some(card=>card.querySelector('[data-field=provider]')?.value===provider);
    return priced?'metered':'subscription';
  }
  function renderBilling() {
    const box=$('billing-rows'),tools=billingTools();box.replaceChildren();$('billing-empty').hidden=tools.length>0;
    for(const provider of tools){
      const fallback=defaultBilling(provider),chosen=state.billing[provider]||fallback,wrap=make('div'),id='billing-'+provider,label=make('label',state.providers[provider].label),select=make('select');
      label.htmlFor=id;select.id=id;select.dataset.billing=provider;
      for(const [value,text] of [['subscription','구독형'],['metered','종량제']]){const option=make('option',text+(value===fallback?' (기본)':''));option.value=value;select.append(option);}
      select.value=chosen;select.addEventListener('change',()=>{state.billing[provider]=select.value;state.dirty=true;});
      wrap.append(label,select);box.append(wrap);
    }
  }
  function collectBilling() {
    // Only choices that differ from the default are stored, so a profile without any reads the same.
    const result={};
    for(const [provider,kind] of Object.entries(state.billing||{}))if(state.providers[provider]&&kind!==defaultBilling(provider))result[provider]=kind;
    return result;
  }
  // Automatic price list: app-wide, so its switch and refresh live on /settings (T-24 K20); this step only shows its state.
  function renderPrices(data) {
    const day=data.fetched_at?new Date(data.fetched_at*1000).toLocaleDateString('ko-KR')+' 갱신':`앱에 포함된 ${data.bundled_on||'기본'} 목록`;
    $('setup-prices-status').textContent=`API 모델 ${data.models}개 · ${day} · 출처 ${data.source} 공개 가격 목록 (${data.currency}) · 자동 갱신 ${data.auto_refresh?'켜짐':'꺼짐'}`+(data.last_error?` · 마지막 갱신 실패: ${data.last_error}`:'');
  }
  async function loadPrices() {try{renderPrices(await api('prices'));}catch(e){$('setup-prices-status').textContent='자동 가격표 상태를 읽지 못했습니다.';}}
  function collectPolicy() {
    const num=v=>{if(v.trim()==='')return null;const n=Number(v);if(!Number.isFinite(n))throw new Error('비용 설정에는 숫자를 입력해주세요.');return n;};
    const book=[...$('price-book').children].map(card=>{const input=k=>card.querySelector(`[data-field=${k}]`),get=k=>input(k).value;
      const rate=k=>{try{return num(get(k));}catch(e){fieldError(input(k),e.message);throw e;}};
      const row={provider:get('provider'),model:get('model').trim(),input_per_million:rate('input_per_million'),cached_input_per_million:rate('cached_input_per_million'),output_per_million:rate('output_per_million')};
      for(const k of ['cache_write_per_million','cache_write_1h_per_million']){const v=rate(k);if(v!==null)row[k]=v;}
      if(get('valid_from').trim())row.valid_from=get('valid_from').trim();return row;});
    const billing=collectBilling();
    const thresholds=$('cost-thresholds').value.split(',').map(v=>v.trim()).filter(Boolean).map(v=>num(v)/100),budget=num($('cost-budget').value);
    const pause=$('cost-pause').checked,currency=$('cost-currency').value,exchange=currency==='USD'?null:num($('cost-exchange-rate').value);
    if(exchange!==null&&!(exchange>0))throw new Error('환율은 0보다 큰 숫자로 입력해주세요.');
    const cap=num($('cost-daily-cap').value);
    if(cap!==null&&!(cap>0))throw new Error('하루 상한은 0보다 큰 숫자로 입력해주세요.');
    if(cap!==null&&currency!=='USD'&&exchange===null)throw new Error('하루 상한을 쓰려면 환율을 입력해주세요. 자동 가격표(USD)로 계산한 비용을 상한과 비교하는 데 씁니다.');
    if(!book.length&&!thresholds.length&&budget===null&&!pause&&exchange===null&&cap===null)return Object.keys(billing).length?{billing}:null;  // a currency alone was never saved
    if(pause&&!(budget>0))throw new Error('예산 도달 시 멈추려면 작업당 예상 예산을 입력해주세요.');
    return {currency,alert_thresholds:thresholds,estimated_budget:budget,pause_at_budget:pause,price_book:book,...(exchange===null?{}:{exchange_rate:exchange}),...(Object.keys(billing).length?{billing}:{}),...(cap===null?{}:{daily_cap:cap})};
  }
  const SETTING_NAME=/(^|_)(PORT|HOST|HOSTNAME|ENV|ENVIRONMENT|MODE|LEVEL|REGION|LOCALE|TZ|DEBUG)$/i,SECRET_NAME=/(^|_)(TOKEN|KEY|SECRET|PASSWORD|PAT|CREDENTIAL)(_|$)/i;
  // A project whose values were never classified (T-27) masks them all on screens and in records,
  // but sends the ones whose name does not look secret as they are (secrets.boundary): the box and
  // the row hints say so, and the first save that stores values asks for the choice (T-212).
  const envClassified=()=>!!(state.settings?.environment_classified||state.classificationTouched);
  const envHints=()=>{for(const card of $('env-rows').children)card.envHint?.();};
  function classifyNotice(){
    let box=$('env-classify');
    if(!box){
      box=make('div',undefined,'trust-panel');box.id='env-classify';box.setAttribute('role','status');$('env-rows').before(box);
      const button=make('button','이 표시대로 분류 확정','secondary');button.type='button';
      button.addEventListener('click',()=>{const restore=hold(button,['#env-rows input']);state.classificationTouched=true;state.dirty=true;classifyNotice();envHints();restore();done('분류를 반영했습니다.','설정을 저장하면 분류가 적용됩니다.');});
      box.append(make('p','환경변수가 아직 비밀값/일반 설정으로 분류되지 않았습니다. 포트·호스트·모드 같은 일반 설정을 표시한 뒤 확정하세요. 확정 전에는 화면과 기록에서만 모두 가리고, 이름만으로 비밀값인지 알 수 없는 값(예: DATABASE_URL)은 AI·커밋·PR로 보낼 때 가려지지 않을 수 있습니다(인증에 쓰는 값은 가립니다).'),button);
    }
    box.hidden=envClassified()||!cards('env-rows').length;
  }
  // After a conflict (409): a row that holds an edit (a value other than the one first shown,
  // another name, a deletion) stays as it is. Any other row follows what is stored now: drawn
  // again, gone when another tab deleted it, kept when only this tab has it. The setting box is
  // judged on its own: one ticked or cleared here keeps this tab's choice.
  function mergeEnvironment(settings){
    const known=new Set((state.settings?.environment||[]).map(row=>row.key)),stored=new Map(settings.environment.map(row=>[row.key,row]));
    const field=(card,name)=>card.querySelector(`[data-field=${name}]`),mode=card=>card.querySelector('input[type=radio]:checked')?.value;
    const seen=new Set(known);
    for(const card of [...$('env-rows').children]){
      const key=field(card,'key').value,row=stored.get(key),chosen=card.dataset.chosen==='true';seen.add(key);
      const edited=mode(card)==='delete'||key!==card.dataset.name||field(card,'value').value!==card.dataset.shown;
      if(edited){if(!chosen&&typeof row?.setting==='boolean')field(card,'setting').checked=row.setting;}
      else if(row){const fresh=envRow(chosen?{...row,setting:field(card,'setting').checked}:row);if(chosen)fresh.dataset.chosen='true';card.replaceWith(fresh);}
      else if(known.has(key))card.remove();
    }
    for(const row of settings.environment)if(!seen.has(row.key))envRow(row);
  }
  function envRow(row={key:'',value:''}) {
    const card=make('div',undefined,'card env-row'),cols=make('div',undefined,'columns');field(cols,'변수 이름',row.key,'text','key');const input=field(cols,'값 (저장 후 숨김)',row.value,'password','value');input.autocomplete='new-password';card.append(cols);
    const original=row.value||'',existing=!!original,group=make('fieldset'),groupName='env-mode-'+crypto.randomUUID();group.append(make('legend','변경 방식'));
    const summary=make('p',undefined,'hint'),radios=[];
    function select(mode){card.dataset.remove=String(mode==='delete');input.readOnly=mode!=='replace';if(mode==='keep')input.value=original;summary.textContent=mode==='delete'?'설정 저장 시 삭제합니다. 저장 전 유지/교체로 되돌릴 수 있습니다.':mode==='keep'?'기존 비밀값을 유지합니다. 원본 값을 다시 표시하지 않습니다.':'새 값을 입력하세요. 설정 저장 후 교체합니다.';}
    for(const [mode,label] of [['keep','유지'],['replace','새 값으로 교체'],['delete','삭제']]){const wrap=make('label',undefined,'check'),radio=make('input');radio.type='radio';radio.name=groupName;radio.value=mode;radio.checked=mode===(existing?'keep':'replace');radio.addEventListener('change',()=>{select(mode);classifyNotice();});wrap.append(radio,document.createTextNode(label));group.append(wrap);radios.push(radio);}
    // T-27 (D-21): a plain setting (port, host, mode…) is not masked; everything else is a secret.
    const settingWrap=make('label',undefined,'check'),setting=make('input'),settingHint=make('p',undefined,'hint');
    setting.type='checkbox';setting.dataset.field='setting';
    const keyInput=cols.querySelector('[data-field=key]');
    const proposal=()=>SETTING_NAME.test(keyInput.value)&&!SECRET_NAME.test(keyInput.value)&&!/(URL|URI|DSN)/i.test(keyInput.value);
    // Saved rows keep their stored state (unclassified rows start as secrets and only show the
    // proposal as a hint); a new row starts with the proposal checked.
    const isNew=!row.key;let manual=false;
    setting.checked=typeof row.setting==='boolean'?row.setting:(isNew&&proposal());
    const hint=()=>{settingHint.textContent=setting.checked?'일반 설정: 가리지 않고 AI에 그대로 보냅니다. 비밀번호·키·계정이 든 주소는 표시하지 마세요.':(proposal()?'이름으로 보면 일반 설정일 수 있습니다. 맞으면 표시하세요.':envClassified()||SECRET_NAME.test(keyInput.value)?'비밀값: 로그·AI 전송에서 가립니다.':'분류 확정 전: 화면·기록에서는 가리지만 AI·커밋·PR로 보낼 때는 가려지지 않을 수 있습니다.');};card.envHint=hint;
    // Changing one box never classifies the project: only '이 표시대로 분류 확정' does (or a
    // project that is classified already).
    setting.addEventListener('change',()=>{manual=true;card.dataset.chosen='true';state.dirty=true;hint();});
    keyInput.addEventListener('input',()=>{if(isNew&&!manual)setting.checked=proposal();hint();});
    settingWrap.append(setting,document.createTextNode('일반 설정 (가리지 않음)'));hint();
    card.append(group,summary,settingWrap,settingHint);select(existing?'keep':'replace');$('env-rows').append(card);
    card.dataset.name=row.key;card.dataset.shown=original;return card;  // the mask or empty, never a value
  }
  function runnerCard(provider,row) {
    const card=make('details',undefined,'card');card.dataset.provider=provider;card.open=provider===$('provider').value;const info=state.providers[provider],isApi=info.kind==='api';card.append(make('summary',info.label),make('p',isApi?'API 생성 · 기획·명세·목업과 텍스트 단계':'개발 CLI · 파일 읽기·수정과 기획 생성','hint'));
    const label=make('label',undefined,'check'),check=make('input');check.type='checkbox';check.checked=row.enabled;check.dataset.field='enabled';label.append(check,document.createTextNode('이 도구 사용'));card.append(label);
    if(isApi){field(card,'API 주소',row.base_url,'url','base_url');field(card,'인증 환경변수 이름 (값은 아래 환경변수에 등록)',row.credential_ref,'text','credential_ref');field(card,'출력 토큰 상한',row.max_output_tokens,'number','max_output_tokens');field(card,'추론 옵션',row.reasoning,'text','reasoning',[['native','모델이 지원하는 추론 옵션 전달'],['none','추론 옵션 전달하지 않음']]);const add=make('button','인증 키 입력란 추가','secondary');add.type='button';add.addEventListener('click',()=>{const key=card.querySelector('[data-field=credential_ref]').value;if(!key){notice('인증 없는 로컬 서버는 키 입력이 필요하지 않습니다.');return;}if(!cards('env-rows').some(r=>r.key===key))envRow({key,value:''});activateStep('environment');const target=[...$('env-rows').children].find(r=>r.querySelector('[data-field=key]').value===key);target?.querySelector('[data-field=value]').focus();state.dirty=true;});card.append(add,make('p','API 모델과 키는 해당 서비스에서 준비합니다. 로컬 호환 서버는 HTTP loopback 주소와 인증 없는 연결을 사용할 수 있습니다.','hint'));}else{field(card,'실행파일 (이름 또는 절대 경로)',row.command,'text','command');if(['codex_cli','claude_cli'].includes(provider))card.append(cliLoginBox(provider));else card.append(make('p','로그인: '+info.login,'hint'));}field(card,isApi?'고정 모델 (자동 선택이 아니면 필수)':'고정 모델 (선택)',row.model,'text','model');
    field(card,'고정 추론 강도',row.effort||'','text','effort',[['','도구 기본값'],...(provider==='gemini_cli'?[]:provider==='gemini_api'||provider==='xai_api'?['low','medium','high']:provider==='exaone_api'?['low','high','max']:provider==='anthropic_api'?['low','medium','high','max']:['low','medium','high','xhigh','max']).map(v=>[v,v])]);
    const policy=row.routing||{mode:'fixed',max_effort:'high',profiles:{}};
    const routeField=(parent,label,value,name,options)=>{const input=field(parent,label,value,'text','',options);delete input.dataset.field;input.dataset.routeField=name;return input;};
    const mode=routeField(card,'선택 방식',policy.mode,'mode',[['fixed','모델·강도 고정'],['auto','작업에 따라 자동 선택 (균형형)']]);
    const body=make('div',undefined,'routing-profiles');
    routeField(body,'자동 선택의 최대 추론 강도',policy.max_effort,'max_effort',['low','medium','high'].map(v=>[v,v]));
    ['simple','standard','complex'].forEach((tier,index)=>{const row=policy.profiles[tier]||{model:'',supported_efforts:[]},group=make('div',undefined,'routing-tier');group.dataset.tier=tier;group.append(make('h4',(['단순 작업 · 목표 low','일반 개발 · 목표 medium','설계·보안·DB · 목표 high'])[index]));routeField(group,'사용할 모델',row.model,'model');routeField(group,'모델 지원 강도 (쉼표 구분)',row.supported_efforts.join(', '),'supported_efforts');body.append(group);});
    body.append(make('p','지원 강도는 모델마다 다릅니다. 예: low, medium, high. 빈칸이면 도구 기본 강도를 사용합니다. Gemini CLI는 강도 목록을 비워주세요. 자동 선택은 모델을 등록한 뒤 적용됩니다.','hint'));
    const fill=make('button','로컬 CLI 모델 후보로 채우기','secondary');fill.type='button';fill.disabled=!(state.catalog[provider]?.length);fill.addEventListener('click',()=>{const models=state.catalog[provider]||[],tags=['luna','sol','astra'];[...body.querySelectorAll('[data-tier]')].forEach((group,index)=>{const row=models.find(m=>m.model.includes(tags[index]))||models[0];group.querySelector('[data-route-field=model]').value=row.model;group.querySelector('[data-route-field=supported_efforts]').value=row.supported_efforts.join(', ');});state.dirty=true;});fill.dataset.catalogUnavailable=state.catalog[provider]?.length?'':'true';body.append(fill,make('p',provider==='codex_cli'?'로컬 Codex 공개 목록을 참고합니다. 목록·이름은 실제 계정 권한이나 가격 순위를 보장하지 않습니다.':'모델·지원 강도는 제공자에서 확인해 직접 등록해주세요. 계정 접근 권한은 별도로 필요합니다.','hint'));
    const sync=()=>body.hidden=mode.value!=='auto';mode.addEventListener('change',sync);sync();card.append(body);const fields=make('div',undefined,'runner-fields');for(const child of [...card.children].slice(1))fields.append(child);card.append(fields);$('runners').append(card);
  }
  const loginLabel=value=>value===true?'앱 전용 로그인: 로그인됨':value===false?'앱 전용 로그인: 로그인 필요':'앱 전용 로그인 상태 확인 중…';
  function cliLoginBox(provider) {
    const box=make('details',undefined,'cli-login'),status=make('p',loginLabel(),'hint'),start=make('button','앱 전용 로그인','secondary'),cancel=make('button','로그인 취소','secondary'),out=make('pre');
    box.append(make('summary','앱 전용 로그인·인증'));status.dataset.cliStatus=provider;status.setAttribute('role','status');start.type=cancel.type='button';cancel.hidden=out.hidden=true;
    box.append(make('p','DevRoster 전용 로그인입니다. 개인 터미널의 CLI 로그인과 분리되며, 저장된 실행파일로 실행합니다. 터미널에서 로그인했어도 여기서 한 번 더 로그인해야 합니다.','hint'),status,start,cancel,out);
    let job='',restore=()=>{};
    const show=data=>{out.hidden=!data.output;out.textContent=data.output||'';cancel.hidden=data.done;start.disabled=!data.done;
      if(data.done){restore();status.textContent=loginLabel(data.logged_in);if(!data.logged_in)notice('로그인이 완료되지 않았습니다. 출력 내용을 확인해주세요.',true);}};
    const poll=async()=>{try{const data=await api('cli-login-status',{root:sourceRoot(),job_id:job});show(data);if(!data.done)setTimeout(poll,2000);}catch(e){notice(errText(e),true);start.disabled=false;}};
    start.addEventListener('click',async()=>{if(state.dirty){notice('실행파일 변경을 먼저 저장한 뒤 로그인해주세요.',true);return;}restore=hold(start);try{start.disabled=true;status.textContent='로그인 진행 중: 아래 안내에 따라 브라우저에서 로그인하세요.';const data=await api('cli-login',{root:sourceRoot(),provider});job=data.job_id;show(data);if(!data.done)setTimeout(poll,1000);}catch(e){notice(errText(e),true);start.disabled=false;}});
    cancel.addEventListener('click',async()=>{try{show(await api('cli-login-cancel',{root:sourceRoot(),job_id:job}));}catch(e){notice(errText(e),true);}});
    return box;
  }
  async function refreshCliAuth() {try{const data=await api('cli-auth',{root:sourceRoot()});for(const el of document.querySelectorAll('[data-cli-status]')){el.textContent=data.trust_required?'설정을 신뢰한 뒤 확인합니다':loginLabel(data[el.dataset.cliStatus]);if(!data.trust_required&&!data[el.dataset.cliStatus]){const box=el.closest('details');if(box)box.open=true;}}}catch(e){for(const el of document.querySelectorAll('[data-cli-status]'))el.textContent='앱 전용 로그인 상태를 확인하지 못했습니다.';}}
  // T-24 K17: each step renders (and is saved) on its own; a save redraws only the steps it saved.
  const STEP_RENDER={
    project(settings){$('root').value=settings.root;if(settings.root_problem)fieldError($('root'),settings.root_problem);else clearFieldError($('root'));$('name').value=settings.name;$('project-id').value=settings.project_id;$('project-id').disabled=settings.profile_version>0;$('create-directories').checked=!!settings.create_directories;$('modules').replaceChildren();restoringModules=true;try{settings.modules.forEach(moduleCard);}finally{restoringModules=false;}refreshModuleChoices();
      const quoted="'"+settings.root.replace(/'/g,/^[A-Za-z]:/.test(settings.root)?"''":"'\\''")+"'";$('commands').textContent=`devroster studio --root ${quoted}\ndevroster dashboard --root ${quoted}\ndevroster setup --check --check-auth --root ${quoted}`;},
    development(settings){$('gates').replaceChildren();$('preview-services').replaceChildren();settings.verification.forEach(gateCard);(settings.preview_services||[]).forEach(previewCard);renderPolicy(settings.usage_policy);renderBilling();
      $('limits').replaceChildren();const labels={max_attempts:'최대 AI 실행 횟수',max_runner_seconds:'총 AI 실행 시간 (초)',phase_timeout_seconds:'단계별 제한시간 (초)',max_reentries:'재진입 횟수',session_timeout_seconds:'세션 제한시간 (초, 0: 역할별 합)',same_failure_limit:'같은 실패 반복 한도'};Object.entries(settings.limits).forEach(([k,v])=>field($('limits'),labels[k],v,'number',k));
      $('ports').replaceChildren();Object.entries(settings.ports).forEach(([k,v])=>field($('ports'),({setup:'설정 화면',studio:'기획·화면 검토',dashboard:'개발 현황'})[k]+' 포트',v,'number',k));
      $('verification-scope').value=settings.verification_scope||'all';$('verification-sandbox').value=settings.verification_sandbox||'prefer';$('completion-mode').value=settings.completion_mode||'local';$('drift-gate').value=settings.drift_gate||'off';$('untrusted-repository').checked=!!settings.untrusted_repository;$('repository-hooks').checked=!!settings.repository_hooks;$('output-language').value=settings.output_language||'';$('test-paths').value=(settings.test_paths||[]).join(', ');$('document-paths').value=(settings.document_paths||[]).join(', ');$('wiki-dir').value=settings.wiki_dir||'';renderStructuredWarning();},
    ai(settings){$('context-token').value=settings.context_policy?.token_mode||'balanced';$('context-ponytail').value=settings.context_policy?.ponytail||'off';$('provider').replaceChildren();Object.entries(state.providers).forEach(([p,info])=>{const option=make('option',info.label);option.value=p;$('provider').append(option);});$('provider').value=settings.ai.provider;$('runners').replaceChildren();Object.keys(state.providers).forEach(p=>runnerCard(p,settings.ai.runners[p]));
      state.aiTools=settings.ai_tools?{selected:[...settings.ai_tools.selected]}:null;renderSharedAi();},
    roles(settings){state.roles=structuredClone(settings.roles);$('role-domain').value=state.roles.domain;renderRoles();},
    guidance(settings){state.skills={bundles:[],repositories:{},roles:{},exclude:[],...(settings.skills||{})};renderSkills();$('skill-status').replaceChildren();loadRules();},
    environment(settings){$('env-rows').replaceChildren();state.classificationTouched=false;settings.environment.forEach(envRow);classifyNotice();},
  };
  function renderMeta(settings){portsNotice(settings.ports_notice);$('revision').textContent=settings.revision?`설정 ${settings.revision} · 프로필 ${settings.profile_version}`:'아직 저장하지 않음';if(settings.preparation_mode)$('revision').textContent+=' · 준비 모드';$('checks').replaceChildren(make('p','저장된 설정으로 준비 상태를 확인해주세요.','hint'));$('next-actions').hidden=!settings.revision;syncContext();}
  function render(settings) {
    state.settings=settings;state.dirty=false;dirtySteps.clear();
    for(const step of Object.keys(STEP_RENDER))STEP_RENDER[step](settings);
    dirtySteps.clear();  // a full redraw is the saved state
    renderMeta(settings);syncStepBars();
  }
  // T-182 D47: saved screen ports outside the allowed range were moved; say so on top until saved.
  // Only the development step's save (where the ports are) is ready meanwhile: nothing counts as an
  // unsaved edit, so leaving, checks and logins are not held back.
  function portsNotice(text){state.portsMoved=!!text;syncStepBars();let banner=$('setup-ports-notice');if(!text){banner?.remove();return;}if(!banner){banner=make('div',undefined,'app-restart-notice');banner.id='setup-ports-notice';banner.setAttribute('role','status');const skip=document.querySelector('body > .app-skip-link');document.body.insertBefore(banner,skip?skip.nextSibling:document.body.firstChild);}banner.textContent=text;}
  const catalogIds=()=>state.roleCatalog.map(r=>r.id);
  // Shared AI tools: the project only picks tools and their order; /ai manages the rest.
  async function loadSharedAi() {try{const r=await fetch('/api/settings/ai');state.sharedAi=r.ok?await r.json():null;}catch(e){state.sharedAi=null;}}
  function aiOrder() {const shared=state.sharedAi?.values?.order||Object.keys(state.providers),selected=state.aiTools?.selected||[];return [...selected,...shared.filter(p=>!selected.includes(p))];}
  function aiStatus(provider) {const tool=state.sharedAi?.values?.tools?.[provider],info=state.providers[provider];if(!tool?.enabled)return 'AI 도구 메뉴에서 꺼짐';if(info.kind==='api'){const key=tool.credential_ref;return !key?'인증 없음':state.sharedAi.keys?.[key]?'API 키 저장됨':'API 키 필요';}if(provider==='gemini_cli'&&state.sharedAi.gemini_login)return state.sharedAi.gemini_login.label;const auth=state.sharedAi.auth?.[provider];return !auth?'로그인 상태 미확인':auth.authenticated?'로그인됨':'로그인 필요';}
  // A CLI that is not ready gets a direct way to its login on the AI tools screen (T-48).
  function needsAiLogin(provider) {const tool=state.sharedAi?.values?.tools?.[provider],info=state.providers[provider];if(!tool?.enabled||info?.kind==='api')return false;if(provider==='gemini_cli'){const g=state.sharedAi.gemini_login;return !g||!g.ready||g.kind==='google_personal';}return !state.sharedAi.auth?.[provider]?.authenticated;}
  function renderSharedAi() {
    const shared=!!state.aiTools;$('shared-ai').hidden=!shared;$('legacy-ai').hidden=shared;$('legacy-ai-banner').hidden=shared;$('legacy-ai-info').hidden=shared;$('check-auth-label').hidden=shared;renderBilling();if(!shared)return;
    const list=$('shared-ai-list'),order=aiOrder();list.replaceChildren();
    order.forEach((provider,index)=>{const li=make('li'),tool=state.sharedAi?.values?.tools?.[provider],label=make('label',undefined,'check'),box=make('input');li.dataset.provider=provider;box.type='checkbox';box.checked=state.aiTools.selected.includes(provider);box.disabled=!tool?.enabled&&!box.checked;box.addEventListener('change',()=>{state.aiTools.selected=[...list.querySelectorAll('li')].filter(r=>r.querySelector('input').checked).map(r=>r.dataset.provider);state.dirty=true;renderSharedAi();});
      label.append(box,document.createTextNode(` ${state.providers[provider].label} · ${aiStatus(provider)}`));const actions=make('span',undefined,'role-actions');
      for(const [text,delta] of [['위로',-1],['아래로',1]]){const b=make('button',text,'secondary');b.type='button';b.disabled=!box.checked||index+delta<0||index+delta>=order.length||!state.aiTools.selected.includes(order[index+delta]);b.setAttribute('aria-label',`${state.providers[provider].label} ${text}`);b.addEventListener('click',()=>{const s=[...state.aiTools.selected],i=s.indexOf(provider);[s[i],s[i+delta]]=[s[i+delta],s[i]];state.aiTools.selected=s;state.dirty=true;renderSharedAi();});actions.append(b);}
      // T-24 K18: the shared tool's current values, read only (edited on /ai).
      const routing=tool?.routing?.mode==='auto'?'작업별 자동 선택('+['simple','standard','complex'].map(t=>tool.routing.profiles?.[t]?.model||'?').join(' · ')+', 상한 '+(tool.routing.max_effort||'high')+')':'고정 · '+(tool?.model||'도구 기본 모델')+' · '+(tool?.effort||'도구 기본 강도');
      const values=make('p',tool?routing:'AI 도구 메뉴에 설정이 없습니다.','shared-ai-values');
      actions.hidden=!box.checked;li.append(label,actions,values);
      if(needsAiLogin(provider)){const go=make('a',provider==='gemini_cli'?'AI 도구에서 Gemini 로그인 설정':'AI 도구에서 로그인');go.href='/ai?login='+encodeURIComponent(provider);go.className='shared-ai-login';li.append(go);}
      list.append(li);});
    const source=$('shared-ai-source')||(()=>{const p=make('p',undefined,'hint');p.id='shared-ai-source';$('shared-ai-list').after(p);return p;})();
    source.replaceChildren(document.createTextNode(state.sharedAi?.revision?`모델·추론 강도·작업별 자동 선택은 모든 프로젝트 공통 설정(AI 도구 설정 ${state.sharedAi.revision})입니다. 바꾸려면 `:'공통 AI 도구 설정이 아직 없습니다. '),Object.assign(make('a','AI 도구 화면에서 편집'),{href:'/ai'}));
    const empty=$('shared-ai-empty');empty.hidden=!!(state.sharedAi?.revision&&state.aiTools.selected.length);empty.textContent=!state.sharedAi?.revision?'공통 AI 도구가 아직 없습니다. AI 도구 메뉴에서 먼저 설정해주세요.':'사용할 AI 도구를 하나 이상 선택해주세요. 선택하지 않으면 준비 모드로 저장되어 AI 실행을 할 수 없습니다.';
  }
  function collectAiTools() {return state.aiTools?{selected:[...state.aiTools.selected]}:null;}
  function skillCell(bundle,module,checked) {const td=make('td'),box=make('input');box.type='checkbox';box.checked=checked;box.dataset.bundle=bundle;box.dataset.module=module;box.setAttribute('aria-label',`${bundle} · ${module||'프로젝트 전체'}`);box.addEventListener('change',()=>{state.dirty=true;});td.append(box);return td;}
  function renderSkills() {const s=state.skills,mods=[...new Set(cards('modules').map(m=>m.id).filter(Boolean))],table=make('table'),thead=make('thead'),body=make('tbody'),head=make('tr');head.append(make('th','스킬 묶음'),make('th','프로젝트 전체'),...mods.map(m=>make('th',m)));thead.append(head);
    for(const [name,b] of Object.entries(state.skillCatalog.bundles||{})){if(b.selectable===false)continue;const tr=make('tr'),th=make('th');th.scope='row';th.append(make('strong',name),make('small',`${b.skills.length}개 · ${b.description}`),skillList(b.skills));tr.append(th,skillCell(name,'',s.bundles.includes(name)));for(const m of mods)tr.append(skillCell(name,m,(s.repositories[m]?.bundles||[]).includes(name)));body.append(tr);}
    table.append(thead,body);$('skill-bundles').replaceChildren(table);renderDirection();}
  // T-23: where each skill comes from, and what it needs (shown under its bundle).
  const SKILL_ORIGINS={pinned:'원본 고정',adapter:'검토한 로컬 어댑터',devroster:'DevRoster'};
  function skillList(names) {const box=make('details','','skill-list'),list=make('ul');box.append(make('summary','스킬 보기'));for(const n of names){const info=state.skillCatalog.skills?.[n]||{},li=make('li');li.append(make('strong',n),make('span',` · ${SKILL_ORIGINS[info.origin]||''}${info.needs?.length?' · 브라우저 도구 필요':''}`));if(info.note)li.append(make('small',info.note));list.append(li);}box.append(list);return box;}
  // One design direction for the design roles, kept in the existing role extras (no new setting).
  const DIRECTION_ROLES=['ux-ui','designer','developer-frontend'];
  function directionNames() {return Object.entries(state.skillCatalog.bundles||{}).filter(([,b])=>b.selectable===false).flatMap(([,b])=>b.skills);}
  function currentDirection() {const styles=directionNames(),excluded=new Set(state.skills?.exclude||[]);for(const names of Object.values(state.skills?.roles||{}))for(const n of names)if(styles.includes(n)&&!excluded.has(n))return n;return '';}
  function renderDirection() {const select=$('skill-direction'),value=currentDirection();select.replaceChildren(make('option','선택 안 함'));select.firstChild.value='';for(const n of directionNames()){const o=make('option',n);o.value=n;select.append(o);}select.value=value;directionNote();}
  function directionNote() {const n=$('skill-direction').value,info=state.skillCatalog.skills?.[n];$('skill-direction-note').textContent=n?(info?.note||''):'참고 화면이 없을 때 화면 모양의 방향을 하나 정합니다. Figma·Stitch 참고 자료와 저장소의 기존 디자인 토큰이 언제나 먼저입니다.';}
  function collectRoles() {const known=new Set(Object.keys(state.skillCatalog.skills||{})),styles=new Set(directionNames()),roles={},direction=$('skill-direction')?.value||'';
    for(const [role,names] of Object.entries(state.skills?.roles||{})){const kept=names.filter(n=>known.has(n)&&!styles.has(n));if(kept.length)roles[role]=kept;}
    if(direction)for(const role of DIRECTION_ROLES)roles[role]=[...(roles[role]||[]),direction];return roles;}
  function collectSkills() {const known=new Set(Object.keys(state.skillCatalog.skills||{})),out={bundles:[],repositories:{},roles:collectRoles(),exclude:(state.skills?.exclude||[]).filter(n=>known.has(n))},modules=new Set(cards('modules').map(r=>r.id));for(const box of $('skill-bundles').querySelectorAll('input[data-bundle]')){if(!box.checked)continue;if(!box.dataset.module)out.bundles.push(box.dataset.bundle);else if(modules.has(box.dataset.module))(out.repositories[box.dataset.module]??={bundles:[]}).bundles.push(box.dataset.bundle);}return out;}
  const SKILL_STATES={installed:'설치됨',missing:'미설치',outdated:'새 버전 있음',modified:'직접 수정됨',conflict:'같은 이름의 다른 스킬',claude_link_missing:'Claude 연결 없음'};
  // Skills install per git repository; modules sharing one repository share one line.
  const repoLabel=(m,row)=>row?.path?`${row.path.split(/[\\/]/).filter(Boolean).pop()} 저장소`:m;
  function renderSkillStatus(data) {const box=$('skill-status');box.replaceChildren();for(const [m,row] of Object.entries(data.suggestions||{})){box.append(make('p',`${m}: 감지 ${row.markers.join(', ')||'없음'} → 제안 ${row.suggested.join(', ')}`,'hint'));}
    const notRun={};for(const [name,scan] of Object.entries((data.status||data).scans||{})){if(scan.state==='미실행'){(notRun[scan.reason]=notRun[scan.reason]||[]).push(name);continue;}const findings=scan.findings||[];if(scan.state==='완료'&&!findings.length)continue;const line=make('p',`스킬 ${name} · 보안 검사(safe-anything) ${scan.state}`+(findings.length?` · 경고 ${findings.length}건: `+findings.slice(0,10).map(f=>`${SCAN_SEVERITY[f.severity]||f.severity} ${f.rule} ${f.path}:${f.line}`).join(', ')+(findings.length>10?` 외 ${findings.length-10}건`:''):'')+(scan.reason?` — ${scan.reason}`:'')+(Object.keys(scan.excluded||{}).length?' · 검사에서 뺀 것: '+Object.entries(scan.excluded).map(([k,v])=>`${k} ${v}`).join(', '):''),findings.length?'warning':'hint');box.append(line);}
    for(const [reason,names] of Object.entries(notRun))box.append(make('p',`스킬 보안 검사(safe-anything) 미실행 — ${reason} (${names.join(', ')})`,'hint'));
    for(const [m,row] of Object.entries(data.status?.repositories||{})){const counts={};Object.values(row.skills).forEach(v=>counts[v]=(counts[v]||0)+1);box.append(make('p',`${repoLabel(m,row)}: `+(Object.entries(counts).map(([k,n])=>`${SKILL_STATES[k]||k} ${n}`).join(' · ')||'선택한 스킬 없음')));
      for(const [role,names] of Object.entries(row.limits||{}))box.append(make('p',`${repoLabel(m,row)} · ${role}: 역할당 한도(12개·설명 4,000자)로 빠지는 스킬 ${names.join(', ')}`,'warning'));}
    for(const [m,row] of Object.entries(data.repositories||{})){const failed=Object.keys(row.failed||{}),origin=Object.values(row.origin||{}),count=k=>origin.filter(v=>v===k).length;box.append(make('p',`${repoLabel(m,row)}: 설치 ${row.installed.length} · 유지 ${row.unchanged.length} · 제거 ${row.removed.length} · 캐시 사용 ${count('cache')} · 새로 받음 ${count('fetched')} · 내장 ${count('local')}`+(row.conflicts.length?` · 건너뜀(같은 이름) ${row.conflicts.join(', ')}`:''),failed.length||row.conflicts.length?'warning':''));
      for(const name of failed){const code=row.codes?.[name],kind=row.kinds?.[name],why=code==='CAPABILITY_UNAVAILABLE'?'네트워크 필요(캐시 없음, 원본을 받지 못함)':code==='POLICY_VIOLATION'&&kind==='pin_missing'?'고정 버전이 원본에 없음(카탈로그 재검토 필요, 설치하지 않음)':code==='POLICY_VIOLATION'?'무결성 실패(고정한 해시·링크 검사와 다름, 설치하지 않음)':'설치 실패';box.append(make('p',`${name}: ${why} · ${row.failed[name]}`,'warning'));}}}
  function roleInfo(id) {const base=state.roleCatalog.find(r=>r.id===id);if(base)return base;const row=state.roles.custom.find(r=>r.id===id);return {id,label:row?row.name:id,kind:'custom',locked:false};}
  function insertCatalogRole(id) {const order=state.roles.order,ids=catalogIds(),next=ids.slice(ids.indexOf(id)+1).find(r=>order.includes(r));order.splice(next?order.indexOf(next):order.length,0,id);}
  function removeRole(id) {state.roles.order=state.roles.order.filter(r=>r!==id);state.roles.custom=state.roles.custom.filter(r=>r.id!==id);}
  const splitPaths=value=>value.split(',').map(v=>v.trim()).filter(Boolean);
  // A structured role in the roster with no scope cannot apply any proposal.
  function renderStructuredWarning() {const order=state.roles?state.roles.order:[],missing=[];if(order.includes('test-automation')&&!splitPaths($('test-paths').value).length)missing.push('Test Automation → 테스트 경로');if(order.includes('tech-writer')&&!splitPaths($('document-paths').value).length)missing.push('Tech Writer → 문서 경로');const box=$('structured-paths-warning');box.hidden=!missing.length;box.textContent=missing.length?'비어 있으면 해당 역할의 수정안이 적용되지 않습니다: '+missing.join(', '):'';}
  function changed() {state.dirty=true;renderRoles();renderStructuredWarning();}
  ['test-paths','document-paths'].forEach(id=>$(id).addEventListener('input',()=>{state.dirty=true;renderStructuredWarning();}));
  const SESSION_LABELS={analysis:'분석',design:'디자인',develop:'개발',verify:'검증',docs:'문서'};
  // Mirrors project_roles.sessions(): custom code roles develop, others join the previous role;
  // a session that returns after another one gets a numbered id.
  function roleSessions() {const out={},used={};let base='',current='';for(const id of state.roles.order){const custom=state.roles.custom.find(r=>r.id===id),name=roleInfo(id).session||(custom&&custom.mode==='code'?'develop':base);if(name&&name!==base){used[name]=(used[name]||0)+1;current=used[name]===1?name:`${name}-${used[name]}`;}if(name)out[id]=current;base=name;}return out;}
  function sessionLabel(id) {const [name,n]=id.split('-');return (SESSION_LABELS[name]||name)+(n?' '+n:'');}
  function renderSessionControls() {const mode=!!state.roles.session_mode,gates=state.roles.gates||{analysis:true};$('session-mode').checked=mode;$('session-gates').hidden=!mode;for(const k of ['analysis','design']){const box=$('gate-'+k);box.checked=!!gates[k];box.disabled=!mode;}}
  function renderRoles() {
    const list=$('role-order'),order=state.roles.order;if(!order.includes(state.selectedRole))state.selectedRole=order[0]||'';list.replaceChildren();$('role-detail').replaceChildren();
    renderSessionControls();const sessions=state.roles.session_mode?roleSessions():{};
    order.forEach((id,index)=>{
      const info=roleInfo(id),item=make('li'),name=make('button',undefined,'role-name role-select'),actions=make('div',undefined,'role-actions');
      name.type='button';name.setAttribute('aria-pressed',String(id===state.selectedRole));name.addEventListener('click',()=>{state.selectedRole=id;renderRoles();[...$('role-order').querySelectorAll('.role-select')].find(b=>b.getAttribute('aria-pressed')==='true')?.focus({preventScroll:true});});name.append(make('strong',`${index+1}. ${info.label}`),make('span',({base:'기본',optional:'선택',custom:'추가'})[info.kind],'badge'));
      const custom=state.roles.custom.find(r=>r.id===id);
      if(custom)name.append(make('span',({readonly:'읽기 전용',documents:'문서 작성',code:'코드 수정'})[custom.mode],'hint'));
      if(sessions[id])name.append(make('span','세션 · '+sessionLabel(sessions[id]),'hint'));
      const move=(label,delta)=>{const b=make('button',label,'secondary');b.type='button';b.setAttribute('aria-label',`${info.label} ${delta<0?'위로':'아래로'} 이동`);b.disabled=index+delta<0||index+delta>=order.length;b.addEventListener('click',()=>{order.splice(index,1);order.splice(index+delta,0,id);changed();list.children[index+delta]?.querySelector(`[aria-label="${b.getAttribute('aria-label')}"]`)?.focus();});return b;};
      actions.append(move('↑',-1),move('↓',1));
      if(!info.locked){const del=make('button','삭제','danger');del.type='button';del.setAttribute('aria-label',`${info.label} 삭제`);del.addEventListener('click',async()=>{if(custom&&!(await ask(`'${info.label}' 역할을 삭제할까요?`,'역할과 지시문이 함께 삭제됩니다. 설정을 저장하기 전까지는 되돌릴 수 있습니다.','역할 삭제',{danger:false})))return;removeRole(id);changed();});actions.append(del);}
      item.append(name,actions);
      if(custom){const box=make('details');box.append(make('summary','이름·지시문 수정'));const n=field(box,'역할 이름',custom.name,'text');n.maxLength=60;delete n.dataset.field;n.addEventListener('change',()=>{custom.name=n.value;changed();});const wrap=make('div'),lab=make('label','역할 지시문'),area=make('textarea');area.id='role-instruction-'+id;lab.htmlFor=area.id;area.rows=5;area.maxLength=8000;area.value=custom.instruction;area.addEventListener('change',()=>{custom.instruction=area.value;state.dirty=true;});wrap.append(lab,area);box.append(wrap);item.append(box);}
      if(id===state.selectedRole){const detail=$('role-detail');detail.append(make('h3',info.label),make('p','역할 ID · '+id,'hint'),make('p',info.locked?'기본 역할 · 순서 변경 가능, 삭제 불가':'선택 역할 · 추가·삭제 가능','hint'));if(custom){const box=item.querySelector('details');if(box){box.open=true;detail.append(box);}}else detail.append(make('p','내장 역할 지시는 읽기 전용입니다. 실행 순서는 목록의 이동 버튼으로 변경하세요.','info'));}
      list.append(item);
    });
    const select=$('role-add-select');select.replaceChildren();
    state.roleCatalog.filter(r=>r.kind==='optional'&&!order.includes(r.id)).forEach(r=>{const o=make('option',r.label);o.value=r.id;select.append(o);});
    select.disabled=$('role-add').disabled=!select.options.length;if(!select.options.length){const none=make('option','추가할 선택 역할 없음');none.value='';select.append(none);}
  }
  $('role-domain').addEventListener('change',()=>{state.roles.domain=$('role-domain').value;const has=state.roles.order.includes('fmea-expert');if(state.roles.domain==='fmea'&&!has)insertCatalogRole('fmea-expert');if(state.roles.domain==='generic'&&has)removeRole('fmea-expert');changed();});
  $('modules').addEventListener('input',()=>{if(state.roles)renderSessionControls();});
  $('session-mode').addEventListener('change',()=>{if($('session-mode').checked)state.roles.session_mode=true;else delete state.roles.session_mode;changed();});
  ['analysis','design'].forEach(k=>$('gate-'+k).addEventListener('change',()=>{state.roles.gates={...(state.roles.gates||{analysis:true}),[k]:$('gate-'+k).checked};changed();}));
  $('role-add').addEventListener('click',()=>{const id=$('role-add-select').value;if(!id||state.roles.order.includes(id))return;insertCatalogRole(id);changed();});
  $('custom-role-create').addEventListener('click',()=>{
    const name=$('custom-role-name').value.trim(),mode=$('custom-role-mode').value,instruction=$('custom-role-instruction').value.trim();
    if(!name||!instruction){notice('새 역할의 이름과 지시문을 입력해주세요.',true);(name?$('custom-role-instruction'):$('custom-role-name')).focus();return;}
    const id=`custom-${mode}-${crypto.randomUUID().slice(0,8)}`;state.roles.custom.push({id,name,mode,instruction});state.roles.order.push(id);
    $('custom-role-name').value='';$('custom-role-instruction').value='';changed();done(`'${name}' 역할을 순서 마지막에 추가했습니다.`,'위치를 조정한 뒤 이 단계를 저장해주세요.');
  });
  function cards(id) {return [...$(id).children].filter(card=>card.dataset.remove!=='true').map(card=>Object.fromEntries([...card.querySelectorAll('[data-field]')].map(input=>[input.dataset.field,input.type==='checkbox'?input.checked:input.type==='number'?Number(input.value):input.value])));}
  function collectRunners() {
    return Object.fromEntries([...$('runners').children].map(card=>{
      const row=Object.fromEntries([...card.querySelectorAll('[data-field]')].map(input=>[input.dataset.field,input.type==='checkbox'?input.checked:input.type==='number'?Number(input.value):input.value]));
      row.routing={mode:card.querySelector('[data-route-field=mode]').value,max_effort:card.querySelector('[data-route-field=max_effort]').value,profiles:Object.fromEntries([...card.querySelectorAll('[data-tier]')].map(group=>[group.dataset.tier,{model:group.querySelector('[data-route-field=model]').value,supported_efforts:group.querySelector('[data-route-field=supported_efforts]').value.split(',').map(v=>v.trim()).filter(Boolean)}]))};
      return [card.dataset.provider,row];
    }));
  }
  // T-24 K17: what each step owns (and only that is read and checked when the step is saved).
  const STEP_COLLECT={
    project:()=>({name:$('name').value,project_id:$('project-id').value,create_directories:$('create-directories').checked,
      modules:cards('modules').map(row=>({...row,allowed_paths:row.allowed_paths.split(',').map(v=>v.trim()).filter(Boolean)}))}),
    // With the shared tools the project's own runners are hidden: the stored value goes back unchanged.
    ai:()=>({context_policy:{token_mode:$('context-token').value,ponytail:$('context-ponytail').value},ai:state.aiTools?state.settings.ai:{provider:$('provider').value,runners:collectRunners()},ai_tools:collectAiTools()}),
    roles:()=>({roles:state.roles}),
    guidance:()=>({skills:collectSkills()}),
    development:()=>({verification:cards('gates').map(({local_ports,...row})=>{const ports=row.network?[]:[...new Set(portList(local_ports).map(Number))].sort((x,y)=>x-y);/* stored as sent: sorted like the server's check */return {...row,command:parseArgs(row.command),...(ports.length?{local_ports:ports}:{})};}),
      preview_services:cards('preview-services').map(row=>({id:row.id,module:row.module,argv:parseArgs(row.argv),cwd:row.cwd||'.',port:row.port,readiness_path:row.readiness_path||'/',startup_timeout:row.startup_timeout,env_refs:row.env_refs.split(',').map(v=>v.trim()).filter(Boolean),allowed_origins:row.allowed_origins.split(',').map(v=>v.trim()).filter(Boolean)})),
      usage_policy:collectPolicy(),verification_scope:$('verification-scope').value,verification_sandbox:$('verification-sandbox').value,completion_mode:$('completion-mode').value,drift_gate:$('drift-gate').value,untrusted_repository:$('untrusted-repository').checked,repository_hooks:$('repository-hooks').checked,output_language:$('output-language').value.trim(),test_paths:splitPaths($('test-paths').value),document_paths:splitPaths($('document-paths').value),wiki_dir:$('wiki-dir').value.trim(),
      limits:Object.fromEntries([...$('limits').querySelectorAll('[data-field]')].map(i=>[i.dataset.field,Number(i.value)])),ports:Object.fromEntries([...$('ports').querySelectorAll('[data-field]')].map(i=>[i.dataset.field,Number(i.value)]))}),
    environment:()=>({environment:cards('env-rows'),environment_classified:!!(state.settings?.environment_classified||state.classificationTouched)}),
  };
  // The saved settings with the given steps' drafts on top (all steps: the whole form, as before).
  function collect(steps=Object.keys(STEP_COLLECT)) {
    if(!state.settings||$('root').value!==state.settings.root)throw new Error('변경한 프로젝트 폴더의 설정을 먼저 불러와주세요.');
    return Object.assign({...state.settings},...steps.map(step=>STEP_COLLECT[step]()));
  }

  function busy(value) {if(value&&!state.pending){const el=document.activeElement;/* a step save button that turns off (nothing left to save) hands focus to its step state */state.restoreFocus=hold(el,[el?.parentElement?.querySelector?.('[data-step-state]')]);}state.pending=value;workspaceStatus();DevRosterProgress.busyAfter($('notice'),value,'설정 작업 처리 중');document.querySelectorAll('#settings-form input,#settings-form select,#settings-form textarea,#settings-form button').forEach(el=>el.disabled=value||el.dataset.catalogUnavailable==='true'||el.dataset.networkOn==='true'||(el.id==='project-id'&&state.settings?.profile_version>0));if(!value){const restore=state.restoreFocus;state.restoreFocus=null;/* after the screen is redrawn; see DevRosterUI.holdFocus */if(restore)setTimeout(()=>restore([]),0);}}
  async function load(root) {const data=await api('bootstrap'+(root?'?root='+encodeURIComponent(root):''));state.token=data.token;state.presets=data.presets;state.catalog=data.model_catalog||{};state.providers=data.providers;state.roleCatalog=data.role_catalog||[];state.skillCatalog=data.skill_catalog||{bundles:{}};state.localPorts=data.local_ports||null;await loadSharedAi();render(data.settings);loadPrices();await loadTrust();refreshCliAuth();notice('설정을 확인하고 저장해주세요.');}
  $('settings-form').addEventListener('input',e=>{if(!['routing-task','routing-phase'].includes(e.target.id))state.dirty=true;});
  // T-24 K17: save one step (or several) as "saved settings + these steps' drafts". The first
  // registration saves everything at once, as before. One save at a time; late answers for another
  // folder are dropped; a conflict (409) keeps the drafts and reloads only the saved settings.
  let saveSeq=0;
  const moduleShape=modules=>JSON.stringify((modules||[]).map(m=>[m.id,m.path]));
  function modulesChanged(){try{return moduleShape(STEP_COLLECT.project().modules)!==moduleShape(state.settings?.modules);}catch{return true;}}
  function savedMessage(result){if(result.shared_ai&&result.shared_ai.skipped==='trust_required')return '설정을 신뢰한 뒤 ‘공통 AI 도구로 전환’을 눌러주세요.';return result.shared_ai?'로그인은 AI 도구 메뉴에서 진행하고, 환경 진단으로 준비 상태를 확인해주세요.':'환경 진단으로 준비 상태를 확인해주세요.';}
  async function saveSteps(steps){
    if(state.pending||!state.settings)return;
    const first=!state.settings.profile_version,ids=first?[...SAVABLE]:[...new Set(steps)].filter(step=>SAVABLE.includes(step));
    if(!ids.length){notice('저장할 변경이 없습니다.');return;}
    if(!first&&modulesChanged()){
      if(!ids.includes('project')&&ids.some(step=>['development','guidance'].includes(step))){notice('모듈 목록이 바뀌었습니다. 검증 명령·미리보기 서비스·스킬 연결이 모듈을 따르므로 프로젝트 단계를 먼저 저장해주세요.',true);activateStep('project',true);return;}
      if(ids.includes('project')){
        // Always asked when modules change, even if the dependent steps are already in this save.
        const extra=['development','guidance'].filter(step=>!ids.includes(step));
        const ok=await ask('모듈 변경과 함께 저장합니다','모듈을 바꾸면 검증 명령·미리보기 서비스(개발·검증)와 스킬 저장소 연결(AI 지침)이 모듈 목록을 따릅니다. 이 단계들의 화면 값을 함께 저장합니다. 이름이 바뀌거나 없어진 모듈의 스킬 연결은 저장되지 않으니 새 이름에서 다시 선택하세요.','함께 저장',{cancel:'취소',danger:false});
        if(!ok)return;ids.push(...extra);
      }
    }
    // A check or preview service that points at a module not in the list is chosen again first.
    const lost=missingModules(ids);
    if(lost.length){activateStep('development');fieldError(lost[0],'목록에 없는 모듈입니다. 다른 모듈을 고르거나 모듈 이름을 되돌려주세요.');lost[0].focus();notice(`검증 명령·미리보기 서비스 ${lost.length}개가 목록에 없는 모듈(${[...new Set(lost.map(x=>x.value))].join(', ')})을 가리킵니다. 다시 고른 뒤 저장해주세요.`,true);return;}
    // Only the saved steps are checked: an unfinished input elsewhere does not block this save.
    for(const step of ids){const bad=[...$(step).querySelectorAll('input,select,textarea')].find(el=>!el.disabled&&!el.checkValidity());if(bad){activateStep(step);fieldError(bad,bad.validationMessage);notice('입력 확인: '+bad.validationMessage,true);bad.focus();return;}}
    // The first values a project stores are classified first (T-212); names alone hold no value yet.
    if(ids.includes('environment')&&!envClassified()&&!state.settings.environment.some(row=>row.value)&&cards('env-rows').length){
      activateStep('environment');classifyNotice();notice('환경변수를 비밀값과 일반 설정으로 나눈 뒤 저장해주세요. 표시를 확인하고 ‘이 표시대로 분류 확정’을 누르세요.',true);$('env-classify').querySelector('button').focus();return;
    }
    let settings;try{settings=collect(ids);}catch(err){notice(errText(err),true);return;}
    const seq=++saveSeq,root=state.settings.root;
    busy(true);notice('설정을 저장하고 있습니다.'+(ids.includes('ai')&&authCheck()?' 로그인 확인을 선택했다면 잠시 기다려주세요.':''));
    try{
      const result=await api('save',{root:sourceRoot(),settings,check_auth:ids.includes('ai')?authCheck():false});
      if(seq!==saveSeq||state.settings?.root!==root)return;
      if(result.shared_ai)await loadSharedAi();
      if(first)render(result.settings);
      else{state.settings=result.settings;for(const step of ids){STEP_RENDER[step](result.settings);dirtySteps.delete(step);}renderMeta(result.settings);}
      await refreshWorkspaces(result.settings.root);
      // Warnings stay on the status line; a clean save is a toast plus the next step.
      if(result.warnings.length)notice(result.warnings.join(' '),true);else done(result.shared_ai&&!result.shared_ai.skipped?'설정을 저장했습니다. 이 프로젝트의 AI 도구가 공통 AI 도구가 되었습니다.':'설정을 저장했습니다.',savedMessage(result));
    }catch(err){
      if(seq!==saveSeq||state.settings?.root!==root)return;
      let reread=null;try{reread=(await api('bootstrap?root='+encodeURIComponent(root))).settings;}catch{}
      if(seq!==saveSeq||state.settings?.root!==root)return;
      if(err.status===409){if(reread){mergeEnvironment(reread);state.settings=reread;classifyNotice();envHints();if(!!reread.ai_tools!==!!state.aiTools){state.aiTools=reread.ai_tools?{selected:[...reread.ai_tools.selected]}:null;renderSharedAi();}renderMeta(reread);}notice('다른 곳에서 설정이 바뀌었습니다. 화면의 입력은 그대로 두었습니다. 확인한 뒤 다시 저장해주세요.',true);}
      else{
        // A first registration may have been saved before a later step failed: adopt what is stored.
        // The AI mode follows what was stored (a first registration may already use the shared tools).
        if(first&&reread?.profile_version){state.settings=reread;state.aiTools=reread.ai_tools?{selected:[...reread.ai_tools.selected]}:null;renderSharedAi();renderMeta(reread);}
        notice(errText(err),true);
      }
    }finally{busy(false);syncStepBars();}
  }
  function revertStep(step){if(!state.settings||state.pending)return;STEP_RENDER[step](state.settings);dirtySteps.delete(step);
    syncStepBars();done('저장한 값으로 되돌렸습니다.');}
  function syncStepBars(){
    const first=!state.settings?.profile_version;
    for(const step of SAVABLE){const bar=$(step+'-actions');if(!bar)continue;bar.hidden=first;const changed=dirtySteps.has(step),moved=step==='development'&&!!state.portsMoved;
      bar.querySelector('[data-step-state]').textContent=changed?'변경됨 · 저장 필요':moved?'옮긴 포트 · 저장 필요':'저장됨';
      for(const b of bar.querySelectorAll('button'))b.disabled=!!state.pending||!(changed||moved&&b.dataset.stepSave!==undefined);}
    if($('save'))$('save').textContent=first?'설정 저장':'변경한 단계 모두 저장';
  }
  for(const step of SAVABLE){
    const bar=make('div',undefined,'step-actions');bar.id=step+'-actions';
    const status=make('span','저장됨','hint');status.dataset.stepState='';status.setAttribute('aria-live','polite');
    const revert=make('button','되돌리기','secondary');revert.type='button';revert.dataset.stepRevert='';revert.addEventListener('click',()=>{const restore=hold(revert,[status]);revertStep(step);restore();});
    const save=make('button','이 단계 저장','primary');save.type='button';save.dataset.stepSave='';save.addEventListener('click',()=>saveSteps([step]));
    bar.append(status,revert,save);$(step).append(bar);
  }
  $('settings-form').noValidate=true;  // each save checks only the steps it saves
  $('settings-form').addEventListener('submit',e=>{e.preventDefault();saveSteps(state.settings?.profile_version?[...new Set([...dirtySteps,...(state.portsMoved?['development']:[])])]:SAVABLE);});
  $('load-root').addEventListener('click',async()=>{if(state.dirty&&!(await ask('저장하지 않은 설정이 있습니다','선택한 폴더의 설정을 불러오면 지금 수정한 내용이 사라집니다.','변경 버리고 불러오기',{cancel:'계속 편집'})))return;try{busy(true);await load($('root').value);}catch(e){notice(errText(e),true);}finally{busy(false);}});
  $('provider').addEventListener('change',()=>{const card=[...$('runners').children].find(c=>c.dataset.provider===$('provider').value);if(card){card.open=true;card.querySelector('[data-field=enabled]').checked=true;}state.dirty=true;renderBilling();});
  $('add-module').addEventListener('click',()=>{const ids=cards('modules').map(m=>m.id),key=!ids.includes('frontend')?'frontend':!ids.includes('backend')?'backend':'module'+(ids.length+1),preset=key==='frontend'?'react':key==='backend'?'spring-boot':'generic';moduleCard({id:key,path:key,preset,allowed_paths:state.presets[preset].paths,base_ref:'HEAD'});state.dirty=true;});
  $('add-gate').addEventListener('click',()=>{gateCard({name:'check_'+($('gates').children.length+1),module:cards('modules')[0]?.id,command:['git','diff','--check']});state.dirty=true;});
  $('preset-gates').addEventListener('click',async()=>{if(!(await ask('검증 명령을 기본 명령으로 바꿀까요?','지금 입력한 검증 명령이 모듈 기술의 기본 명령으로 대체됩니다. 설정을 저장하기 전까지는 되돌릴 수 있습니다.','기본 명령으로 바꾸기',{danger:false})))return;
    // The server leaves out `npm run` scripts the module's package.json does not have.
    try{busy(true);const data=await api('preset-gates',{root:sourceRoot(),modules:cards('modules').map(({id,preset,path})=>({id,preset,path}))});
      $('gates').replaceChildren();data.gates.forEach(g=>gateCard({...g,required:true,timeout_seconds:900}));dirtySteps.add('development');syncStepBars();
      if(data.skipped.length)notice('기본 명령을 가져왔습니다. 제외한 명령: '+data.skipped.map(s=>s.name+' ('+s.reason+')').join(', '));else done('기본 명령을 가져왔습니다.','저장 전에 확인해주세요.');}
    catch(e){notice(errText(e),true);}finally{busy(false);}});
  $('add-env').addEventListener('click',()=>{envRow();state.dirty=true;classifyNotice();});
  $('add-price').addEventListener('click',()=>{priceCard({provider:$('provider').value});state.dirty=true;renderBilling();});
  $('add-preview').addEventListener('click',()=>{previewCard({module:cards('modules')[0]?.id});state.dirty=true;});
  $('diagnose').addEventListener('click',async()=>{if(state.dirty){notice('수정 내용을 저장한 뒤 진단해주세요.',true);return;}try{busy(true);notice('환경을 확인하고 있습니다.');const data=await api('check',{root:sourceRoot(),check_auth:authCheck()});$('checks').replaceChildren();data.checks.forEach(row=>{const el=make('div',undefined,'result'),badge=make('span',({pass:'준비됨',warn:'확인 필요',fail:'조치 필요'})[row.status]||row.status,'badge '+row.status),body=make('div');body.append(make('strong',row.label||row.name),make('p',row.summary||row.message));if(row.status!=='pass'&&row.action)body.append(make('p',row.action));const detail=make('details');detail.append(make('summary','자세히 보기'),make('p',row.message));if(row.fix&&row.status!=='pass')detail.append(make('p',row.fix));body.append(detail);el.append(badge,body);$('checks').append(el);});if(data.ready)done('검사를 마쳤습니다.','확인 필요 항목도 읽어주세요.');else notice('진단 결과에 표시된 조치부터 진행해주세요.',true);}catch(e){notice(errText(e),true);}finally{busy(false);}});
  $('skills-suggest').addEventListener('click',async()=>{try{busy(true);const data=await api('skills/status',{root:sourceRoot(),modules:cards('modules').map(({id,path})=>({id,path}))});let changed=0;for(const [m,row] of Object.entries(data.suggestions)){for(const b of row.suggested){const box=$('skill-bundles').querySelector(`input[data-bundle="${CSS.escape(b)}"][data-module="${CSS.escape(b==='core'?'':m)}"]`);if(box&&!box.checked){box.checked=true;changed++;}}}if(changed){dirtySteps.add('guidance');syncStepBars();}renderSkillStatus(data);if(changed)done('감지한 스택으로 스킬 묶음을 제안했습니다.','확인한 뒤 이 단계를 저장해주세요.');else notice('현재 선택이 감지한 스택과 같습니다.');}catch(e){notice(errText(e),true);}finally{busy(false);}});
  $('skill-direction').addEventListener('change',()=>{state.dirty=true;directionNote();});
  // A copy the user edited is kept (T-68 U1); replacing it is a separate, confirmed choice.
  async function syncSkills(replace){if(state.dirty){notice('스킬 선택을 바꿨다면 먼저 설정을 저장해주세요.',true);return;}if(replace&&!await ask('직접 고친 스킬 사본을 바꿀까요?','저장소에서 직접 고친 DevRoster 관리 스킬 사본을 기본 내용으로 덮어씁니다. 고친 내용은 사라집니다.','고친 사본도 바꾸기'))return;try{busy(true);notice('고정한 버전의 스킬을 받아 저장소에 설치하고 있습니다.');const data=await api('skills/sync',{root:sourceRoot(),replace_modified:!!replace});renderSkillStatus(data);const failed=Object.values(data.repositories).some(r=>Object.keys(r.failed).length||r.conflicts.length);const kept=[...new Set(Object.values(data.repositories).flatMap(r=>r.kept||[]))];if(kept.length){const line=make('p',`직접 고친 사본은 바꾸지 않았습니다: ${kept.join(', ')}. 기본 내용으로 바꾸려면 오른쪽 버튼을 누르거나 devroster skills sync --replace-modified 를 실행하세요.`,'hint');const button=make('button','고친 사본도 바꾸기','secondary');button.type='button';button.id='skills-replace-modified';button.addEventListener('click',()=>syncSkills(true));line.append(' ',button);$('skill-status').append(line);}if(failed)notice('일부 스킬을 설치하지 못했습니다. 아래 결과를 확인해주세요.',true);else{$('skill-status').append(make('p','Claude Code·Codex·Gemini CLI(신뢰한 폴더)를 다시 열면 설치한 스킬이 보입니다.','hint'));done('스킬을 저장소에 설치했습니다.');}}catch(e){notice(errText(e),true);}finally{busy(false);}}
  $('skills-sync').addEventListener('click',()=>syncSkills(false));
  // Project AI rules (.ai/rules): this project only. DevRoster's own rules stay read only.
  function renderRules(data){
    $('rules-builtin').textContent='DevRoster 기본 규칙(수정 불가): '+(data.builtin||[]).join(', ');
    const list=$('rules-list');list.replaceChildren();
    if(data.error)list.append(make('li',data.error,'field-error'));
    else if(!data.items.length)list.append(make('li','아직 프로젝트 규칙이 없습니다. Markdown 파일을 첨부하거나 .ai/rules에 직접 넣으세요.','hint'));
    for(const item of data.items){const li=make('li');const name=item.path.split('/').pop();li.append(make('code',item.path),make('span',Math.max(1,Math.round(item.bytes/1024))+'KB','hint'));const del=make('button','삭제','ghost sm');del.type='button';del.setAttribute('aria-label',name+' 규칙 삭제');del.addEventListener('click',()=>removeRule(name));li.append(del);list.append(li);}
    const skills=$('ai-skills-list');skills.replaceChildren();
    if(!(data.skills||[]).length)skills.append(make('li','프로젝트 스킬이 없습니다.','hint'));
    for(const skill of data.skills||[]){const li=make('li');const size=skill.bytes===undefined?'':` · ${(skill.bytes/1024).toFixed(1)}KB · 약 ${skill.tokens.toLocaleString()}토큰`+(skill.references?` · 참고 파일 ${skill.references}개`:'');li.append(make('code',skill.name),make('span',skill.description+(skill.roles.length?' · 역할: '+skill.roles.join(', '):' · 모든 역할')+size,'hint'));for(const w of skill.warnings||[])li.append(make('p',w,'warning'));skills.append(li);}
    const labels={current:'최신',update:'다시 생성 필요',create:'새로 만들 예정',absent:'만들 내용 없음',conflict:'충돌',remove:'정리 예정',created:'생성함',updated:'갱신함',removed:'정리함'};
    $('rules-files').textContent=[...(data.warnings||[]),...(data.files||[]).map(f=>`${f.file}: ${labels[f.state]||f.state}${f.warning?' ('+f.warning+')':''}${f.reason?' ('+f.reason+')':''}`)].join(' · ');
    $('rules-preview').textContent=data.preview||'전달할 프로젝트 규칙이 없습니다.';
  }
  // Project hooks (.ai/hooks): reviewed and approved by this user before anything runs.
  const hookLabels={after_edit:'코드 수정 직후',before_verify:'검증 전',before_publish:'게시 전',after_verify:'검증 후',after_publish:'게시 후',on_problem:'문제 발생 시',phase_start:'단계 시작',phase_end:'단계 끝',studio_confirmed:'Studio 확정·인계'};
  let hooksData=null;
  function renderHooks(data){
    hooksData=data;const list=$('ai-hooks-list');list.replaceChildren();
    const events=Object.entries(data.events||{});
    if(data.error)list.append(make('li',data.error,'field-error'));
    else if(!events.length)list.append(make('li','프로젝트 훅이 없습니다.','hint'));
    for(const [event,hooks] of events)for(const hook of hooks){const li=make('li');li.append(make('span',hookLabels[event]||event,'badge '+(data.modes[event]==='block'?'warning':'')),make('code',hook.run.join(' ')),make('span',data.modes[event]==='block'?'실패 시 막음':'기록만','hint'));
      // T-199 S7: what the hook may reach, and what an approved port means here (studio_confirmed runs outside any task).
      if(hook.network)li.append(make('span','네트워크 허용','badge warning'));
      if((hook.local_ports||[]).length){const iso=data.isolation||{};li.append(make('span','로컬 포트 '+hook.local_ports.join('·'),'badge warning'),make('span',(event==='studio_confirmed'?iso.outside:iso.where)||'','hint'));}
      list.append(li);}
    $('hooks-approve').hidden=!events.length||data.approved;
    $('hooks-status').textContent=!events.length?'':data.approved?'승인된 훅입니다. 새로 승인하는 작업부터 실행됩니다.':'승인 전입니다. 승인하기 전에는 작업을 승인할 수 없습니다.';
    const last=(data.recent||[])[0];if(last)$('hooks-status').textContent+=` 최근 Studio 훅: ${last.results.every(r=>r.ok)?'성공':'실패'} (${new Date(last.at*1000).toLocaleString('ko-KR')})`;
  }
  const TRUST_REASONS={outside_changed:'프로젝트 폴더의 메신저·환경 설정이 DevRoster 밖에서 바뀌었습니다. 다시 확인해주세요.',outside_unreviewed:'프로젝트 폴더에 아직 확인하지 않은 메신저·환경 설정이 있습니다.',outside_unreadable:'프로젝트 폴더의 메신저·환경 설정 파일을 읽지 못했습니다.'};
  function trustItem(item){const li=make('li');const head=make('small',item.kind+(item.name?' · '+item.name:''));if(item.warning){head.append(' ',make('strong',item.badge||'AI 요청에 영향','badge-warning'));}li.append(head);
    const command=(item.command||[]).join(' ');if(command||!item.detail&&item.kind!=='환경변수 이름')li.append(make('code',command||'(명령 없음)'));if(item.folder)li.append(make('small','실행 폴더 · '+item.folder));if(item.detail)li.append(make('small',item.detail));return li;}
  // Why a part cannot be trusted, and what can be done about it (T-94). The AI-step fix is offered
  // only where saving that step really rewrites the profile: not with the shared AI tools.
  // safe-anything warnings before trusting (T-63): warnings only, the tool's fixed rule text, as text.
  const SCAN_FAMILY={code:'코드',secret:'비밀값',agent:'AI 지시·MCP',mobile:'모바일',config:'설정',dependency:'의존성'};
  const SCAN_SEVERITY={critical:'매우 높음',high:'높음',medium:'중간',low:'낮음'};
  function renderTrustScan(scan){const box=$('trust-scan');box.replaceChildren();box.hidden=!scan;if(!scan)return;
    const findings=scan.findings||[];const head=make('p',`보안 검사(safe-anything) · ${scan.state}`+(scan.state==='완료'||scan.state==='부분 검사'?` · 경고 ${findings.length}건`:'')+(scan.reason?` — ${scan.reason}`:''),findings.length?'warning':'hint');box.append(head);
    const excluded=Object.entries(scan.excluded||{}).map(([k,v])=>`${k} ${v}`);if(excluded.length)box.append(make('p','검사에서 뺀 것: '+excluded.join(', '),'hint'));
    if(findings.length){const list=make('ul',undefined,'trust-items');for(const f of findings){const li=make('li');li.append(make('small',`${SCAN_SEVERITY[f.severity]||f.severity} · ${SCAN_FAMILY[f.family]||f.family} · ${f.rule}${f.cwe?' · '+f.cwe:''}`));li.append(make('div',`${f.path}:${f.line}`));if(f.message)li.append(make('div',f.message,'hint'));if(f.fix)li.append(make('div','고치는 방법: '+f.fix,'hint'));list.append(li);}box.append(list);}
    box.append(make('p',`${scan.note||''}${scan.isolated?' · 격리 실행':''} · 경고만 보여 주며 신뢰를 막지 않습니다. 경고가 없어도 안전하다는 판정은 아닙니다.`,'hint'));}
  function trustReadFailure(data){const causes=data.causes||{};const parts=data.unreadable||[];const lines=['설정을 읽지 못해 신뢰할 수 없습니다: '+parts.join(', ')+'.'];
    if(parts.some(p=>causes[p]==='read'))lines.push('파일이나 DB 내용이 읽을 수 있는 형식이 아닙니다. 고친 뒤 다시 읽어주세요.');
    if(parts.some(p=>causes[p]==='unsavable_frozen'))lines.push('이미 있는 작업이나 다른 프로젝트가 설정 화면에서 고칠 수 없는 실행 설정을 갖고 있습니다. 직접 만든 것이 아니면 이 폴더를 신뢰하지 마세요.');
    if(parts.some(p=>causes[p]==='unsavable_latest'))lines.push('프로젝트 프로필에 설정 화면이 저장할 수 없는 AI 도구 설정이 있습니다. 직접 만든 설정이 아니면 신뢰하지 마세요.'+(state.aiTools?'':' 직접 만든 것이면 \'사용할 AI\' 단계에서 값을 확인해 바꾼 뒤 저장하고 다시 읽어주세요.'));
    return lines.join(' ');}
  async function loadTrust(){
    try{const data=await api('trust',{root:sourceRoot()});const show=data.needs_trust&&!data.trusted;$('trust').hidden=!show;if(!show)return;
      state.trustDigest=data.digest||'';const list=$('trust-items');list.replaceChildren(...(data.items||[]).map(trustItem));renderTrustScan(data.scan);
      $('trust-empty').hidden=(data.items||[]).length>0||data.readable===false;
      $('trust-reason').hidden=!TRUST_REASONS[data.reason];$('trust-reason').textContent=TRUST_REASONS[data.reason]||'';
      const unreadable=data.readable===false;$('trust-error').hidden=!unreadable;$('trust-error').textContent=unreadable?trustReadFailure(data):'';
      $('trust-approve').disabled=unreadable||!state.trustDigest;}
    catch(e){$('trust').hidden=false;$('trust-items').replaceChildren();renderTrustScan(null);$('trust-error').hidden=false;$('trust-error').textContent=errText(e);$('trust-approve').disabled=true;}}
  $('trust-reload').addEventListener('click',()=>loadTrust());
  $('trust-approve').addEventListener('click',async()=>{try{busy(true);const data=await api('trust/approve',{root:sourceRoot(),digest:state.trustDigest});$('trust').hidden=!(data.needs_trust&&!data.trusted);done('이 프로젝트의 설정을 신뢰했습니다.','이제 설정의 명령을 실행할 수 있습니다. 훅은 아래에서 따로 승인해주세요.');refreshCliAuth();loadHooks();}catch(e){notice(errText(e),true);loadTrust();}finally{busy(false);}});
  async function loadHooks(){try{renderHooks(await api('hooks',{root:sourceRoot()}));}catch(e){$('ai-hooks-list').replaceChildren();$('hooks-approve').hidden=true;$('hooks-status').textContent='';}}
  $('hooks-approve').addEventListener('click',async()=>{if(!hooksData)return;const shown=hooksData,root=sourceRoot();const lines=Object.entries(shown.events).flatMap(([event,hooks])=>hooks.map(h=>`${hookLabels[event]||event}: ${h.run.join(' ')}`+(h.network?' (네트워크 허용)':'')+((h.local_ports||[]).length?` (로컬 포트 ${h.local_ports.join('·')} 허용, macOS, 격리 밖 서버)`:'')));const ports=Object.values(shown.events).some(hooks=>hooks.some(h=>(h.local_ports||[]).length));
    if(!await ask('이 명령들을 실행해도 될까요?','저장소의 .ai/hooks에 있는 명령입니다. 승인하면 정해진 순간에 이 컴퓨터에서 실행됩니다.\n\n'+lines.join('\n')+(ports?'\n\n허용한 포트의 서버가 허락하는 일은 격리 밖에서 일어납니다.':''),'승인'))return;
    try{busy(true);renderHooks(await api('hooks/approve',{root,digest:shown.digest}));notice('');/* #hooks-status (role=status) states the approval and when it applies: one announcement */}catch(e){notice(errText(e),true);}finally{busy(false);}});
  async function loadRules(){loadHooks();try{renderRules(await api('rules',{root:sourceRoot()}));}catch(e){$('rules-builtin').textContent='';$('rules-list').replaceChildren(make('li','프로젝트 설정을 저장하면 규칙을 관리할 수 있습니다.','hint'));$('rules-files').textContent='';$('rules-preview').textContent='';}}
  async function removeRule(name){if(!await ask(`${name} 규칙을 삭제할까요?`,'이 프로젝트의 .ai/rules에서 파일을 지웁니다. 이미 승인된 작업에는 영향이 없습니다.','삭제',{danger:true}))return;try{busy(true);renderRules(await api('rules/remove',{root:sourceRoot(),name}));done(`${name} 규칙을 삭제했습니다.`);}catch(e){notice(errText(e),true);}finally{busy(false);}}
  $('rules-upload').addEventListener('change',async e=>{const file=e.target.files[0];e.target.value='';if(!file)return;if(file.size>65536){notice('규칙 파일은 64KB 이하만 첨부할 수 있습니다.',true);return;}
    try{busy(true);const content=await file.text();let data;
      try{data=await api('rules/attach',{root:sourceRoot(),name:file.name,content});}
      catch(err){if(!/같은 이름/.test(err.message))throw err;if(!await ask(`${file.name} 규칙을 바꿀까요?`,'같은 이름의 규칙이 이미 있습니다. 첨부한 파일 내용으로 바꿉니다.','바꾸기'))return;data=await api('rules/attach',{root:sourceRoot(),name:file.name,content,replace:true});}
      renderRules(data);done(`${file.name} 규칙을 이 프로젝트에 추가했습니다. 다음에 승인하는 작업부터 적용됩니다.`);}
    catch(err){notice(errText(err),true);}finally{busy(false);}});
  $('rules-sync').addEventListener('click',async()=>{try{busy(true);renderRules(await api('rules/sync',{root:sourceRoot()}));done('CLAUDE.md·AGENTS.md·GEMINI.md와 스킬 연결을 .ai 내용으로 맞췄습니다. 표시 영역 밖 내용은 그대로 둡니다.');}catch(e){notice(errText(e),true);}finally{busy(false);}});
  $('shared-ai-import').addEventListener('click',async()=>{if(state.dirty){notice('변경 내용을 먼저 저장한 뒤 전환해주세요.',true);return;}try{busy(true);const call=async apply=>{const r=await fetch('/api/settings/ai/import',{method:'POST',headers:{'Content-Type':'application/json','X-Setup-Token':state.token},body:JSON.stringify({root:sourceRoot(),apply})});const d=await r.json();if(!r.ok)throw new Error(d.error||'전환하지 못했습니다.');return d;};const plan=await call(false);if(plan.trust_required){notice('위의 설정 신뢰에서 이 프로젝트 설정을 먼저 신뢰한 뒤 전환해주세요.',true);loadTrust();return;}const names=plan.selected.map(p=>state.providers[p]?.label||p).join(', ')||'없음';const diff=plan.differences.map(d=>d.reason==='project_local'?`${state.providers[d.provider]?.label||d.provider} 실행파일: 프로젝트 폴더 안 파일은 공통 설정에 넣지 않고 기본 이름 ${JSON.stringify(d.shared)}을 씁니다(AI 도구 메뉴에서 직접 바꿀 수 있습니다)`:`${state.providers[d.provider]?.label||d.provider} ${d.field}: 프로젝트 ${JSON.stringify(d.project)} → 공통 ${JSON.stringify(d.shared)}`);const message=(plan.creates_shared?'이 프로젝트의 AI 설정으로 공통 AI 도구를 처음 만듭니다.\n':'이미 있는 공통 AI 도구를 사용합니다.\n')+`사용할 도구: ${names}`+(diff.length?`\n\n공통 설정과 다른 값(전환 후 공통 값을 씁니다):\n${diff.join('\n')}`:'\n실행에 쓰는 도구·모델·강도는 그대로입니다.');if(!(await ask('공통 AI 도구로 전환할까요?',message,'공통 AI 도구로 전환',{danger:false,iconName:'sliders'}))){done('공통 AI 도구 전환을 취소했습니다.','','info');return;}await call(true);await load(sourceRoot());done('공통 AI 도구로 전환했습니다.');}catch(e){notice(errText(e),true);}finally{busy(false);}});
  $('preview-routing').addEventListener('click',async()=>{try{const settings=collect();busy(true);const data=await api('preview',{root:sourceRoot(),settings,task:{title:$('routing-task').value},phase_id:$('routing-phase').value});$('routing-result').replaceChildren();data.selections.forEach(row=>$('routing-result').append(make('p',`${state.providers[row.provider]?.label||row.provider} · ${row.model||'CLI 기본 모델'} · ${row.effort||'CLI 기본 강도'} · ${row.reason}`)));done('미리보기를 마쳤습니다. 실제 AI 호출 없이 선택 정책만 확인했습니다.');}catch(e){notice(errText(e),true);}finally{busy(false);}});
  $('export').addEventListener('click',()=>{try{const value=collect();value.environment=value.environment.map(row=>({...row,value:'••••••••'}));const blob=new Blob([JSON.stringify(value,null,2)+'\n'],{type:'application/json'}),a=make('a');a.href=URL.createObjectURL(blob);a.download='project-settings.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);done('설정 파일을 내보냈습니다. 환경변수 값은 포함하지 않습니다.','내보낸 파일을 다른 프로젝트에 적용할 때 revision·profile_version·경로를 다시 확인해주세요.');}catch(e){notice(errText(e),true);}});
  let folderPath='';async function browse(path){try{const data=await api('folders?path='+encodeURIComponent(path));folderPath=data.path;$('folder-path').value=data.path;$('folders').replaceChildren();const up=make('button','↑ 상위 폴더');up.type='button';up.addEventListener('click',()=>browse(data.parent));$('folders').append(up);data.directories.forEach(dir=>{const b=make('button','📁 '+dir.name);b.type='button';b.addEventListener('click',()=>browse(dir.path));$('folders').append(b);});$('folder-info').textContent=data.truncated?'처음 200개 폴더를 표시합니다. 경로를 직접 입력할 수도 있습니다.':'현재 위치의 폴더만 표시합니다.';}catch(e){$('folder-info').textContent=errText(e);folderPath='';}}
  function openFolders(target){state.folderTarget=target;$('folder-dialog').showModal();const path=target.value||$('root').value;browse(path.startsWith('/')||/^[A-Za-z]:/.test(path)?path:$('root').value+'/'+path);}
  $('browse-root').addEventListener('click',()=>openFolders($('root')));$('folder-go').addEventListener('click',()=>browse($('folder-path').value));$('folder-cancel').addEventListener('click',()=>$('folder-dialog').close());$('folder-select').addEventListener('click',()=>{if(folderPath){state.folderTarget.value=folderPath;dirtySteps.add(state.folderTarget.closest('[data-setup-step]')?.id||'project');syncStepBars();$('folder-dialog').close();}});
  const integrations=[['앱 서버·DB','DATABASE_URL / DB_PASSWORD / VITE_API_BASE_URL','애플리케이션의 환경변수 이름에 맞춰 입력합니다.'],['Redis·스토리지','REDIS_URL / AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY','프로젝트가 사용하는 서비스만 추가합니다.'],['AI API 인증 (선택)','OPENAI_API_KEY / ANTHROPIC_API_KEY / GEMINI_API_KEY','API 카드의 인증 환경변수 이름과 같은 키를 등록합니다. 값은 비공개로 저장합니다.'],['Stitch·Figma·GitHub','STITCH_API_KEY / FIGMA_ACCESS_TOKEN / GITHUB_PAT_TOKEN','CLI의 MCP 연결 설정과 작업별 권한 승인이 별도로 필요합니다.'],['알림·Discord','DISCORD_BOT_TOKEN / DISCORD_CHANNEL_ID','기존 알림 설정 또는 앱 실행 환경에도 연결해야 합니다.'],['추가 도구·Docker','프로젝트가 요구하는 환경변수','npm·Java·Python·Docker 설치는 터미널에서 준비합니다.']];
  integrations.forEach(([title,keys,description])=>{const card=make('article');card.append(make('strong',title),make('pre',keys),make('p',description));$('integrations').append(card);});
  window.addEventListener('beforeunload',e=>{if(state.dirty){e.preventDefault();e.returnValue='';}});
  let workspaceRows=[],activeWorkspace='',workspaceMode='new',workspaceOpener=null,workspaceBusy=false;
  function workspaceStatus(){const row=workspaceRows.find(p=>p.root===$('workspace-select').value);$('workspace-select').disabled=workspaceBusy||state.pending;$('workspace-open').disabled=workspaceBusy||state.pending||!row?.available||row.current;$('workspace-status').textContent=!row?'등록한 프로젝트가 없습니다.':row.error||((row.current?'현재 열린 프로젝트입니다. ':'')+(row.configured?'설정이 저장된 프로젝트입니다.':'준비 전 · 열면 설정부터 진행합니다.'));}
  async function refreshWorkspaces(selected){const data=await api('projects');if(!state.token)state.token=data.token;workspaceRows=data.projects;activeWorkspace=data.active_root;$('workspace-active').textContent='현재 작업 폴더: '+activeWorkspace;$('workspace-select').replaceChildren();for(const row of workspaceRows){const option=make('option',row.name+' · '+row.root+(row.current?' · 현재 작업':''));option.value=row.root;option.disabled=!row.available;$('workspace-select').append(option);}$('workspace-select').value=selected||state.settings?.root||activeWorkspace;if(!$('workspace-select').value)$('workspace-select').value=activeWorkspace;workspaceStatus();}
  async function discardWorkspaceDraft(){if(document.activeElement?.closest('#settings-form'))document.activeElement.blur();return !state.dirty||!!(await ask('저장하지 않은 설정이 있습니다','다른 프로젝트로 전환하면 지금 수정한 설정이 사라집니다.','변경 버리고 전환',{cancel:'계속 편집'}));}
  $('workspace-select').addEventListener('change',async()=>{if(workspaceBusy||state.pending)return;const selected=$('workspace-select').value;if(!(await discardWorkspaceDraft())){$('workspace-select').value=state.settings?.root||activeWorkspace;workspaceStatus();return;}try{workspaceBusy=true;workspaceStatus();const row=workspaceRows.find(p=>p.root===selected);await load(row?.configuration_root||selected);}catch(e){notice(errText(e),true);}finally{workspaceBusy=false;workspaceStatus();}});
  // T-182 D34·D36 ⑥: another project opens in a new tab only. The unnamed tab is opened on the click
  // itself (before any await, so no popup blocker stops it) and cut from this page; it then goes to
  // the one-time start address. This tab keeps its unsaved input: it cannot know whether that tab worked.
  $('workspace-open').addEventListener('click',async()=>{if(workspaceBusy||state.pending)return;const root=$('workspace-select').value;const tab=window.open('','_blank');if(!tab){notice('브라우저가 새 탭을 막았습니다. 이 주소의 팝업을 허용한 뒤 다시 눌러주세요.',true);return;}tab.opener=null;try{workspaceBusy=true;workspaceStatus();const data=await api('project-open',{root});const destination=new URL(data.url);if(destination.protocol!=='http:'||destination.hostname!=='127.0.0.1'||destination.pathname!=='/launch'||!['/setup','/agent'].includes(destination.searchParams.get('next')))throw new Error('작업 공간 주소를 확인하지 못했습니다.');if(destination.origin===location.origin)throw new Error('이 탭에서 이미 열린 프로젝트입니다.');if(tab.closed)throw new Error('새 탭이 닫혀 프로젝트를 열지 않았습니다. 다시 눌러주세요.');tab.location.replace(destination.href);done('새 탭에서 프로젝트를 열도록 요청했습니다. 이 탭의 저장하지 않은 변경은 그대로 있습니다.');}catch(e){if(!tab.closed)tab.close();notice(errText(e),true);}finally{workspaceBusy=false;workspaceStatus();}});
  function showWorkspaceDialog(mode,opener){if(state.pending||workspaceBusy)return;workspaceMode=mode;workspaceOpener=opener;$('workspace-dialog-title').textContent=mode==='new'?'새 프로젝트':'기존 폴더 등록';$('workspace-name').hidden=mode!=='new';document.querySelector('label[for=workspace-name]').hidden=mode!=='new';$('workspace-name').required=mode==='new';$('workspace-name').value='';$('workspace-path').value='';$('workspace-dialog-error').textContent='';$('workspace-dialog-submit').textContent=mode==='new'?'설정 준비':'폴더 등록';$('workspace-dialog-help').textContent=mode==='new'?'독립 최상위 폴더를 지정하세요. 설정을 저장할 때 폴더가 생성되고 프로젝트 목록에 등록됩니다.':'프로젝트의 기존 최상위 폴더를 등록하세요. 폴더나 데이터를 이동하지 않습니다.';$('workspace-dialog').showModal();}
  $('workspace-new').addEventListener('click',()=>showWorkspaceDialog('new',$('workspace-new')));$('workspace-register').addEventListener('click',()=>showWorkspaceDialog('register',$('workspace-register')));$('workspace-dialog-cancel').addEventListener('click',()=>$('workspace-dialog').close());$('workspace-dialog').addEventListener('close',()=>workspaceOpener?.focus());
  $('workspace-form').addEventListener('submit',async event=>{event.preventDefault();if(workspaceBusy||!(await discardWorkspaceDraft()))return;const path=$('workspace-path').value.trim();if(!path.startsWith('/')&&!/^[A-Za-z]:[\\/]/.test(path)){$('workspace-dialog-error').textContent='최상위 폴더의 절대 경로를 입력해주세요.';return;}try{workspaceBusy=true;$('workspace-dialog-submit').disabled=true;if(workspaceMode==='register'){await api('project-register',{root:path});await load(path);await refreshWorkspaces(state.settings.root);}else{await load(path);if(state.settings.revision>0)throw new Error('이미 설정된 프로젝트입니다. 기존 폴더 등록을 사용해주세요.');$('name').value=$('workspace-name').value.trim();$('create-directories').checked=true;activateStep('project');dirtySteps.add('project');syncStepBars();syncContext();done('새 프로젝트 설정을 준비했습니다.','설정을 저장하면 폴더와 프로젝트 목록이 생성됩니다.');}$('workspace-dialog').close();}catch(e){$('workspace-dialog-error').textContent=errText(e);}finally{workspaceBusy=false;$('workspace-dialog-submit').disabled=false;workspaceStatus();}});
  load().then(()=>refreshWorkspaces()).catch(e=>notice(errText(e),true));

})();
