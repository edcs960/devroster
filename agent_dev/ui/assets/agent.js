'use strict';
const $ = id => document.getElementById(id);
let taskRows=[], selectedTask=null,pinned=false;
let token='', catalog=[], selected=null, checked=null, submitting=false, pollBusy=false, context={}, inputGeneration=0, previewRequest=0;
// T-93: a check (preview) asked for and not answered yet, and whether a poll already asked again for it.
let previewPending=false, previewRetry=false, previewRetried=false;
const states={queued:'대기',running:'실행 중',completed:'완료',failed:'실패',cancelled:'취소됨',interrupted:'중단됨'};
function node(tag,text,cls){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el;}
function error(e){$('error').hidden=false;$('error').textContent=e.message||String(e);}
async function api(action,payload){const response=await fetch('/api/agent/'+action,payload===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify(payload)});const value=await response.json();if(!response.ok||value.error)throw new Error(value.error||'요청을 처리하지 못했습니다.');return value;}
// Also forgets a check still being made: its answer is dropped, and only a new one may be asked again (T-93).
let notePending=false;  // T-176, see notePrepared
function invalidate() {inputGeneration++;checked=null;notePending=false;previewPending=false;$('preview').hidden=true;$('execute').disabled=true;}
function payload(){const fields={},options={};selected.fields.forEach(f=>fields[f.name]=$('field-'+f.name).value);selected.options.forEach(name=>{const el=$('option-'+name);if(el.type==='checkbox')options[name]=el.checked;else if(el.value)options[name]=el.type==='number'?Number(el.value):el.value;});return {operation:selected.id,fields,options};}
const preparationReason='준비 모드에서는 AI 실행을 할 수 없습니다. 프로젝트 설정의 AI 도구에서 기본 AI를 활성화하고 인증을 확인해주세요.';
const aiBlocked=()=>!!context.preparation_mode&&['task.run','task.resume','task.quick'].includes(selected?.id);
function choose(op,task){if(!op)return;selected=op;invalidate();$('title').textContent=op.label;$('category').textContent=op.group;$('description').textContent=op.mutates?'선택한 대상과 입력 내용을 확인한 뒤 실행을 요청합니다.':'대상과 입력 내용을 확인하여 정보를 조회합니다.';$('fields').replaceChildren();$('option-fields').replaceChildren();$('result').textContent='입력·범위를 확인하면 실행할 수 있습니다.';
for(const field of op.fields){const label=node('label',['backup.inspect','backup.restore'].includes(op.id)&&field.name==='source'?'백업 파일 이름':op.id==='backup.restore'&&field.name==='destination'?'새 검사 폴더 이름':field.type==='project-file'?'커밋된 Markdown 문서 경로':field.label);label.htmlFor='field-'+field.name;$('fields').append(label);let input=node(field.type==='document'?'textarea':op.id==='task.quick'&&field.name==='module'?'select':'input');input.id='field-'+field.name;if(input.tagName==='SELECT'){for(const name of Object.keys(context.profile?.repositories||{})){const option=node('option',name);option.value=name;input.append(option);}input.addEventListener('change',invalidate);}input.required=true;if(input.tagName==='INPUT')input.type='text';if(input.tagName!=='SELECT')input.maxLength=op.id==='task.quick'?(field.type==='document'?4000:120):field.type==='document'?500000:1000;input.addEventListener('input',invalidate);if(field.name==='task_id'&&task){input.value=task;input.readOnly=true;}if(field.name==='version')input.value='1';if(field.name==='profile')input.value=JSON.stringify(context.profile||{},null,2);if(field.type==='document'&&field.name==='source'){const samples={'design.refine':'## Scope\n구현하려는 기능\n\n## Acceptance\n사용자가 확인할 기대 동작\n\n## Constraints\n변경 범위와 제약','plan.create':JSON.stringify([{id:'TASK-001',title:'구현할 작업',system_name:'프로젝트',depends_on:[]}],null,2),'feedback.add':'확인한 화면/기능:\n\n문제:\n\n기대 동작:\n','task.quick':'문제:\n\n기대 동작:\n','view.set-settings':'{"theme": "dark"}','tool.register':JSON.stringify({connection_id:'tool-1',project_id:context.projects?.[0]?.id||'PROJECT',capabilities:['code.read'],enabled:false,authenticated:false,healthy:false,allowlist:[]},null,2)};input.value=samples[op.id]||'';}if(field.name==='project_id'&&context.projects?.length===1)input.value=context.projects[0].id;$('fields').append(input);if(field.type==='document'){const file=node('input');file.type='file';file.accept='.md,.json,text/markdown,application/json';file.setAttribute('aria-label',field.label+' 파일 불러오기');file.addEventListener('change',async()=>{try{if(!file.files[0])return;if(file.files[0].size>500000)throw new Error('문서는 500KB 이하로 줄여주세요.');input.value=await file.files[0].text();invalidate();}catch(e){error(e);}});$('fields').append(file,node('p','문서 내용만 프로젝트 내부에 저장합니다. 민감한 값은 프로젝트 설정 화면에서 관리해주세요.','hint'));}if(field.type==='artifact')$('fields').append(node('p','이 화면에서 만든 파일 이름을 입력해주세요.','hint'));if(field.name==='profile')$('fields').append(node('p','실행기·도구·검증 프로그램은 프로젝트 설정 화면의 검증된 설정을 사용합니다.','hint'));}
for(const name of op.options){const label=node('label');const input=node('input');input.id='option-'+name;input.type=['apply','dry_run','recover','check_auth','keep_worktree','fix_permissions','protect_credentials'].includes(name)?'checkbox':['limit','page'].includes(name)?'number':'text';const names={apply:'변경 적용',dry_run:'미리 검사만 하기',recover:'중단된 업그레이드 복구',check_auth:'인증 상태 확인',keep_worktree:'완료 후에도 작업 폴더 남기기',fix_permissions:'인증 파일 권한 바로잡기',protect_credentials:'인증 값을 OS 보안 저장소로 옮기기',limit:'조회 개수',page:'페이지',search:'검색어',state:'상태',project:'프로젝트 ID'};if(input.type==='checkbox'){if(name==='dry_run')input.checked=true;label.append(input,document.createTextNode(names[name]||name));$('option-fields').append(label);}else{label.textContent=names[name]||name;label.htmlFor=input.id;$('option-fields').append(label,input);}input.addEventListener('input',invalidate);}
$('task-operation').value=op.id;if(!op.id.startsWith('task.')&&$('operation-editor'))$('operation-editor').hidden=false;$('options').hidden=!op.options.length;blockState();renderCatalog();}
// Run/resume/quick-fix availability follows the current preparation mode (bootstrap and every poll).
function blockState(){if(!selected)return;const blocked=aiBlocked();$('preview-button').disabled=blocked;$('preview-button').title=blocked?preparationReason:'';$('description').textContent=blocked?preparationReason:selected.mutates?'선택한 대상과 입력 내용을 확인한 뒤 실행을 요청합니다.':'대상과 입력 내용을 확인하여 정보를 조회합니다.';}
function renderCatalog(){
 const needle=$('filter').value.toLowerCase(),container=$('catalog');container.replaceChildren();
 const groups=new Map();for(const op of catalog){if(!op.fields||![op.group,op.label,op.id].join(' ').toLowerCase().includes(needle))continue;if(!groups.has(op.group))groups.set(op.group,[]);groups.get(op.group).push(op);}
 for(const [name,operations] of groups){const group=node('details');group.open=!!needle||operations.some(op=>op.id===selected?.id);group.append(node('summary',name+' · '+operations.length+'개'));
 for(const op of operations){const button=node('button',op.label);button.type='button';button.title=op.id;button.setAttribute('aria-pressed',String(selected?.id===op.id));if(selected?.id===op.id)button.className='selected';button.addEventListener('click',()=>{closeResult();pinned=true;choose(op,op.id.startsWith('task.')?selectedTask?.id:null);showEditor(true);$('all-functions').open=false;$('operation-editor').focus();});group.append(button);}container.append(group);}
 if(!groups.size)container.append(node('p','일치하는 기능이 없습니다. 검색어를 바꿔주세요.'));
}

// T-24 K5: run state and step approval for the selected task (shared with /workflows).
const steps=globalThis.DevRosterStepApproval.mount($('step-panel'),{currentTask:()=>selectedTask?.id??null,onResume:id=>{if(selectedTask?.id===id)startAction('task.resume');},onChanged:()=>refresh().catch(error)});
// T-172: the ready run panel; a task in it opens here (past the list's first 100 it is looked up by ID).
const openTask=async(id,then)=>{try{let task=taskRows.find(t=>t.id===id);if(!task){const found=(await api('tasks?search='+encodeURIComponent(id))).tasks.find(t=>t.id===id);task=found&&{...found,outside:true};}if(!task)throw new Error('작업 '+id+'을(를) 찾지 못했습니다. 작업 목록을 새로고침하세요.');selectTask(task,!then);if(then)then();}catch(e){error(e);}};
const readyRun=globalThis.DevRosterReadyRun.mount($('ready-run'),{api,onTask:id=>openTask(id),onExplain:id=>openTask(id,()=>startAction('task.explain'))});
function showSteps(task){const on=!!task?.next;$('step-section').hidden=!on;if(on)steps.load(task.id).catch(error);else steps.clear();}
function focusSteps(){const heading=$('step-heading');if($('step-section').hidden)return;heading.scrollIntoView({block:'start'});heading.focus();}
function selectTask(task,focus=true){selectedTask=task;pinned=false;notePending=false;showSteps(task);invalidate();$('selected-id').textContent=task.id;$('selected-title').textContent=task.title;$('selected-state').textContent=task.label||stateLabels[task.state]||task.state;chooseDefault(task);closeResult();showEditor(false);renderActions(task);renderTasks();loadOverview(task.id);watchExecution(task.id).catch(error);if(focus)($('primary-action').hidden?$('more-actions'):$('primary-action')).focus();}
// Merged development status: state groups for the list and a read-only overview for the selection.
// T-24 K3: the shared groups (task_guidance / domain STATE_GROUP); rows carry their group.
const STATE_GROUPS=[['','전체'],['blocked','조치 필요',['blocked']],['needs_user','확인·승인 필요',['needs_user']],['in_progress','진행 중',['in_progress']],['planned','계획 중',['planned']],['completed','완료',['completed']],['cancelled','취소됨',['cancelled']]];
let stateGroup='';
const inGroup=(task,key)=>!key||(STATE_GROUPS.find(g=>g[0]===key)?.[2]||[]).includes(task.group);
function renderStateFilter(){
 const box=$('task-state-filter');if(!box)return;
 box.replaceChildren(...STATE_GROUPS.map(([key,label])=>{const count=taskRows.filter(t=>inGroup(t,key)).length;const b=node('button',undefined,'chip-btn');b.type='button';b.setAttribute('aria-pressed',String(stateGroup===key));b.append(node('span',label),node('span',String(count),'count muted'));b.addEventListener('click',()=>{stateGroup=key;renderTasks();box.querySelector('[aria-pressed=true]')?.focus();});return b;}).filter((b,i)=>i===0||STATE_GROUPS[i][0]===stateGroup||taskRows.some(t=>inGroup(t,STATE_GROUPS[i][0]))));
}
let overviewGeneration=0;
async function loadOverview(id){
 const box=$('task-overview');if(!box)return;const generation=++overviewGeneration;
 box.hidden=false;box.replaceChildren(node('p','작업 현황을 불러오는 중입니다.','hint'));
 try{
  const response=await fetch('/api/task?id='+encodeURIComponent(id),{cache:'no-store'});const data=await response.json();
  if(generation!==overviewGeneration)return;  // a newer selection wins
  if(!response.ok)throw new Error(data.error||'작업 현황을 불러오지 못했습니다.');
  renderOverview(data);
 }catch(e){if(generation===overviewGeneration)box.replaceChildren(node('p',globalThis.DevRosterUI?DevRosterUI.errorMessage(e):e.message,'hint'));}
}
function renderOverview(data){
 const box=$('task-overview'),def=data.task?.definition||{},approvals=data.approvals||{};
 const section=(title,...children)=>{const s=node('section','', 'overview-block');s.append(node('h3',title),...children);return s;};
 const chips=node('div',undefined,'chips');
 for(const [key,label] of [['design','설계'],['plan','실행 계획'],['snapshot','작업 준비']]){chips.append(node('span',label+(approvals[key]?' 확인됨':' 승인 대기'),'badge '+(approvals[key]?'success':'warning')));}
 const goal=node('div',undefined,'overview-goal');goal.append(node('p',def.title||data.task?.task_id||''));
 const reqs=node('div',undefined,'chips');(def.requirement_ids||[]).forEach(r=>reqs.append(node('span',r,'badge accent')));if(reqs.children.length)goal.append(reqs);
 if((def.depends_on||[]).length)goal.append(node('p','선행 작업: '+def.depends_on.join(', '),'hint'));
 const gates=data.gates||[];const checks=node('div',undefined,'overview-checks');
 if(!gates.length)checks.append(node('p','아직 검증 결과가 없습니다. 개발이 끝나면 등록한 검증 명령의 결과가 여기에 표시됩니다.','hint'));
 for(const g of gates){const failed=g.verdict==='fail',passed=g.verdict==='pass',row=node('div',undefined,'overview-row');row.append(node('span',g.label||g.gate||'검증'),node('span',failed?'실패':passed?'통과':'대기','badge '+(failed?'danger':passed?'success':'')));checks.append(row);}
 if(gates.length){const more=node('a','변경 검토에서 근거 보기','text-link');more.href='/review?'+new URLSearchParams({task:data.task?.task_id||''});checks.append(more);}
 const timeline=node('ol',undefined,'overview-timeline');
 for(const ev of (data.timeline||[]).slice(-6).reverse()){const li=node('li');li.append(node('span',ev.kind||'기록'),node('time',ev.created_at?new Date(ev.created_at*1000).toLocaleString('ko-KR'):''));timeline.append(li);}
 if(!timeline.children.length)timeline.append(node('li','변경 이력이 없습니다.'));
 const blocks=[node('h2','작업 현황'),section('확인·승인',chips),section('이번 작업의 목표',goal),section('테스트와 검증',checks),section('최근 변경 이력',timeline)];
 // Code review link carried over from the former development status page (approved-run tasks only).
 if(data.source!=='legacy'&&data.task?.task_id){const review=node('a','변경 검토 열기','text-link');review.href='/review?'+new URLSearchParams({task:data.task.task_id});blocks.push(section('코드 변경 검토',node('p','등록된 작업 저장소의 변경 파일·검증 근거·코멘트를 확인합니다.','hint'),review));}
 box.replaceChildren(...blocks);
}
// State-based primary action and the ⋯ menu. The editor below stays for inputs (게시·완료),
// deep links and the project-wide catalogue; every change still goes through the confirmation panel.
const DEFAULT_OPERATION={ready:'run',blocked:'explain',waiting_for_capacity:'resume',verifying:'verify',pr_ready:'review',user_review:'review',completed:'show',cancelled:'show'};
const defaultOperation=state=>'task.'+(DEFAULT_OPERATION[state]||'show');
// The task's default function is its shared next action (with its inputs); legacy rows keep the table.
function chooseDefault(task){const id=task.next?(task.next.id?.startsWith('task.')?task.next.id:'task.show'):defaultOperation(task.state);choose(catalog.find(o=>o.id===id),task.id);if(task.next?.id===id)for(const [name,value] of Object.entries(task.next.fields||{})){const el=$('field-'+name);if(el&&!el.readOnly)el.value=value;}}
const PRIMARY={ready:['task.run','실행'],blocked:['task.explain','차단 원인 보기'],waiting_for_capacity:['task.resume','이어서 실행'],verifying:['task.verify','검증 실행'],pr_ready:['task.review','검토 상태 확인'],user_review:['review-page','변경 검토 열기'],planned:['task.explain','대기 이유 보기'],approval_pending:['task.explain','대기 이유 보기'],feedback_required:['task.explain','대기 이유 보기'],completed:['task.show','상세 보기'],cancelled:['task.show','상세 보기']};
const TASK_MENU=[['task.explain','상태·차단 원인','info'],['task.usage','사용량','clock'],['task.show','상세','file-text'],['review-page','변경 검토 열기','eye'],'-',['task.run','실행','arrow-right'],['task.resume','이어서 실행','refresh-cw'],['task.verify','검증','check-square'],['task.review','검토 상태 확인','eye'],['task.publish','게시','upload'],['task.complete','완료','check-circle'],['task.checkpoint','체크포인트 저장','archive'],'-',['task.cancel','작업 취소','x']];
function unavailable(id,task){
 const op=catalog.find(o=>o.id===id);if(!op||!op.fields)return '이 작업 공간에서 사용할 수 없는 기능입니다.';
 if(!op.mutates)return '';
 if(['completed','cancelled'].includes(task.state))return '끝난 작업입니다.';
 if(context.preparation_mode&&['task.run','task.resume'].includes(id))return preparationReason;
 if(id==='task.run'&&task.state!=='ready')return '실행 준비 상태에서만 사용할 수 있습니다.';
 if(id==='task.complete'&&task.state!=='user_review')return '사용자 검토 단계에서만 사용할 수 있습니다.';
 return '';
}
function showEditor(on){$('operation-editor').hidden=!on;}
// T-93: the task changed while its check was asked for or shown. A check being made is asked for
// again once (it only reads the local state; the server checks again on 실행); an open one, or a
// second change, is closed with a note and the check button shown, so nothing vanishes silently.
function recheck(task,pending){
 const UI=globalThis.DevRosterUI,reason=selected?(aiBlocked()?preparationReason:unavailable(selected.id,task)):'';
 if(reason){UI?.toast(reason,{type:'info'});return;}
 if(pending&&pinned&&!previewRetried){previewRetried=true;previewRetry=true;UI?.toast('작업 상태가 바뀌어 다시 확인합니다.',{type:'info'});$('form').requestSubmit();return;}
 showEditor(true);UI?.toast('작업 상태가 바뀌었습니다. 입력·범위 확인을 다시 눌러주세요.',{type:'info'});
}
function renderActions(task){
 const box=$('task-actions'),primary=$('primary-action'),hint=$('primary-hint');
 box.hidden=!task;hint.hidden=true;hint.textContent='';if(!task)return;
 const next=task.next,entry=next?[next.id,next.button]:PRIMARY[task.state];primary.hidden=!entry;
 if(!entry){hint.textContent=task.state==='running'?'실행 중입니다. 아래 실행 현황이 자동으로 갱신됩니다.':'';hint.hidden=!hint.textContent;return;}
 const [id,label]=entry,reason=['review-page','step-approval'].includes(id)?'':unavailable(id,task);
 primary.textContent=label;primary.dataset.action=id;primary.disabled=!!reason;primary.title=reason;
 const note=reason||next?.note||'';if(note){hint.textContent=note;hint.hidden=false;}
}
function openTaskMenu(anchor){
 const task=selectedTask,UI=globalThis.DevRosterUI;if(!task||!UI)return;
 const items=TASK_MENU.map(entry=>{if(entry==='-')return '-';const [id,label,icon]=entry,reason=id==='review-page'?'':unavailable(id,task);return {label,icon,disabled:!!reason,reason,danger:id==='task.cancel',run:()=>startAction(id)};});
 items.push('-',{label:'프로젝트 전체 기능',icon:'list',run:()=>{const all=$('all-functions');all.open=true;all.scrollIntoView({block:'start'});$('filter').focus();}});
 UI.menu(anchor,items);
}
async function startAction(id){
 notePending=false;const task=selectedTask;if(!task||!id)return;
 if(id==='review-page'){location.href='/review?'+new URLSearchParams({task:task.id});return;}
 if(id==='step-approval'){focusSteps();return;}
 const op=catalog.find(o=>o.id===id),reason=unavailable(id,task);
 if(!op||reason){globalThis.DevRosterUI?.toast(reason||'사용할 수 없는 기능입니다.',{type:'info'});return;}
 closeResult();pinned=true;choose(op,task.id);
 if(task.next?.id===id)for(const [name,value] of Object.entries(task.next.fields||{})){const el=$('field-'+name);if(el&&!el.readOnly)el.value=value;}
 if(!op.mutates)return showReadOnly(op,task);
 const needsInput=op.fields.some(f=>f.name!=='task_id')||op.options.length>0;
 showEditor(needsInput);
 if(needsInput){$('operation-editor').focus();return;}
 $('form').requestSubmit();  // Goes straight to the confirmation panel; nothing runs until 실행 is pressed.
}
// Read-only views open at once: nothing changes, so there is no confirmation step.
let resultGeneration=0;
function closeResult(){resultGeneration++;const box=$('action-result');if(box)box.hidden=true;}
function facts(rows){const dl=node('dl',undefined,'facts');for(const [key,value] of rows){dl.append(node('dt',key),node('dd',value==null||value===''?'—':String(value)));}return dl;}
const metricLabels={input_tokens:'입력 토큰',output_tokens:'출력 토큰',cached_input_tokens:'캐시 입력 토큰',reasoning_tokens:'추론 토큰',runner_seconds:'AI 실행 시간(초)',cost:'비용'};
// T-176: the resume panel open right now was opened for a note just prepared: cancelling it keeps the note.
// Any other panel, a new action, a failed run or a changed task clears it (invalidate, startAction).
const NOTE_KEPT='메모가 준비된 채 남았습니다. 어느 이어서 실행(작업실·CLI·메신저)으로도 메모와 함께 실행됩니다.';
function notePrepared(id){
 if(selectedTask?.id!==id){globalThis.DevRosterUI?.toast('메모가 준비된 채 남았습니다. 그 작업을 이어서 실행하면 메모와 함께 실행됩니다.',{type:'info'});return;}
 const reason=unavailable('task.resume',selectedTask);
 if(reason){globalThis.DevRosterUI?.toast(NOTE_KEPT+' 지금은 이어서 실행할 수 없습니다: '+reason,{type:'info'});return;}
 startAction('task.resume');notePending=true;  // set after: startAction clears it and opens the panel first
}
function explainView(data){
 const rows=data.next_actions||[],BR=globalThis.DevRosterBlockedReport,r=data.blocked_report,id=data.task?.id;
 if(!rows.length)return [node('p',data.terminal?'끝난 작업입니다.':'막힌 이유가 없습니다. 다음 행동을 진행할 수 있습니다.','hint'),BR?.noteStatus?.(data.resume_note)].filter(Boolean);
 const list=node('ul',undefined,'reason-list');
 for(const row of rows){const li=node('li');li.append(node('strong',row.message),node('p',row.action));list.append(li);}
 const parts=[list,BR?.render(r),BR?.noteStatus?.(data.resume_note)];  // T-170: each try of the stopped finding
 if(r?.note_target&&BR?.note){const reason=selectedTask?.id===id?unavailable('task.resume',selectedTask):'';
  parts.push(reason?node('p',reason,'hint'):BR.note(r,{taskId:id,remainingAttempts:(data.limits?.max_attempts??NaN)-(data.usage?.attempts??0),onPrepared:notePrepared,onStale:()=>{if(selectedTask?.id===id)startAction('task.explain');}}));}
 else if(r?.note_refusal)parts.push(node('p',r.note_refusal,'hint'));
 return parts.filter(Boolean);
}
function usageView(result){
 const usage=result.usage||{},cost=result.cost||{},limits=result.limits||{};
 const rows=[['실행 시도',(usage.attempts??0)+'회']];
 for(const m of usage.measurements||[])rows.push([metricLabels[m.metric]||m.metric,m.value==null?'기록 없음':Number(m.value).toLocaleString('ko-KR')]);
 rows.push([cost.cost_basis===2?'종량제 예상 비용':'예상 비용',cost.configured?`${cost.currency||''} ${(cost.cost_basis===2?cost.budget_cost:cost.known_cost)??0}`.trim():'가격표 미설정']);
 if(cost.cost_basis===2&&cost.kinds&&cost.kinds.subscription&&cost.kinds.subscription.known_calls)rows.push(['구독형 환산(실제 청구 아님)',`${cost.currency||''} ${cost.kinds.subscription.cost}`.trim()]);
 if(cost.failed_calls)rows.push(['실패한 AI 호출',cost.failed_calls+'회(보고된 사용량은 비용에 포함)']);
 if(limits.max_attempts)rows.push(['최대 시도',limits.max_attempts+'회']);
 if(limits.max_runner_seconds)rows.push(['AI 실행 한도',duration(limits.max_runner_seconds)]);
 return [facts(rows)];
}
function showView(result){
 const def=result.definition||{};
 return [facts([['작업 ID',result.task_id],['상태',stateLabels[result.state]||result.state],['계획',result.plan_id],['실행 조건',result.snapshot_id||'아직 없음'],['요구사항',(def.requirement_ids||[]).join(', ')],['선행 작업',(def.depends_on||[]).join(', ')||'없음'],['우선순위',def.priority]])];
}
async function waitForJob(id){
 for(let i=0;i<80;i++){const {jobs}=await api('history');const job=jobs.find(j=>j.id===id);if(job&&!['queued','running'].includes(job.state))return job;await new Promise(r=>setTimeout(r,250));}
 throw new Error('조회가 오래 걸리고 있습니다. 실행 이력에서 결과를 확인해주세요.');
}
async function showReadOnly(op,task){
 const generation=++resultGeneration,UI=globalThis.DevRosterUI,box=$('action-result');
 $('action-result-title').textContent=op.id==='task.explain'?(task.state==='blocked'?'차단 원인':'상태와 대기 이유'):op.id==='task.usage'?'사용량':'작업 상세';
 $('action-result-body').replaceChildren(node('p','불러오는 중입니다.','hint'));box.hidden=false;box.focus();
 const load=async()=>{
  if(op.id==='task.explain')return explainView(await api('execution?'+new URLSearchParams({task:task.id,cursor:'0'})));
  const input={operation:op.id,fields:{task_id:task.id},options:{}};
  const preview=await api('preview',input);
  const job=await api('submit',{...input,preview_digest:preview.preview_digest,request_id:crypto.randomUUID()});
  const done=await waitForJob(job.id);
  if(done.state!=='completed')throw new Error(done.error||'조회하지 못했습니다.');
  return op.id==='task.usage'?usageView(done.result||{}):showView(done.result||{});
 };
 const button=$('primary-action').dataset.action===op.id&&!$('primary-action').hidden?$('primary-action'):null;
 try{const view=button&&UI?await UI.busy(button,load):await load();if(generation===resultGeneration&&selectedTask?.id===task.id)$('action-result-body').replaceChildren(...view);}
 catch(e){if(generation===resultGeneration)$('action-result-body').replaceChildren(node('p',UI?UI.errorMessage(e):e.message,'hint error-text'));}
}
function renderTasks(){
 renderStateFilter();
 const container=$('tasks'),needle=$('task-filter').value.trim().toLowerCase(),focused=document.activeElement;
 const focusId=focused?.classList.contains('task-choice')?focused.dataset.taskId:null;
 const existing=new Map([...container.querySelectorAll('.task-choice')].map(b=>[b.dataset.taskId,b]));
 const rows=taskRows.filter(t=>inGroup(t,stateGroup)&&[t.id,t.title].join(' ').toLowerCase().includes(needle));
 const wanted=[];
 for(const task of rows){
  let button=existing.get(task.id);
  if(!button){button=node('button',undefined,'task-choice');button.type='button';button.dataset.taskId=task.id;button.addEventListener('click',()=>{const current=taskRows.find(t=>t.id===button.dataset.taskId);if(current)selectTask(current);});}
  button.setAttribute('aria-pressed',String(selectedTask?.id===task.id));
  const signature=JSON.stringify([task.title,task.state,task.label]);
  if(button.dataset.signature!==signature){button.replaceChildren(node('strong',task.title),node('small',task.id),node('span',task.label||stateLabels[task.state]||task.state,'task-status badge '+task.state));button.dataset.signature=signature;}
  wanted.push(button);
 }
 for(const child of [...container.children])if(!wanted.includes(child))child.remove();
 wanted.forEach((button,i)=>{if(container.children[i]!==button)container.insertBefore(button,container.children[i]||null);});
 if(!rows.length)container.append(node('p',taskRows.length?'검색 결과가 없습니다. 검색어를 바꿔주세요.':'등록된 작업이 없습니다. 기획·화면 검토에서 새 작업을 준비해주세요.'));
 if(focusId&&document.activeElement!==focused){const replacement=wanted.find(b=>b.dataset.taskId===focusId);(replacement||$('task-filter')).focus();}
}
function taskTable(value){
 taskRows=value.tasks;
 if(selectedTask){
  const current=taskRows.find(t=>t.id===selectedTask.id);
  if(current){
   const changed=current.state!==selectedTask.state||JSON.stringify(current.next||null)!==JSON.stringify(selectedTask.next||null);selectedTask=selectedTask.outside?{...current,outside:true}:current;  // T-172: opened past the list stays so
   $('selected-title').textContent=current.title;$('selected-state').textContent=current.label||stateLabels[current.state]||current.state;
   if(changed){
    const pending=previewPending,open=!$('preview').hidden;
    invalidate();
    if(selected?.id.startsWith('task.')&&!pinned)chooseDefault(current);
    renderActions(current);
    watchExecution(current.id).catch(error);
    if((pending||open)&&!submitting)recheck(current,pending);
   }
   if(current.next&&(changed||['blocked','running'].includes(current.state)))steps.poll().catch(error);
  }else if(selectedTask.outside&&value.has_next){
   // T-172: opened by ID past the list's first 100; missing from that page is not gone.
  }else{
   selectedTask=null;gitExec=null;gitShow();invalidate();renderActions(null);closeResult();$('selected-id').textContent='';$('selected-title').textContent='목록에서 작업을 다시 선택해주세요.';$('selected-state').textContent='';
   if(selected?.id.startsWith('task.')&&$('field-task_id'))$('field-task_id').value='';
   clearTimeout(execTimer);execGen++;execTask='';$('task-detail').hidden=true;showSteps(null);
  }
 }
 renderTasks();if(value.has_next)$('tasks').append(node('p','처음 100개 작업입니다. 검색이나 상태 필터로 범위를 좁혀주세요.'));
}
let execTask='',execCursor=0,execTimer=null,execGen=0;
const stateLabels={planned:'계획됨',approval_pending:'승인 대기',ready:'실행 준비',running:'실행 중',blocked:'차단됨',waiting_for_capacity:'AI 사용량 대기',verifying:'검증 중',pr_ready:'게시 준비',user_review:'사용자 검토',feedback_required:'피드백 필요',completed:'완료',cancelled:'취소됨'};
const providerLabels={codex_cli:'Codex CLI',claude_cli:'Claude CLI',gemini_cli:'Gemini CLI',openai_api:'OpenAI API',anthropic_api:'Anthropic API',gemini_api:'Gemini API',xai_api:'Grok API',exaone_api:'K-EXAONE API',compatible_api:'호환 API'};
const duration=s=>s<60?Math.round(s)+'초':s<3600?Math.floor(s/60)+'분 '+Math.round(s%60)+'초':Math.floor(s/3600)+'시간 '+Math.floor(s%3600/60)+'분';
const fmtTime=s=>s?new Date(s*1000).toLocaleString('ko-KR'):'—';
function card(title,value,note){const c=node('div',undefined,'exec-card');c.append(node('span',title,'exec-label'),node('strong',value));if(note)c.append(node('small',note));return c;}
const sessionNames={analysis:'분석',design:'디자인',develop:'개발',verify:'검증',docs:'문서'},sessionStates={passed:'완료',running:'진행 중',failed:'실패',skipped:'건너뜀',not_started:'시작 전'};
function sessionCard(rows){const name=id=>{const [base,n]=id.split('-');return (sessionNames[base]||base)+(n?' '+n:'');};return card('세션',`${rows.filter(r=>r.state==='passed'||r.state==='skipped').length} / ${rows.length} 완료`,rows.map(r=>`${name(r.id)} ${sessionStates[r.state]||r.state}`).join(' · '));}
// Done steps (passed or skipped) out of all steps: the run's real progress. Stripes while it runs.
let execBar=null;
function executionProgress(data){
 const s=data.stages;if(!execBar||!execBar.element.isConnected){execBar=DevRosterProgress.create('작업 단계 진행');execBar.element.id='exec-progress';$('exec-state').after(execBar.element);}
 execBar.element.hidden=!s.total;if(!s.total)return;
 const done=s.passed+(s.skipped||0),running=['running','verifying'].includes(data.task.state);
 execBar.set(done/s.total,`단계 ${done} / ${s.total} 끝남${s.running?' · 진행 중 '+s.running:''}${s.awaiting_approval?' · 승인 대기':''}`,running?'active':'');
}
function renderExecution(data){$('execution-retry').hidden=true;$('exec-title').textContent=`${data.task.id} · ${data.task.title}`;$('exec-state').textContent=`${data.task.state === 'waiting_for_capacity' ? stateLabels.waiting_for_capacity : data.task.state_label}${data.started_at?' · 시작 '+fmtTime(data.started_at):''}${data.elapsed_seconds!=null&&['running','verifying'].includes(data.task.state)?' · 경과 '+duration(data.elapsed_seconds):''}`;
 executionProgress(data);
 const s=data.stages,c=data.current,cost=data.cost;$('exec-cards').hidden=!s.total&&!c.recorded;$('execution-empty').hidden=!!s.total||!!c.recorded;$('execution-empty').textContent='실행을 요청하면 이곳에서 진행과 결과를 확인할 수 있습니다.';$('exec-cards').replaceChildren(
  card('단계',`${s.passed} / ${s.total} 완료`,[s.running&&`진행 ${s.running}`,s.failed&&`실패 ${s.failed}`,s.skipped&&`건너뜀 ${s.skipped}`,s.awaiting_approval&&`승인 대기 ${s.awaiting_approval}`,s.not_started&&`시작 전 ${s.not_started}`].filter(Boolean).join(' · ')),
  card('현재 AI 선택',c.recorded?`${providerLabels[c.provider]||c.provider||'도구 미기록'} · ${c.model||'모델 미기록'}${c.effort?' · '+c.effort:''}`:'아직 기록 없음',c.reason?'선택 이유: '+c.reason:(c.phase?'진행 단계: '+c.phase:'')),
  ...(data.sessions&&data.sessions.length?[sessionCard(data.sessions)]:[]),
  ...(data.prompt&&data.prompt.total?[card('프롬프트 크기',`${data.prompt.total.toLocaleString()}자`,'큰 항목: '+data.prompt.sections.slice(0,3).map(x=>`${x.label} ${x.chars.toLocaleString()}자`).join(' · ')+(data.prompt.api_reference_bytes?` · API 모델이면 스킬 참고 파일 최대 ${data.prompt.api_reference_bytes.toLocaleString()}바이트 추가`:''))]:[]),
  card('대기',data.wait.capacity?'AI 사용량 대기':data.wait.lease_expires_at?'실행 소유권 유지 중':'대기 없음',data.wait.lease_expires_at?'만료 예정 '+fmtTime(data.wait.lease_expires_at)+'. '+data.wait.note:''),
  card(cost&&cost.cost_basis===2?'종량제 예상 비용':'예상 비용',!cost||!cost.configured?'가격표 미설정':`${cost.currency} ${cost.cost_basis===2?cost.budget_cost:cost.known_cost}`,!cost?'승인 스냅샷 없음':!cost.configured?'프로젝트 설정에서 가격표를 입력하면 추정합니다.'+(cost.failed_calls?` 실패한 AI 호출 ${cost.failed_calls}회 포함.`:''):costNote(cost)));
 {const g=data.next_actions.find(r=>gitKinds.has(r.kind));gitExec=g?{kind:g.kind,message:g.message}:null;gitShow();}
 $('exec-actions').replaceChildren(...(data.next_actions.length?data.next_actions.map(r=>node('li',`${r.message} → ${r.action}`)):[node('li',data.terminal?'종료된 작업입니다.':'차단 사유가 없습니다.')]));
 for(const e of data.timeline){const li=node('li');const d=e.details||{};li.append(node('strong',e.label),node('span',' '+fmtTime(e.at)+' ',''),node('span',[d.phase_id,d.from&&d.to&&`${d.from}→${d.to}`,d.selection_model,d.reason,d.threshold&&`예산 ${Math.round(d.threshold*100)}% 도달(추정)`].filter(Boolean).join(' · '),'exec-meta'));$('exec-timeline').append(li);}
 execCursor=data.cursor;$('task-detail').hidden=data.task.state==='ready'&&!s.total&&!c.recorded&&!data.timeline.length&&!data.next_actions.length;}
// T-16: basis 2 shows pay-per-use (budget) apart from subscription prices; basis 1 is the earlier rule.
const COST_FLAGS={cache_write_ttl_assumed:'캐시 생성 수명 모름(기본 단가)',cache_write_rate_fallback:'캐시 생성 단가 없음(입력 단가)',cache_write_unmeasured:'캐시 생성 미보고(입력 단가)',cache_counts_missing:'캐시 수 미보고',legacy_record:'캐시 생성 구분 없음'};
function costNote(cost){const parts=[`산정 ${cost.known_calls}회 · 미산정 ${cost.unknown_calls}회`];const sub=cost.kinds&&cost.kinds.subscription;
 if(cost.cost_basis===2&&sub&&sub.known_calls)parts.push(`구독형 환산 ${cost.currency} ${sub.cost}(API 단가로 환산, 실제 청구 아님)`);
 if(cost.failed_calls)parts.push(`실패한 호출 ${cost.failed_calls}회 포함`);
 if(cost.budget)parts.push('예산 대비 '+Math.round((cost.budget_ratio||0)*100)+'%');
 const flagged=Object.entries(cost.flags||{}).filter(([k])=>COST_FLAGS[k]).map(([k,n])=>`${COST_FLAGS[k]} ${n}회`);if(flagged.length)parts.push('추정 포함: '+flagged.join(', '));if(cost.cost_basis!==2)parts.push('이전 계산 기준(구독형·종량제 구분 전 승인)');
 return parts.join(' · ')+'. '+cost.note;}
async function pollExecution(gen){if(gen!==execGen)return;try{const data=await api('execution?'+new URLSearchParams({task:execTask,cursor:String(execCursor)}));if(gen!==execGen)return;renderExecution(data);if(data.terminal)return;execTimer=setTimeout(()=>pollExecution(gen),document.hidden?data.poll.hidden_ms:data.poll.active_ms);}catch(e){if(gen===execGen){gitExec=null;gitShow();$('exec-state').textContent=e.message||'실행 현황을 불러오지 못했습니다.';$('exec-cards').replaceChildren();$('exec-actions').replaceChildren(node('li','프로젝트 설정의 준비 상태와 선택한 작업을 확인해주세요.'));$('execution-retry').hidden=false;error(e);}}}
let logTimer=null,logGen=0,logAttempt='',logOffset=0;
function resetLog(){clearTimeout(logTimer);logGen+=1;logAttempt='';logOffset=0;$('live-log-text').textContent='아직 기록이 없습니다.';$('live-log-state').textContent='';}
async function pollLog(gen,task){if(gen!==logGen)return;let running=false;try{const data=await api('log?'+new URLSearchParams({task,attempt:logAttempt,offset:String(logOffset)}));if(gen!==logGen)return;const pre=$('live-log-text');if(data.attempt_id&&data.attempt_id!==logAttempt){if(logAttempt)pre.textContent+='\n── '+data.phase_id+' ──\n';else pre.textContent='── '+data.phase_id+' ──\n';logAttempt=data.attempt_id;}if(data.text){const atEnd=pre.scrollTop+pre.clientHeight>=pre.scrollHeight-8;pre.textContent+=data.text;if(atEnd)pre.scrollTop=pre.scrollHeight;}logOffset=data.offset;running=data.running;$('live-log-state').textContent=running?'· 진행 중':data.attempt_id?'· 멈춤':'';}catch(e){$('live-log-state').textContent='· 불러오지 못함';}
 if(gen===logGen&&(running||$('live-log').open))logTimer=setTimeout(()=>pollLog(gen,task),document.hidden?10000:running?1000:5000);}
async function watchExecution(id){clearTimeout(execTimer);execGen+=1;execTask=id;gitExec=null;gitShow();resetLog();pollLog(logGen,id);execCursor=0;$('exec-timeline').replaceChildren();$('execution-empty').hidden=true;$('task-detail').hidden=false;$('exec-title').textContent=id+' · 실행 현황';$('exec-cards').replaceChildren();$('exec-actions').replaceChildren();$('execution-retry').hidden=true;$('exec-state').textContent='실행 현황을 불러오는 중…';$('exec-raw').textContent='불러오는 중…';const gen=execGen;api('task?id='+encodeURIComponent(id)).then(raw=>{if(gen===execGen)$('exec-raw').textContent=JSON.stringify(raw,null,2);}).catch(()=>{});await pollExecution(execGen);}
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&execTask&&execTimer){clearTimeout(execTimer);pollExecution(execGen);}});
// T-160: a refusal over changed Git settings in a source repository; the shown settings can be trusted
// here (GIT_SETTINGS_CHANGED), a Git folder other than the approved one only put back (GIT_FOLDER_MOVED).
const gitKinds=new Set(['GIT_SETTINGS_CHANGED','GIT_FOLDER_MOVED']);let gitJob=null,gitExec=null,gitTrusted='';
// Settings names and paths come from the repository: control and bidi characters would hide what they say.
// Blank-looking fillers and stacked marks too; a long name is cut in the middle so its last part (the
// setting that runs, e.g. .helper after a long subsection) stays shown, with … where it was cut.
const gitClean=v=>{const c=Array.from(String(v??'-').replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\u115F\u1160\u3164\uFFA0\u2800]/gu,'?').replace(/\p{M}{3,}/gu,'?'));return c.length>300?c.slice(0,140).join('')+'…'+c.slice(-140).join(''):c.join('');},gitBy={'first-use':'처음 사용','cli':'명령줄','web':'작업실 화면'};
// Trusting hides the banner and its button: the focus goes to the task instead of the page body.
function gitFocus(){if(!$('git-trust-banner').hidden)return;const p=$('primary-action');(!p.hidden&&!p.disabled&&!$('task-actions').hidden?p:$('selected-title')).focus();}
function gitShow(){const r=gitExec||gitJob,banner=$('git-trust-banner');banner.hidden=!r||r.message===gitTrusted;if(banner.hidden)return;if($('git-trust-text').textContent!==r.message)$('git-trust-text').textContent=r.message;$('git-trust-check').hidden=r.kind!=='GIT_SETTINGS_CHANGED';}
async function gitCheck(){const UI=globalThis.DevRosterUI,title='원본 저장소 Git 설정 확인';let rows;try{rows=(await api('git-check')).repositories.filter(r=>r.state!=='same');}catch(e){error(e);return;}
 if(!rows.length){UI.toast('바뀐 Git 설정이 없습니다. 작업을 다시 실행해 보세요.',{type:'info'});return;}
 for(const r of rows){const box=node('div');box.append(node('p','저장소: '+gitClean(r.repository)));
  if(r.state!=='changed'){box.append(node('p',gitClean(r.reason||'Git 설정을 읽지 못했습니다.')));await UI.dialog({title,body:'이 저장소의 Git 설정을 읽지 못해 신뢰할 수 없습니다. 원본 저장소에서 git status로 원인을 확인하세요.',content:box,cancel:'',confirm:'닫기',wide:true});continue;}
  const changed=r.changed||[],list=node('ul');for(const item of changed)list.append(node('li',gitClean(item)));box.append(node('p',`바뀐 항목 ${changed.length}개`),list,node('p',`마지막으로 신뢰한 기록: ${Object.hasOwn(gitBy,r.recorded_by)?gitBy[r.recorded_by]:gitClean(r.recorded_by)} · ${gitClean(r.at)}`));
  const ok=await UI.dialog({title,body:`직접 바꾼 것만 신뢰하세요. 모르는 변경이면 원본 저장소의 Git 폴더(${gitClean(r.common_dir)})에서 되돌린 뒤 다시 실행하세요. 격리 없이 실행된 AI 역할이 바꾼 것일 수 있습니다.`,content:box,confirm:'이 설정 신뢰',danger:true,wide:true});
  if(!ok)continue;
  // The fingerprint with hooks: the dialog listed hook changes too, so only what it showed is trusted.
  try{await api('git-trust',{fingerprint:r.current});const text=$('git-trust-text').textContent;
   // Only a refusal naming this repository's fingerprint is cleared; another repository's stays up.
   // The last "git-trust <fingerprint>" is the refusal's own; the changed names before it are the repository's.
   const named=[...text.matchAll(/git-trust ([0-9a-f]{16})\)/g)].at(-1)?.[1];
   if(named&&[r.current,r.current_without_hooks].includes(named))gitTrusted=text;gitShow();gitFocus();UI.toast('신뢰했습니다. 작업을 다시 실행하세요.',{type:'success'});}catch(e){UI.toast(e.message||'신뢰하지 못했습니다. Git 설정을 다시 확인하세요.',{type:'error'});}
 }}
function history(jobs){const done=jobs.find(job=>!['running','queued'].includes(job.state));gitJob=done?.state==='failed'&&gitKinds.has(done.kind)?{kind:done.kind,message:done.error}:null;gitShow();$('history').replaceChildren();if(!jobs.length){$('history').append(node('p','실행 이력이 없습니다.'));return;}for(const job of jobs){const article=node('article',undefined,'job'),line=node('div',undefined,'job-line');line.append(node('strong',job.operation),node('span',states[job.state]||job.state,'state'),node('span',job.task_id||''),node('small',new Date(job.created_at*1000).toLocaleString()));if(['running','queued'].includes(job.state)){const button=node('button','실행 요청 취소');button.addEventListener('click',async()=>{button.disabled=true;try{await api('cancel',{id:job.id});await refresh();}catch(e){error(e);button.disabled=false;}});line.append(button);}article.append(line);const details=node('details'),summary=node('summary','결과 · '+job.id),pre=node('pre',JSON.stringify(job.result||{error:job.error||'진행 중',code:job.code},null,2));details.append(summary,pre);article.append(details);if(job.state==='completed'&&['backup.inspect','backup.restore'].includes(job.operation)&&job.result?.manifest){const download=node('button','검증 manifest 내려받기');download.type='button';download.addEventListener('click',()=>{const url=URL.createObjectURL(new Blob([JSON.stringify(job.result.manifest,null,2)],{type:'application/json'})),link=node('a');link.href=url;link.download=job.id+'-manifest.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});article.append(download);}$('history').append(article);}}
async function refresh(){if(pollBusy)return;pollBusy=true;try{const [jobs,tasks]=await Promise.all([api('history'),api('tasks')]);history(jobs.jobs);const prep=typeof tasks.preparation_mode==='boolean'&&tasks.preparation_mode!==!!context.preparation_mode;if(prep){context.preparation_mode=tasks.preparation_mode;$('workspace').textContent=$('workspace').textContent.replace(/ · 준비 모드$/,'')+(context.preparation_mode?' · 준비 모드':'');}taskTable(tasks);if(prep){if(aiBlocked())invalidate();blockState();if(selectedTask)renderActions(selectedTask);}}finally{pollBusy=false;}}
$('git-trust-check').addEventListener('click',gitCheck);$('task-filter').addEventListener('input',renderTasks);$('task-operation').addEventListener('change',()=>{pinned=true;choose(catalog.find(o=>o.id===$('task-operation').value),selectedTask?.id);});$('execution-retry').addEventListener('click',()=>watchExecution(execTask).catch(error));$('filter').addEventListener('input',renderCatalog);$('refresh').addEventListener('click',()=>refresh().catch(error));$('ready-run-open').addEventListener('click',event=>readyRun.open(event.currentTarget));$('live-log').addEventListener('toggle',()=>{if($('live-log').open&&execTask){clearTimeout(logTimer);pollLog(logGen,execTask);}});$('quick-fix').addEventListener('click',()=>{const op=catalog.find(o=>o.id==='task.quick');if(!op)return;selectedTask=null;renderTasks();choose(op);showEditor(true);$('task-actions').hidden=true;$('selected-id').textContent='새 작업';$('selected-title').textContent='빠른 수정';$('selected-state').textContent='설명과 모듈을 입력하면 설계·계획 승인과 실행을 한 번의 확인으로 진행합니다.';$('operation-editor').focus();});
$('primary-action').addEventListener('click',()=>startAction($('primary-action').dataset.action));$('more-actions').addEventListener('click',event=>openTaskMenu(event.currentTarget));$('action-result-close').addEventListener('click',()=>{closeResult();$('more-actions').focus();});
$('form').addEventListener('submit',async e=>{
 e.preventDefault();if(!selected||submitting)return;if(aiBlocked()){error(new Error(preparationReason));return;}
 invalidate();const generation=inputGeneration,request=++previewRequest,input=payload();
 if(!previewRetry)previewRetried=false;previewRetry=false;previewPending=true;
 $('preview-button').disabled=true;$('error').hidden=true;
 try{
  const value=await api('preview',input);
  if(generation!==inputGeneration||request!==previewRequest||JSON.stringify(input)!==JSON.stringify(payload()))return;
  checked={...input,preview_digest:value.preview_digest,request_id:crypto.randomUUID()};
  $('preview-summary').replaceChildren(node('p',value.label),node('p','프로젝트: '+value.project),...value.notes.map(t=>node('p',t)));
  if(value.cost_guard){const line=node('p',value.cost_guard,value.cost_guard_warn?'preview-warning':undefined);if(value.cost_guard_warn)line.setAttribute('role','note');$('preview-summary').append(line);}  // T-116
  for(const text of [value.price_warning,value.trust_warning,value.sandbox_warning]){if(!text)continue;const warn=node('p',text,'preview-warning');warn.setAttribute('role','note');$('preview-summary').append(warn);}
  if(value.quick_fix){const design=node('pre',value.quick_fix.design,'quick-fix-design');$('preview-summary').append(node('h4','만들어질 설계 문서'),design);}
  $('preview-detail').textContent=JSON.stringify(value,null,2);$('preview').hidden=false;$('preview').tabIndex=-1;$('preview').focus();$('execute').disabled=false;
 }catch(e){if(generation===inputGeneration&&request===previewRequest)error(e);}
 finally{if(request===previewRequest){previewPending=false;$('preview-button').disabled=aiBlocked();}}
});
$('preview-cancel').addEventListener('click',()=>{const kept=notePending;invalidate();if(kept)globalThis.DevRosterUI?.toast(NOTE_KEPT,{type:'info'});($('primary-action').hidden||$('task-actions').hidden?$('operation-editor'):$('primary-action')).focus();});
$('execute').addEventListener('click',async()=>{
 if(!checked||submitting)return;if(aiBlocked()){invalidate();error(new Error(preparationReason));return;}
 const current=payload();
 if(JSON.stringify(current)!==JSON.stringify({operation:checked.operation,fields:checked.fields,options:checked.options})){invalidate();error(new Error('입력 내용이 바뀌었습니다. 입력·범위를 다시 확인해주세요.'));return;}
 const confirmed=checked;submitting=true;notePending=false;$('execute').disabled=true;
 try{const job=await api('submit',confirmed);$('result').textContent='실행 요청이 등록되었습니다: '+job.id+'\n실행 이력에서 진행과 결과를 확인할 수 있습니다.';globalThis.DevRosterUI?.toast('실행 요청을 등록했습니다. 진행은 실행 현황에서 확인할 수 있습니다.',{type:'success'});$('result').closest('details').open=true;invalidate();await refresh();}
 catch(e){error(e);}
 finally{submitting=false;$('execute').disabled=!checked;}
});
$('doctor-run')?.addEventListener('click',async event=>{const UI=globalThis.DevRosterUI,button=event.currentTarget;
 const run=async()=>{const response=await fetch('/api/doctor',{cache:'no-store'});const data=await response.json();if(!response.ok)throw new Error(data.error||'환경 진단에 실패했습니다.');return data;};
 try{const data=UI?await UI.busy(button,run):await run();const failed=Number(data.failed||0),warnings=Number(data.warnings||0);
  UI?.toast(failed||warnings?'실패 '+failed+'개 · 주의 '+warnings+'개 — 프로젝트 설정의 준비 상태에서 항목별로 확인하세요.':'Git·AI 실행 도구·작업 공간에 문제가 없습니다.',{type:failed?'error':warnings?'info':'success',title:'환경 진단을 마쳤습니다',action:failed||warnings?{label:'준비 상태 열기',run:()=>{location.href='/setup';}}:null});}
 catch(e){UI?.toast(UI.errorMessage(e),{type:'error',title:'환경 진단을 하지 못했습니다'});}
});
(async()=>{try{const data=await api('bootstrap');token=data.token;catalog=data.catalog.operations;for(const op of catalog.filter(o=>o.fields&&o.id.startsWith('task.'))){const option=node('option',op.label);option.value=op.id;$('task-operation').append(option);}context=data.context||{};$('workspace').textContent=data.workspace+(context.preparation_mode?' · 준비 모드':'');for(const link of data.catalog.links.filter(link=>['studio','setup'].includes(link.label))){const a=node('a',({studio:'기획·화면 검토',setup:'프로젝트 설정',workflow:'워크플로',integration:'연결',source:'소스 탐색',figma:'Figma 참조',stitch:'Stitch 참조',dashboard:'작업 현황',init:'프로젝트 준비'})[link.label]||link.label,'link');a.href=context.preparation_mode&&link.label==='setup'?'/setup#ai':link.route;$('links').append(a);}renderCatalog();taskTable(data.tasks);history(data.jobs);const params=new URLSearchParams(location.search);const rawHash=(/(?:^#|&)task=([^&]*)/.exec(location.hash)||[])[1];let hashTask='';if(rawHash){try{hashTask=decodeURIComponent(rawHash.replace(/\+/g,' '));}catch{hashTask='';}}const requested=params.get('task')||params.get('task_id')||hashTask,op=catalog.find(o=>o.id===params.get('operation'));choose(op||catalog.find(o=>o.id==='task.run'));const linked=requested?taskRows.find(t=>t.id===requested):null;if(linked){selectTask(linked,false);if(op){choose(op,op.id.startsWith('task.')?linked.id:null);pinned=true;}if(params.get('panel')==='steps')focusSteps();}else if(requested){const notice=$('task-link-notice');notice.textContent='요청한 작업 '+requested+'을(를) 이 작업 공간의 목록(처음 100개)에서 찾지 못했습니다. 검색하거나 목록에서 고르세요.';notice.hidden=false;}else if(!params.has('operation')&&taskRows.length)selectTask(taskRows[0],false);for(const field of selected.fields){const el=$('field-'+field.name);if(!el)continue;if(field.name==='task_id'&&requested){el.value=requested;continue;}if(params.has(field.name))el.value=params.get(field.name);}if(params.has('operation')){showEditor(true);pinned=true;}setInterval(()=>refresh().catch(error),3000);}catch(e){error(e);}})();
