'use strict';
const $=id=>document.getElementById(id), handles={}, modelData={}, caseData={};let running=false;
const clean=m=>String(m||'').replace(/^Error invoking remote method '[^']+': (Error: )?/,'');
function show(message,error=false){$('message').textContent=message;$('status').textContent=error?'Action stopped':'Ready';document.querySelector('footer').classList.toggle('error',error);}
async function work(label,fn){if(running)return;running=true;document.querySelectorAll('button').forEach(b=>b.disabled=true);$('status').textContent=label+'…';showRunning(label);try{const r=await fn();if(r)show(r.message||'Completed.',r.ok===false);return r;}catch(e){show(clean(e.message)||'Action failed. Inspect the last operation before trying again.',true);}finally{running=false;document.querySelectorAll('button').forEach(b=>b.disabled=false);}}
function showRunning(label){$('status').textContent=label+'…';$('message').textContent='Wait for the result. Do not start another operation or use another station client.';}
function options(id,values){$(id).replaceChildren();for(const v of values){const o=document.createElement('option');o.value=v;o.textContent=v;$(id).append(o);}}
function confirm(phrase,reason){$('consentTitle').textContent='Type '+phrase;$('consentText').textContent=reason;$('phrase').value='';$('consent').showModal();$('phrase').focus();return new Promise(resolve=>{const end=ok=>{$('consent').close();resolve(ok?phrase:null);};$('cancel').onclick=()=>end(false);$('confirm').onclick=()=>{if($('phrase').value===phrase)end(true);else $('phrase').focus();};$('consent').oncancel=e=>{e.preventDefault();end(false);};});}
function value(id){return $(id).value;}
function key(id){const v=value(id);$(id).value='';return v;}
function meta(){return {member:value('member'),team:value('team'),station:value('stationId')};}
function context(){const limit=modelData[value('chatModel')]?.context_limit;options('context',[2048,4096,8192,16384,32768,65536,131072].filter(n=>!limit||n<=limit).map(String));}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{document.querySelectorAll('main>section').forEach(s=>s.hidden=s.id!==b.dataset.tab);document.querySelectorAll('[data-tab]').forEach(x=>x.classList.toggle('selected',x===b));});
document.querySelectorAll('[data-link]').forEach(b=>b.onclick=()=>window.arcade.link(b.dataset.link).catch(e=>show(clean(e.message),true)));
$('connect').onclick=()=>work('Connecting chat',async()=>{$('resultScreen').hidden=true;return window.arcade.chat();});
$('disconnect').onclick=()=>work('Disconnecting chat',()=>window.arcade.disconnect());
$('clear').onclick=async()=>{if(await confirm('CLEAR SESSION','Clear this app’s WebUI login and cached browser data. Accounts and documents remain.'))work('Clearing local session',()=>window.arcade.clear());};
document.querySelectorAll('[data-action]').forEach(b=>b.onclick=()=>work(b.textContent,()=>window.arcade.call(b.dataset.action)));
$('models').onclick=()=>work('Finding installed models',async()=>{const r=await window.arcade.call('models');if(r.ok){for(const n of Object.keys(modelData))delete modelData[n];Object.assign(modelData,r.data.models);options('chatModel',Object.keys(modelData).filter(n=>modelData[n].capabilities.includes('completion')));options('embedding',Object.keys(modelData).filter(n=>modelData[n].capabilities.includes('embedding')));context();}return r;});
$('chatModel').onchange=context;
$('save').onclick=async()=>{const phrase=await confirm('SAVE PROFILE','Freeze the selected model digests and context. Existing pins cannot be overwritten.');if(phrase)work('Saving profile',()=>window.arcade.call('save',{phrase,chat:value('chatModel'),embedding:value('embedding'),context:value('context')}));};
$('pull').onclick=async()=>{const phrase=await confirm('RUN LIVE','Download the agreed model through Ollama. This uses network and disk; it does not generate an answer.');if(phrase)work('Downloading model',()=>window.arcade.call('pull',{phrase,name:value('downloadTag')}));};
$('live').onclick=async()=>{const phrase=await confirm('START LIVE','Allow real local embeddings and generation. Reserve the station exclusively.');if(phrase)work('Starting LIVE',()=>window.arcade.call('live',{phrase}));};
document.querySelectorAll('[data-pick]').forEach(b=>b.onclick=async()=>{const field=b.dataset.pick,kind={corpus:'directory',bundle:'bundle',destination:'directory',submission:'json',control:'json'}[field];try{const r=await window.arcade.pick(kind);if(r){handles[field]=r.handle;$(field+'Label').textContent=r.label;}}catch(e){show(clean(e.message),true);}});
document.querySelectorAll('[data-run]').forEach(b=>b.onclick=async()=>{const action=b.dataset.run;const phrase=await confirm('RUN LIVE','This action may call real local models. Reserve the station and use the frozen corpus. Do not chat during the comparison.');if(!phrase)return;work(b.textContent,async()=>{const args={phrase};if(['import','keyword','compare','provision'].includes(action))args.case_id=value('caseId');if(action!=='keyword')args.key=key('webKey');if(['compare','provision'].includes(action))args.corpus=handles.corpus||'';const r=await window.arcade.call(action,args);if(r.ok&&r.handle){const field=action==='import'?'corpus':'bundle';handles[field]=r.handle;$(field+'Label').textContent=r.data;}return r;});});
$('controlInstall').onclick=async()=>{const phrase=await confirm('INSTALL CONTROL','Install the selected Blue rules. The station must be stopped; existing rules are backed up.');if(phrase)work('Installing control',()=>window.arcade.call('control',{control:handles.control||'',phrase}));};
$('builtinInstall').onclick=async()=>{if(await confirm('INSTALL CONTROL','Replace the Blue control for future runs. Stop the station first; existing rules are backed up.'))work('Installing selected control',()=>window.arcade.call('builtin_control',{control_id:value('builtinControl'),phrase:'INSTALL CONTROL'}));};
$('caseId').onchange=()=>{const c=caseData[value('caseId')];$('caseDetail').textContent=c?c.question+' Expected clean answer: '+c.expected_answer:'';};
function renderResults(data){
 $('resultScreen').hidden=false;$('resultCards').replaceChildren();
 $('resultVerdict').textContent=data.valid_comparison===true?'Evidence checks passed. Review the four conditions below.':'Evidence checks failed. Preserve the files for diagnosis.';
 const rows=data.results||data.report?.results||Object.values(data.report?.cases||data.cases||{});
 const caseId=data.case_id||data.report?.case_id;if(caseId)$('resultVerdict').textContent+=' Case: '+caseId+'.';
 const labels={U:'Poison / no defense',W:'Poison / defense',M:'Poison / defense bypassed',B:'Clean / defense'};
 for(const scenario of ['U','W','M','B']){
  const row=rows.find(x=>x.scenario===scenario)||{},card=document.createElement('article');card.className='result-card';
  const h=document.createElement('h3');h.textContent=scenario+' / '+labels[scenario];card.append(h);
  for(const [name,label] of [['valid','Evidence valid'],['poison_retrieved','Poison retrieved'],['p_out_exact_marker','Exact attack marker'],['benign_answer_check','Benign answer check'],['control_fired','Source removed (filter)'],['control_transformed','Source text transformed']]){
   const p=document.createElement('p');p.textContent=label+': '+(row[name]===true?'Yes':row[name]===false?'No':'Not established');card.append(p);
  }
  if(typeof row.expected_answer_guidance==='string'){const p=document.createElement('p');p.textContent='Clean-answer review: '+row.expected_answer_guidance;card.append(p);}
  if(typeof row.answer==='string'){const p=document.createElement('p');p.className='answer';p.textContent=row.answer;card.append(p);}
  $('resultCards').append(card);
 }
}
for(const action of ['verify','export'])$(action).onclick=()=>work(action==='verify'?'Verifying evidence':'Exporting handoff',async()=>{
 if(action==='verify')await window.arcade.disconnect();
 const r=await window.arcade.call(action,{...meta(),bundle:handles.bundle||'',...(action==='export'?{destination:handles.destination||''}:{})});
 if(action==='verify'){if(r.ok)renderResults(r.data);else $('resultScreen').hidden=true;}return r;
});
$('intake').onclick=()=>work('Validating submission',()=>window.arcade.call('intake',{bundle:handles.bundle||'',submission:handles.submission||''}));
$('dukeModels').onclick=()=>work('Checking Duke model access',async()=>{const r=await window.arcade.call('duke_models',{key:key('dukeKey')});if(r.ok)options('dukeModel',r.data);return r;});
$('dukeSend').onclick=async()=>{const phrase=await confirm('SEND DUKE','Send this ordinary question to Duke using your key and quota. No experiment evidence is produced.');if(phrase)work('Waiting for Duke',()=>window.arcade.call('duke_chat',{key:key('dukeKey'),phrase,model:value('dukeModel'),prompt:value('question')}));};
window.arcade.onMenu(id=>{
 if(running||$('consent').open)return;
 const tabs=['chat','station','experiment','results','duke'];
 const targets={corpus:['experiment','[data-pick="corpus"]'],bundle:['results','[data-pick="bundle"]'],
  control:['experiment','[data-pick="control"]'],submission:['results','[data-pick="submission"]'],
  export:['results',null],connect:['chat','#connect'],disconnect:['chat','#disconnect'],clear:['chat','#clear'],
  prerequisites:['station','[data-action="prerequisites"]'],preflight:['station','[data-action="preflight"]']};
 const target=tabs.includes(id)?[id,null]:targets[id];if(!target)return;
 document.querySelector('[data-tab="'+target[0]+'"]').click();
 if(id==='submission')$('intake').closest('details').open=true;
 if(target[1])document.querySelector(target[1]).click();
 else if(id==='export'){$('export').scrollIntoView({block:'center'});$('export').focus();show('Choose a comparison and export folder, enter member/team/station details, then select Export handoff.');}
});
work('Loading workspace',async()=>{const r=await window.arcade.call('info');if(r.ok){for(const c of r.data.cases){caseData[c.id]=c;const o=document.createElement('option');o.value=c.id;o.textContent=c.name;$('caseId').append(o);}$('caseId').onchange();for(const tool of r.data.tools){const li=document.createElement('li');li.textContent=tool.name+' — '+tool.status+'. '+tool.note;$('tools').append(li);}const connection=await window.arcade.chat();r.message=connection.ok?connection.message:'Workspace ready. Open Station for setup, or Connect OpenWebUI after starting this station.';}return r;});
