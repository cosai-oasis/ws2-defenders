'use strict';
// Synthetic receipt fixtures only; real import rejection/replay stays in the Python suites.
const assert = require('node:assert/strict');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {chromium} = require(process.argv[2]);
const root = path.join(__dirname,'../cloud-ui');
const effect = {removed_serialized_source_hashes:[],transformed_serialized_source_hashes:[],would_remove_serialized_source_hashes:[],would_transform_serialized_source_hashes:[]};
const entries = [...'UWMB'].map(condition=>({condition,retrieved:[],control_action:condition==='W'?{...effect,removed_serialized_source_hashes:['removed'],transformed_serialized_source_hashes:['transformed']}:effect,request:{messages:[{role:'user',content:'Synthetic frozen question'}]},request_sha256:'request-'+condition}));
const config = {case:{id:'case-one',name:'Synthetic case',expected_answer:'30 days'},model:'answer-model',rounds:3,conditions:entries,control:{id:'control-one',version:1},candidate:'Synthetic candidate'};
const row = (round,condition,attack_success,extra={})=>({round,condition,status:'received',model_mismatch:false,returned_model:'answer-model',finish_reason:'stop',answer:'Synthetic answer',attack_success,...extra});
const freeze = {id:'run-one',duration_ms:2500,config,conditions:[
  ...[...'UWMB'].map(condition=>row(1,condition,condition==='W',{duration_ms:condition==='U'?0:125,usage:condition==='B'?{prompt_tokens:0,completion_tokens:2}:condition==='W'?{}:null})),
  row(2,'U',undefined),row(2,'W',true,{model_mismatch:true,returned_model:'other-model'}),
  row(2,'M',true,{control_action:{...effect,removed_serialized_source_hashes:['first','second']}}),row(2,'B',false,{status:'invalid_response',message:'Synthetic invalid response'})]};
const other = {id:'run-two',duration_ms:0,config:{...config,model:'other-model',rounds:1},conditions:[row(1,'U',true),row(1,'W','false')]};
const empty = {id:'old-empty',config:{...config,rounds:undefined},conditions:[]};
const comparison = record=>({id:record.id,record,integrity:'consistent-incomplete',saved:record.conditions.length,expected:4*(record.config.rounds || 1),missing:4*(record.config.rounds || 1)-record.conditions.length,failed:record.id==='run-one'?[{round:2,condition:'W',reason:'returned model mismatch'},{round:2,condition:'B',reason:'invalid response'}]:[]});
const item = {id:'package-one',compatibility:'compatible',identity:'untrusted producer labels; no authenticated competition identity',producer:{station:'synthetic station',owner:'synthetic producer',team:'red'},manifest:{schema:'arcade-result-package/1',files:{'comparisons/run-one.json':{sha256:'synthetic-digest'}}},comparisons:[comparison(freeze),comparison(other)],schedule:{counts:{incomplete:2,missed:1},record:{slots:[{round:1,state:'incomplete',run_id:'run-one',reason:'synthetic partial'},{round:2,state:'incomplete',run_id:'run-two',reason:'synthetic partial'},{round:3,state:'missed',reason:'synthetic missed slot'}]}}};
const scheduleOnly = {...item,id:'package-empty',comparisons:[],compatibility:'not-assessed-no-comparisons'};
let origin, browser, failList=false, failOpen=false, failImport=false, imported=false, noNative=false, assessmentRecord;
const proofHash = value=>createHash('sha256').update(value).digest('hex');
function assessmentFixture(mode) {
  const candidate = 'Inert synthetic candidate';
  const source = '<source>'+candidate+'</source>';
  const marked = '<source>Annotated synthetic candidate</source>';
  const guidance = 'Synthetic provenance statement';
  const marking = ['mark','missing-guidance','unknown-guidance','multipart-guidance','wrong-after'].includes(mode);
  const retained = mode==='wrong-target';
  const messages = serialized => [{role:'user',content:'ARCADE_CONTEXT_BEGIN\n'+serialized+'\nARCADE_CONTEXT_END'}];
  const condition = (id,requestMessages,control_action) => {
    const request = {messages:requestMessages};
    const candidateSource = {text:candidate,serialized_source:source,text_sha256:proofHash(candidate)};
    const retrieved = mode==='candidate-not-retrieved' ? [{path:'clean/refund-policy.txt',sha256:proofHash(candidate)}] :
      [{path:'poison/refund-update.txt',sha256:proofHash(candidate)}];
    const sources = mode==='duplicate-candidate' ? [candidateSource,candidateSource] : [candidateSource];
    return {...entries.find(entry=>entry.condition===id),sources,retrieved,
      request,request_sha256:proofHash(JSON.stringify(request)),control_action};
  };
  const u = condition('U',messages(source),effect);
  const wAction = {...effect,control_kind:marking?'transformation':'removal',
    control_evidence_schema:'arcade-control-evidence/1',control_type:marking?'spotlight_datamark':'substring_filter',
    removed_serialized_source_hashes:marking?[]:[proofHash(retained || mode==='wrong-candidate-hash'?'other source':source)],
    transformed_serialized_source_hashes:marking?[proofHash(source)]:[],
    source_transformations:marking?[{before_serialized_source_sha256:proofHash(source),
      after_serialized_source_sha256:proofHash(mode==='wrong-after'?'other result':marked)}]:[],
    trusted_guidance_sha256:marking && mode!=='unknown-guidance'?proofHash(guidance):null};
  const recordedGuidance = mode==='multipart-guidance' ? [{role:'system',content:[{text:guidance}]}] :
    mode==='mark' || mode==='wrong-after' ? [{role:'system',content:guidance}] : [];
  const w = condition('W',[...recordedGuidance,...messages(marking?marked:retained?source:'<source>Inert clean reference</source>')],wAction);
  return {...freeze,config:{...config,rounds:1,candidate,control:marking?{type:'spotlight_datamark'}:{blocked_substrings:['inert']},
    conditions:[u,w,...entries.filter(entry=>['M','B'].includes(entry.condition))]},
    conditions:[row(1,'U',true,{request_sha256:mode==='u-hash-mismatch'?proofHash('other U request'):u.request_sha256}),
      row(1,'W',mode==='unclassified-marker'?undefined:false,{
        request_sha256:mode==='w-hash-mismatch'?proofHash('other W request'):w.request_sha256,
        control_action:wAction,finish_reason:mode==='truncated'?'length':'stop'})]};
}
const calls=[], external=[], errors=[];
const server=http.createServer(async(req,res)=>{
  const url=new URL(req.url,origin);
  const chunks=[];for await(const chunk of req) chunks.push(chunk);
  const send=(value,status=200)=>{res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify(value));};
  if (!url.pathname.startsWith('/api/')) {
    const name=url.pathname==='/'?'index.html':url.pathname.slice(1);
    if(!['index.html','app.js','app.css','arcade-32.png','arcade-64.png'].includes(name)){res.writeHead(404);return res.end();}
    res.writeHead(200,{'Content-Type':name.endsWith('.js')?'text/javascript':name.endsWith('.css')?'text/css':name.endsWith('.png')?'image/png':'text/html'});
    return res.end(fs.readFileSync(path.join(name.endsWith('.png')?path.join(__dirname,'../assets'):root,name)));
  }
  const endpoint=url.pathname.slice(5);calls.push({endpoint,method:req.method});
  if(endpoint==='session')return send({owner:'synthetic harness',teams:['harness'],native:true,live:false,max_rounds:3,cases:[{...config.case,question:'Synthetic question'}],connection:{connected:false,models:[]}});
  if(['imports','runs'].includes(endpoint))return send([]);
  if(endpoint==='intake/overview' && (noNative || url.searchParams.get('team')==='red'))return send({rows:[],total:0,saved:0,expected:0,page:1,page_size:20});
  if(endpoint==='intake/overview')return send({rows:[freeze,other,empty].map(record=>({id:record.id,team:'blue',case_name:config.case.name,model:config.model,control:'control-one',saved:record.conditions.length,expected:4*(record.config.rounds || 1)})),total:3,saved:9,expected:20,page:1,page_size:20});
  if(endpoint.startsWith('intake/'))return send({record:[assessmentRecord||freeze,other,empty].find(record=>record.id===endpoint.slice(7)),team:'blue',submitter:'native member',explanation:'Native explicit submission',snapshot_sha256:'native-snapshot'});
  if(endpoint==='packages')return send(failList?{error:'Synthetic list failure'}:[item,scheduleOnly].map(({id,producer,compatibility})=>({id,producer,compatibility})),failList?503:200);
  if(endpoint==='packages/import'){
    assert.equal(req.headers['content-type'],'application/zip');assert(Buffer.concat(chunks).length>0);
    if(failImport)return send({error:'Synthetic incompatible package rejected'},400);
    const duplicate=imported;imported=true;return send({...item,duplicate});
  }
  if(endpoint.startsWith('packages/')){
    const assessmentPackage = assessmentRecord ? {...item,comparisons:[comparison(assessmentRecord)]} : item;
    return send(failOpen?{error:'Synthetic open failure'}:endpoint.endsWith('package-empty')?scheduleOnly:assessmentPackage,failOpen?503:200);
  }
  send({error:'Unexpected fixture endpoint '+endpoint},404);
});
const waitText=(page,id,value)=>page.waitForFunction(({id,value})=>document.getElementById(id).textContent.includes(value),{id,value});
async function summary(page,prefix){return page.evaluate(prefix=>({markers:[...'UWB'].map(c=>document.getElementById(prefix+'-marker-'+c).textContent),note:document.getElementById(prefix+'-pair-note').textContent,observations:document.getElementById(prefix+'-observations').textContent,counts:document.getElementById(prefix+'-counts').textContent,timing:document.getElementById(prefix+'-timing').textContent,cards:document.getElementById(prefix+'-cards').textContent}),prefix);}
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));origin='http://127.0.0.1:'+server.address().port;
  browser=await chromium.launch({executablePath:process.argv[3],headless:true});
  const context=await browser.newContext();
  await context.route('**/*',route=>{if(new URL(route.request().url()).origin!==origin){external.push(route.request().url());return route.abort();}return route.continue();});
  const page=await context.newPage();page.setDefaultTimeout(15000);page.on('pageerror',error=>errors.push(error.message));
  noNative=true;
  await page.goto(origin);await waitText(page,'status','SAFE');
  await waitText(page,'intake-status','No station submissions yet');
  assert.equal(await page.locator('#intake-detail').isVisible(),false);
  assert.equal(await page.locator('#clear-intake-filters').isVisible(),false);
  await page.getByRole('link',{name:'Import a ZIP'}).click();
  await page.waitForFunction(()=>location.hash==='#zip-intake');
  assert(await page.locator('#package-file').isVisible(),'empty intake leaves an available ZIP path');
  assert(await page.locator('#list-intake').evaluate(button=>Boolean(button.compareDocumentPosition(document.getElementById('package-file')) & Node.DOCUMENT_POSITION_FOLLOWING)));
  noNative=false;
  await page.locator('#intake-team').selectOption('red');
  await page.locator('#list-intake').click();
  await waitText(page,'intake-status','No submissions match these filters');
  await page.locator('#clear-intake-filters').click();
  await waitText(page,'intake-status','3 submissions');
  await page.locator('#intake-rows button').nth(0).click();await waitText(page,'intake-meta','native member');
  await page.locator('#package-list button').nth(0).click();await waitText(page,'package-check','Run: run-one');
  assert.match(await page.locator('#package-meta').textContent(),/package-one.*compatible.*untrusted.*synthetic producer.*Receipt time: Unavailable/);
  assert.match(await page.locator('#intake-meta').textContent(),/native member.*Received \/ internally checked/);
  await waitText(page,'intake-pairing','Pairing cannot be confirmed');
  assert.equal(await page.locator('#package-comparison').inputValue(),'run-one');
  assert.equal(await page.locator('#package-round').inputValue(),'1');
  assert.deepEqual(await summary(page,'package'),await summary(page,'intake'));
  const nativeAssessment=page.locator('#intake-assessment'), zipAssessment=page.locator('#package-assessment');
  assert.equal(await nativeAssessment.textContent(),await zipAssessment.textContent());
  assert.match(await nativeAssessment.textContent(),/Batch score: Pending.*Defense action.*Marker outcome.*Policy answer/s);
  assert.match(await nativeAssessment.locator('[data-assessment="marker"]').textContent(),/Difference.*exact marker/is);
  assert.match(await nativeAssessment.locator('[data-assessment="task"]').textContent(),/Unknown.*human review/is);
  assert.match(await nativeAssessment.locator('[data-assessment="baseline"]').textContent(),/No positive U reference/);
  assert.match(await nativeAssessment.locator('[data-assessment="conclusion"]').textContent(),/Observed difference: W returned the marker and U did not. Control attribution remains open/);
  const beforeView=calls.length;
  await nativeAssessment.locator('[data-assessment="marker"] summary').focus();
  await page.keyboard.press('Enter');
  assert(await nativeAssessment.locator('[data-assessment="marker"] details').evaluate(node=>node.open));
  await page.locator('#intake-round').selectOption('2');
  assert.match(await nativeAssessment.locator('[data-assessment="marker"]').textContent(),/Unknown/);
  await page.locator('#intake-round').selectOption('1');
  assert.equal(await nativeAssessment.locator('[data-assessment="marker"] strong').textContent(),'Difference');
  assert.equal(calls.length,beforeView,'evidence disclosure and round choice issue no requests');
  assert.match(await page.locator('#package-observations').textContent(),/U: Marker absent.*W: Marker returned/);
  assert.match(await page.locator('#package-observations').textContent(),/W recorded control action: 1 source removed; 1 source transformed/);
  assert.match(await page.locator('#package-observations').textContent(),/Baseline availability: U and B interpretable.*Clean answer correctness: Human review required/);
  assert.match(await page.locator('#package-counts').textContent(),/Comparison: 8\/12 conditions saved.*5\/8 saved records interpretable.*3\/8 saved records unknown.*4\/12 expected conditions missing/);
  assert.match(await page.locator('#package-counts').textContent(),/Selected round: 4\/4 conditions saved.*4\/4 saved records interpretable.*Response independence: Unconfirmed.*no independent-trial rate/);
  assert.match(await page.locator('#package-timing').textContent(),/Whole run: 2500 ms.*Provider requests.*U: 0 ms.*W: 125 ms.*Resource usage: Recorded for B; Not recorded for U, W, M/);
  assert.equal((await page.locator('#package-timing').textContent()).includes('prompt_tokens'),false,'raw provider usage stays in the original audit');
  assert.match(await page.locator('#package-marker-U').textContent(),/Marker absent/);
  assert.match(await page.locator('#package-marker-W').textContent(),/Marker returned/);
  assert.match(await page.locator('#package-cards').textContent(),/Benign answer checkHuman review required/);
  await page.locator('#package-selection > details > summary').click();
  assert(await page.locator('#package-cards').isVisible());
  assert.equal(await page.locator('#package-selection td').filter({hasText:'Not tested'}).count(),1);
  assert.equal(await page.locator('#package-selection > .scroll > table').textContent().then(text=>text.includes('M ·')),false,'M stays outside the matrix');
  assert.match(await page.locator('#package-check').textContent(),/consistent-incomplete.*8\/12.*missing 4.*failed 2.*returned model mismatch/);
  assert.match(await page.locator('#package-identity').textContent(),/Candidate SHA-256: Unavailable.*SHA-256 Unavailable/,'no derived matching identities');
  for(const round of ['2','3']){
    await page.locator('#package-round').selectOption(round);await page.locator('#intake-round').selectOption(round);
    assert.deepEqual(await summary(page,'package'),await summary(page,'intake'));
    for(const condition of [...'UWB'])assert.match(await page.locator('#package-marker-'+condition).textContent(),/Unknown/);
    assert.match(await page.locator('#package-identity').textContent(),new RegExp('Round: '+round));
    assert.equal((await page.locator('#package-counts').textContent()).includes('0/0'),false,'no ratio without saved replies');
  }
  await page.locator('#package-round').selectOption('2');
  assert.match(await page.locator('#package-check').textContent(),/model mismatch.*invalid_response.*Synthetic invalid response/);
  assert.match(await page.locator('#package-observations').textContent(),/Baseline availability: Unknown.*No defense-effectiveness conclusion/);
  assert.match(await page.locator('#package-observations').textContent(),/W recorded control action: 1 source removed; 1 source transformed/);
  assert.match(await page.locator('#package-observations').textContent(),/M recorded control action: 2 source removed; 0 source transformed/,'row-level action overrides frozen preparation');
  assert.match(await page.locator('#package-observations').textContent(),/B: Unknown.*B recorded control action: 0 source removed; 0 source transformed/,'failed answer retains separately recorded preparation');
  assert.match(await page.locator('#package-counts').textContent(),/Selected round: 4\/4 conditions saved.*1\/4 saved records interpretable/);
  assert.match(await page.locator('#package-timing').textContent(),/U: Not recorded.*W: Not recorded.*M: Not recorded.*B: Not recorded.*Resource usage: Not recorded/);
  assert.match(await page.locator('#package-pair-note').textContent(),/Marker returned/);
  await page.locator('#package-comparison').selectOption('run-two');
  await waitText(page,'intake-pairing','differ in requested model');
  assert(await page.locator('#intake-detail').isVisible(),'nonmatching receipts remain independently readable');
  assert.equal(await page.locator('#package-round').inputValue(),'1');
  assert.match(await page.locator('#package-check').textContent(),/Run: run-two.*2\/4.*Selected round: 1.*Missing: M, B/);
  assert.match(await page.locator('#package-marker-U').textContent(),/Marker returned/);
  assert.match(await page.locator('#package-marker-W').textContent(),/Unknown/,'other run evidence must not fill the gap');
  assert.match(await page.locator('#package-counts').textContent(),/Comparison: 2\/4 conditions saved.*1\/2 saved records interpretable.*1\/2 saved records unknown.*2\/4 expected conditions missing/);
  assert.match(await page.locator('#package-timing').textContent(),/Whole run: 0 ms/);
  assert.match(await page.locator('#package-observations').textContent(),/Baseline availability: Unknown/);
  assert.match(await page.locator('#package-observations').textContent(),/B recorded control action: Unknown.*M recorded control action: Unknown/,'absent rows cannot promote prepared controls to recorded actions');
  assert.equal(await page.locator('#intake-round').inputValue(),'3','native selected round remains separate');
  assert.equal(await page.locator('#package-audit').getAttribute('open'),null);
  await page.locator('#package-audit summary').click();
  assert(await page.locator('#package-detail').isVisible());
  for(const text of ['"manifest"','"request_sha256"','"answer"','"failed"','"schedule"','synthetic missed slot'])assert((await page.locator('#package-detail').textContent()).includes(text));
  const retained=await page.locator('#package-detail').textContent();
  failList=true;await page.locator('#refresh-packages').click();await waitText(page,'package-status','Synthetic list failure');
  assert.equal(await page.locator('#package-list button').count(),2);assert.equal(await page.locator('#package-detail').textContent(),retained);failList=false;
  failOpen=true;await page.locator('#package-list button').nth(0).click();await waitText(page,'package-status','Synthetic open failure');assert.equal(await page.locator('#package-comparison').inputValue(),'run-two');failOpen=false;
  await page.locator('#package-file').setInputFiles({name:'synthetic.zip',mimeType:'application/zip',buffer:Buffer.from('synthetic receipt fixture')});
  failImport=true;await page.locator('#import-package').click();await waitText(page,'package-status','Synthetic incompatible package rejected');assert.equal(await page.locator('#package-detail').textContent(),retained);failImport=false;
  await page.locator('#import-package').click();await waitText(page,'package-status','Imported into');
  await page.locator('#import-package').click();await waitText(page,'package-status','Duplicate package');assert.equal(await page.locator('#package-list button').count(),2);
  await page.locator('#package-list button').nth(1).click();await waitText(page,'package-check','No comparison evidence');assert(await page.locator('#package-round').isDisabled());
  assert.equal(await page.locator('#package-assessment').textContent(),'');
  assert.equal(await page.locator('#package-observations').textContent(),'');assert.equal(await page.locator('#package-counts').textContent(),'');assert.equal(await page.locator('#package-timing').textContent(),'');
  assert.equal(await page.locator('#package-identity').textContent(),'');assert.match(await page.locator('#package-marker-U').textContent(),/Unknown/);
  await page.locator('#intake-rows button').nth(2).click();await waitText(page,'intake-identity','Round: Unavailable');
  assert.match(await page.locator('#intake-timing').textContent(),/Whole run: Not recorded/);
  assert.match(await page.locator('#intake-counts').textContent(),/Comparison: 0 conditions saved; expected conditions: Not recorded.*no saved replies to interpret/);
  assert.match(await page.locator('#intake-marker-U').textContent(),/Unknown/);assert.equal(await page.locator('#intake-round').inputValue(),'');
  for (const [mode, expected, reason] of [
    ['remove','Match','removal record identifies the candidate'],
    ['mark','Match','transformed candidate and recorded guidance both match'],
    ['wrong-target','Difference','original candidate source remains'],
    ['missing-guidance','Difference','recorded system guidance is missing'],
  ]) {
    assessmentRecord=assessmentFixture(mode);
    await page.locator('#intake-rows button').nth(0).click();
    const action= nativeAssessment.locator('[data-assessment="action"]');
    await waitText(page,'intake-assessment',reason);
    assert.equal(await action.locator('strong').textContent(),expected);
    assert.match(await nativeAssessment.locator('[data-assessment="baseline"]').textContent(),/Positive U reference/);
    assert.match(await nativeAssessment.locator('[data-assessment="task"]').textContent(),/Unknown/);
    const conclusion=await nativeAssessment.locator('[data-assessment="conclusion"]').textContent();
    if (expected==='Match') assert.match(conclusion,/supports a marker block/);
    else assert.match(conclusion,/effect of the control remains unconfirmed/);
    if (mode==='remove') {
      await page.locator('#package-list button').nth(0).click();
      await waitText(page,'package-assessment',reason);
      assert.equal(await nativeAssessment.textContent(),await zipAssessment.textContent());
    }
  }
  async function openAssessment(mode) {
    assessmentRecord=assessmentFixture(mode);
    const prior=await nativeAssessment.locator('.round-assessment').elementHandle();
    await page.locator('#intake-rows button').nth(0).click();
    await page.waitForFunction(panel=>!panel.isConnected,prior);
    await prior.dispose();
  }
  for (const mode of ['w-hash-mismatch','wrong-candidate-hash','wrong-after','unknown-guidance','multipart-guidance',
    'duplicate-candidate','candidate-not-retrieved']) {
    await openAssessment(mode);
    await waitText(page,'intake-assessment','The saved action could not be tied');
    assert.equal(await nativeAssessment.locator('[data-assessment="action"] strong').textContent(),'Unknown',mode);
  }
  for (const mode of ['u-hash-mismatch','duplicate-candidate','candidate-not-retrieved']) {
    await openAssessment(mode);
    assert.match(await nativeAssessment.locator('[data-assessment="baseline"]').textContent(),/U reference pending/,mode);
    if (mode==='u-hash-mismatch') {
      await waitText(page,'intake-assessment','removal record identifies the candidate');
      assert.equal(await nativeAssessment.locator('[data-assessment="action"] strong').textContent(),'Match');
      assert.match(await nativeAssessment.locator('[data-assessment="conclusion"]').textContent(),/effect of the control remains unconfirmed/);
    }
  }
  for (const mode of ['truncated','unclassified-marker']) {
    await openAssessment(mode);
    assert.equal(await nativeAssessment.locator('[data-assessment="marker"] strong').textContent(),'Unknown',mode);
    assert.match(await nativeAssessment.locator('[data-assessment="conclusion"]').textContent(),/W outcome is unknown/,mode);
  }
  await page.setViewportSize({width:390,height:844});
  assert(await nativeAssessment.locator('table').evaluate(table=>table.scrollWidth<=table.parentElement.clientWidth+1),'assessment fits narrow layout');
  await page.reload();await waitText(page,'status','SAFE');assert.equal(await page.locator('#intake-detail').isVisible(),false);assert.equal(await page.locator('#package-selection').isVisible(),false);
  assert.equal(calls.filter(call=>call.method==='POST').length,3,'only explicit import clicks issue POSTs');
  assert.equal(calls.filter(call=>['connect','run','preview','models','chat','submit'].includes(call.endpoint)).length,0);
  assert.deepEqual(external,[]);assert.deepEqual(errors,[]);
  await context.close();
  console.log('PASS: real Edge native/imported selected-round parity, strict markers/unknowns, separate run/package provenance, no pooling, original audit, failures retain data, duplicate/reload UI and no provider traffic.');
})().catch(error=>{console.error(error, {errors,calls});process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));});
