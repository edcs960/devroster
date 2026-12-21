'use strict';
// Readable failure text: network/parse errors become a Korean hint, server messages pass through.
  const errText = error => globalThis.DevRosterUI ? globalThis.DevRosterUI.errorMessage(error) : (error?.message || String(error));
const jsonInput=(text,label)=>{try{return JSON.parse(text);}catch{throw Error('JSON 형식이 올바르지 않습니다('+label+'). 고친 뒤 다시 시도하세요.');}};
const $ = id => document.getElementById(id);
let token = '', catalog = [], connections = [], selected = null, reading = null, editorOrigin = null;
const states = {configured:'설정됨 · 검사 필요',ready:'실제 읽기 성공',partial:'목록 확인 · 읽기 검사 필요',auth_required:'인증 필요',installation_required:'설치 필요',approval_required:'실행 확인 필요',error:'연결 오류',disabled:'비활성화'};
const groups = {docs:'문서·라이브러리',github:'코드·PR',design:'화면·디자인 참고',browser:'브라우저 검증',tasks:'요구사항·업무',database:'데이터베이스 조회',observability:'오류·운영 로그',security:'보안 검사',deployment:'배포 상태',web:'웹 자료 수집',code:'코드 심볼 탐색',context:'긴 자료 검색·발췌',graph:'코드 관계 그래프',bridge:'로컬 MCP 관리',analysis:'앱·바이너리 분석'};
function notice(message,error=false){$('notice').textContent=message;$('notice').classList.toggle('error',error);}
// Success is a toast (T-24 K27); the status line keeps errors and check results.
function done(message){notice('');if(globalThis.DevRosterUI)globalThis.DevRosterUI.toast(message);else notice(message);}
async function api(action, data){const response=await fetch('/api/integrations/'+action, data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify(data)});const body=await response.json();if(!response.ok){const failure=Error(body.error||'요청 실패');failure.status=response.status;throw failure;}return body;}
function el(tag,text,cls){const node=document.createElement(tag);if(text)node.textContent=text;if(cls)node.className=cls;return node;}
function button(text,action){const b=el('button',text,'secondary');b.addEventListener('click',async()=>{try{const pending=action();if(pending&&typeof pending.then==='function'){b.disabled=true;await pending;}}catch(error){notice(errText(error),true);}finally{b.disabled=false;}});return b;}
async function load(){const data=await api('bootstrap');token=data.token;catalog=data.catalog;connections=data.connections;render();}
function render(){const area=$('connections');area.replaceChildren();if(!connections.length)area.append(el('div','아직 연결한 도구가 없습니다. 아래 도구에서 “연결 설정”을 선택하세요.','empty'));for(const row of connections){const card=el('article',null,'card');card.dataset.id=row.id;const blocked=row.shared_state&&SHARED_BLOCK[row.shared_state];card.append(el('h3',row.name),el('span',blocked||states[row.state]||row.state,'badge '+(blocked?'danger':row.state)));if(row.shared)card.append(el('span','공통 연결 '+row.shared.connection_id+' v'+row.shared.version,'badge info shared'));card.append(el('p',row.message||`${row.provider} · 자료 범위 ${row.scopes.length}개`));const actions=el('div',null,'actions');actions.append(button('설정',()=>edit(catalog.find(p=>p.id===row.provider),row)),button('목록 확인',async()=>{const result=await api('check',{id:row.id});notice(result.message);await load();}),button('실제 읽기',()=>read(row)),button('인증',async()=>{const result=await api('auth',{id:row.id,redirect_uri:location.origin.replace('localhost','127.0.0.1')+'/api/integrations/callback'});window.open(result.authorization_url,'_blank','noopener');notice('새 창에서 인증한 뒤 목록을 다시 검사해주세요.');}),button('비활성화',async()=>{await api('disable',{id:row.id});await load();}));if(row.launch_approved===false)actions.prepend(button('실행 확인',()=>confirmLaunch(row)));if(row.last_read_digest)actions.append(button('읽은 자료 보기',async()=>{const data=await api('artifact?id='+encodeURIComponent(row.id)+'&digest='+encodeURIComponent(row.last_read_digest));$('artifact-content').textContent=JSON.stringify(data,null,2);$('artifact-view').showModal();}));card.append(actions);area.append(card);}renderCatalog();}
// safe-anything warnings on the launch command (T-63): warnings only, the tool's fixed rule text, as text.
const SCAN_SEVERITY={critical:'매우 높음',high:'높음',medium:'중간',low:'낮음'};
async function scanFacts(row,fact){let scan=null;try{scan=await api('launch-scan?id='+encodeURIComponent(row.id));}catch(e){fact('보안 검사(safe-anything)','검사 결과를 받지 못했습니다(실행 확인에는 영향 없음).');return;}
  const findings=scan.findings||[];fact('보안 검사(safe-anything)',`${scan.state}`+(scan.state==='완료'||scan.state==='부분 검사'?` · 경고 ${findings.length}건`:'')+(scan.reason?` — ${scan.reason}`:'')+' · 경고만 보여 주며 허용을 막지 않습니다. 경고가 없어도 안전하다는 판정은 아닙니다.');
  const excluded=Object.entries(scan.excluded||{}).map(([k,v])=>`${k} ${v}`);if(excluded.length)fact('검사에서 뺀 것',excluded.join(', '));
  for(const f of findings.slice(0,20))fact(`${SCAN_SEVERITY[f.severity]||f.severity} · ${f.rule}`,(f.message||'')+(f.fix?' 고치는 방법: '+f.fix:''));
  if(findings.length>20)fact('그 밖의 경고',`외 ${findings.length-20}건`);}
// What the server will run with (T-125): isolated by default; a container or Windows runs as before.
function isolationText(iso){iso=iso||{};if(iso.state==='container')return '격리 불가(컨테이너) — '+(iso.reason||'');if(iso.state==='none')return '격리 없이 실행 — '+(iso.reason||'');if(iso.state!=='planned')return '';return (iso.mode==='require'?'격리해서 실행(격리할 수 없으면 실행하지 않음)':'격리해서 실행(격리 도구가 없으면 격리 없이)')+' · 자기 캐시·임시 폴더에만 쓰고 비밀 경로는 읽지 않음 · '+(iso.network?'네트워크 허용':'네트워크 차단(이 컴퓨터의 다른 서버 포함)');}
// A stdio server starts only after the user saw the exact program, arguments and environment names.
async function confirmLaunch(row){const launch=await api('launch?id='+encodeURIComponent(row.id));if(!launch.found){notice('MCP 실행 파일을 찾을 수 없습니다. 먼저 설치하거나 연결 설정의 실행 명령을 확인하세요.',true);return;}if(launch.blocked||launch.problem){notice(launch.blocked||launch.problem,true);return;}const facts=el('dl',null,'launch-facts');const fact=(label,value)=>facts.append(el('dt',label),el('dd',value||'(없음)'));if(launch.content_changed)fact('다시 확인하는 이유','확인한 뒤 실행 파일이나 스크립트 내용이 바뀌었습니다(업데이트·교체). 직접 바꾼 것이 맞는지 확인하세요.');fact('실행 파일',launch.executable);if(launch.real_path&&launch.real_path!==launch.executable)fact('실제 위치',launch.real_path);fact('내용 지문',launch.fingerprint);for(const [path,sha] of launch.scripts||[])fact('스크립트 '+path,sha);fact('인수',launch.arguments.length?JSON.stringify(launch.arguments):'');fact('전달할 환경변수 이름',launch.environment_keys.join(', '));fact('격리',isolationText(launch.isolation));await scanFacts(row,fact);const ok=await globalThis.DevRosterUI.dialog({title:row.name+' 실행 확인',body:'이 연결을 검사하거나 자료를 읽을 때 아래 프로그램이 이 컴퓨터에서 내 권한으로 실행됩니다. 직접 설치한 MCP 서버가 맞는지 확인하세요. 명령이나 실행 파일·스크립트 내용이 바뀌면 다시 확인합니다. 그 스크립트가 불러오는 다른 파일과 실행기가 프로젝트에서 스스로 찾아 읽는 파일은 확인하지 않습니다.',confirm:'확인하고 허용',cancel:'취소',danger:true,tone:'warning',content:facts});if(!ok)return;await api('approve-launch',{id:row.id,digest:launch.digest});done('실행 명령을 확인했습니다. 목록 확인을 진행하세요.');await load();}
function renderCatalog(){const area=$('catalog');area.replaceChildren();const term=$('search').value.toLowerCase();const grouped=new Map();for(const item of catalog.filter(p=>(p.name+' '+(groups[p.group]||'')).toLowerCase().includes(term))){if(!grouped.has(item.group))grouped.set(item.group,[]);grouped.get(item.group).push(item);}// Every tool is visible at once as a row; the category is a label, not a closed folder.
const list=el('ul',null,'catalog-list');for(const [key,items] of grouped){for(const item of items){const row=el('li',null,'catalog-row');const name=el('div',null,'catalog-name');name.append(el('strong',item.name),el('span',item.transport==='stdio'?'로컬 실행 파일 설치가 필요합니다.':'외부 계정·자료 접근 권한을 연결합니다.'));row.append(name,el('span',groups[key]||key,'catalog-group-tag'),el('span',item.transport==='stdio'?'로컬 실행':'원격 연결','catalog-transport'),button('연결 설정',()=>edit(item)));list.append(row);}}if(grouped.size)area.append(list);if(!grouped.size)area.append(el('p','일치하는 도구가 없습니다. 검색어를 바꿔주세요.','empty'));}

function edit(item,row=null){editorOrigin=document.activeElement;selected={item,row};$('dialog-title').textContent=item.name+' 연결';$('description').textContent=(groups[item.group]||'외부 도구')+' · '+(item.supported_client_only?'제공자가 승인한 MCP 클라이언트만 사용 가능합니다. Figma는 REST 연결도 지원합니다.':'등록한 자료 범위 안에서 허용된 기능만 사용합니다.');$('conn-id').value=row?.id||item.id;$('conn-id').readOnly=!!row;$('conn-name').value=row?.name||item.name;$('transport').value=row?.transport||item.transport;$('scopes').value=(row?.scopes||[]).join('\n');$('credential').value=row?.credential_ref||'';$('endpoint').value=row?.endpoint||item.endpoint;$('command').value=JSON.stringify(row?.command||item.command);$('bound').value=JSON.stringify(row?.bound_arguments||{},null,2);$('env-keys').value=(row?.environment_keys||[]).join(',');$('oauth-id').value=row?.oauth_client_id||'';$('supported').checked=!!row?.supported_client;$('network').checked=row?row.network===true:item.network===true;$('local').checked=!!row?.local;$('token-mode').value=row?.token_mode||'balanced';$('official').href=item.documentation;$('connection-placeholder').hidden=true;if(matchMedia('(min-width:901px)').matches)$('editor').show();else $('editor').showModal();$('conn-name').focus({preventScroll:true});}
function closeEditor(){$('editor').close();$('connection-placeholder').hidden=false;editorOrigin?.focus({preventScroll:true});}
$('editor').addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();closeEditor();}});
$('config-form').addEventListener('submit',async event=>{event.preventDefault();try{const config={id:$('conn-id').value,provider:selected.item.id,name:$('conn-name').value,transport:$('transport').value,scopes:$('scopes').value.split('\n').map(s=>s.trim()).filter(Boolean),credential_ref:$('credential').value,endpoint:$('endpoint').value,command:jsonInput($('command').value,'실행 명령'),bound_arguments:jsonInput($('bound').value,'고정 자료 인수'),environment_keys:$('env-keys').value.split(',').map(s=>s.trim()).filter(Boolean),oauth_client_id:$('oauth-id').value,supported_client:$('supported').checked,network:$('network').checked,local:$('local').checked,token_mode:$('token-mode').value,enabled:true};await api('configure',{config,expected_version:selected.row?.version||0});$('editor').close();done('설정을 저장했습니다. 목록 확인과 실제 읽기 검사를 진행하세요.');await load();}catch(error){notice(errText(error),true);}});
function read(row){reading=row;$('read-scope').replaceChildren(...row.scopes.map(s=>{const o=el('option',s);o.value=s;return o;}));$('read-operation').replaceChildren(...Object.keys(row.operations).map(s=>{const o=el('option',s);o.value=s;return o;}));$('read-arguments').value=JSON.stringify(row.bound_arguments||{},null,2);showSchema();$('reader').showModal();}
function showSchema(){const op=reading?.operations[$('read-operation').value];$('schema').textContent=JSON.stringify(reading?.tool_schemas?.[op?.tool]||{안내:'먼저 목록을 확인하면 필수 입력값을 볼 수 있습니다.'},null,2);}
$('read-form').addEventListener('submit',async event=>{event.preventDefault();try{const result=await api('check',{id:reading.id,scope:$('read-scope').value,operation:$('read-operation').value,arguments:jsonInput($('read-arguments').value,'입력값')});notice(result.message);$('reader').close();await load();}catch(error){notice(errText(error),true);}});
$('editor').addEventListener('close',()=>{$('connection-placeholder').hidden=false;editorOrigin?.focus({preventScroll:true});});
$('search').addEventListener('input',renderCatalog);$('cancel').onclick=closeEditor;$('read-cancel').onclick=()=>$('reader').close();$('read-operation').onchange=showSchema;
$('export').onclick=async()=>{try{const data=await api('export');const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));const a=el('a');a.href=url;a.download='integrations.json';a.click();URL.revokeObjectURL(url);}catch(error){notice(errText(error),true);}};
$('import').onchange=async event=>{try{const file=event.target.files[0];if(!file)return;if(file.size>1000000)throw Error('파일은 1MB 이하로 줄여주세요.');const result=await api('import',{document:jsonInput(await file.text(),'가져올 파일')});done(`${result.imported}개 가져왔습니다. 자료 범위와 인증을 다시 연결하세요.`);await load();}catch(error){notice(errText(error),true);}event.target.value='';};
$('artifact-close').onclick=()=>$('artifact-view').close();
load().catch(error=>notice(errText(error),true));

// ---- T-24 U10 K23: use a shared connection (defined in /settings) in this project ----------
// The dialog fixes what it saw: the project row's version it would replace is sent as
// expected_version, never refreshed silently before saving. A conflict keeps the draft and asks
// again after reloading. Shared-definition versions and project-row versions are kept apart.
const SHARED_BLOCK={SHARED_CONNECTION_DISABLED:'공통 연결이 비활성화됨 · 사용할 수 없음',SHARED_CONNECTION_MISSING:'공통 연결 버전을 찾을 수 없음 · 다시 지정 필요'};
let shared={connections:[],credential_keys:[],local:{}},sharedGen=0,binding=null;
async function loadShared(){const gen=++sharedGen;const data=await api('shared');if(gen!==sharedGen)return null;shared=data;renderShared();return data;}
function sharedUses(id){return Object.entries(shared.local).filter(([,row])=>row.shared&&row.shared.connection_id===id).map(([local,row])=>local+' (v'+row.shared.version+')');}
function renderShared(){
  const list=$('shared-list');list.replaceChildren();
  if(!shared.connections.length){const empty=el('li',null,'empty');empty.append(el('span','공통 설정에 등록한 연결이 없습니다. '));const link=el('a','공통 연결 등록');link.href='/settings#connections';empty.append(link);list.append(empty);return;}
  for(const row of shared.connections){
    const latest=row.versions[row.versions.length-1];const item=el('li',null,'shared-row');item.dataset.id=row.connection_id;
    const name=el('div',null,'shared-name');name.append(el('strong',row.connection_id+' · v'+row.latest),el('span',(latest.name||latest.provider)+' · '+latest.provider));
    const uses=sharedUses(row.connection_id);
    item.append(name,el('span',row.enabled?'사용 가능':'비활성화됨','badge '+(row.enabled?'ready':'danger')));
    if(uses.length)item.append(el('span','이 프로젝트: '+uses.join(', '),'shared-uses'));
    const use=el('button','이 프로젝트에서 사용','secondary');use.type='button';use.disabled=!row.enabled;
    if(!row.enabled)use.title='비활성화된 공통 연결은 지정할 수 없습니다.';
    use.addEventListener('click',()=>openBind(row.connection_id));item.append(use);list.append(item);
  }
}
function sharedRow(id){return shared.connections.find(row=>row.connection_id===id);}
function chosenVersion(){const row=sharedRow($('bind-connection').value);return row&&row.versions.find(v=>v.version===Number($('bind-version').value));}
function choices(box,legend,values){const kept=box.querySelector('legend');box.replaceChildren(kept||el('legend',legend));for(const value of values){const label=el('label',null,'check');const input=el('input');input.type='checkbox';input.value=value;input.checked=true;label.append(input,el('span',' '+value));box.append(label);}}
function checked(box){return [...box.querySelectorAll('input:checked')].map(input=>input.value);}
function fillVersion(){
  const version=chosenVersion();if(!version)return;
  choices($('bind-scopes'),'',version.scopes||[]);choices($('bind-operations'),'',version.operations||[]);
  const select=$('bind-credential');const previous=select.value;select.replaceChildren();
  const first=el('option',version.credential_ref?'공통 연결 인증 사용 ('+version.credential_ref+')':'인증 없음 (공통 연결에 인증 이름 없음)');first.value='';select.append(first);
  if(shared.credential_keys.length){const group=document.createElement('optgroup');group.label='이 프로젝트의 비밀값 환경변수';for(const key of shared.credential_keys){const option=el('option',key.name+(key.readable?'':' · 이 컴퓨터에서 읽을 수 없음'));option.value=key.name;option.disabled=!key.readable;group.append(option);}select.append(group);}
  if([...select.options].some(o=>o.value===previous&&!o.disabled))select.value=previous;
  credentialHint();
}
function credentialHint(){
  const version=chosenVersion();const hint=$('bind-credential-hint');hint.replaceChildren();
  if($('bind-credential').value)hint.append(el('span','이 프로젝트 환경변수의 값을 씁니다. 값은 여기 표시하지 않습니다.'));
  else if(version&&version.credential_ref&&!version.credential_saved)hint.append(el('span','공통 인증 값('+version.credential_ref+')이 이 컴퓨터에 아직 없습니다. 지정은 되지만 검사·읽기는 값을 저장한 뒤에 됩니다.'));
  else if(version&&version.credential_ref)hint.append(el('span','공통 연결에 저장한 인증 값을 씁니다.'));
  if(!shared.credential_keys.length||shared.credential_keys.some(key=>!key.readable)){const link=el('a',shared.credential_keys.length?'환경변수 확인':'프로젝트 비밀값 환경변수 추가');link.href='/setup#environment';hint.append(el('span',' '),link);}
}
function localVersion(){const row=shared.local[$('bind-local').value.trim()];return row?row.version:0;}
function overwriteNote(){
  const id=$('bind-local').value.trim();const row=shared.local[id];const note=$('bind-overwrite');
  binding.localVersion=localVersion();
  note.hidden=!row;note.textContent=row?'이 프로젝트에 이미 '+id+' 연결이 있습니다(연결 버전 '+row.version+(row.shared?', 공통 연결 '+row.shared.connection_id+' v'+row.shared.version:', 직접 설정한 연결')+'). 지정하면 이 연결로 바뀝니다.':'';
}
function openBind(id){
  // A request still running keeps its own state: the dialog opens again only after it ends.
  if(binding?.pending){notice('이전 지정 요청을 처리하는 중입니다. 끝난 뒤 다시 열어주세요.',true);return;}
  binding={opener:document.activeElement,sharedId:id,localVersion:0,pending:false};
  const select=$('bind-connection');select.replaceChildren(...shared.connections.filter(row=>row.enabled).map(row=>{const o=el('option',row.connection_id+' (최신 v'+row.latest+')');o.value=row.connection_id;return o;}));
  select.value=id;fillVersions();$('bind-local').value=id;overwriteNote();$('bind-error').hidden=true;
  $('bind-description').textContent='공통 연결의 정의는 그대로 두고, 고른 버전을 이 프로젝트 연결로 고정합니다. 새 공통 버전이 나와도 바뀌지 않으며, 공통 연결을 비활성화하면 바로 막힙니다.';
  $('bind-dialog').showModal();select.focus();
}
function fillVersions(){const row=sharedRow($('bind-connection').value);const select=$('bind-version');select.replaceChildren(...(row?row.versions.slice().reverse():[]).map(v=>{const o=el('option','v'+v.version+(v.version===row.latest?' (최신)':''));o.value=String(v.version);return o;}));fillVersion();}
function bindError(message){$('bind-error').textContent=message;$('bind-error').hidden=!message;}
$('bind-connection').addEventListener('change',()=>{fillVersions();});
$('bind-version').addEventListener('change',fillVersion);
$('bind-credential').addEventListener('change',credentialHint);
$('bind-local').addEventListener('input',overwriteNote);
$('bind-cancel').addEventListener('click',()=>$('bind-dialog').close());
// The list may have been drawn again meanwhile (a conflict reloads it): return to the same row's
// button, else to the shared section's management link.
$('bind-dialog').addEventListener('close',()=>{if(!binding||binding.saved)return;  // after a save, focus goes to the new card
if(binding.opener?.isConnected)return binding.opener.focus({preventScroll:true});const again=[...document.querySelectorAll('#shared-list .shared-row')].find(node=>node.dataset.id===binding.sharedId)?.querySelector('button');(again||document.querySelector('#shared a.button'))?.focus({preventScroll:true});});
$('bind-form').addEventListener('submit',async event=>{
  event.preventDefault();if(!binding||binding.pending)return;
  const version=chosenVersion();const local=$('bind-local').value.trim();const scopes=checked($('bind-scopes'));const operations=checked($('bind-operations'));
  if(!version)return bindError('공통 연결과 버전을 골라주세요.');
  if(!/^[a-zA-Z][a-zA-Z0-9_-]{0,79}$/.test(local))return bindError('연결 ID는 영문자로 시작하고 영문·숫자·_·-만 쓸 수 있습니다.');
  if(!scopes.length)return bindError('자료 범위를 하나 이상 고르세요.');
  if(!operations.length)return bindError('도구를 하나 이상 고르세요.');
  bindError('');
  // Everything sent is fixed here, before the confirmation.
  const payload={local_id:local,connection_id:$('bind-connection').value,version:version.version,scopes,operations,expected_version:binding.localVersion,credential_ref:$('bind-credential').value};
  const facts=el('dl',null,'launch-facts');const fact=(label,value)=>facts.append(el('dt',label),el('dd',value));
  fact('공통 연결',payload.connection_id+' v'+payload.version);fact('이 프로젝트 연결 ID',local+(binding.localVersion?' (기존 연결을 바꿈)':' (새 연결)'));
  fact('자료 범위',scopes.join(', '));fact('도구',operations.join(', '));fact('인증',payload.credential_ref?'이 프로젝트 환경변수 '+payload.credential_ref:(version.credential_ref?'공통 연결 인증 '+version.credential_ref:'없음'));
  if(version.transport==='stdio')fact('실행 확인','지정한 뒤 내 연결 카드의 “실행 확인”에서 실행 명령을 확인해야 검사·읽기가 됩니다.');
  const ok=await globalThis.DevRosterUI.dialog({title:'이 프로젝트에서 공통 연결을 사용할까요?',body:'다시 지정하거나 비활성화해 되돌릴 수 있습니다.',confirm:'지정',cancel:'취소',danger:false,content:facts});
  if(!ok)return;
  const current=binding;current.pending=true;$('bind-submit').disabled=true;
  try{
    await api('shared-bind',payload);
    current.saved=true;if(binding===current)$('bind-dialog').close();done(local+' 연결을 지정했습니다. 목록 확인과 실제 읽기 검사를 진행하세요.');
    await Promise.all([load(),loadShared()]);
    const card=[...document.querySelectorAll('#connections .card')].find(node=>node.dataset.id===local);
    card?.querySelector('button')?.focus();
  }catch(error){
    if(binding!==current||!$('bind-dialog').open)notice(errText(error),true);
    else if(error.status===409){
      // Someone changed this project's connection meanwhile: keep the draft, show the latest.
      await loadShared().catch(()=>{});overwriteNote();
      bindError('다른 곳에서 이 프로젝트 연결이 바뀌었습니다. 바뀐 내용을 확인하고 다시 지정해주세요.');
    }else bindError(errText(error));
  }finally{current.pending=false;if(binding===current)$('bind-submit').disabled=false;}
});
loadShared().catch(error=>notice(errText(error),true));
