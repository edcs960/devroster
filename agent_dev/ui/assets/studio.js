(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const preparationReason='준비 모드에서는 AI 실행을 할 수 없습니다. 프로젝트 설정의 AI 도구에서 기본 AI를 활성화하고 인증을 확인해주세요.';
  const state = {preparationMode:false,data:null, token:'', template:'', documents:[], documentGroups:null, optionalKey:'', step:'brief', screen:'', element:'', document:'', specDraft:null, specDirty:false, briefDirty:false, commenting:true, commentKind:'change', selected:new Set(), selectionKey:'', batchMemo:'', preview:false, pending:false, history:false, timer:null};
  // T-22 1/2: wording edit (find → replace on display text of the confirmed revisions).
  const wording = {open:false,pairs:[{old:'',new:''}],preview:null,previewContext:'',generation:0,pending:false,opener:null};
  const make = (tag, text, cls) => {const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e;};
  const button = (title, action, cls='secondary') => {const b=make('button',title,cls);b.type='button';b.addEventListener('click',action);return b;};
  // Feedback rules: blocking errors stay in a dismissible banner until handled; successes are toasts.
  const UI = globalThis.DevRosterUI;
  const notice = (message, error=false) => {
    const box=$('notice');
    if(!message || !error){box.hidden=true;box.replaceChildren();box.classList.remove('error');if(message){if(UI)UI.toast(message);else{box.textContent=message;box.hidden=false;}}return;}
    const text=make('p',UI?UI.errorMessage(message):message),dismiss=make('button','닫기','ghost sm');dismiss.type='button';dismiss.addEventListener('click',()=>{box.hidden=true;box.replaceChildren();});
    box.replaceChildren(text,dismiss);box.classList.add('error');box.hidden=false;
  };
  const live = () => state.data?.jobs.find(j=>['queued','running'].includes(j.state));
  const current = () => !!state.data?.mock && !state.history && state.data.mock.revision===state.data.project.mock_revision;
  const approved = screen => state.data?.approvals.some(a=>a.screen_id===screen);
  const writable = () => current() && !approved(state.screen) && !live() && !state.pending;
  // T-17: only open change requests block approval and handoff; notes go to the handoff as reference.
  const blocking = c => c.state==='open' && c.kind!=='note';
  const allApproved = () => !!state.data?.mock && state.data.mock.payload.screens.every(s=>approved(s.id));
  const commentEditable = c => current() && !live() && !state.pending && (c.orphaned ? !allApproved() : !approved(c.screen_id));
  const KIND_LABEL = {change:'수정 요청', note:'참고'};
  async function api(path, payload) {
    let response,value;
    try {response=await fetch('/api/studio/'+path,{method:payload ? 'POST':'GET',headers:payload ? {'Content-Type':'application/json','X-Studio-Token':state.token}:undefined,body:payload ? JSON.stringify(payload):undefined});value=await response.json();}
    catch(error){throw new Error(UI?UI.errorMessage(error):error.message);}
    if(!response.ok)throw new Error(value.error || '요청을 처리하지 못했습니다.');return value;
  }
  function base() {return {id:state.data.project.id,version:state.data.project.version,revision:state.data.mock?.revision};}
  function apply(data, {brief=false}={}) {
    const previous=state.data;
    if(data?.handoff_targets)state.handoffTargets={project:data.project.id,list:data.handoff_targets};
    // A style preview belongs to one mock revision of one project (T-23 2/2).
    if(previous?.project.id!==data.project.id || previous?.mock?.revision!==data.mock?.revision || previous?.mock?.digest!==data.mock?.digest)state.stylePreview=undefined;
    if(previous?.project.id!==data.project.id){$('journey-editor').hidden=true;$('journey-result').replaceChildren();journeySelection=null;invalidateJourney();}
    else if(previous?.project.version!==data.project.version){invalidateJourney();journeyStatus('Studio 변경됨 · 입력을 확인하고 새 미리보기를 준비해주세요.');}
    state.data=data;state.history=!!data.readonly;syncOptionalGroups(data);$('projects').value=data.project.id;
    syncDesigns();
    if(brief || !state.briefDirty) {$('title').value=data.project.title;$('brief').value=data.project.brief;state.briefDirty=false;}
    if(!state.specDirty || previous?.spec?.revision!==data.spec?.revision) {
      state.specDraft=data.spec ? structuredClone(data.spec.payload):null;state.specDirty=false;
    }
    render();poll();
  }
  // T-24 K13: the step (and the open document or screen) lives in the address. A step the user
  // chooses adds a history entry; restoring, polling and selection changes replace the current one.
  const STEPS=['brief','spec','mock','handoff'];
  let navIndex=0,urlReady=false,popBusy=false,expected=null;  // expected: the history index a corrective move is heading to
  function syncUrl(mode='replace'){
    if(!urlReady||mode==='none'||popBusy||expected!==null)return;
    const q=new URLSearchParams(location.search);
    if(state.data?.project?.id)q.set('project_id',state.data.project.id);else q.delete('project_id');
    q.set('step',state.step);
    const view=state.step==='spec'?state.document:state.step==='mock'?state.screen:'';
    if(view)q.set('view',view);else q.delete('view');
    const url=location.pathname+'?'+q;
    if(mode==='push'&&url!==location.pathname+location.search){navIndex++;history.pushState({i:navIndex},'',url);}
    else history.replaceState({i:navIndex},'',url);
  }
  // A project change writes one new history entry at the end (renders during it do not).
  async function navigate(work){const was=urlReady;urlReady=false;try{await work();}finally{urlReady=was;}syncUrl('push');}
  function applyAddress(q){
    const step=STEPS.includes(q.get('step'))?q.get('step'):null,view=q.get('view')||'';
    if(view&&step==='spec')state.document=view;
    if(view&&step==='mock')state.screen=view;
    if(step)setStep(step,'none');else syncUrl('replace');
  }
  function setStep(step, mode='replace') {
    state.step=step;
    // A new entry first; the render below then fills in the open document or screen.
    if(mode==='push')syncUrl('push');
    const stepTitle = $('studio-step-title');
    if(stepTitle) stepTitle.textContent = {brief:'기획서 작성',spec:'명세서 검토',mock:'화면 검토',handoff:'개발 인계'}[step];
    const stepDescription = $('studio-step-description');
    if(stepDescription) stepDescription.textContent = {brief:'기획 내용을 작성하고 생성 조건을 확인하세요.',spec:'본문과 확인 질문을 검토해 현재 명세를 확정하세요.',mock:'요소별 의견을 확인하고 현재 화면을 확정하세요.',handoff:'확정 자료와 개발 대상 연결을 확인해 인계하세요.'}[step];
    ['brief','spec','mock','handoff'].forEach(s=>{$(s+'-panel').hidden=s!==step;});
    $('steps').querySelectorAll('button').forEach(b=>{if(b.dataset.step===step)b.setAttribute('aria-current','step');else b.removeAttribute('aria-current');});
    render();
    syncUrl(mode==='push'?'replace':mode);
  }
  function syncButtons() {
    const busy=!!live() || state.pending, spec=state.data?.spec;
    $('save-brief').disabled=busy;
    $('generate-spec').disabled=state.preparationMode || busy || !state.data || state.briefDirty;
    const studioContext = $('studio-context');
    if(studioContext){studioContext.textContent='기획 프로젝트 · '+(state.data?.project.title||'저장 전 초안')+(state.preparationMode?' · 준비 모드 · '+preparationReason+' ':'');if(state.preparationMode){const link=make('a','AI 설정');link.href='/setup#ai';studioContext.append(link);}}
    ['generate-spec','generate-mock','regenerate-mock'].forEach(id=>{$(id).title=state.preparationMode?preparationReason:'';});
    const briefSaveState = $('brief-save-state');
    if(briefSaveState) briefSaveState.textContent = busy ? '생성·저장 처리 중' : state.briefDirty ? '변경됨 · 저장 필요' : state.data ? '현재 기획서 저장됨' : '기획서를 저장하면 명세서를 생성할 수 있습니다.';
    $('save-spec').disabled=busy || !state.specDraft || state.history || !state.specDirty;
    $('approve-spec').disabled=busy || !spec || state.history || state.specDirty || !!spec.approved || state.specDraft?.questions.some(q=>!q.answer?.trim()) || blockingFindings('spec').length>0;
    $('generate-mock').disabled=state.preparationMode || busy || !spec?.approved || state.specDirty || state.history || !spec.payload.screens.length;
    $('regenerate-mock').disabled=state.preparationMode || busy || !spec?.approved || state.history || !state.data?.mock;
    $('new-review').disabled=busy || !current();
    syncStyle();
    $('carry-mock').disabled=busy || !spec?.approved || state.history || !!state.data?.mock;
    $('download-spec').disabled=busy || !spec || state.history || state.specDirty;
    $('approve-screen').disabled=!writable() || state.data?.comments.some(c=>blocking(c) && (c.screen_id===state.screen || c.orphaned));
    // The server's source conditions decide (the same rule the ZIP and the registration apply).
    const ready=current() && !!(state.data?.handoff_readiness||[]).length && state.data.handoff_readiness.every(c=>c.ok);
    $('download-handoff').disabled=busy || !ready;
    $('prepare-development').disabled=busy || !ready;
    renderJob();
    renderSteps(busy);
    syncWording();
  }
  // Step completion and gate reasons: say what is done and why a step's main action is unavailable.
  const STEP_ICON={done:'check',locked:'lock'};
  function stepStates() {
    const data=state.data, spec=data?.spec, mock=current() ? data.mock : null;
    const unanswered=(state.specDraft?.questions||[]).filter(q=>!q.answer?.trim()).length;
    const screens=mock?.payload.screens||[], done=screens.filter(s=>approved(s.id)).length;
    const open=(data?.comments||[]).filter(blocking).length;
    const ready=!!mock && !!spec?.approved && screens.length>0 && done===screens.length && !open;
    return {
      brief: state.briefDirty ? ['attention','변경됨 · 저장 필요'] : data ? ['done','저장됨'] : ['active','작성 중'],
      spec: !spec ? ['locked','기획서 저장 후 생성'] : state.specDirty ? ['attention','수정됨 · 저장 필요'] : spec.approved ? ['done','버전 '+spec.revision+' 확정'] : unanswered ? ['attention','확인 질문 '+unanswered+'개 남음'] : ['active','버전 '+spec.revision+' 검토 중'],
      mock: !spec?.approved ? ['locked','명세서 확정 후'] : !mock ? ['active','목업 생성 전'] : ready ? ['done',screens.length+'개 화면 확정'] : ['attention',done+'/'+screens.length+' 확정'+(open?' · 의견 '+open+'개':'')],
      handoff: (()=>{const c=data?.handoff_readiness||[],left=c.filter(x=>!x.ok);return !ready?['locked','모든 화면 확정 후']:c.length&&!left.length?['active','인계 준비 완료']:['attention',(left[0]?.label||'인계 조건')+' 확인 필요'];})()
    };
  }
  function renderSteps(busy) {
    const states=stepStates(), tones={done:'success',attention:'warning',active:'accent',locked:''};
    $('steps').querySelectorAll('button[data-step]').forEach((b,i)=>{
      const [st,text]=states[b.dataset.step];b.dataset.state=st;
      b.querySelector('.s-status').textContent=text;
      const ico=b.querySelector('.s-ico');
      if(STEP_ICON[st])ico.innerHTML='<svg class="i sm" viewBox="0 0 24 24" aria-hidden="true"><use href="/brand-mark.svg#nav-'+STEP_ICON[st]+'"/></svg>';else ico.textContent=String(i+1);
      b.setAttribute('aria-label',(i+1)+'단계 '+b.querySelector('.s-label').textContent+', '+text);
    });
    const [st,text]=states[state.step]||['',''];const badge=$('studio-step-badge');
    if(badge){badge.className=st&&tones[st]!==undefined?'badge '+tones[st]:'badge';badge.textContent=text;badge.hidden=!text;}
    const unanswered=(state.specDraft?.questions||[]).filter(q=>!q.answer?.trim()).length, spec=state.data?.spec;
    gate('brief-gate', $('generate-spec').disabled && !busy && (state.preparationMode ? '준비 모드에서는 생성할 수 없습니다.' : !state.data ? '기획서를 저장하면 생성할 수 있습니다.' : state.briefDirty ? '저장한 뒤 생성할 수 있습니다.' : ''));
    gate('spec-gate', spec && !spec.approved && $('approve-spec').disabled && !busy && !state.history && (state.specDirty ? '수정 내용을 저장한 뒤 확정할 수 있습니다.' : unanswered ? '확인 질문 '+unanswered+'개에 답변해야 확정할 수 있습니다.' : blockingFindings('spec').length ? '독립 검토의 심각한 지적 '+blockingFindings('spec').length+'건을 처리해야 확정할 수 있습니다.' : ''));
  }
  function gate(id,text){const el=$(id);if(!el)return;el.textContent=text||'';el.hidden=!text;}
  // AI tools report no progress: compare elapsed time with recent runs of the same kind.
  const JOB_DEFAULT_SECONDS={specs:210,mock:60};
  let jobTicker=null,jobBar=null;
  function clock(seconds){const s=Math.max(0,Math.round(seconds));return s<60?s+'초':Math.floor(s/60)+'분'+(s%60?' '+(s%60)+'초':'');}
  function renderJob(){
    const job=live(),box=$('job-status');box.hidden=!job;
    if(!job){clearInterval(jobTicker);jobTicker=null;jobBar=null;box.dataset.job='';box.replaceChildren();return;}
    const key=job.id+':'+job.state;
    if(box.dataset.job!==key){
      box.dataset.job=key;
      const what=job.kind==='specs'?'명세서를':job.kind==='spec_documents'?'선택한 문서를':job.kind==='review'?'독립 검토를':'목업을',head=make('div',undefined,'job-head');
      head.append(make('strong',job.state==='queued'?'AI 생성 준비 중입니다':'AI가 '+what+' 만들고 있습니다'),button('생성 중단',()=>mutate('cancel',{job_id:job.id})));
      jobBar=DevRosterProgress.create('AI 생성 진행 상황 (예상)');
      const meta=make('p',undefined,'job-meta');meta.setAttribute('aria-hidden','true');  // ticks every second; the bar carries it
      box.replaceChildren(head,jobBar.element,meta,make('p','다른 단계는 완료 후 수정할 수 있습니다.','job-meta'));
      clearInterval(jobTicker);jobTicker=setInterval(tickJob,1000);
    }
    tickJob();
  }
  function tickJob(){
    const job=live(),box=$('job-status');if(!job||box.hidden)return;
    const meta=box.querySelector('.job-meta');if(!jobBar||!meta)return;
    const estimate=state.data?.job_estimates?.[job.kind]||JOB_DEFAULT_SECONDS[job.kind]||120;
    const elapsed=Date.now()/1000-job.created,over=job.state==='running'&&elapsed>estimate;
    const percent=job.state==='queued'?0:Math.min(95,Math.round(elapsed/estimate*100));
    const stage=job.state==='running'&&job.message?job.message+' · ':'';const text=job.state==='queued'?'AI 실행 순서를 기다리고 있습니다':stage+(over?'예상보다 오래 걸리고 있습니다 · 경과 '+clock(elapsed):'경과 '+clock(elapsed)+' · 보통 약 '+clock(estimate)+' 걸립니다');
    jobBar.set(percent/100,text,over?'over':'');meta.textContent=text;
  }
  // Independent review (domain/spec_review.py): lenses, merged findings, decisions.
  const REVIEW_LENSES=[['comprehension','이해도·자기완결성'],['design','설계 결함'],['readiness','구현 준비도'],['scope','범위·근거'],['mockup','명세·화면 일치']];
  const LENS_LABEL=Object.fromEntries(REVIEW_LENSES),SEVERITY_LABEL={high:'심각',medium:'보통',low:'낮음'},FINDING_STATE={open:'열림',resolved:'반영함',accepted:'수용(위험 감수)',rebutted:'반박'};
  function blockingFindings(gate){return (state.data?.findings||[]).filter(f=>f.state==='open'&&f.severity==='high'&&(gate==='handoff'||f.lens!=='mockup'));}
  function renderReview() {
    const panel=$('review-panel'),spec=state.data?.spec,show=!!spec&&!state.history&&(state.step==='spec'||state.step==='mock');panel.hidden=!show;if(!show)return;
    const box=$('review-lenses');
    if(!box.querySelector('input')){REVIEW_LENSES.forEach(([id,label])=>{const l=make('label',undefined,'check'),c=make('input');c.type='checkbox';c.value=id;c.id='lens-'+id;c.checked=id!=='mockup';l.append(c,document.createTextNode(label));box.append(l);});}
    const hasMock=!!state.data?.mock,mockup=$('lens-mockup');mockup.disabled=!hasMock;if(!hasMock)mockup.checked=false;
    $('run-review').disabled=!!live()||state.pending||state.specDirty;$('review-depth').disabled=$('run-review').disabled;reviewCost();
    const findings=state.data?.findings||[],last=(state.data?.reviews||[])[0];
    $('review-empty').hidden=findings.length>0||!!last;
    $('review-meta').textContent=last?`최근 검토: 명세 버전 ${last.spec_revision} · 검토 AI ${last.reviewers.map(r=>r.provider+(r.model?' ('+r.model+')':'')).join(', ')} · 호출 ${last.calls}회`+(last.failed?` (실패 ${last.failed})`:'')+` · 지적 ${findings.filter(f=>f.state==='open').length}건 열림`:'';
    const list=$('review-findings');list.replaceChildren();
    for(const f of findings){
      const li=make('li',undefined,'review-finding');li.dataset.severity=f.severity;li.dataset.state=f.state;
      const head=make('div',undefined,'finding-head'),sev=make('span',SEVERITY_LABEL[f.severity],'review-chip');sev.dataset.severity=f.severity;
      const agree=make('span',f.agreement>1?f.agreement+'개 계열 함께 지적':'1개 계열','review-chip');if(f.agreement>1)agree.dataset.agreement='many';agree.title=(f.reviewers||[]).map(r=>r.provider+(r.model?' '+r.model:'')).join(', ');
      head.append(sev,make('strong',f.title),make('span',LENS_LABEL[f.lens]||f.lens,'review-chip'),agree,make('span',FINDING_STATE[f.state],'review-chip'));
      li.append(head,make('p',(f.anchor_id?f.anchor_id+' · ':'')+f.detail));
      if(f.suggestion)li.append(make('p','제안: '+f.suggestion,'hint'));
      if(f.note)li.append(make('p','처리 메모: '+f.note,'hint'));
      const actions=make('div',undefined,'finding-actions'),note=make('input');note.placeholder='처리 메모 (수용·반박은 필수)';note.maxLength=4000;note.setAttribute('aria-label',f.title+' 처리 메모');
      const act=(label,next)=>{const b=button(label,()=>{if((next==='accepted'||next==='rebutted')&&!note.value.trim()){notice('수용·반박에는 이유를 적어주세요.',true);note.focus();return;}mutate('finding',{finding_id:f.id,state:next,note:note.value},{message:'검토 지적을 처리했습니다.'});});b.classList.add('ghost');return b;};
      if(f.state==='open')actions.append(note,act('명세에 반영함','resolved'),act('위험 수용','accepted'),act('반박','rebutted'));else actions.append(act('다시 열기','open'));
      li.append(actions);list.append(li);
    }
  }
  // Cost grows with lenses x model families; fewer families start with the best hit rate so far.
  function reviewCost(){const lenses=$('review-lenses').querySelectorAll('input:checked').length,depth=Number($('review-depth').value);$('review-cost').textContent=`AI 호출 최대 ${lenses*depth}회 (관점 ${lenses}개 × 모델 계열 ${depth}개).`+(depth<3?' 계열을 줄이면 지금까지 지적 적중률이 확인된 계열부터 씁니다.':'');}
  $('review-lenses').addEventListener('change',reviewCost);$('review-depth').addEventListener('change',reviewCost);
  $('run-review').addEventListener('click',()=>{const lenses=[...$('review-lenses').querySelectorAll('input:checked')].map(i=>i.value);if(!lenses.length){notice('검토 관점을 하나 이상 고르세요.',true);return;}mutate('review',{lenses,depth:Number($('review-depth').value)},{message:'독립 검토를 시작했습니다. 관점·모델마다 따로 호출하므로 몇 분 걸릴 수 있습니다.'});});
  function render() {
    syncButtons();
    renderSelection();
    renderReview();
    if(state.step==='spec')renderSpecs();
    if(state.step==='mock')renderMock();
    if(state.step==='handoff')renderHandoff();
  }
  function markSpec() {state.specDirty=true;syncButtons();const b=$('regenerate-spec-answers');if(b)b.disabled=true;}
  function field(label,value,onchange,multiline=false) {
    const box=make('label',label), input=make(multiline?'textarea':'input');input.value=value || '';input.addEventListener('input',()=>onchange(input.value));box.append(input);return box;
  }
  function renderSpecs() {
    const spec=state.data?.spec, draft=state.specDraft;
    const selector=$('spec-revisions');selector.replaceChildren();
    if(!spec){const o=make('option','현재 기획서 · 명세 생성 전');o.value='';selector.append(o);}
    (state.data?.spec_versions || []).forEach(v=>{const o=make('option',`버전 ${v.revision} · ${v.approved?'확정':'초안'}`);o.value=v.revision;selector.append(o);});selector.value=spec?.revision || '';selector.disabled=!state.data?.spec_versions.length;
    if(!draft)$('spec-summary').textContent='현재 기획서의 명세서를 생성해주세요. 이전 명세서는 버전 목록에서 읽을 수 있습니다.';
    $('spec-empty').hidden=!!draft;$('spec-content').hidden=!draft;if(!draft)return;
    $('spec-summary').textContent=`버전 ${spec.revision} · 요구사항 ${draft.requirements.length}개 · 화면 ${draft.screens.length}개 · ${spec.approved?'확정됨':'검토 중'}${state.history?' · 과거 버전 (읽기 전용)':''}`;
    const questions=$('questions');questions.replaceChildren();
    if(draft.questions.length) {
      questions.append(make('h3','확정 전에 확인해주세요.'));
      draft.questions.forEach(q=>{const f=field(q.question,q.answer,v=>{q.answer=v;markSpec();},true);f.querySelector('textarea').disabled=state.history || !!live() || state.pending;questions.append(f);});
      const regenerate=button('저장한 답변으로 명세서 다시 생성',()=>generate('specs'));regenerate.id='regenerate-spec-answers';regenerate.disabled=state.preparationMode || state.specDirty || state.history || !!live() || state.pending;questions.append(regenerate);
      questions.append(make('p','답변을 저장해 확정 근거로 남깁니다. 답변에 따라 문서 내용이 달라진다면 1단계의 ‘명세서 생성’으로 답변을 반영해 다시 생성하고 검토해주세요.','hint'));
    }
    const requirements=$('requirements');requirements.replaceChildren();
    draft.requirements.forEach(r=>{
      const card=make('article',undefined,'requirement');card.append(make('strong',r.id+' · '+r.priority));
      card.append(field('요구사항 이름',r.title,v=>{r.title=v;markSpec();}),field('구체적인 동작',r.description,v=>{r.description=v;markSpec();},true));
      card.append(make('blockquote','기획서 근거: '+r.source_quote));
      card.append(field('수용 기준 (한 줄에 하나)',r.acceptance.join('\n'),v=>{r.acceptance=v.split('\n').filter(x=>x.trim());markSpec();},true));
      card.querySelectorAll('input,textarea').forEach(e=>e.disabled=state.history || !!live() || state.pending);requirements.append(card);
    });
    if(!Object.hasOwn(draft.documents||{},state.document))state.document=state.documents[0];
    renderDocList();
    renderDocument();
  }
  // Mermaid source with a copy button. The screen's CSP (style-src 'self') blocks the inline
  // styles Mermaid draws with, so the picture is left to GitHub or any Mermaid viewer.
  function diagram(pre, code) {
    const box=make('figure',undefined,'mermaid-block'), head=make('figcaption');
    head.append(make('span','Mermaid 다이어그램 · GitHub나 Mermaid 편집기에 붙여 넣으면 그림으로 보입니다.'),button('코드 복사',async()=>{
      try{await navigator.clipboard.writeText(code.textContent);notice('다이어그램 코드를 복사했습니다.');}
      catch{notice('복사 권한이 없습니다. 코드를 선택해 직접 복사하세요.',true);}
    },'secondary sm'));
    box.append(head,pre);return box;
  }
  function markdown(container, text) {
    container.replaceChildren();
    const lines=text.split('\n'), cells=line=>line.trim().replace(/^\||\|$/g,'').split('|').map(v=>v.trim());
    let code=null, list=null;
    for(let i=0;i<lines.length;i++) {
      const line=lines[i];
      if(line.trim().startsWith('```')) {if(code){code=null;}else{const pre=make('pre');code=make('code');pre.append(code);container.append(line.trim().slice(3).trim().toLowerCase()==='mermaid'?diagram(pre,code):pre);}list=null;continue;}
      if(code){code.append(document.createTextNode(line+'\n'));continue;}
      if(line.includes('|') && i+1<lines.length && /^\s*\|?[\s:|\-]+\|?\s*$/.test(lines[i+1]) && lines[i+1].includes('---')) {
        const table=make('table'), head=make('thead'), row=make('tr');cells(line).forEach(c=>row.append(make('th',c)));head.append(row);table.append(head);i++;
        const body=make('tbody');while(i+1<lines.length && lines[i+1].includes('|')) {i++;const tr=make('tr');cells(lines[i]).forEach(c=>tr.append(make('td',c)));body.append(tr);}table.append(body);
        const scroll=make('div',undefined,'markdown-table');scroll.append(table);container.append(scroll);list=null;continue;
      }
      const item=line.match(/^\s*[-*]\s+(.+)$/);
      if(item){if(!list){list=make('ul');container.append(list);}list.append(make('li',item[1]));continue;}
      list=null;
      const heading=line.match(/^(#{1,4})\s+(.+)$/);
      if(heading)container.append(make('h'+Math.min(heading[1].length+1,6),heading[2]));
      else if(line.trim())container.append(make('p',line));
    }
  }
  // Specification documents in reading order: the required ones first, then the optional groups; unknown names fall into 기타.
  const DOC_GROUPS=[['요구사항',['개발기획서','사용자요구사항정의서','유스케이스명세서','비기능요구사항정의서','정책정의서','요구사항추적표']],['화면·인터페이스',['사용자인터페이스설계서','인터페이스설계서']],['데이터·권한',['엔티티관계모형기술서','데이터베이스설계서','권한정의서']],['설계·시험',['아키텍처설계서','시험시나리오']],['선택 · 상세 설계',['컴포넌트설계서','클래스설계서','시퀀스다이어그램','프로세스정의서','프로그램목록','코드공통코드정의서']],['선택 · 관리',['용어사전','갭분석및보완사항','산출물목록']]];
  // The optional groups to write (domain/studio.py OPTIONAL_GROUPS): all checked unless the current spec left a whole group out.
  function renderOptionalGroups() {
    const list=$('optional-group-list'), groups=state.documentGroups?.optional||[];if(!list||list.childElementCount||!groups.length)return;
    for(const group of groups){
      const label=make('label',undefined,'check'), input=make('input'), names=make('p',group.documents.join(', '),'hint');
      input.type='checkbox';input.id='optional-group-'+group.key;input.checked=true;names.id=input.id+'-documents';input.setAttribute('aria-describedby',names.id);
      label.append(input,document.createTextNode(' '+group.label+' '+group.documents.length+'종'));list.append(label,names);
    }
    if(state.data)syncOptionalGroups(state.data,true);
  }
  function syncOptionalGroups(data,force=false) {
    if(data.readonly)return;
    const key=data.project.id+':'+(data.spec?.revision||0);if(key===state.optionalKey&&!force)return;
    const groups=state.documentGroups?.optional||[];if(!groups.length)return;
    state.optionalKey=key;const skipped=data.spec?.payload.skipped_documents||[];
    for(const group of groups){const box=$('optional-group-'+group.key);if(box)box.checked=!group.documents.every(name=>skipped.includes(name));}
  }
  function chosenOptionalGroups() {
    const groups=state.documentGroups?.optional||[];if(!groups.length||groups.some(group=>!$('optional-group-'+group.key)))return null;
    return groups.filter(group=>$('optional-group-'+group.key).checked).map(group=>group.key);
  }
  function renderDocList() {
    const draft=state.specDraft, nav=$('documents');if(!draft)return;nav.replaceChildren();
    const needle=($('document-filter')?.value||'').trim();
    const known=new Set(DOC_GROUPS.flatMap(g=>g[1]));
    const groups=[...DOC_GROUPS,['기타',state.documents.filter(name=>!known.has(name))]];
    let shown=0;
    for(const [label,names] of groups){
      const list=names.filter(name=>state.documents.includes(name)&&(!needle||name.includes(needle)));if(!list.length)continue;
      nav.append(make('p',label,'doc-group'));
      for(const name of list){const b=button(name,()=>{state.document=name;renderDocument();nav.querySelectorAll('button').forEach(e=>e.classList.toggle('active',e===b));});b.classList.toggle('active',name===state.document);b.dataset.available=String(typeof draft.documents[name]==='string');if((draft.failed_documents||[]).includes(name)){b.dataset.failed='true';b.title='생성 실패 · 다시 생성 필요';}else if((draft.skipped_documents||[]).includes(name)){b.dataset.skipped='true';b.title='선택 문서 · 작성하지 않음';}if(name===state.document)b.setAttribute('aria-current','true');nav.append(b);shown++;}
    }
    if(!shown)nav.append(make('p','‘'+needle+'’와 일치하는 문서가 없습니다.','hint'));
  }
  function renderDocument() {
    if(state.step==='spec')syncUrl('replace');
    if(!state.specDraft)return;
    $('document-title').textContent=state.document;$('document-body').value=state.specDraft.documents[state.document]||'';
    $('document-body').disabled=state.history || !!live() || state.pending;$('document-body').hidden=state.preview;$('document-preview').hidden=!state.preview;
    $('document-toggle').textContent=state.preview?'편집 내용으로 돌아가기':'미리보기';
    markdown($('document-preview'),state.specDraft.documents[state.document]||'이 버전에는 선택한 문서 본문이 없습니다.');
    const failed=(state.specDraft.failed_documents||[]).includes(state.document);$('document-failed').hidden=!failed;$('document-failed').textContent=failed?'이 문서는 AI 생성에 실패했습니다. 아래에서 다시 생성해주세요.':'';
    const skipped=!failed&&(state.specDraft.skipped_documents||[]).includes(state.document);$('document-skipped').hidden=!skipped;$('document-skipped').textContent=skipped?'선택 문서라 이번 생성에서 작성하지 않았습니다. 필요하면 아래에서 이 문서만 생성해주세요. 개발 인계 문서에는 들어가지 않습니다.':'';
    const blocked=state.preparationMode||state.history||!!live()||state.pending||state.specDirty||state.document==='개발기획서'||!state.data?.spec;
    $('regenerate-document').disabled=blocked;$('document-note').disabled=blocked;$('regenerate-document').title=state.document==='개발기획서'?'개발기획서는 입력한 기획서 원문입니다.':state.specDirty?'수정 내용을 저장한 뒤 다시 생성할 수 있습니다.':'';
  }
  // T-28 3/4: approved designs linked to the current screens (workspace project profile). The
  // request names the spec revision; a late answer for another project, spec revision or request
  // is dropped; a failure is retried on the next update; past versions show none.
  let designSeq=0;
  function syncDesigns(force=false) {
    const key=state.history||!state.data?.spec?'':state.data.project.id+':'+state.data.spec.revision;
    if(key===state.designsKey&&!force)return;
    state.designsKey=key;if(key!==state.designsShownKey)state.designs=null;
    if(!key)return;
    const mine=++designSeq,revision=state.data.spec.revision;
    api('designs?id='+encodeURIComponent(state.data.project.id)+'&spec_revision='+revision).then(data=>{
      if(mine!==designSeq||key!==state.designsKey||state.history)return;
      if(data.spec_revision!==revision){state.designsKey='';return;}  // ask again on the next update
      state.designs=data;state.designsShownKey=key;if(state.data?.mock)renderMock();
    }).catch(()=>{if(mine===designSeq)state.designsKey='';});
  }
  // Coming back from the references page (approve or release) asks again.
  window.addEventListener('focus',()=>{if(state.data)syncDesigns(true);});
  const designsFor=screen=>(state.history?[]:state.designs?.designs||[]).filter(d=>d.screens.includes(screen));
  function renderScreenDesign() {
    const box=$('screen-design');box.querySelectorAll('img').forEach(UI.releaseImage);box.replaceChildren();const items=designsFor(state.screen);
    const live=!state.history&&state.designs;
    const conflict=live&&(state.designs.conflicts||[]).includes(state.screen);
    const ambiguous=live&&(state.designs.ambiguous||[]).some(a=>a.screens.includes(state.screen));
    const broken=live?(state.designs.broken||[]).length:0;
    box.hidden=!items.length&&!ambiguous&&!broken;if(box.hidden)return;
    box.append(make('h3','확정 디자인'));
    const basis=state.designs.basis||{};
    box.append(make('p','기준: '+basis.project_id+' 프로젝트 설정 (프로필 '+basis.profile_version+')','hint'));
    if(conflict)box.append(make('p','이 화면에 확정 디자인이 둘 이상 연결되어 있습니다. 화면 참고 자료에서 하나만 남겨주세요. 인계가 막힙니다.','warning'));
    if(ambiguous)box.append(make('p','이름이 같은 화면이 여럿이라 이름으로 연결한 확정 디자인을 연결하지 않았습니다. 화면 참고 자료에서 이 화면을 직접 골라 다시 확정해주세요.','warning'));
    if(broken)box.append(make('p',`확인할 수 없는 확정 디자인이 ${broken}개 있습니다(기록이나 이미지가 바뀜). 화면 참고 자료에서 다시 확정해주세요. 인계가 막힙니다.`,'warning'));
    for(const item of items){
      const shot=item.assets.find(a=>a.media_type.startsWith('image/'));
      if(shot){const img=document.createElement('img');img.alt='확정 디자인 화면 이미지';UI.blobImage(img,'/api/studio/design-asset?id='+encodeURIComponent(state.data.project.id)+'&name='+encodeURIComponent(shot.name));box.append(img);}
      else box.append(make('p','화면 이미지 없이 구조만 확정되었습니다.','hint'));
      box.append(make('p',item.provider+' · 내용 '+item.content_digest.slice(0,12)));
      if(item.revision_changed)box.append(make('p','이전 명세 버전에서 연결한 디자인입니다. 화면이 같은지 확인해주세요.','warning'));
      if(item.note)box.append(make('p','메모: '+item.note,'hint'));
    }
    const link=make('a','화면 참고 자료에서 보기','text-link');link.href='/references';box.append(link);
  }
  function collect(items,result={}) {items.forEach(e=>{result[e.id]=e;collect(e.children || [],result);});return result;}
  function renderMock() {
    if(state.step==='mock')syncUrl('replace');
    const mock=state.data?.mock;$('mock-empty').hidden=!!mock;$('mock-content').hidden=!mock;if(!mock)return;
    const screens=mock.payload.screens;
    if(!screens.some(s=>s.id===state.screen)){state.screen=screens[0].id;state.element='';}
    $('mock-badge').textContent=state.history?'과거 버전 · 읽기 전용':`명세 ${mock.spec_revision} · 목업 ${mock.revision}`;
    const revisions=$('revisions');revisions.replaceChildren();state.data.mock_versions.forEach(v=>{const option=make('option',`목업 ${v.revision} · 명세 ${v.spec_revision}`);option.value=v.revision;revisions.append(option);});revisions.value=mock.revision;
    const nav=$('screens');nav.replaceChildren();screens.forEach(s=>{const b=button((approved(s.id)?'✓ ':'')+s.title,()=>{state.screen=s.id;state.element='';renderMock();syncButtons();});b.classList.toggle('active',s.id===state.screen);if(designsFor(s.id).length){b.append(make('span','디자인','design-badge'));b.setAttribute('aria-label',(approved(s.id)?'확정됨, ':'')+s.title+', 확정 디자인 있음');}nav.append(b);});
    drawCanvas();renderStyle();renderInspector();renderScreenComments();renderScreenDesign();
    $('screen-status').textContent=state.history?'이전 검토 결과':approved(state.screen)?'✓ 이 화면은 확정되었습니다.':'이 화면은 검토 중입니다.';
    $('screen-help').textContent=state.history?'최신 버전에서 의견과 확정을 진행해주세요.':approved(state.screen)?'변경이 필요하면 새 검토 버전을 만드세요.':'미해결 수정 요청을 처리한 뒤 개발할 화면을 확정해주세요. 참고 의견은 확정을 막지 않습니다.';
    const orphan=$('orphan-comments');orphan.replaceChildren();state.data.comments.filter(c=>c.orphaned && c.state==='open').forEach(c=>orphan.append(commentCard(c,true)));
    if(!orphan.children.length)orphan.append(make('p','삭제된 요소에 남은 열린 의견이 없습니다.','hint'));
    syncButtons();
  }
  function renderScreenComments(){
    const area=$('screen-comments-list');area.replaceChildren();area.tabIndex=-1;
    // The selection is a set of comment ids, kept while the same project, revision and screen stay.
    const key=[state.data.project.id,state.data.mock.revision,state.screen].join('|');
    if(state.selectionKey!==key){state.selected=new Set();state.batchMemo='';state.selectionKey=key;}
    const rows=state.data.comments.filter(c=>c.screen_id===state.screen||c.orphaned);
    const selectable=rows.filter(c=>c.state==='open' && commentEditable(c));
    for(const id of [...state.selected])if(!selectable.some(c=>c.id===id))state.selected.delete(id);
    if(!rows.length){area.append(make('p','이 화면에 남긴 의견이 없습니다.','hint'));return;}
    if(selectable.length)area.append(batchBar(selectable));
    const table=make('table'),head=make('tr');['선택','종류·상태','요소','의견'].forEach(t=>head.append(make('th',t)));const thead=make('thead');thead.append(head);table.append(thead);const body=make('tbody');
    for(const c of rows){
      const tr=make('tr'),pick=make('td');
      if(selectable.includes(c)){const box=make('input');box.type='checkbox';box.checked=state.selected.has(c.id);box.setAttribute('aria-label',`${KIND_LABEL[c.kind]||'수정 요청'} 선택: ${c.orphaned?'삭제된 요소 ':''}${c.element_id} · ${c.body.slice(0,40)}`);box.addEventListener('change',()=>{if(box.checked)state.selected.add(c.id);else state.selected.delete(c.id);renderScreenComments();area.querySelector(`[data-comment="${c.id}"]`)?.focus();});box.dataset.comment=c.id;pick.append(box);}
      tr.append(pick,make('td',(KIND_LABEL[c.kind]||'수정 요청')+' · '+(c.state==='open'?(c.kind==='note'?'열림':'미해결'):'처리 완료')),make('td',c.orphaned?'삭제된 요소 · '+c.element_id:c.element_id));
      const cell=make('td');cell.append(make('p',c.body));if(!c.orphaned)cell.append(button('요소·처리 근거 보기',()=>{state.element=c.element_id;drawCanvas();renderInspector();$('inspector').scrollIntoView({block:'nearest'});}));tr.append(cell);body.append(tr);
    }
    table.append(body);area.append(table);
  }
  function batchBar(selectable) {
    // D-05 A: several comments closed with one memo; the memo is required when a change request is among them.
    const bar=make('div',undefined,'comment-batch'),all=make('input'),label=make('label');all.type='checkbox';all.id='comment-select-all';
    const chosen=selectable.filter(c=>state.selected.has(c.id));all.checked=chosen.length===selectable.length;all.indeterminate=chosen.length>0&&chosen.length<selectable.length;
    all.addEventListener('change',()=>{state.selected=new Set(all.checked?selectable.map(c=>c.id):[]);renderScreenComments();$('comment-select-all')?.focus();});
    label.append(all,' 이 화면의 열린 의견 모두 선택');
    const count=make('span',`${chosen.length}개 선택됨`,'hint');count.id='comment-selected-count';count.setAttribute('aria-live','polite');
    const memo=make('input');memo.id='comment-batch-memo';memo.maxLength=8000;memo.placeholder='처리 메모 (수정 요청이 있으면 필수)';memo.setAttribute('aria-label','선택한 의견의 처리 메모');memo.setAttribute('aria-describedby','comment-batch-error');memo.value=state.batchMemo;memo.addEventListener('input',()=>{state.batchMemo=memo.value;});
    const error=make('p','','field-error');error.id='comment-batch-error';error.hidden=true;
    const go=button(`선택한 의견 ${chosen.length}개 처리 완료`,async()=>{
      if(state.pending)return;  // A second click while the first request is on its way does nothing.
      const picked=selectable.filter(c=>state.selected.has(c.id));
      if(picked.some(c=>c.kind!=='note') && !memo.value.trim()){error.textContent='수정 요청이 있으면 처리 메모를 입력해주세요.';error.hidden=false;memo.setAttribute('aria-invalid','true');memo.focus();return;}
      // Memo and selection are locked while the request is on its way, so what was sent is what stays.
      // The draft is emptied before the answer redraws the list, so the next one is never cleared later.
      const locked=[memo,go,...document.querySelectorAll('#screen-comments-list input[type=checkbox]')];locked.forEach(e=>{e.disabled=true;});
      const sentMemo=memo.value,sentSelection=state.selected;state.batchMemo='';state.selected=new Set();
      if(await mutate('comment-batch',{comment_ids:picked.map(c=>c.id),state:'resolved',resolution:sentMemo},{message:`의견 ${picked.length}개를 처리했습니다.`})){if(!document.activeElement||document.activeElement===document.body)$('screen-comments-list')?.focus();}
      // Restore only when the comments were not processed (a later project-list refresh can fail after success).
      else if(picked.every(c=>state.data.comments.find(x=>x.id===c.id)?.state==='open')){state.batchMemo=sentMemo;state.selected=sentSelection;locked.forEach(e=>{e.disabled=false;});}
    });go.id='comment-batch-resolve';go.disabled=!chosen.length;
    bar.append(label,count,memo,go,error);return bar;
  }
  // T-23 2/2: the mock's design direction. A preview only redraws the canvas; applying makes a new revision.
  const STYLE_NAMES={'clean-minimal-beige-light-mode':'베이지 미니멀(밝음)','light-mode-paper-technical':'종이 질감 기술형(밝음)','orange-clean-paper-saas':'따뜻한 종이 + 주황(밝음)','dark-glass-clean-layout':'다크 글래스(어두움)','tech-green-dark-mode-modern':'다크 + 초록(어두움)','dark-blue-contrasting-clean':'진한 파랑 고대비(어두움)'};
  const styleName=value=>value?STYLE_NAMES[value]||value:'기본';
  function renderStyle() {
    const mock=state.data?.mock,select=$('mock-style');if(!mock)return;
    const stored=mock.payload.style||'',shown=state.stylePreview===undefined?stored:state.stylePreview;
    select.replaceChildren(make('option','기본'));select.firstChild.value='';
    (window.StudioMock.styles||[]).forEach(v=>{const o=make('option',styleName(v));o.value=v;select.append(o);});
    select.value=shown;
    const previewing=state.stylePreview!==undefined && state.stylePreview!==stored;
    $('mock-style-bar').hidden=!previewing;
    $('mock-style-preview').textContent=previewing?`미리보기: ${styleName(state.stylePreview)} · 저장되지 않았습니다.`:'';
    syncStyle();
  }
  // Enabled state and the reason shown under the toolbar (a disabled select cannot show a tooltip to keyboard users).
  function syncStyle() {
    const mock=state.data?.mock;if(!mock)return;
    const stored=mock.payload.style||'',direction=state.designDirection||'';
    const why=state.history?'과거 버전은 목업 스타일을 바꿀 수 없습니다.':!current()?'목업 스타일은 최신 목업에서 바꿀 수 있습니다.':live()?'AI 생성이 끝난 뒤 목업 스타일을 바꿀 수 있습니다.':'';
    $('mock-style').disabled=!!why || state.pending;
    $('mock-style-apply').disabled=$('mock-style-bar').hidden || state.pending || !!live();
    const hint=why || (direction===stored?'':`프로젝트 설정의 디자인 방향: ${styleName(direction)}. 목업을 다시 생성하거나 이어 쓰면 이 방향으로 그려집니다.`);
    $('mock-style-hint').hidden=!hint;$('mock-style-hint').textContent=hint;
  }
  function cancelStylePreview() {if(state.stylePreview===undefined)return;state.stylePreview=undefined;drawCanvas();renderStyle();}
  function drawCanvas() {
    if(!state.data?.mock)return;
    const preview=state.stylePreview===undefined?{}:{styleOverride:state.stylePreview||null};
    window.StudioMock.render($('canvas'),state.data.mock.payload,state.screen,{...preview,mobile:$('viewport').value==='mobile',commenting:state.commenting,selected:state.element,comments:state.data.comments,
      onSelect:id=>{state.element=id;drawCanvas();renderInspector();const selected=$('canvas').querySelector('[data-element-id="'+id+'"]');selected?.focus({preventScroll:true});},
      onNavigate:id=>{state.screen=id;state.element='';renderMock();}});
  }
  function commentCard(comment, orphan=false) {
    const note=comment.kind==='note';
    const card=make('article',undefined,'comment-card '+(note?'note ':'')+(comment.state==='resolved'?'resolved':''));
    card.append(make('small',(orphan?comment.screen_id+' / '+comment.element_id+' · ':'')+(KIND_LABEL[comment.kind]||'수정 요청')+' · '+(comment.state==='open'?(note?'열림 · 확정을 막지 않음':'미해결'):'처리 완료')));
    card.append(make('p',comment.body));if(comment.resolution)card.append(make('small','처리 메모: '+comment.resolution));
    const editable=commentEditable(comment);
    if(comment.state==='open') {
      const input=make('input');input.placeholder=note?'메모 (선택)':'어떻게 처리했는지 작성해주세요.';input.maxLength=8000;input.setAttribute('aria-label',(note?'참고 끝내기':'코멘트 처리')+' 메모');input.disabled=!editable;
      const b=button(note?'참고 끝냄':'처리 완료',()=>mutate('comment-state',{comment_id:comment.id,state:'resolved',resolution:input.value}));b.disabled=!editable;
      const kind=button(note?'수정 요청으로 바꾸기':'참고로 바꾸기',()=>mutate('comment-kind',{comment_id:comment.id,kind:note?'change':'note'},{message:note?'수정 요청으로 바꿨습니다.':'참고로 바꿨습니다. 확정을 막지 않고 인계 문서에 참고로 들어갑니다.'}),'ghost sm');kind.disabled=!editable;
      card.append(input,b,kind);
    } else {const b=button('다시 검토',()=>mutate('comment-state',{comment_id:comment.id,state:'open'}));b.disabled=!editable;card.append(b);}
    return card;
  }
  function renderInspector() {
    const box=$('inspector');box.replaceChildren();
    const screen=state.data.mock.payload.screens.find(s=>s.id===state.screen), item=collect(screen.elements)[state.element];
    if(!item) {box.append(make('h3','어느 부분을 바꾸고 싶으신가요?'),make('p','‘요소에 의견 남기기’ 모드에서 화면의 제목, 입력창, 버튼 등을 선택해주세요.'));return;}
    box.append(make('h3',item.label),make('p',item.id+' · '+item.kind,'element-meta'));
    item.requirement_ids.forEach(id=>{const req=state.data.spec.payload.requirements.find(r=>r.id===id);box.append(make('p',id+' · '+req.title,'hint'));});
    for(const id of item.reference_ids||[]){const reference=state.data.mock.payload.design_references?.find(row=>row.id===id);if(reference)box.append(make("p",reference.provider+" 참고 출처 · "+reference.source_digest.slice(0,12)+" (원본과 동일하다는 확인은 아님)","hint"));}
    const body=make('textarea');body.placeholder='예: 저장 버튼을 하단에 고정해주세요.';body.maxLength=8000;body.setAttribute('aria-label',item.label+'에 남길 코멘트');body.disabled=!writable();
    const kinds=make('fieldset',undefined,'comment-kind');kinds.append(make('legend','의견 종류'));
    for(const [value,label,hint] of [['change','수정 요청','처리해야 화면을 확정할 수 있음'],['note','참고','확정을 막지 않고 인계 문서에 참고로 들어감']]){const option=make('label'),radio=make('input');radio.type='radio';radio.name='comment-kind';radio.id='comment-kind-'+value;radio.value=value;radio.checked=state.commentKind===value;radio.disabled=!writable();radio.addEventListener('change',()=>{state.commentKind=value;});option.append(radio,' '+label,make('small',' '+hint,'hint'));kinds.append(option);}
    box.append(kinds);
    const add=button('코멘트 남기기',()=>mutate('comment',{screen:state.screen,element:item.id,body:body.value,kind:state.commentKind}),'');add.id='element-comment-add';add.setAttribute('aria-keyshortcuts','Control+Enter Meta+Enter');body.dataset.submit=add.id;add.disabled=!writable();box.append(body,add);
    const edits=make('details');edits.append(make('summary','요소 문구 직접 수정'));
    const title=field('요소 이름',item.label,()=>{}), content=field('표시 내용',item.text || '',()=>{},true);
    const save=button('문구 수정해 새 버전 만들기',()=>{const payload=structuredClone(state.data.mock.payload);const change=collect(payload.screens.find(s=>s.id===state.screen).elements)[item.id];change.label=title.querySelector('input').value;change.text=content.querySelector('textarea').value;mutate('mock-save',{payload});});save.disabled=!current() || !!live() || state.pending;
    edits.append(title,content,save);box.append(edits);
    state.data.comments.filter(c=>c.screen_id===state.screen && c.element_id===item.id && !c.orphaned).forEach(c=>box.append(commentCard(c)));
  }
  function renderSelection() {
    const lastJob=(state.data?.events||[]).find(e=>e.kind==='job.queued');
    let selection=lastJob?.payload;if(typeof selection==='string'){try{selection=JSON.parse(selection);}catch{selection={};}}
    selection=selection?.selection;
    $('last-selection').textContent=selection?`최근 생성: ${selection.model||'도구 기본 모델'} · ${selection.effort||'도구 기본 강도'} · ${selection.reason}`:'';
  }
  function renderHandoff() {
    const box=$('handoff-status');box.replaceChildren();
    const spec=state.data?.spec, mock=state.data?.mock;
    // T-24 K15: the server's source conditions as they are (the final ZIP and the registration
    // use the same rule), then what the registration checks on top.
    const conditions=state.data?.handoff_readiness||[];
    conditions.forEach(c=>{const row=make('div',(c.ok?'✓ ':'○ ')+c.label+(c.ok?'':' · '+c.detail),'check-row'+(c.ok?' done':''));row.dataset.condition=c.key;box.append(row);});
    if(mock&&!state.history)mock.payload.screens.forEach(s=>box.append(make('div',(approved(s.id)?'✓ ':'○ ')+s.title+' 화면 확정','check-row'+(approved(s.id)?' done':''))));
    box.append(make('p','ZIP의 확정 디자인은 이 작업 공간의 프로젝트 설정을 기준으로 확인합니다. 개발 계획 등록 때는 대상 개발 프로젝트의 설정·작업 매핑과 확정 디자인을 한 번 더 확인합니다.','hint'));
    const ready=conditions.length&&conditions.every(c=>c.ok);
    const targets=state.handoffTargets?.project===state.data?.project.id?state.handoffTargets.list:[];
    const steps=$('handoff-steps');steps.replaceChildren();
    for(const [title,where,status] of [
      ['Studio 확정','이 Studio 프로젝트(기획 작업 공간)',ready?'준비됨':'위 조건을 충족해야 합니다'],
      ['인계 초안 등록','대상 개발 프로젝트 작업 공간의 인계 기록',targets.length?'등록됨: '+targets.map(t=>t.project_id).join(', '):'오른쪽 ‘개발 계획 준비’ → 미리보기 → 초안 설계·계획 등록'],
      ['개발 설계 승인','대상 개발 프로젝트의 설계 문서','대상 프로젝트 홈의 다음 할 일에서 승인'],
      ['계획 승인','대상 개발 프로젝트의 실행 계획·작업','설계 승인 뒤 같은 곳에서 승인'],
      ['실행','대상 개발 프로젝트의 작업실','작업실에서 작업을 실행'],
    ]){const item=make('li',undefined,'handoff-step');item.append(make('strong',title),make('span',where,'handoff-step-where'),make('span',status,'handoff-step-status'));steps.append(item);}
    // Approvals happen in the development project: link to its home, no state claimed here.
    for(const t of targets){const li=make('li',undefined,'handoff-step handoff-target'),a=make('a',`대상 프로젝트 ${t.project_id} 홈에서 승인 진행 보기`);a.href='/home?'+new URLSearchParams({project_id:t.project_id});li.append(a);steps.append(li);}
    const notes=state.data?.comments.filter(c=>c.state==='open' && c.kind==='note').length || 0;if(notes)box.append(make('div',`참고 의견 ${notes}개 · 인계 문서에 참고 사항으로 들어갑니다`,'check-row info'));
    const history=$('history');history.replaceChildren();const names={'project.created':'프로젝트 생성','brief.updated':'기획서 변경','spec.edited':'명세서 수정','spec.approved':'명세서 확정','mock.revised':'목업 새 버전','comment.created':'요소 의견 추가','comment.processed':'의견 처리','screen.approved':'화면 확정','job.queued':'AI 생성 시작','job.completed':'AI 생성 완료','job.failed':'AI 생성 실패','job.cancelled':'AI 생성 중단','job.interrupted':'세션 중단','wording.edited':'문구 수정','mock.carried':'이전 목업 이어 쓰기','mock.styled':'목업 스타일 변경'};
    (state.data?.events || []).forEach(e=>{const row=make('div',new Date(e.created*1000).toLocaleString('ko-KR')+' · '+(names[e.kind] || e.kind),'history-row');let payload=e.payload;if(typeof payload==='string'){try{payload=JSON.parse(payload);}catch{payload={};}}const selected=payload?.selection;if(selected)row.append(make('p',`${state.providers?.[selected.provider]?.label||selected.provider} · ${selected.model||'도구 기본 모델'} · ${selected.effort||'도구 기본 강도'} · ${selected.reason}`));history.append(row);});
  }
  // The Journey and Studio boundaries deliberately retain separate CSRF tokens.
  let journeyToken='',journeyProfile=null,journeySelection=null,journeyPreview=null,journeyRequest='',journeyGeneration=0,journeyPreviewContext=null,studioLoadGeneration=0;
  const journeyStatus=(text,error=false)=>{$('journey-status').textContent=text;$('journey-status').classList.toggle('error-state',error);};
  function invalidateJourney(){journeyGeneration++;journeyPreview=null;journeyPreviewContext=null;$('handoff-register').disabled=true;}
  function journeyContext(){return {generation:journeyGeneration,project:$('handoff-project').value,source:JSON.stringify([state.data?.project.id,state.data?.project.version,state.data?.spec?.revision,state.data?.spec?.digest,state.data?.mock?.revision,state.data?.mock?.digest,state.history,$('projects').value,state.briefDirty,state.specDirty])};}
  function currentJourney(context){const now=journeyContext();return context.generation===now.generation&&context.project===now.project&&context.source===now.source;}
  function boundJourney(selection,context){return currentJourney(context)&&selection.project_id===context.project&&selection.source_studio_id===state.data?.project.id&&selection.expected_source_version===state.data?.project.version;}

  async function journeyApi(path,payload){
    const response=await fetch(path,payload?{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':journeyToken},body:JSON.stringify(payload)}:undefined);
    const data=await response.json();if(!response.ok)throw new Error(data.error||'개발 계획 요청을 처리하지 못했습니다.');return data;
  }
  function gatherJourney(){
    if(!journeySelection)return null;
    const tasks=[...$('handoff-mappings').querySelectorAll('.handoff-task')].map((box,index)=>{
      const previous=journeySelection.tasks[index];const mappings=[];
      box.querySelectorAll('[data-criterion]').forEach(select=>{if(!select.value)return;const [gate,target]=JSON.parse(select.value);mappings.push({requirement_id:select.dataset.requirement,criteria_ids:[select.dataset.criterion],gate,target});});
      return {...previous,id:box.querySelector('[data-field=id]').value,title:box.querySelector('[data-field=title]').value,module_id:box.querySelector('[data-field=module]').value,requirement_ids:[...box.querySelector('[data-field=requirements]').selectedOptions].map(o=>o.value),depends_on:[...box.querySelector('[data-field=depends]').selectedOptions].map(o=>o.value),verification_gates:[...box.querySelectorAll('[data-gate]:checked')].map(e=>e.value),verification_mapping:mappings,skip_reviews:[...box.querySelectorAll('[data-review]:not(:checked)')].map(e=>e.value)};
    });const ids=new Set(tasks.map(t=>t.id));tasks.forEach(t=>{t.depends_on=t.depends_on.filter(d=>ids.has(d)&&d!==t.id);});return {...journeySelection,tasks};
  }
  function journeyInput(selection){
    if(!selection)return '';
    // Only set-valued UI fields and equivalent per-criterion mappings are unordered.
    return JSON.stringify({...selection,tasks:selection.tasks.map(task=>({...task,
      requirement_ids:[...new Set(task.requirement_ids)].sort(),depends_on:[...new Set(task.depends_on||[])].sort(),verification_gates:[...new Set(task.verification_gates)].sort(),
      verification_mapping:(task.verification_mapping||[]).flatMap(m=>m.criteria_ids.map(id=>JSON.stringify([m.requirement_id,id,m.gate,m.target]))).sort()
    }))});
  }
  function renderJourney(prepared,context=journeyContext()){
    if(!boundJourney(prepared.selection,context))return;
    journeySelection=prepared.selection;journeyPreview=prepared;journeyPreviewContext=context;journeyRequest=crypto.randomUUID();
    const container=$('handoff-mappings');container.replaceChildren();
    $('handoff-profile').textContent=`프로파일 버전 ${journeySelection.profile_version} · 명세 ${prepared.spec_revision} · 목업 ${prepared.mock_revision} · 요구사항 ${prepared.requirement_count}개 · 화면 ${prepared.screen_count}개 · 설계·계획 각각 명시적 승인 필요`;
    journeySelection.tasks.forEach((task,index)=>{
      const box=make('fieldset',undefined,'handoff-task');box.append(make('legend',task.id));
      const input=(label,value,key)=>{const field=make('label',label),control=make('input');control.value=value;control.dataset.field=key;field.append(control);box.append(field);return control;};
      input('제안 작업 ID',task.id,'id');input('작업 이름',task.title,'title');
      const moduleLabel=make('label','등록 모듈'),module=make('select');module.dataset.field='module';journeyProfile.modules.forEach(m=>{const option=make('option',m.id+' · '+m.allowed_paths.join(', '));option.value=m.id;module.append(option);});module.value=task.module_id;moduleLabel.append(module);box.append(moduleLabel);
      const reqLabel=make('label','연결할 요구사항 (복수 선택)'),req=make('select');req.multiple=true;req.dataset.field='requirements';prepared.mappings.forEach(r=>{const option=make('option',r.requirement_id+' · '+r.title+(r.backend_only?' · 백엔드 요구사항':''));option.value=r.requirement_id;option.selected=task.requirement_ids.includes(r.requirement_id);req.append(option);});reqLabel.append(req);box.append(reqLabel);
      // Order between tasks, e.g. the API task before the screen task.
      const depLabel=make('label','먼저 끝나야 할 작업 (복수 선택, 없으면 함께 실행)'),dep=make('select');dep.multiple=true;dep.dataset.field='depends';journeySelection.tasks.forEach(other=>{if(other.id===task.id)return;const option=make('option',other.id+' · '+other.title);option.value=other.id;option.selected=(task.depends_on||[]).includes(other.id);dep.append(option);});dep.disabled=journeySelection.tasks.length<2;depLabel.append(dep);box.append(depLabel);dep.addEventListener('change',()=>invalidateJourney());
      const selectedModule=journeyProfile.modules.find(m=>m.id===task.module_id),gates=make('fieldset');gates.append(make('legend','등록된 검증 범위'));for(const gate of selectedModule.gates){const label=make('label'),check=make('input');check.type='checkbox';check.dataset.gate=gate.name;check.value=gate.name;check.checked=task.verification_gates.includes(gate.name);label.append(check,make('span',gate.name));gates.append(label);}box.append(gates);
      // Infra and DB reviews come from repository markers alone; drop them when the task does not need them.
      const optional=[['infra','인프라 검토 (Dockerfile 등 감지)'],['db','DB 검토 (PostgreSQL 등 감지)']].filter(([key])=>(task.workstreams||[]).includes(key)||(task.risk||[]).includes(key)||(task.skip_reviews||[]).includes(key));
      if(optional.length){const reviews=make('fieldset');reviews.append(make('legend','저장소 표식으로 추가된 검토 (기능과 무관하면 해제)'));for(const [key,text] of optional){const label=make('label'),check=make('input');check.type='checkbox';check.dataset.review=key;check.value=key;check.checked=!(task.skip_reviews||[]).includes(key);check.addEventListener('change',()=>invalidateJourney());label.append(check,make('span',text));reviews.append(label);}box.append(reviews);}
      const criteria=make('details');criteria.append(make('summary','수용 기준별 검증 대상 연결 (선택)'));for(const mapping of prepared.mappings.filter(r=>task.requirement_ids.includes(r.requirement_id))){for(const id of mapping.criteria_ids){const label=make('label',id),select=make('select');select.dataset.requirement=mapping.requirement_id;select.dataset.criterion=id;const unknown=make('option','미연결 · 수동/일반 검증은 근거로 확대하지 않음');unknown.value='';select.append(unknown);for(const gate of selectedModule.gates){for(const target of gate.targets){const option=make('option',gate.name+' · '+target);option.value=JSON.stringify([gate.name,target]);select.append(option);}}const existing=task.verification_mapping?.find(m=>m.requirement_id===mapping.requirement_id&&m.criteria_ids.includes(id));if(existing)select.value=JSON.stringify([existing.gate,existing.target]);label.append(select);criteria.append(label);}}box.append(criteria);
      module.addEventListener('change',()=>{const edited=gatherJourney();const selected=journeyProfile.modules.find(m=>m.id===module.value);edited.tasks[index].allowed_paths=selected.allowed_paths;edited.tasks[index].verification_gates=selected.gates.map(g=>g.name);edited.tasks[index].verification_mapping=[];renderJourney({...prepared,selection:edited});invalidateJourney();journeyStatus('모듈 변경을 반영해 새 미리보기를 확인해주세요.');});
      req.addEventListener('change',()=>{const edited=gatherJourney();edited.tasks[index].verification_mapping=[];renderJourney({...prepared,selection:edited});invalidateJourney();});
      // Tasks can be merged or split: each task runs the whole roster.
      const remove=make('button','이 작업 삭제','secondary');remove.type='button';remove.disabled=journeySelection.tasks.length<2;remove.addEventListener('click',()=>{const edited=gatherJourney();edited.tasks.splice(index,1);renderJourney({...prepared,selection:edited});invalidateJourney();journeyStatus('작업을 삭제했습니다. 남은 작업에 모든 요구사항이 연결됐는지 확인하고 새 미리보기를 받아주세요.');});box.append(remove);
      container.append(box);
    });
    const add=make('button','작업 추가','secondary');add.type='button';add.addEventListener('click',()=>{const edited=gatherJourney(),first=edited.tasks[0],used=new Set(edited.tasks.map(t=>t.id));let n=edited.tasks.length+1,id=first.id.replace(/-\d+$/,'')+'-'+String(n).padStart(2,'0');while(used.has(id))id=first.id.replace(/-\d+$/,'')+'-'+String(++n).padStart(2,'0');edited.tasks.push({...first,id,title:'새 작업',requirement_ids:[],verification_mapping:[]});renderJourney({...prepared,selection:edited});invalidateJourney();journeyStatus('작업을 추가했습니다. 연결할 요구사항을 고르고 새 미리보기를 받아주세요.');});container.append(add);
    if(prepared.designs?.length){
      // T-28 3/4: approved designs of the target project linked to these screens go along.
      const changed=prepared.designs.filter(d=>d.revision_changed).length;
      container.append(make('p',`확정 디자인 ${prepared.designs.length}개가 함께 전달됩니다(화면 ${[...new Set(prepared.designs.flatMap(d=>d.screens))].join(', ')}). 개발 역할은 이 디자인을 화면 명세로 따릅니다.`+(changed?` 그중 ${changed}개는 이전 명세 버전에서 연결한 것이니 화면이 같은지 확인해주세요.`:''),'hint'));
    }
    if(prepared.runs_per_task)container.append(make('p',`예상 AI 실행: 작업 ${journeySelection.tasks.length}개 × 작업당 최대 ${prepared.runs_per_task}회 = 최대 ${journeySelection.tasks.length*prepared.runs_per_task}회. 작업이 많을수록 구독 사용량이 늘어납니다.`,'hint'));
    $('handoff-json').textContent=JSON.stringify(journeySelection,null,2);$('handoff-register').disabled=false;
  }
  async function selectJourneyProject(){
    invalidateJourney();journeySelection=null;journeyProfile=null;$('handoff-mappings').replaceChildren();$('handoff-json').textContent='';$('journey-result').replaceChildren();
    const context=journeyContext(),project=context.project,source=state.data?.project.id,version=state.data?.project.version;
    if(!project){journeyStatus('프로젝트 설정에서 개발 프로젝트를 먼저 등록해주세요.');return;}
    try {
      const bootstrap=await journeyApi('/api/home/bootstrap?project_id='+encodeURIComponent(project));if(!currentJourney(context))return;
      journeyToken=bootstrap.token;journeyProfile=bootstrap.profile;
      const prepared=await journeyApi('/api/handoff/preview',{project_id:project,source_studio_id:source,expected_source_version:version,profile_version:journeyProfile?.version});if(!currentJourney(context))return;
      renderJourney(prepared,context);journeyStatus('확정 버전과 모든 요구사항·모듈·검증 범위를 확인한 뒤 초안으로 등록하세요.');
    }catch(error){if(currentJourney(context))journeyStatus(error.message,true);}
  }
  $('prepare-development').addEventListener('click',async()=>{
    invalidateJourney();const context=journeyContext();
    try {
      $('prepare-development').disabled=true;journeyStatus('등록된 프로젝트와 확정 자료를 불러오는 중…');const bootstrap=await journeyApi('/api/home/bootstrap');if(!currentJourney(context))return;
      journeyToken=bootstrap.token;$('journey-editor').hidden=false;$('handoff-project').replaceChildren();for(const p of bootstrap.projects){const option=make('option',p.name+' · '+p.id);option.value=p.id;$('handoff-project').append(option);}await selectJourneyProject();
    }catch(error){if(currentJourney(context))journeyStatus(error.message,true);}finally{syncButtons();}
  });
  $('handoff-project').addEventListener('change',selectJourneyProject);
  $('handoff-mappings').addEventListener('input',()=>{invalidateJourney();journeyStatus('입력 변경됨 · 새 미리보기를 확인해주세요.');});
  $('handoff-preview').addEventListener('click',async()=>{
    const selection=gatherJourney();if(!selection)return;invalidateJourney();const context=journeyContext();if(!boundJourney(selection,context))return;
    try {const prepared=await journeyApi('/api/handoff/preview',selection);if(!currentJourney(context))return;renderJourney(prepared,context);journeyStatus('미리보기가 갱신되었습니다. 확정 버전과 범위를 확인해주세요.');}
    catch(error){if(currentJourney(context))journeyStatus(error.message+' 입력은 유지됩니다.',true);}
  });
  $('handoff-register').addEventListener('click',async()=>{
    const context=journeyPreviewContext;
    if(!journeyPreview||!context||!boundJourney(journeyPreview.selection,context)||journeyInput(gatherJourney())!==journeyInput(journeyPreview.selection)){invalidateJourney();journeyStatus('현재 선택과 입력으로 새 미리보기를 확인해주세요.',true);return;}
    const payload=structuredClone({...journeyPreview.selection,preview_digest:journeyPreview.preview_digest,request_id:journeyRequest});
    $('handoff-register').disabled=true;
    try {
      const result=await journeyApi('/api/handoff/commit',payload);if(!currentJourney(context))return;
      invalidateJourney();journeyStatus('초안 설계·계획이 등록되었습니다. 설계 승인 후 계획을 직접 승인해주세요.');
      if(state.data&&!(state.handoffTargets?.project===state.data.project.id&&state.handoffTargets.list.some(t=>t.import_id===result.import_id)))state.handoffTargets={project:state.data.project.id,list:[{project_id:payload.project_id,import_id:result.import_id},...((state.handoffTargets?.project===state.data.project.id?state.handoffTargets.list:[]).filter(t=>t.project_id!==payload.project_id))]};if(state.step==='handoff')renderHandoff();const box=$('journey-result');box.replaceChildren();
      for(const [label,href] of [['1. 설계 명시적 승인','/agent?operation=design.approve&design_id='+encodeURIComponent(result.design_id)+'&version=1'],['2. 계획 명시적 승인','/agent?operation=plan.approve&plan_id='+encodeURIComponent(result.plan_id)],['요구사항 근거 확인','/traceability?project_id='+encodeURIComponent(payload.project_id)+'&import_id='+encodeURIComponent(result.import_id)]]){const p=make('p'),a=make('a',label);a.href=href;p.append(a);box.append(p);}box.append(make('p','승인 후 devroster task run TASK-ID, 완료 후 devroster task verify TASK-ID로 실행·검증합니다.'));
    }catch(error){if(currentJourney(context)){journeyStatus(error.message+' 입력은 유지됩니다. 변경 내용을 확인하고 미리보기를 갱신해주세요.',true);$('handoff-register').disabled=false;}}
  });
  async function mutate(action, payload={}, options={}) {
    if(state.pending)return false;state.pending=true;syncButtons();notice('');
    try {
      const gen=studioLoadGeneration,pid=state.data?.project.id;
      const data=await api(action,{...((action==='create')?{}:base()),...payload});
      if(gen!==studioLoadGeneration||state.data?.project.id!==pid){state.pending=false;syncButtons();notice('요청이 끝났지만 그 사이 다른 프로젝트로 이동해 화면에 반영하지 않았습니다.');return false;}
      state.pending=false;if(action==='create'){const was=urlReady;urlReady=false;try{apply(data,options);}finally{urlReady=was;}}else apply(data,options);notice(options.message || '저장했습니다.');if(options.result)options.result(data);
      await refreshProjects(state.data?.project.id||data.project.id);if(action==='create')syncUrl('push');return true;
    } catch(error) {state.pending=false;notice(error.message,true);syncButtons();return false;}
  }
  async function refreshProjects(selected) {
    const bootstrap=await api('bootstrap');state.preparationMode=!!bootstrap.preparation_mode;state.designDirection=bootstrap.design_direction||"";syncStyle();state.token=bootstrap.token;state.documents=bootstrap.documents;state.documentGroups=bootstrap.document_groups||null;renderOptionalGroups();state.template=bootstrap.template;
    if(!state.aiInitialized&&bootstrap.ai){state.providers=bootstrap.providers;$('provider').replaceChildren();Object.entries(state.providers).forEach(([p,info])=>{const note=bootstrap.ai_notes?.notes?.[p]??(bootstrap.ai.runners[p].enabled?'':'설정 필요'),option=make('option',info.label+(note?' · '+note:''));option.value=p;$('provider').append(option);});$('provider').value=bootstrap.ai.provider;state.ai=bootstrap.ai;state.aiShared=!!bootstrap.ai_notes?.shared;state.aiInitialized=true;syncRouting();}
    const select=$('projects');select.replaceChildren(make('option','새 프로젝트'));select.firstChild.value='';
    bootstrap.projects.forEach(p=>{const o=make('option',p.title);o.value=p.id;select.append(o);});select.value=state.data?.project.id || selected || '';syncButtons();
    return bootstrap.projects;
  }
  // Reopen the project the user last worked on; browser storage is a convenience only.
  const LAST_PROJECT='studio:last-project';
  function rememberProject(id){try{localStorage.setItem(LAST_PROJECT,id);}catch(e){}}
  function lastProject(projects){let id='';try{id=localStorage.getItem(LAST_PROJECT)||'';}catch(e){}if(projects.some(p=>p.id===id))return id;return [...projects].sort((a,b)=>(b.created||0)-(a.created||0))[0]?.id||'';}
  function poll() {
    clearTimeout(state.timer);const job=live();if(!job)return;
    state.timer=setTimeout(async()=>{
      const pid=state.data?.project.id,gen=studioLoadGeneration;
      try {const data=await api('project?id='+encodeURIComponent(pid));if(gen!==studioLoadGeneration||state.data?.project.id!==pid)return;const completed=data.jobs.find(j=>j.id===job.id);apply(data);
        if(completed && !['queued','running'].includes(completed.state)) {notice(completed.message,completed.state==='failed');if(completed.state==='done')setStep(job.kind==='specs'?'spec':'mock');}
      } catch(error) {if(gen!==studioLoadGeneration||state.data?.project.id!==pid)return;notice(error.message+' 잠시 후 다시 확인합니다.',true);poll();}
    },1800);
  }
  function unsaved() {return state.briefDirty || state.specDirty || wordingTyped();}
  function wordingTyped() {return wording.pairs.some(p=>(p.old||'').trim()||(p.new||'').trim());}
  async function confirmDiscard() {
    if(!unsaved())return true;
    const what=[state.briefDirty&&'기획서',state.specDirty&&'명세서',wordingTyped()&&'문구 수정 입력'].filter(Boolean).join('와 ');
    return !!(await ask('저장하지 않은 변경이 있습니다',what+' 수정 내용이 아직 저장되지 않았습니다. 이동하면 변경 내용이 사라집니다.','변경 버리고 이동','계속 편집'));
  }
  // Shared confirmation dialog; falls back to the browser dialog if the shared module is missing.
  // Dangerous by default; a check that only replaces unsaved input or saves a new version passes
  // {danger:false} so Ctrl+Enter confirms it (D-09, T-71).
  function ask(title, body, confirm, cancel='취소', opts={}) {return UI?UI.confirmAction(title,body,confirm,{cancel,...opts}):Promise.resolve(window.confirm(title+'\n'+body));}
  function reset() {dropWording();studioLoadGeneration++;invalidateJourney();$('journey-editor').hidden=true;$('journey-result').replaceChildren();journeySelection=null;clearTimeout(state.timer);state.data=null;state.specDraft=null;state.specDirty=false;state.briefDirty=false;state.history=false;state.screen='';state.element='';$('title').value='';$('brief').value='';$('projects').value='';notice('');setStep('brief');}
  // T-22 2/2: after a wording edit of a handed-off project, point at the development side.
  function showWordingFollowup(data) {
    const box=$('wording-followup'),targets=data.wording_followup||[];box.hidden=!targets.length;if(!targets.length)return;
    box.dataset.project=data.project.id;
    const links=$('wording-followup-links');links.replaceChildren();
    targets.forEach((target,index)=>{const a=make('a',targets.length>1?`요구사항 변경 열기 (${target.project_id})`:'요구사항 변경 열기');a.href=target.href;if(index)links.append(' · ');links.append(a);});
  }
  // Typed wording pairs belong to one project: leaving it clears them (the confirmation already asked).
  function dropWording(){wording.pairs=[{old:'',new:''}];wording.preview=null;if(wording.open)closeWording();}
  async function load(id, revision, specRevision) {
    if(state.handoffTargets?.project!==id)state.handoffTargets=null;
    if(state.data?.project.id!==id)dropWording();
    if($('wording-followup').dataset.project!==id)$('wording-followup').hidden=true;
    const generation=++studioLoadGeneration;invalidateJourney();$('journey-editor').hidden=true;$('journey-result').replaceChildren();journeySelection=null;
    try {state.specDirty=false;state.briefDirty=false;const data=await api('project?id='+encodeURIComponent(id)+(revision?'&revision='+revision:'')+(specRevision?'&spec_revision='+specRevision:''));if(generation!==studioLoadGeneration)return;apply(data,{brief:true});rememberProject(id);}
    catch(e){if(generation===studioLoadGeneration)notice(e.message,true);}
  }
  async function download(final) {
    try {const response=await fetch('/api/studio/'+(final?'handoff':'specs')+'.zip?id='+encodeURIComponent(state.data.project.id));if(!response.ok){const v=await response.json();throw new Error(v.error);}saveFile(await response.blob(),final?'development-handoff.zip':'specifications.zip');}
    catch(e){notice(e.message,true);}
  }
  function saveFile(blob,name){const url=URL.createObjectURL(blob), a=make('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  $('steps').addEventListener('click',e=>{const b=e.target.closest('button[data-step]');if(b)setStep(b.dataset.step,'push');});
  $('new-project').addEventListener('click',async()=>{if(await confirmDiscard()){await navigate(async()=>reset());$('title').focus();}});
  $('projects').addEventListener('change',async()=>{const id=$('projects').value;if(!(await confirmDiscard())){$('projects').value=state.data?.project.id || '';return;}await navigate(async()=>{if(id)await load(id);else reset();});});
  ['title','brief'].forEach(id=>$(id).addEventListener('input',()=>{state.briefDirty=true;syncButtons();}));
  $('template').addEventListener('click',()=>saveFile(new Blob([state.template],{type:'text/markdown;charset=utf-8'}),'프로젝트_기획서_템플릿.md'));
  $('use-template').addEventListener('click',async()=>{if($('brief').value.trim() && !(await ask('작성 중인 내용을 템플릿으로 바꿀까요?','현재 기획서 내용이 템플릿으로 대체됩니다. 저장하기 전까지는 마지막 저장본이 그대로 남아 있습니다.','템플릿으로 바꾸기',undefined,{danger:false})))return;$('brief').value=state.template;state.briefDirty=true;syncButtons();});
  $('upload').addEventListener('change',async()=>{
    const file=$('upload').files[0];if(!file)return;
    try {if(!/\.(md|markdown|txt)$/i.test(file.name) || file.size>500000)throw new Error('500KB 이하의 Markdown·텍스트 파일을 선택해주세요.');
      const value=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());if(value.length>120000)throw new Error('기획서 내용을 120,000자 이하로 줄여주세요.');
      if($('brief').value.trim() && !(await ask('작성 중인 내용을 파일 내용으로 바꿀까요?','‘'+file.name+'’의 내용이 현재 기획서를 대체합니다.','파일 내용으로 바꾸기',undefined,{danger:false})))return;
      $('brief').value=value;if(!$('title').value)$('title').value=file.name.replace(/\.[^.]+$/,'');state.briefDirty=true;syncButtons();notice('파일을 가져왔습니다. 기획서를 저장한 뒤 명세서를 생성해주세요.');
    }catch(e){notice(e.message,true);}finally{$('upload').value='';}
  });
  $('save-brief').addEventListener('click',()=>mutate(state.data?'brief':'create',{title:$('title').value,brief:$('brief').value},{brief:true,message:'기획서를 저장했습니다. ‘명세서 생성’으로 다음 단계를 시작하세요.'}));
  function syncRouting() {
    const provider=$('provider').value,selected=state.ai?.runners[provider];
    const levels=provider==='gemini_cli'||selected?.reasoning==='none'?[]:provider==='gemini_api'||provider==='xai_api'?['low','medium','high']:provider==='exaone_api'?['low','high','max']:provider==='anthropic_api'?['low','medium','high','max']:['low','medium','high','xhigh','max'];
    $('effort').replaceChildren();['',...levels].forEach(level=>{const option=make('option',level||'도구 기본값');option.value=level;$('effort').append(option);});
    $('model').value=selected?.model||'';$('effort').value=selected?.effort||'';
    const automatic=$('auto-routing').checked;
    $('model').disabled=automatic;$('effort').disabled=automatic;
    const info=state.providers?.[$('provider').value];$('provider-help').textContent=info?.kind==='api'?'등록한 API 또는 로컬 서버로 기획서를 전달합니다. 모델·인증 키는 '+(state.aiShared?'AI 도구 메뉴':'AI·환경 설정')+'에서 준비해주세요.':'로컬에 설치하고 로그인한 CLI를 사용합니다. 생성 시 선택한 AI 서비스로 기획서를 전달합니다.';
    $('routing-hint').textContent=automatic?(selected?.routing?.mode==='auto'?'균형형 자동 선택: 명세·위험 검토 high, 일반 작업 medium, 단순 작업 low. 등록한 지원 강도와 상한 안에서 선택합니다.':'프로젝트에 저장한 고정 모델·추론 강도를 사용합니다.'):'이번 생성에만 모델·추론 강도를 직접 지정합니다.';
  }
  const generate=(kind,extra={})=>{if(state.preparationMode){notice(preparationReason,true);return Promise.resolve(false);}const optional=kind==='specs'?chosenOptionalGroups():null;return mutate('generate',{kind,...extra,...(optional?{optional_groups:optional}:{}),provider:$('provider').value,...($('auto-routing').checked?{}:{model:$('model').value,effort:$('effort').value})},{message:kind==='spec_documents'?'선택한 문서를 다시 생성합니다. 완료되면 새 버전으로 열립니다.':'AI 생성을 시작했습니다. 완료되면 검토 화면으로 이동합니다.'});};
  $('regenerate-document').addEventListener('click',async()=>{const name=state.document;if(!name||$('regenerate-document').disabled)return;if(!await ask('이 문서 다시 생성',name+' 문서만 AI로 다시 씁니다. 다른 문서와 요구사항은 그대로이고, 결과는 새 명세 버전으로 저장됩니다.','다시 생성',undefined,{danger:false}))return;if(await generate('spec_documents',{documents:[name],note:$('document-note').value.trim()}))$('document-note').value='';});
  $('provider').addEventListener('change',syncRouting);
  $('auto-routing').addEventListener('change',syncRouting);
  $('generate-spec').addEventListener('click',()=>{if(state.specDirty){notice('명세서 수정 내용을 먼저 저장해주세요.',true);return;}generate('specs');});
  $('save-spec').addEventListener('click',()=>mutate('spec-save',{payload:state.specDraft},{message:'새 명세서 버전으로 저장했습니다. 내용을 확인한 뒤 확정해주세요.'}));
  $('approve-spec').addEventListener('click',()=>mutate('spec-approve',{}, {message:'명세서를 확정했습니다. 이제 목업을 생성할 수 있습니다.'}));
  $('generate-mock').addEventListener('click',()=>generate('mock'));
  $('regenerate-mock').addEventListener('click',()=>generate('mock'));
  $('carry-mock').addEventListener('click',()=>mutate('mock-carry',{}, {message:'이전 목업을 현재 명세서에 이어 붙였습니다. 화면을 확인하고 확정해주세요.'}));
  $('mock-style').addEventListener('change',()=>{const value=$('mock-style').value;state.stylePreview=value===(state.data?.mock?.payload.style||'')?undefined:value;drawCanvas();renderStyle();});
  $('mock-style-cancel').addEventListener('click',()=>{cancelStylePreview();$('mock-style').focus();});
  $('mock-style-bar').addEventListener('keydown',e=>{if(e.key==='Escape'&&!e.isComposing){e.preventDefault();cancelStylePreview();$('mock-style').focus();}});
  $('mock-style').addEventListener('keydown',e=>{if(e.key==='Escape'&&state.stylePreview!==undefined){e.preventDefault();cancelStylePreview();}});
  $('mock-style-apply').addEventListener('click',async()=>{
    const style=state.stylePreview;if(style===undefined || !state.data?.mock)return;
    const confirmed=state.data.mock.payload.screens.filter(s=>approved(s.id)).length;
    const again=confirmed?` 확정된 화면 ${confirmed}개 중 미해결 수정 요청이 없는 화면은 다시 확정됩니다.`:'';
    const yes=await (UI?UI.confirmAction('목업 스타일을 바꿀까요?',`${styleName(style)}(으)로 새 목업 버전을 만듭니다. 의견은 모두 옮깁니다.${again} 인계한 프로젝트는 바꿀 수 없습니다.`,'새 버전 만들기',{danger:false}):Promise.resolve(window.confirm('목업 스타일을 바꿀까요?')));
    if(!yes)return;
    const done=await mutate('mock-style',{revision:state.data.mock.revision,style},{message:`목업 스타일을 ${styleName(style)}(으)로 바꾼 새 버전을 만들었습니다.`});
    if(done){state.stylePreview=undefined;renderStyle();$('mock-style').focus();}
  });
  $('new-review').addEventListener('click',()=>mutate('mock-save',{}, {message:'새 검토 버전을 만들었습니다. 열린 의견을 이어서 검토해주세요.'}));
  $('document-body').addEventListener('input',()=>{state.specDraft.documents[state.document]=$('document-body').value;markSpec();});
  $('document-filter')?.addEventListener('input',renderDocList);
  $('document-toggle').addEventListener('click',()=>{state.preview=!state.preview;renderDocument();});
  $('download-spec').addEventListener('click',()=>download(false));$('download-handoff').addEventListener('click',()=>download(true));
  $('comment-mode').addEventListener('click',()=>{state.commenting=true;$('comment-mode').setAttribute('aria-pressed','true');$('preview-mode').setAttribute('aria-pressed','false');drawCanvas();});
  $('preview-mode').addEventListener('click',()=>{state.commenting=false;$('comment-mode').setAttribute('aria-pressed','false');$('preview-mode').setAttribute('aria-pressed','true');drawCanvas();});
  $('viewport').addEventListener('change',drawCanvas);
  $('spec-revisions').addEventListener('change',async()=>{if(await confirmDiscard())load(state.data.project.id,null,$('spec-revisions').value);else $('spec-revisions').value=state.data.spec.revision;});
  $('revisions').addEventListener('change',async()=>{if(await confirmDiscard())load(state.data.project.id,$('revisions').value);else $('revisions').value=state.data.mock.revision;});
  $('approve-screen').addEventListener('click',()=>mutate('screen-approve',{screen:state.screen,note:$('approval-note').value},{message:'이 화면을 확정했습니다. 모든 화면이 확정되면 개발 인계를 받을 수 있습니다.'}));
  // Wording edit ------------------------------------------------------------------------
  function wordingAvailable() {
    const spec=state.data?.spec;
    return !!spec?.approved && !state.history && !state.specDirty && !live() && !state.pending && spec.revision===state.data.project.spec_revision && (!state.data.mock || current());
  }
  function wordingContext() {return JSON.stringify([state.data?.project.id,state.data?.project.version,state.data?.spec?.revision,state.data?.mock?.revision,state.history,state.specDirty,wording.pairs]);}
  function wordingError(message) {const box=$('wording-error');box.textContent=message||'';box.hidden=!message;}
  function invalidateWording() {
    wording.generation++;wording.pending=false;wording.preview=null;wording.previewContext='';
    $('wording-confirm').checked=false;$('wording-result').replaceChildren();
  }
  function syncWording() {
    const available=wordingAvailable();
    const reason=!state.data?.spec?.approved?'명세서를 확정한 뒤 문구를 고칠 수 있습니다.':state.history?'최신 버전에서 고칠 수 있습니다.':state.specDirty?'명세서 수정 내용을 먼저 저장해주세요.':'';
    ['wording-open-spec','wording-open-mock'].forEach(id=>{$(id).disabled=!available;$(id).title=available?'':reason;});
    if(wording.preview && wording.previewContext!==wordingContext())invalidateWording();
    const shown=wording.open && ['spec','mock'].includes(state.step);
    $('wording-panel').hidden=!shown;
    if(shown && !available && !state.pending && !live()){wording.open=false;$('wording-panel').hidden=true;}
    const busy=wording.pending || state.pending || !available;
    $('wording-preview').disabled=busy;$('wording-add').disabled=busy || wording.pairs.length>=20;
    $('wording-pairs').querySelectorAll('input,button').forEach(e=>{e.disabled=wording.pending || state.pending;});
    $('wording-confirm').disabled=busy || !wording.preview;
    $('wording-apply').disabled=busy || !wording.preview || !$('wording-confirm').checked;
  }
  function renderWordingPairs() {
    const box=$('wording-pairs');box.replaceChildren();
    wording.pairs.forEach((pair,index)=>{
      const row=make('div',undefined,'wording-pair');
      [['old','찾을 문구'],['new','바꿀 문구']].forEach(([key,label])=>{
        const field=make('div',undefined,'field'),name=make('label',label+' '+(index+1)),input=make('input');
        input.id=`wording-${key}-${index}`;name.htmlFor=input.id;input.maxLength=200;input.value=pair[key];input.autocomplete='off';
        input.addEventListener('input',()=>{pair[key]=input.value;invalidateWording();wordingError('');syncWording();});
        input.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();previewWording();}});
        field.append(name,input);row.append(field);
      });
      const remove=make('button','삭제','ghost sm');remove.type='button';remove.setAttribute('aria-label',`문구 ${index+1} 삭제`);remove.hidden=wording.pairs.length<2;
      remove.addEventListener('click',()=>{wording.pairs.splice(index,1);invalidateWording();renderWordingPairs();syncWording();$('wording-old-'+Math.min(index,wording.pairs.length-1)).focus();});
      row.append(remove);box.append(row);
    });
  }
  const WHERE={requirement:'요구사항',screen:'화면',mock_screen:'목업 화면',element:'화면 요소',question:'확인 질문',document:'문서'};
  const FIELD={title:'이름',description:'설명',acceptance:'수용 기준',purpose:'목적',label:'요소 이름',text:'표시 글',placeholder:'입력 안내',options:'선택지',columns:'표 열',rows:'샘플 값',source_quote:'기획서 근거',question:'질문',answer:'답변'};
  function place(item) {return [WHERE[item.where]||item.where,item.screen,item.id,FIELD[item.field]||item.field].filter(Boolean).join(' · ');}
  function beforeAfter(before,after) {
    const box=make('div',undefined,'wording-diff');box.append(make('span',before,'wording-before'),make('span','→','wording-arrow'),make('span',after,'wording-after'));return box;
  }
  function section(title,items,render) {
    if(!items.length)return null;
    const box=make('section',undefined,'wording-section'),list=make('ul');box.append(make('h3',title));
    items.forEach(item=>{const li=make('li');render(li,item);list.append(li);});box.append(list);return box;
  }
  function renderWordingResult() {
    const p=wording.preview,box=$('wording-result');box.replaceChildren();if(!p)return;
    if(p.handed_off)box.append(make('p','이미 개발로 인계한 프로젝트입니다. 적용한 뒤 요구사항 변경 화면에서 ‘Studio 문구 수정 불러오기’로 개발 쪽에 반영합니다.','wording-handed'));
    box.append(make('p',`바뀌는 곳 ${p.replaced}곳 · 명세서 ${p.spec_changed?'새 버전':'그대로'} · 목업 ${state.data?.mock?'새 버전':'없음'}`,'wording-summary'));
    [
      section('바뀌는 칸',p.changes,(li,c)=>{li.append(make('strong',place(c)),beforeAfter(c.before,c.after));}),
      section('바뀌는 문서',p.documents,(li,d)=>{
        li.append(make('strong',`${d.name} · ${d.count}곳`));
        const spot=x=>beforeAfter('…'+x.before+'…','…'+x.after+'…');
        d.samples.slice(0,5).forEach(x=>li.append(spot(x)));
        if(d.samples.length>5){const more=make('details'),summary=make('summary',`나머지 ${d.samples.length-5}곳 보기`);more.append(summary);d.samples.slice(5).forEach(x=>more.append(spot(x)));li.append(more);}
      }),
      section('찾았지만 바꾸지 않는 곳',p.excluded,(li,x)=>{li.textContent=`${place(x)} · ${x.count}곳 · ${x.reason}`;}),
      section('다시 확정되는 화면',p.screens.filter(s=>s.restamp),(li,s)=>{li.textContent=s.title;}),
      section('다시 확정해야 하는 화면',p.screens.filter(s=>!s.restamp),(li,s)=>{li.textContent=`${s.title} · ${s.reason}`;}),
      section('인계 전에 처리할 독립 검토 지적',p.handoff_findings,(li,f)=>{li.textContent=f.title;}),
    ].forEach(part=>{if(part)box.append(part);});
  }
  async function previewWording() {
    if(!wordingAvailable() || wording.pending)return;
    const pairs=wording.pairs.filter(p=>p.old!==''||p.new!=='');
    if(!pairs.length){wordingError('찾을 문구를 적어주세요.');$('wording-old-0').focus();return;}
    invalidateWording();wordingError('');
    const generation=wording.generation,context=wordingContext();
    wording.pending=true;syncWording();
    try {
      const value=await api('wording-preview',{id:state.data.project.id,version:state.data.project.version,pairs});
      if(generation!==wording.generation || context!==wordingContext())return;
      wording.preview=value.preview;wording.previewContext=context;renderWordingResult();
    } catch(error) {if(generation===wording.generation)wordingError(error.message);}
    finally {if(generation===wording.generation){wording.pending=false;syncWording();}}
  }
  function openWording(opener) {
    if(!wordingAvailable())return;
    wording.open=true;wording.opener=opener;renderWordingPairs();syncWording();$('wording-old-0').focus();
  }
  function closeWording() {
    wording.open=false;invalidateWording();wordingError('');syncWording();
    if(wording.opener && !wording.opener.disabled)wording.opener.focus();
  }
  document.querySelectorAll('[data-wording-open]').forEach(b=>b.addEventListener('click',()=>openWording(b)));
  $('wording-close').addEventListener('click',closeWording);
  $('wording-panel').addEventListener('keydown',e=>{if(e.key==='Escape'&&!e.isComposing){e.preventDefault();closeWording();}});
  $('wording-add').addEventListener('click',()=>{if(wording.pairs.length>=20)return;wording.pairs.push({old:'',new:''});invalidateWording();renderWordingPairs();syncWording();$('wording-old-'+(wording.pairs.length-1)).focus();});
  $('wording-preview').addEventListener('click',previewWording);
  $('wording-confirm').addEventListener('change',syncWording);
  $('wording-apply').addEventListener('click',async()=>{
    const p=wording.preview;if(!p || !$('wording-confirm').checked || wording.previewContext!==wordingContext())return;
    const pairs=p.pairs,before=state.data?.project.version;
    const done=await mutate('wording-apply',{pairs,preview:p.digest,confirmed:true},{message:`문구를 고친 새 버전을 확정했습니다. 다시 확정한 화면 ${p.screens.filter(s=>s.restamp).length}개.`,result:showWordingFollowup});
    // Applied even when only the project list refresh afterwards failed (the version moved on).
    if(done || state.data?.project.version!==before){wording.pairs=[{old:'',new:''}];closeWording();}
    else {invalidateWording();wordingError('적용하지 못했습니다. 위 안내를 확인하고 다시 미리보기 해주세요.');syncWording();}
  });
  window.addEventListener('beforeunload',e=>{if(unsaved()){e.preventDefault();e.returnValue='';}});
  // Back/forward: the same project only changes the step (drafts and past-version views stay); another
  // project asks before unsaved input is dropped, and a cancel steps the history back where it was.
  let loadingPid=null;  // a project being opened by back/forward
  function moveTo(index){const here=history.state?.i??0;if(here===index)return;expected=index;history.go(index-here);}
  window.addEventListener('popstate',async e=>{
    const here=e.state?.i??0;
    if(expected!==null){const done=here===expected;expected=null;if(done)return;}
    if(popBusy)return;  // a confirmation is open: it settles the history when answered
    const q=new URLSearchParams(location.search),pid=q.get('project_id')||'';
    if(pid!==(state.data?.project.id||'')){
      popBusy=true;
      let ok=false;
      try{ok=await confirmDiscard();}finally{popBusy=false;}
      if(!ok){moveTo(navIndex);return;}
      // Answered: open whatever entry the history is on now (more moves may have happened).
      const now=new URLSearchParams(location.search),nowPid=now.get('project_id')||'';
      navIndex=history.state?.i??0;urlReady=false;
      const gen=studioLoadGeneration+1;loadingPid=nowPid||null;
      try{if(nowPid){$('projects').value=nowPid;await load(nowPid);}else reset();}finally{urlReady=true;if(loadingPid===(nowPid||null))loadingPid=null;}
      if(studioLoadGeneration!==gen)return;  // another move took over while it loaded
      applyAddress(now);
      return;
    }
    // Same project as on screen: a load of another project still on its way is dropped.
    if(loadingPid){loadingPid=null;studioLoadGeneration++;$('projects').value=state.data?.project.id||'';poll();}
    navIndex=here;applyAddress(q);
  });
  refreshProjects().then(async projects=>{const q=new URLSearchParams(location.search),id=q.get('project_id')||lastProject(projects||[]);if(id)await load(id);syncButtons();navIndex=history.state?.i??0;urlReady=true;applyAddress(q);}).catch(e=>notice('Studio를 불러오지 못했습니다. '+e.message,true));
})();
