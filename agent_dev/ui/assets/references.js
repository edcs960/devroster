'use strict';
// Readable failure text: network/parse errors become a Korean hint, server messages pass through.
  const errText = error => globalThis.DevRosterUI ? globalThis.DevRosterUI.errorMessage(error) : (error?.message || String(error));
const $=id=>document.getElementById(id);let token='',connections=[],projects=[],selectedReference='';
// T-24 U10 K24: what each apply acts on is read once and kept (project id + version), so an
// apply never lands on a version the page did not show. targetGen drops answers for an older
// planning-project choice; busy blocks a second apply while one runs.
let profile=null,attachTarget=null,targetGen=0,targetLoad=0,busy=false,approveReady=false,profileGen=0,approvedGen=0;
function node(tag,text){const n=document.createElement(tag);n.textContent=text;return n;}
async function api(action,payload){const response=await fetch('/api/design-references/'+action,payload===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify(payload)});const data=await response.json();if(!response.ok){const failure=Error(data.error);failure.status=response.status;throw failure;}return data;}
function notice(text,error=false){$('notice').textContent=text;$('notice').classList.toggle('error',error);}
// Success is a toast (T-24 K27); the status line keeps errors.
function done(text){notice('');if(globalThis.DevRosterUI)globalThis.DevRosterUI.toast(text);else notice(text);}
function syncSelection(){
 const chosen=document.querySelectorAll('input[name=reference]:checked').length>0;
 $('attach').disabled=busy||!chosen||!attachTarget;
 $('attach').title=!chosen?'목록에서 참고 자료를 선택해주세요.':!$('project').value?'Studio에서 기획 프로젝트를 먼저 만들어주세요.':!attachTarget?'기획 프로젝트 정보를 불러오는 중입니다.':'';
 $('apply-profile').disabled=busy||!chosen||!profile;
 $('apply-profile').title=!chosen?'목록에서 참고 자료를 선택해주세요.':!profile?'프로젝트 설정을 먼저 저장해주세요.':'';
 if(approveReady)syncApprove();  // the approve part of the page is set up further below
}
$('references').addEventListener('change',syncSelection);$('project').addEventListener('change',()=>selectProject());syncSelection();
function showReference(row){selectedReference=row.id;showApproveTarget(row);const view=$('reference-detail-view');view.replaceChildren(node('h2',row.locator.provider+' · '+(row.locator.file_key||row.locator.project_id)),node('p','조회 '+new Date(row.fetched_at*1000).toLocaleString()),node('p','출처 digest '+row.source_digest),node('h3','참고 자료 내용 · 읽기 전용'),node('pre',JSON.stringify(row.content,null,2)));for(const card of $('references').children)card.dataset.selected=String(card.dataset.referenceId===row.id);}
async function load(){const gen=++profileGen;const data=await api('bootstrap');token=data.token;connections=data.connections;$('connection').replaceChildren(...connections.map(row=>{const o=node('option',row.name+' · '+(row.state==='ready'?'읽기 준비됨':'검사 필요'));o.value=row.id;return o;}));if(!connections.length){const o=node('option','등록된 Stitch·Figma 연결 없음');o.value='';$('connection').append(o);}$('connection').disabled=!connections.length;$('reference-read').disabled=!connections.length;$('reference-empty-reason').hidden=!!connections.length;const area=$('references');area.replaceChildren();if(!data.references.some(r=>r.id===selectedReference)){selectedReference='';$('reference-detail-view').replaceChildren(node('h2','선택한 자료 상세'),node('p','목록에서 자료를 선택하면 원본 근거를 확인할 수 있습니다.'));}if(!data.references.length)area.append(node('p','보관된 자료가 없습니다. 연결을 준비하고 파일·화면을 읽어주세요.'));for(const row of data.references){const card=node('article','');card.className='card';const label=node('label','');const check=node('input','');check.type='checkbox';check.value=row.id;check.name='reference';label.append(check,node('span',' '+row.locator.provider+' · '+(row.locator.file_key||row.locator.project_id)));const line=node('div','');line.className='reference-row';const select=node('button','상세 보기');select.type='button';select.className='secondary';line.append(label,select);card.append(line,node('p','출처 '+row.source_digest.slice(0,12)+' · '+new Date(row.fetched_at*1000).toLocaleString()));select.onclick=()=>showReference(row);card.dataset.referenceId=row.id;card.dataset.selected=String(row.id===selectedReference);const details=node('details','');details.append(node('summary','참고 자료 내용 (읽기 전용)'));const pre=node('pre',JSON.stringify(row.content,null,2));details.append(pre);area.append(card);if(!selectedReference||selectedReference===row.id)showReference(row);}if(gen===profileGen){profile=data.profile||null;renderProfile();}const response=await fetch('/api/studio/bootstrap');const studio=await response.json();projects=studio.projects||[];const previous=$('project').value;$('project').replaceChildren(...projects.map(row=>{const o=node('option',row.title);o.value=row.id;return o;}));if(!projects.length){const o=node('option','등록된 기획 프로젝트 없음');o.value='';$('project').append(o);}$('project').disabled=!projects.length;if(projects.some(row=>row.id===previous))$('project').value=previous;loadApproved().catch(error=>notice(errText(error),true));selectProject();}
$('reference-form').onsubmit=async event=>{event.preventDefault();try{const row=connections.find(r=>r.id===$('connection').value);if(!row)throw Error('먼저 Stitch·Figma를 연결해주세요.');await api('inspect',{connection_id:row.id,locator:row.provider==='figma'?$('locator').value:{project_id:$('locator').value,screen_id:$('screen').value}});done('원본을 읽어 보관했습니다.');await load();}catch(error){notice(errText(error),true);}};
$('attach').onclick=async()=>{
 const ids=[...document.querySelectorAll('input[name=reference]:checked')].map(n=>n.value);const target=attachTarget,gen=targetGen;
 if(!ids.length||!target||busy)return;
 const yes=globalThis.DevRosterUI?await globalThis.DevRosterUI.confirmAction('기획 프로젝트에 참고 자료를 연결할까요?','“'+target.title+'” 기획 v'+target.version+'에 연결된 참고 자료 '+target.references.length+'개를 선택한 '+ids.length+'개로 바꿉니다. 다음 목업 생성부터 쓰이며, 다시 연결하면 되돌릴 수 있습니다.','연결',{danger:false}):window.confirm('기획 프로젝트에 참고 자료를 연결할까요?');
 if(!yes)return;
 busy=true;syncSelection();
 try{await api('attach',{project_id:target.project_id,version:target.version,ids});done('참고 자료를 연결했습니다. Studio에서 목업을 생성하세요.');}
 catch(error){notice(error.status===409?'기획 프로젝트가 그사이 바뀌었습니다. 바뀐 버전을 다시 읽었으니 확인하고 다시 연결해주세요.':errText(error),true);}
 finally{
  // Whatever was chosen meanwhile, if the written project is the one shown now its version moved:
  // drop the shown one and read it again before unlocking.
  if($('project').value===target.project_id){
   const now=targetGen;attachTarget=null;renderAttachTarget('기획 버전을 다시 읽는 중…');
   await loadTarget(now).catch(error=>{if(now===targetGen){attachTarget=null;renderAttachTarget('기획 프로젝트 정보를 다시 읽지 못했습니다. 다시 불러오기를 눌러주세요.');}notice(errText(error),true);});
  }
  busy=false;syncSelection();
 }
};
$('refresh').onclick=()=>load().catch(error=>notice(errText(error),true));load().catch(error=>notice(errText(error),true));

$('apply-profile').onclick=async()=>{
 const ids=[...document.querySelectorAll('input[name=reference]:checked')].map(n=>n.value);const target=profile;
 if(!ids.length||!target||busy)return;
 const yes=globalThis.DevRosterUI?await globalThis.DevRosterUI.confirmAction('개발 흐름 참고 자료를 바꿀까요?','이 프로젝트 개발 흐름의 기본 참고 자료 '+target.design_references.length+'개를 선택한 '+ids.length+'개로 바꿉니다. 다음 승인 작업부터 고정되며, 다시 설정하면 되돌릴 수 있습니다.','설정',{danger:false}):window.confirm('개발 흐름 참고 자료를 바꿀까요?');
 if(!yes)return;
 busy=true;syncSelection();
 try{await api('apply-profile',{ids,expected_version:target.project_version});done('개발 흐름의 기본 참고 자료를 설정했습니다. 단계별 화면 참고를 선택하고 다음 작업을 승인해주세요.');}
 catch(error){notice(error.status===409?'프로젝트 설정이 그사이 바뀌었습니다. 다시 읽었으니 확인하고 다시 설정해주세요.':errText(error),true);}
 finally{await Promise.all([refreshProfile(),refreshApproved()]);busy=false;syncSelection();}
};

function renderProfile(problem){
 const line=$('profile-target');
 line.textContent=problem||(profile?'대상: 이 프로젝트('+profile.project_id+') 개발 흐름 · 지금 참고 자료 '+profile.design_references.length+'개 · 프로젝트 버전 '+profile.project_version:'프로젝트 설정을 먼저 저장하면 개발 흐름 참고 자료를 정할 수 있습니다.');
}
async function reloadProfile(){const gen=++profileGen;let data;try{data=await api('bootstrap');}catch(error){if(gen!==profileGen)return;throw error;}if(gen!==profileGen)return;profile=data.profile||null;renderProfile();}
// After any write that moves the project version (apply-profile, approve, unapprove) the version
// an apply-profile sends is read again; until then, and if that fails, applying stays off.
async function refreshProfile(){profile=null;renderProfile('프로젝트 버전을 다시 읽는 중…');try{await reloadProfile();}catch(error){profile=null;renderProfile('프로젝트 설정을 다시 읽지 못했습니다. 다시 불러오기를 눌러주세요.');notice(errText(error),true);}}
function renderAttachTarget(problem){
 const line=$('attach-target');
 line.textContent=problem||(attachTarget?'대상: “'+attachTarget.title+'” 기획 v'+attachTarget.version+' · 지금 연결된 참고 자료 '+attachTarget.references.length+'개':$('project').value?'기획 프로젝트 정보를 불러오는 중…':'Studio에서 기획 프로젝트를 먼저 만들어주세요.');
}
async function loadTarget(gen){
 const id=$('project').value;if(!id)return;
 // targetLoad: only the newest read of the target applies (a read started before a write may
 // still be on its way after the write).
 const mine=++targetLoad;
 const data=await api('attach-target?project_id='+encodeURIComponent(id));
 if(gen!==targetGen||mine!==targetLoad)return;attachTarget=data;renderAttachTarget();syncSelection();
}
function selectProject(){
 const gen=++targetGen;attachTarget=null;renderAttachTarget();syncSelection();
 loadTarget(gen).catch(error=>{if(gen===targetGen)notice(errText(error),true);});
 loadScreens(gen).catch(()=>{});
}

// T-28 1/3: approved designs. A saved reference becomes the screen to build, frozen when approved.
const UI=globalThis.DevRosterUI;let approvedState={approved:[],project_version:null},studioScreens=null;approveReady=true;
const placeLabel=link=>link.kind==='studio'?link.screen_id+' ('+link.studio_project_id+')':link.value;
function showApproveTarget(row){$('approve-target').textContent='확정할 자료: '+row.locator.provider+' · '+(row.locator.file_key||row.locator.project_id)+(row.locator.node_id?' · 프레임 '+row.locator.node_id:row.locator.screen_id?' · 화면 '+row.locator.screen_id:' · 프레임·화면 미지정(확정 불가)');syncApprove();}
function syncApprove(){$('approve').disabled=busy||!selectedReference||approvedState.project_version===null;}
// The approved list carries the project version approve/unapprove send. After a write that moved
// it, the list is read again before either may run; if that fails, the old version is dropped.
async function refreshApproved(){approvedState={...approvedState,project_version:null};syncApprove();try{await loadApproved();}catch(error){approvedState={...approvedState,project_version:null};syncApprove();notice(errText(error),true);}}
async function loadScreens(gen=targetGen){
 const box=$('approve-studio-screens');box.replaceChildren();studioScreens=null;const id=$('project').value;
 if(!id){box.append(node('p','Studio 기획 프로젝트를 고르면 화면 목록이 나옵니다.'));return;}
 const response=await fetch('/api/studio/project?id='+encodeURIComponent(id));const detail=await response.json();
 if(gen!==targetGen)return;  // another planning project was chosen meanwhile
 const spec=detail.spec;if(!response.ok||!spec?.payload?.screens?.length){box.append(node('p','이 프로젝트에는 아직 확정할 화면 명세가 없습니다.'));return;}
 studioScreens={project:id,revision:spec.revision};
 for(const screen of spec.payload.screens){const label=node('label','');const check=node('input','');check.type='checkbox';check.name='approve-screen';check.value=screen.id;label.append(check,node('span',screen.id+' · '+screen.title));box.append(label);}
}
function screenLinks(){
 const links=[...document.querySelectorAll('input[name=approve-screen]:checked')].map(n=>({kind:'studio',studio_project_id:studioScreens.project,spec_revision:studioScreens.revision,screen_id:n.value}));
 for(const name of $('approve-names').value.split(',').map(v=>v.trim()).filter(Boolean))links.push({kind:'name',value:name});
 return links;
}
function approvedCard(row){
 const card=node('article','');card.className='card approved-item';
 if(row.error){card.append(node('h3','확인할 수 없는 확정 디자인'),node('p',row.error));return card;}
 card.append(node('h3',row.provider+' · '+(row.locator.file_key||row.locator.project_id)));
 const shot=row.assets.find(a=>a.media_type.startsWith('image/'));
 if(shot){const img=document.createElement('img');img.alt='확정 디자인 화면 이미지';UI.blobImage(img,'/api/design-references/asset?name='+encodeURIComponent(shot.name));card.append(img);}
 else card.append(node('p','화면 이미지를 받지 못했습니다. 구조 정보만 고정했습니다.'));
 card.append(node('p','연결 화면: '+row.screens.map(placeLabel).join(', ')),node('p','확정 '+new Date(row.approved_at*1000).toLocaleString()+' · 내용 '+row.content_digest.slice(0,12)));
 if(row.note)card.append(node('p','메모: '+row.note));
 for(const warning of row.warnings)card.append(node('p','주의: '+warning.message));
 const html=row.assets.find(a=>a.kind==='html');if(html){const link=node('a','HTML 코드 받기(텍스트)');link.href='#';link.className='text-link';link.onclick=async event=>{event.preventDefault();if(link.getAttribute('aria-busy')==='true')return;link.setAttribute('aria-busy','true');try{await UI.download('/api/design-references/asset?name='+encodeURIComponent(html.name),'design-'+html.name.slice(0,12)+'.html.txt');}catch(error){notice(errText(error),true);}finally{link.removeAttribute('aria-busy');}};card.append(link);}
 const state=node('p','');state.setAttribute('role','status');const actions=node('div','');actions.className='actions';
 const check=node('button','원본 변경 확인');check.type='button';check.className='secondary sm';
 check.onclick=async()=>{check.disabled=true;state.textContent='확인 중…';try{const result=await api('check',{approval_id:row.id});state.textContent=result.state==='same'?'원본이 확정 때와 같습니다.':result.state==='changed'?'원본이 바뀌었습니다. 다시 가져와 확정해야 개발에 반영됩니다.':'확인할 수 없습니다: '+result.message;}catch(error){state.textContent=errText(error);}finally{check.disabled=false;}};
 const release=node('button','확정 해제');release.type='button';release.className='ghost sm';
 release.onclick=async()=>{if(busy||approvedState.project_version===null)return;const yes=UI?await UI.confirmAction('확정을 해제할까요?','이 디자인은 다음 작업부터 확정 디자인으로 쓰이지 않습니다. 확정 기록과 이미지는 근거로 남습니다.','확정 해제'):window.confirm('확정을 해제할까요?');if(!yes)return;try{busy=true;syncSelection();try{await api('unapprove',{approval_id:row.id,expected_version:approvedState.project_version});done('확정을 해제했습니다.');await refreshApproved();}finally{await refreshProfile();busy=false;syncSelection();}}catch(error){notice(errText(error),true);}};
 actions.append(check,release);card.append(state,actions);return card;
}
async function loadApproved(){
 const gen=++approvedGen;let data;
 try{const response=await fetch('/api/design-references/approved');data=await response.json();if(!response.ok)throw Error(data.error);}
 catch(error){if(gen!==approvedGen)return;throw error;}  // an older request's failure changes nothing
 if(gen!==approvedGen)return;approvedState=data;
 const area=$('approved');area.querySelectorAll('img').forEach(UI.releaseImage);area.replaceChildren();$('approved-count').textContent=data.approved.length+'개';
 if(!data.approved.length)area.append(node('p','확정 디자인이 없습니다. 참고 자료의 상세 보기에서 확정할 수 있습니다.'));
 for(const row of data.approved)area.append(approvedCard(row));syncApprove();
}
$('approve').onclick=async()=>{
 if(busy)return;
 $('approve-error').textContent='';let locked=false;
 try{
  if(!selectedReference)throw Error('목록에서 확정할 자료를 골라주세요.');
  const links=screenLinks();if(!links.length){$('approve-error').textContent='연결할 화면을 고르거나 이름을 입력해주세요.';return;}
  const yes=UI?await UI.confirmAction('확정 디자인으로 지정할까요?','원본을 다시 읽어 지금 내용과 화면 이미지를 고정합니다. 연결한 화면 '+links.length+'개는 개발 단계에서 이 디자인을 그대로 따릅니다.','확정',{danger:false}):window.confirm('확정 디자인으로 지정할까요?');if(!yes)return;
  // Locked from the request until the approved list and the profile are read again.
  locked=busy=true;syncSelection();$('approve').setAttribute('aria-busy','true');
  await api('approve',{id:selectedReference,screens:links,note:$('approve-note').value,expected_version:approvedState.project_version});
  done('확정 디자인으로 지정했습니다.');$('approve-note').value='';$('approve-names').value='';
  for(const check of document.querySelectorAll('input[name=approve-screen]:checked'))check.checked=false;
  await Promise.all([refreshApproved(),refreshProfile()]);
 }catch(error){$('approve-error').textContent=errText(error);}
 finally{$('approve').removeAttribute('aria-busy');if(locked)busy=false;syncSelection();}
};
