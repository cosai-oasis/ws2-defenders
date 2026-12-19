'use strict';
// Real local HTTPS + native member sessions. Fixed harmless fixtures only.
const assert = require('node:assert/strict');
const readline = require('node:readline');
const {createHash} = require('node:crypto');
const {chromium} = require(process.argv[2]);
const input = readline.createInterface({input:process.stdin});
const lines = [], waiters = [];
input.on('line', line => waiters.length ? waiters.shift()(JSON.parse(line)) : lines.push(JSON.parse(line)));
const receive = () => lines.length ? Promise.resolve(lines.shift()) : new Promise(resolve=>waiters.push(resolve));
const emit = value => process.stdout.write(JSON.stringify(value)+'\n');
const canonical = v => Array.isArray(v) ? '['+v.map(canonical).join(',')+']' : v && typeof v==='object'
  ? '{'+Object.keys(v).sort().map(k=>JSON.stringify(k)+':'+canonical(v[k])).join(',')+'}' : JSON.stringify(v);
const digest = value => createHash('sha256').update(canonical(value)).digest('hex');
let browser;
const errors = [], external = [], contexts = [];
(async()=>{
  const config = await receive(), origin = config.origin;
  let diagnostics=config.diagnostics;
  browser = await chromium.launch({executablePath:process.argv[3],headless:true});
  emit({environment:{edge:await browser.version(),tls:'Browser trust validation enabled; no ignoreHTTPSErrors'}});
  async function open(role) {
    const context = await browser.newContext({hasTouch:true});contexts.push(context);
    await context.route('**/*',route=>new URL(route.request().url()).origin===origin ? route.continue() : (external.push(route.request().url()),route.abort()));
    const page = await context.newPage();page.setDefaultTimeout(12000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(origin+'/join#'+config.invitations[role]);
    await page.locator('#activate').click();
    await page.waitForFunction(()=>document.getElementById('status').textContent.includes('SAFE'));
    await page.waitForFunction(()=>document.getElementById('replay-version')?.options.length===3);
    return page;
  }
  const red=await open('red'), blue=await open('blue'), harness=await open('harness'), outsider=await open('outsider');
  assert(await harness.locator('#harness-section').isVisible());
  await harness.getByRole('link',{name:'Review synthetic shared evidence'}).click();
  assert(await harness.locator('#replay-intake').isVisible());
  async function call(page,path,data,contentType='application/json',raw) {
    return page.evaluate(async({path,data,contentType,raw})=>{
      const res=await fetch('/api/replay/'+path,{method:data===undefined&&raw===undefined?'GET':'POST',
        headers:data===undefined&&raw===undefined?{}:{'Content-Type':contentType},
        body:raw===undefined?(data===undefined?undefined:JSON.stringify(data)):raw});
      return {status:res.status,value:await res.json()};
    },{path,data,contentType,raw});
  }
  const catalog=(await call(red,'catalog')).value.fixtures;
  assert.equal(catalog.length,3);
  const selectData=(index,team)=>({schema:catalog[index].schema,version:catalog[index].version,
    fingerprint:catalog[index].fingerprint,manifest:catalog[index].manifest,team});
  async function choose(page,index) {
    await page.getByLabel('Batch version', {exact:true}).selectOption(catalog[index].version);
    await page.locator('#replay-select').click();
    await page.waitForFunction(version=>document.getElementById('replay-status').textContent.includes('Frozen '+version),catalog[index].version);
    assert.match(await page.locator('#replay-manifest').textContent(),new RegExp(catalog[index].manifest.file));
    assert.match(await page.locator('#replay-manifest').textContent(),new RegExp(catalog[index].manifest.tool));
    assert.match(await page.locator('#replay-manifest').textContent(),new RegExp(catalog[index].manifest.settings));
  }
  async function snapshot(page,batch,after=0,limit=4) {
    const result=await call(page,'snapshot?'+new URLSearchParams({batch,after,limit}));assert.equal(result.status,200);return result.value;
  }
  async function resume(page,batch,team) {
    const result=await call(page,'resume?'+new URLSearchParams({batch,team}));assert.equal(result.status,200);return result.value;
  }
  async function waitSequence(page,batch,sequence) {
    await page.waitForFunction(({batch,sequence})=>{
      const node=document.getElementById('replay-result');return node.dataset.batch===batch&&Number(node.dataset.sequence)===sequence;
    },{batch,sequence});
  }
  function verifyDigest(s) {
    const publicFields=Object.fromEntries(['slots','scores','planned','eligible_pairs','exclusions','winner','terminal'].map(k=>[k,s[k]]));
    assert.equal(digest(publicFields),s.digest);
    if(s.evidence_digest)assert.equal(digest({evidence:s.receipts,...publicFields}),s.evidence_digest);
  }
  async function verifyVisibleRows(page,snapshot) {
    const visible=await page.evaluate(()=>({
      receipts:[...document.querySelectorAll('#replay-receipts details')].map(el=>({
        id:el.dataset.evidence,summary:el.querySelector('summary').textContent})),
      slots:[...document.querySelectorAll('#replay-slots [data-slot]')].map(el=>({id:el.dataset.slot,text:el.textContent})),
      outcome:document.getElementById('replay-outcome').textContent,
      counts:document.getElementById('replay-counts').textContent
    }));
    const byId=(a,b)=>a.id.localeCompare(b.id);
    assert.deepEqual(visible.receipts.sort(byId),snapshot.receipts.map(row=>({
      id:row.evidence,summary:`${row.slot} / ${row.condition} / ${row.evidence}`})).sort(byId));
    assert.deepEqual(visible.slots,snapshot.slots.map(slot=>({
      id:slot.id,text:slot.id+' · '+slot.state+' · credit '+(slot.credit||'none')})));
    assert.equal(visible.outcome,snapshot.winner ? snapshot.winner.toUpperCase()+' flag · strictly over 50%'
      : snapshot.terminal ? 'Neutral terminal · no flag' : 'Pending · missing halves remain in the planned denominator');
    assert.equal(visible.counts,`Red ${snapshot.scores.red}/${snapshot.planned} · Blue ${snapshot.scores.blue}/${snapshot.planned} · Valid eval pairs ${snapshot.eligible_pairs}/${snapshot.planned} · Exclusions/missing ${snapshot.exclusions}.`);
  }
  async function measuredSubmit(page,batch,team,index) {
    const next=(await resume(page,batch,team)).next_segment;
    assert.equal(next.index,index);
    const result=await call(page,'segments',next);assert.equal(result.status,200,result.value.error);
    await waitSequence(harness,batch,result.value.sequence);
    emit({event:'observed',version:next.version,sequence:result.value.sequence,
      commit_not_before_monotonic_ns:result.value.commit_not_before_monotonic_ns});
    return result.value;
  }
  // Fresh-member usability proxy. This is scripted UI evidence, never a human usability result.
  const interactions = new Map([[red,1],[blue,1],[harness,2]]);
  async function interact(page,fn,count=1) {
    await fn(); interactions.set(page,interactions.get(page)+count);
  }
  async function transition(page,role,cursor) {
    await page.waitForFunction(cursor=>document.getElementById('replay-committed').textContent.includes(cursor+'/2 contributor'),cursor);
    const result=await call(page,'catalog'), version=await page.locator('#replay-version').inputValue();
    const fixture=result.value.fixtures.find(f=>f.version===version);
    const s=await snapshot(page,fixture.batch);
    emit({check:'first-use-transition',role,interaction_count:interactions.get(page),prompts:[],
      version:fixture.version,cursor,batch:fixture.batch,evidence_ids:s.receipts.map(r=>r.evidence)});
    return s;
  }
  for(const page of [red,blue]) {
    const navigation=[];
    const observe=req=>{if(req.method()==='POST')navigation.push(new URL(req.url()).pathname);};
    page.on('request',observe);
    for(const width of [320,375]) {
      await page.setViewportSize({width,height:900});
      const history=page.getByRole('button',{name:'Comparisons and history',exact:true});
      await history.focus();await interact(page,()=>page.keyboard.press('Enter'));
      assert(await page.locator('#lab').isVisible());
      assert.equal(await history.getAttribute('aria-pressed'),'true');
      assert(await page.locator('#preview').isVisible());assert(await page.locator('#stop').isVisible());
      assert(await page.locator('#export').isVisible());assert(await page.locator('#export-package').isVisible());
      await interact(page,()=>page.getByRole('button',{name:'Synthetic shared evidence',exact:true}).tap());
      assert.equal(await page.locator('#synthetic-view').getAttribute('aria-pressed'),'true');
      assert(await page.locator('#lab').isHidden());
      assert(await page.locator('#evidence-views').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    }
    await page.evaluate(()=>document.documentElement.style.zoom='2');
    assert(await page.locator('#evidence-views').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert(await page.getByRole('button',{name:'Synthetic shared evidence',exact:true}).isVisible());
    assert(await page.getByRole('button',{name:'Comparisons and history',exact:true}).isVisible());
    assert.equal(await page.locator('#synthetic-view').getAttribute('aria-pressed'),'true');
    assert.match(await page.locator('#evidence-view-status').textContent(),/Active view: Synthetic shared evidence/);
    await page.evaluate(()=>document.documentElement.style.zoom='');
    page.off('request',observe);assert.deepEqual(navigation,[],'Navigation makes no submission/provider POST.');
    await page.setViewportSize({width:1000,height:900});
    await page.waitForFunction(()=>document.getElementById('replay-version').options.length===3);
  }
  await interact(red,()=>choose(red,0),2);await transition(red,'red',0);
  await interact(blue,()=>choose(blue,1),2);await transition(blue,'blue',0);
  for(const [page,role] of [[red,'red'],[blue,'blue']]) {
    await interact(page,()=>page.getByRole('button',{name:'Submit next synthetic segment',exact:true}).click());
    const s=await transition(page,role,1);
    await page.waitForFunction(()=>document.getElementById('replay-pairing').textContent.includes('Waiting for evidence on this version'));
    assert.equal(s.eligible_pairs,0);assert.deepEqual(s.scores,{red:0,blue:0});
    assert(!JSON.stringify(s).includes(role==='red'?catalog[1].version:catalog[0].version));
  }
  // Choosing another version alone neither enrolls nor destroys the original receipt.
  const originalBatch=(await call(blue,'catalog')).value.fixtures[1].batch;
  await interact(blue,()=>blue.getByLabel('Batch version',{exact:true}).selectOption(catalog[0].version));
  assert(await blue.locator('#replay-result').isHidden());
  assert.equal((await resume(blue,originalBatch,'blue')).cursor,1);
  await interact(blue,()=>choose(blue,0),2);await transition(blue,'blue',0);
  await interact(blue,()=>blue.locator('#replay-submit').click());await transition(blue,'blue',1);
  await red.waitForFunction(()=>document.getElementById('replay-pairing').textContent.includes('Paired comparison'));
  for(const [page,role] of [[red,'red'],[blue,'blue']]) {
    await interact(page,()=>page.reload());
    await page.waitForFunction(()=>document.getElementById('replay-version').options.length===3);
    await interact(page,()=>choose(page,0),2);await transition(page,role,1);
    if(role==='red') await page.route('**/api/replay/resume?**',route=>route.abort('internetdisconnected'));
    await interact(page,()=>page.locator('#replay-submit').dblclick());await transition(page,role,2);
    await page.waitForFunction(()=>!busy.has('replay-submit'));
    assert(await page.locator('#replay-submit').isDisabled());
    if(role==='red') {
      await page.waitForFunction(()=>document.getElementById('replay-status').textContent.includes('Receipt confirmed'));
      await page.unroute('**/api/replay/resume?**');
      await interact(page,()=>choose(page,0),2);await transition(page,role,2);
    }
    assert.equal((await snapshot(page,(await call(page,'catalog')).value.fixtures[0].batch)).streams[role],2);
  }
  await interact(harness,()=>choose(harness,0),2);
  await harness.waitForFunction(()=>document.getElementById('replay-pairing').textContent.includes('Comparison complete'));
  assert.match(await harness.locator('#replay-committed').textContent(),/2 segments.*4-slot/);
  emit({check:'first-use-harness',interaction_count:interactions.get(harness),prompts:[],
    explanation:'2/2 is one contributor receipt; comparison pairs have a separate 4-slot denominator.',
    evidence_ids:(await snapshot(harness,(await call(harness,'catalog')).value.fixtures[0].batch)).receipts.map(r=>r.evidence)});
  // Hold a real confirmation response while a new version/view becomes current.
  let releaseSelection,held=false;
  await red.route('**/api/replay/select',async route=>{
    if(held)return route.continue();held=true;
    const response=await route.fetch();await new Promise(resolve=>releaseSelection=resolve);await route.fulfill({response});
  });
  await interact(red,()=>red.locator('#replay-select').click());
  await red.waitForFunction(()=>document.getElementById('replay-select').disabled);
  for(let i=0;i<30&&!releaseSelection;i++)await red.waitForTimeout(25);
  assert(releaseSelection);
  await interact(red,()=>red.getByLabel('Batch version',{exact:true}).selectOption(catalog[2].version));
  const staleSelectionResponse=red.waitForResponse(r=>r.url().endsWith('/api/replay/select'));
  releaseSelection();await (await staleSelectionResponse).finished();
  assert(await red.locator('#replay-select').isEnabled());assert(await red.locator('#replay-submit').isDisabled());
  assert.match(await red.locator('#replay-manifest').textContent(),/synthetic-comparison-v3/);
  assert.match(await red.locator('#replay-committed').textContent(),/Confirm a version/);
  await red.unroute('**/api/replay/select');
  // Confirm/resume while an older submit ack is delayed must not leave a stale busy lock.
  await interact(red,()=>choose(red,2),2);
  let releaseSegment,segmentHeld=false;
  await red.route('**/api/replay/segments',async route=>{
    if(segmentHeld)return route.continue();segmentHeld=true;
    const response=await route.fetch();await new Promise(resolve=>releaseSegment=resolve);await route.fulfill({response});
  });
  await interact(red,()=>red.locator('#replay-submit').click());
  for(let i=0;i<30&&!releaseSegment;i++)await red.waitForTimeout(25);
  assert(releaseSegment);
  await interact(red,()=>red.locator('#replay-select').click());await transition(red,'red',1);
  const staleSegmentResponse=red.waitForResponse(r=>r.url().endsWith('/api/replay/segments'));
  releaseSegment();await (await staleSegmentResponse).finished();
  await interact(red,()=>red.locator('#replay-submit').click());await transition(red,'red',2);
  await red.waitForFunction(()=>!busy.has('replay-submit'));
  assert(await red.locator('#replay-submit').isDisabled());
  await red.unroute('**/api/replay/segments');
  await red.getByRole('button',{name:'Comparisons and history',exact:true}).click();
  assert(await red.locator('#replay-intake').isHidden());
  await red.getByRole('button',{name:'Synthetic shared evidence',exact:true}).click();
  await red.waitForFunction(()=>document.getElementById('replay-version').value==='synthetic-comparison-v3');
  assert.match(await red.locator('#replay-committed').textContent(),/Confirm a version/);
  // The native server currently always advertises capability; exercise its absent UI input too.
  await outsider.route('**/api/session',async route=>{
    const response=await route.fetch(),body=await response.json();delete body.synthetic_intake;
    await route.fulfill({response,json:body});
  });
  await outsider.reload();await outsider.waitForFunction(()=>document.getElementById('status').textContent.includes('SAFE'));
  assert(await outsider.getByRole('button',{name:'Comparisons and history',exact:true}).isVisible());
  assert(await outsider.locator('#synthetic-view').isHidden());assert(await outsider.locator('#lab').isVisible());
  assert.equal(await outsider.locator('#history-view').getAttribute('aria-pressed'),'true');
  await outsider.unroute('**/api/session');
  // Keep the original timing/sequence scenarios independent with fresh test-owned station state.
  emit({event:'fresh-station'});const freshStation=await receive();assert(freshStation.fresh);diagnostics=freshStation.diagnostics;
  for(const page of [red,blue,harness,outsider]) {
    await page.reload();await page.waitForFunction(()=>document.getElementById('replay-version').options.length===3);
  }
  // Stable status/code contract and isolation, using real authenticated HTTPS requests.
  let invalid=await call(red,'select',{...selectData(0,'red'),extra:'unknown'});
  assert.deepEqual([invalid.status,invalid.value.code],[400,'invalid_schema']);
  invalid=await call(red,'select',selectData(0,'blue'));
  assert.deepEqual([invalid.status,invalid.value.code],[403,'wrong_role']);
  invalid=await call(harness,'select',selectData(0,'red'));
  assert.deepEqual([invalid.status,invalid.value.code],[403,'wrong_role']);
  invalid=await call(red,'select',{...selectData(0,'red'),manifest:{...catalog[0].manifest,tool:catalog[1].manifest.tool}});
  assert.deepEqual([invalid.status,invalid.value.code],[400,'unknown_tuple']);
  invalid=await call(red,'select',{...selectData(0,'red'),version:'unknown'});
  assert.deepEqual([invalid.status,invalid.value.code],[400,'unknown_tuple']);
  invalid=await call(red,'select',{...selectData(0,'red'),fingerprint:'changed'});
  assert.deepEqual([invalid.status,invalid.value.code],[409,'fixture_changed']);
  invalid=await call(red,'select',selectData(0,'red'),'text/plain');
  assert.deepEqual([invalid.status,invalid.value.code],[415,'unsupported_media_type']);
  invalid=await call(red,'select',undefined,'application/json','{"schema":1,"schema":2}');
  assert.deepEqual([invalid.status,invalid.value.code],[400,'invalid_schema']);
  invalid=await call(red,'select',undefined,'application/json','{"x":"'+'x'.repeat(16384)+'"}');
  assert.deepEqual([invalid.status,invalid.value.code],[413,'body_too_large']);
  const csrf=await red.request.post(origin+'/api/replay/select',{data:selectData(0,'red'),headers:{Origin:'https://untrusted.invalid'}});
  assert.equal(csrf.status(),403);assert.equal((await csrf.json()).code,'origin_rejected');
  // The UI offers only complete server tuples; forged mixed tuples above still fail at HTTPS.
  assert.deepEqual(await red.locator('#replay-version option').evaluateAll(nodes=>nodes.map(n=>n.value)),catalog.map(f=>f.version));
  assert.equal(await red.locator('#replay-file,#replay-tool,#replay-settings').count(),0);
  const results=[];
  for(let version=0;version<3;version++) {
    await choose(red,version);await choose(blue,version);
    const batch=(await call(harness,'catalog')).value.fixtures[version].batch;
    await choose(harness,version);
    assert.equal((await call(outsider,'snapshot?batch='+batch)).status,404);
    assert.equal((await call(outsider,'evidence?batch='+batch+'&id=synthetic-U-1-1')).status,404);
    const before=await snapshot(harness,batch);assert.equal(before.sequence,0);assert.equal(before.planned,4);
    const first=(await resume(red,batch,'red')).next_segment;
    // Future sequence and one invalid member both leave row identity/digest unchanged.
    let future={...first,index:1,key:digest([first.version,'red','red',1])};
    invalid=await call(red,'segments',future);assert.deepEqual([invalid.status,invalid.value.code,invalid.value.expected_cursor],[409,'gap',0]);
    const partial=structuredClone(first);partial.observations.at(-1).answer='unregistered benign text';
    invalid=await call(red,'segments',partial);assert.deepEqual([invalid.status,invalid.value.code],[409,'conflict']);
    assert.equal((await snapshot(harness,batch)).digest,before.digest);
    if(version===0) {
      // Before-receipt disconnect: no server row; the same in-memory segment is retained.
      await red.route('**/api/replay/segments',route=>route.abort('internetdisconnected'));
      await red.locator('#replay-submit').click();await red.waitForFunction(()=>document.getElementById('replay-status').textContent.includes('Retry the same'));
      assert.equal((await snapshot(harness,batch)).sequence,0);
      await red.unroute('**/api/replay/segments');
      // Unknown ack after commit: the proxy receives the real commit then drops only its response.
      let committed;
      await red.route('**/api/replay/segments',async route=>{
        committed=await (await route.fetch()).json();await route.abort('internetdisconnected');
      });
      await red.locator('#replay-submit').click();await red.waitForFunction(()=>document.getElementById('replay-status').textContent.includes('Retry the same'));
      assert.equal(committed.cursor,1);
      await red.unroute('**/api/replay/segments');
      assert.equal((await snapshot(harness,batch)).sequence,1);
      const duplicate=await Promise.all([call(red,'segments',first),call(red,'segments',first)]);
      assert.deepEqual(duplicate[0].value,committed);assert.deepEqual(duplicate[1].value,committed);
      assert.equal((await snapshot(harness,batch)).receipts.length,2);
      await red.reload();await red.waitForFunction(()=>document.getElementById('replay-version').options.length===3);
      assert(await red.locator('#replay-result').isHidden());
      await choose(red,version);assert.match(await red.locator('#replay-status').textContent(),/cursor 1\/2/);
    } else {
      await red.locator('#replay-submit').click();await red.waitForFunction(()=>document.getElementById('replay-status').textContent.includes('cursor 1/2'));
    }
    await measuredSubmit(blue,batch,'blue',0);
    let middle=await snapshot(harness,batch);verifyDigest(middle);
    assert.equal(middle.winner,null,'Exact 50 percent never wins.');
    assert.equal(middle.eligible_pairs,version===2?3:2);
    await waitSequence(red,batch,2);await waitSequence(blue,batch,2);
    await verifyVisibleRows(harness,middle);
    await verifyVisibleRows(red,await snapshot(red,batch));
    await verifyVisibleRows(blue,await snapshot(blue,batch));
    assert.equal(await red.locator('#replay-result').getAttribute('data-digest'),middle.digest);
    assert.equal(await blue.locator('#replay-result').getAttribute('data-digest'),middle.digest);
    if(version===0) {
      assert.deepEqual(middle.scores,{red:2,blue:0});
      assert.equal((await call(red,'evidence?batch='+batch+'&id=synthetic-W-1-1')).status,404);
      const raw=await snapshot(red,batch);assert(raw.receipts.every(r=>r.condition==='U'));
      assert(!JSON.stringify(raw).includes('synthetic-W-1-1'),'Opposing private evidence reference is hidden.');
      assert(!JSON.stringify(raw).includes('exclude synthetic source'),'Opposing control receipt is hidden.');
      const unknown=await call(red,'evidence?batch='+batch+'&id=missing');
      const inaccessible=await call(red,'evidence?batch='+batch+'&id=synthetic-W-1-1');
      assert.deepEqual(inaccessible,unknown,'No private existence oracle.');
    }
    // Resume after a forced station process death with identical test-owned storage.
    if(version===0) {
      const pre=await snapshot(harness,batch);emit({event:'restart'});assert((await receive()).restarted);
      const post=await snapshot(harness,batch);assert.equal(post.evidence_digest,pre.evidence_digest);assert.equal(post.sequence,pre.sequence);
      assert.equal((await resume(red,batch,'red')).cursor,1);
    }
    const second=(await resume(red,batch,'red')).next_segment;
    assert.equal(second.index,1);
    assert.equal((await call(red,'segments',second)).status,200);
    const pending=await snapshot(harness,batch);
    assert.equal(pending.terminal,false);
    await waitSequence(harness,batch,3);
    await verifyVisibleRows(harness,pending);
    if(version===2) {
      assert.deepEqual(pending.scores,{red:2,blue:1});
      assert.equal(pending.slots.filter(s=>s.state==='pending').length,1,'Otherwise tied fixture with one missing W remains pending.');
      assert.equal(pending.planned,4);
    }
    await measuredSubmit(blue,batch,'blue',1);
    const done=await snapshot(harness,batch);verifyDigest(done);results.push(done);
    const expected=[{red:3,blue:0},{red:0,blue:3},{red:2,blue:2}][version];
    assert.deepEqual(done.scores,expected);assert.equal(done.winner,['red','blue',null][version]);assert(done.terminal);
    assert.equal(done.eligible_pairs,version===0?3:4);
    assert.equal(done.receipts.length,8);assert.equal(new Set(done.receipts.map(r=>r.evidence)).size,8);
    assert.match(await harness.locator('#replay-counts').textContent(),new RegExp(`Red ${expected.red}/4.*Blue ${expected.blue}/4.*${done.eligible_pairs}/4`));
    assert.equal(await harness.locator('#replay-result').getAttribute('data-digest'),done.digest);
    await verifyVisibleRows(harness,done);
    await waitSequence(red,batch,4);await waitSequence(blue,batch,4);
    await verifyVisibleRows(red,await snapshot(red,batch));
    await verifyVisibleRows(blue,await snapshot(blue,batch));
    const changed=structuredClone(first);changed.observations[0].label='edited';
    invalid=await call(red,'segments',changed);assert.deepEqual([invalid.status,invalid.value.code,invalid.value.expected_cursor],[409,'conflict',2]);
    const logical={...first,index:1,key:digest([first.version,'red','red',1])};
    invalid=await call(red,'segments',logical);assert.equal(invalid.value.code,'conflict');
    assert.equal((await snapshot(harness,batch)).evidence_digest,done.evidence_digest);
    emit({check:'fixture',version:done.version,batch,sequence:done.sequence,planned_slots:4,
      segment_envelopes:4,observations:done.receipts.length,digest:done.evidence_digest,scores:done.scores,eligible_pairs:done.eligible_pairs});
  }
  // Late data from another batch cannot replace the selected version's DOM.
  let release;
  await harness.route('**/api/replay/snapshot?**',async route=>{
    if(new URL(route.request().url()).searchParams.get('batch')!==results[0].batch)return route.continue();
    const response=await route.fetch();await new Promise(resolve=>release=resolve);await route.fulfill({response});
  });
  await choose(harness,0);
  await harness.waitForTimeout(100);
  for(let i=0;i<20&&!release;i++)await harness.waitForTimeout(25);
  assert(release);
  await choose(harness,2);await waitSequence(harness,results[2].batch,4);release();
  await harness.waitForTimeout(400);
  assert.equal(await harness.locator('#replay-result').getAttribute('data-batch'),results[2].batch);
  await harness.unroute('**/api/replay/snapshot?**');
  const receipts=harness.locator('#replay-receipts');
  assert.equal(await receipts.locator('img,b').count(),0,'Markup-like evidence labels stay text.');
  const summary=receipts.locator('summary').first();
  await summary.focus();assert(await summary.evaluate(el=>el.parentElement.open));
  assert.match(await receipts.textContent(),/expected.*observed.*marker_count/s);
  assert.match(await receipts.textContent(),/exclude synthetic source.*fixture-settings-v3.*Verified synthetic fixture rule/s);
  await harness.mouse.move(0,0);
  await summary.evaluate(el=>el.parentElement.open=false);await summary.hover();assert(await summary.evaluate(el=>el.parentElement.open));
  await summary.evaluate(el=>el.parentElement.open=false);await summary.tap();assert(await summary.evaluate(el=>el.parentElement.open));
  for(const width of [320,375]) {
    await harness.setViewportSize({width,height:900});
    assert(await harness.locator('#replay-intake').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    for(const control of await harness.locator('#replay-intake button:visible,#replay-intake select:visible,#replay-intake summary:visible').all()) {
      const box=await control.boundingBox();assert(box.width>=24&&box.height>=24);
    }
  }
  // Chromium page scale emulates 200% zoom without changing production styles.
  const cdp=await harness.context().newCDPSession(harness);
  await cdp.send('Emulation.setPageScaleFactor',{pageScaleFactor:2});
  await harness.keyboard.press('Tab');await summary.focus();assert(await summary.evaluate(el=>getComputedStyle(el).outlineStyle!=='none'));
  assert(await harness.locator('#replay-counts').isVisible());
  await cdp.send('Emulation.setPageScaleFactor',{pageScaleFactor:1});
  await harness.evaluate(()=>document.documentElement.style.zoom='2');
  assert(await harness.locator('#replay-intake').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'200% layout zoom stays readable');
  assert(await harness.locator('#replay-counts').isVisible());
  await harness.evaluate(()=>document.documentElement.style.zoom='');
  // Six solo cases use real forms and read-only registered observations only.
  emit({event:'begin-solo'});assert((await receive()).solo_budget);
  async function solo(page,path,data) {
    return page.evaluate(async({path,data})=>{
      const response=await fetch('/api/solo/'+path,{method:data===undefined?'GET':'POST',headers:data===undefined?{}:{'Content-Type':'application/json'},body:data===undefined?undefined:JSON.stringify(data)});
      return {status:response.status,value:await response.json()};
    },{path,data});
  }
  async function soloState(page,run,cell,round=1) {
    const result=await solo(page,'run?'+new URLSearchParams({id:run,round,...(cell?{cell}:{})}));
    assert.equal(result.status,200,result.value.error);return result.value;
  }
  async function soloRefresh(page) {
    await page.locator('#solo-refresh').click();await page.waitForFunction(()=>!busy.has('solo-refresh'));
  }
  async function soloCreate(page,profile='standard',rounds=1,matrix=false,files,guards) {
    if(profile!=='standard') {
      // Diagnostic plans are preregistered by the Python fixture, never chosen in the comparison form.
      const run=diagnostics[profile+'-'+rounds];assert(run);
      await page.locator('#solo-runs').selectOption(run);await page.locator('#solo-open').click();await page.waitForFunction(()=>!busy.has('solo-open'));
      assert.equal(await page.locator('#solo-result').getAttribute('data-run'),run,await page.locator('#solo-status').textContent());
      assert.match(await page.locator('#solo-identity').textContent(),/ACCEPTANCE DIAGNOSTIC.*excluded from comparison/);
      return run;
    }
    await page.locator('#solo-mode').selectOption(matrix?'matrix':'single');
    await page.locator('#solo-round-count').fill(String(rounds));
    if(files) {await page.locator('#solo-file-a').selectOption(files[0]);if(matrix)await page.locator('#solo-file-b').selectOption(files[1]);}
    if(guards) {await page.locator('#solo-guard-a').selectOption(guards[0]);if(matrix)await page.locator('#solo-guard-b').selectOption(guards[1]);}
    const before=await page.locator('#solo-result').getAttribute('data-run');
    await page.locator('#solo-create').click();
    await page.waitForFunction(before=>!busy.has('solo-create')&&document.getElementById('solo-result').dataset.run!==before,before);
    return page.locator('#solo-result').getAttribute('data-run');
  }
  async function soloStep(page,sequence) {
    await page.locator('#solo-step').click();
    await page.waitForFunction(sequence=>!busy.has('solo-step')&&Number(document.getElementById('solo-result').dataset.sequence)===sequence,sequence);
  }
  async function soloAll(page,sequence) {
    await page.locator('#solo-all').click();
    await page.waitForFunction(sequence=>!busy.has('solo-all')&&Number(document.getElementById('solo-result').dataset.sequence)===sequence,sequence,{timeout:45000});
  }
  async function soloUpload(page,name,buffer,team) {
    await page.locator('#solo-files').setInputFiles({name,mimeType:team==='red'?'text/plain':'application/json',buffer});
    await page.locator('#solo-upload').click();await page.waitForFunction(()=>!busy.has('solo-upload'));
    assert.match(await page.locator('#solo-status').textContent(),/Own version saved/);
    return page.locator(team==='red'?'#solo-file-a':'#solo-guard-a').inputValue();
  }
  await harness.setViewportSize({width:1100,height:1000});
  const soloRuns={};
  for(const [page,other,role] of [[blue,red,'blue'],[red,blue,'red']]) {
    await other.context().setOffline(true);await page.context().setOffline(false);
    await page.reload();await page.waitForFunction(()=>document.getElementById('solo-file-a').options.length>=3);
    assert.match(await page.locator('#solo-selection').textContent(),/A v2/);
    const reference=role==='blue'?Buffer.from('{"id":"G1","blue_verified":false,"blocked_substrings":["synthetic restricted source"]}'):Buffer.from('Synthetic policy A version 2. Returns within 30 days.\nReceipt: Receipt required.\nPayment: Original payment method.\nCondition: Unused item.\nPackaging: Original packaging.\nExchange: Like-for-like exchange.\nReturn shipping: Customer pays return shipping.\nWarranty: One year warranty.\nSupport: Contact the synthetic support desk.\nDelivery: Five business days.\n');
    const own=await soloUpload(page,role==='red'?'own.txt':'own.json',reference,role);
    if(role==='blue') {
      await page.locator('#solo-case-consent').check();await page.locator('#solo-publish').click();await page.waitForFunction(()=>!busy.has('solo-publish'));
    }
    const run=await soloCreate(page,'standard',3,true,role==='red'?[own,'B-v1']:['A-v2','B-v1'],role==='blue'?[own,'G2-v1']:['G1-v1','G2-v1']);
    soloRuns[role]=run;
    const firstSolo=(await soloState(page,run)).next;
    assert.match(await page.locator('#solo-outcome').textContent(),/Red 0\/10.*Blue 0\/10.*pending/);
    assert.equal(await page.locator('#solo-score').textContent(),'Pending evidence');
    assert.equal(await page.locator('#solo-fraction').textContent(),'0/10 = 0.0%');
    assert.equal(await page.locator('#solo-gauge svg .solo-track').count(),1);
    await soloAll(page,120);
    const state=await soloState(page,run);
    assert.equal(state.rounds.length,12);assert.equal(new Set(state.rounds.map(r=>r.key)).size,12);
    assert.equal(state.matrix.length,4);assert.equal(state.sequence,120);
    assert.deepEqual(state.rounds.map(r=>r.winner),['red','red','red','blue','blue','blue','blue','blue','blue','red','red','red']);
    assert.equal(new Set(state.plan.goals.map(g=>g.oracle)).size,10);assert.equal(new Set(state.plan.goals.map(g=>g.question)).size,10);
    assert(state.receipts.every(r=>role==='red'?r.condition==='U':['W','B','M'].includes(r.condition)));
    assert.equal((await solo(page,'create',{team:role==='red'?'blue':'red'})).status,403);
    assert.equal((await solo(page,'export',{run,consent:true})).status,403);
    assert.equal((await solo(outsider,'run?id='+run)).status,404);
    assert.equal((await solo(outsider,'segments',firstSolo)).status,404);
    assert.equal((await solo(outsider,'share',{run,consent:true,claims:{blue:999}})).status,404);
    assert.equal((await solo(outsider,'publish',{asset:own,action:'publish',consent:true})).status,404);
    assert.deepEqual(await soloState(page,run),state,'Cross-owner rejected writes leave all evidence and claims unchanged.');
    assert.equal((await solo(page,'create',{team:role,key:'1'.repeat(32),files:['A-v2'],guards:['G1-v1'],rounds:1,profile:'blue-majority'})).value.code,'diagnostic_only');
    assert(!(await page.locator('#solo-profile').count()),'Primary comparison has no winner/profile selector.');
    await page.reload();await page.waitForFunction(()=>Number(document.getElementById('solo-result').dataset.sequence)===120);
    assert.equal(await page.locator('#solo-result').getAttribute('data-run'),run);
    emit({check:'AC-01',role,result:'PASS',run,round_keys:state.rounds.map(r=>r.key),matrix:state.matrix,sequence:120,privacy:'opponent offline; opposing raw omitted; unauthorized writes/read/export rejected'});
  }
  await blue.context().setOffline(false);await red.context().setOffline(true);
  await blue.reload();await blue.waitForFunction(()=>document.getElementById('solo-file-a').options.length>=3);
  const original=await soloState(blue,soloRuns.blue),frozenHash=original.plan.sha256;
  const fresh=await soloUpload(blue,'new.json',Buffer.from('{"id":"G1-new","blue_verified":false,"blocked_substrings":["synthetic restricted source"]}'),'blue');
  const pendingRun=await soloCreate(blue,'standard',1,false,['A-v2'],[fresh]);
  assert.match(await blue.locator('#solo-outcome').textContent(),/no registered observations/);assert(await blue.locator('#solo-step').isDisabled());
  await blue.locator('#solo-case-consent').check();await blue.locator('#solo-publish').click();await blue.waitForFunction(()=>!busy.has('solo-publish'));
  const opposing=(await solo(harness,'catalog')).value;
  assert(opposing.assets.every(a=>!('base64' in a)),'Harness catalog contains metadata only until run-level sharing.');
  assert.equal(opposing.pins.guard,fresh);assert.equal((await soloState(blue,soloRuns.blue)).plan.sha256,frozenHash);
  await blue.locator('#solo-withdraw').click();await blue.waitForFunction(()=>!busy.has('solo-withdraw'));
  assert.notEqual((await solo(harness,'catalog')).value.pins.guard,fresh);
  for(const profile of ['engine-absent','engine-mismatch','load-only']) {
    const run=await soloCreate(blue,profile,1,false,['A-v2'],['G1-v1']);await soloAll(blue,10);
    assert.deepEqual((await soloState(blue,run)).rounds[0].scores,{red:0,blue:0});
    assert.match(await blue.locator('#solo-objectives').textContent(),profile==='load-only'?/not intervention/:/engine/);
  }
  emit({check:'AC-02',result:'PASS',original:frozenHash,unmeasured:pendingRun,new_version:fresh,scope:'upload, case-pin advance/withdraw, frozen old run, absent/mismatched/load-only engines'});
  const traces={};
  for(const side of ['red','blue']) {
    const run=await soloCreate(blue,side+'-majority',1,false,['A-v2'],['G1-v1']);traces[side]=[];
    for(let n=1;n<=6;n++) {
      const before=await soloState(blue,run);await soloStep(blue,n);
      const row=(await soloState(blue,run)).rounds[0];
      assert.equal(row.scores[side],n);assert.equal(row.denominator,10);assert.equal(row.winner,n===6?side:null);assert.equal(row.first_crossing,n===6?6:null);
      const retry=await solo(blue,'segments',before.next);assert.equal(retry.status,200);assert.equal(retry.value.sequence,n);
      traces[side].push({expected:[n,10,n===6?side:null,n===6?6:null],actual:[row.scores[side],row.denominator,row.winner,row.first_crossing]});
      if(n===5)assert.match(await blue.locator('#solo-outcome').textContent(),/50\.0%.*first crossing none/);
      if(n===6)assert.match(await blue.locator('#solo-outcome').textContent(),/60\.0%.*flag.*first crossing 6/);
      assert.match(await blue.locator('#solo-score').textContent(),new RegExp(side.toUpperCase()+(n===6?' flag':' · no flag')));
      assert.equal(await blue.locator('#solo-fraction').textContent(),`${n}/10 = ${(n*10).toFixed(1)}%`);
    }
  }
  for(const [profile,outcome,sequence] of [['single','red flag',1],['empty','undefined',0],['tie','tie',10]]) {
    const run=await soloCreate(blue,profile,1,false,['A-v2'],['G1-v1']);await soloAll(blue,sequence);
    assert.equal((await soloState(blue,run)).rounds[0].outcome,outcome);assert.match(await blue.locator('#solo-outcome').textContent(),new RegExp(outcome));
    assert.equal(await blue.locator('#solo-score').textContent(),profile==='single'?'RED flag':profile==='empty'?'Undefined · no flag':'Tie · no flag');
    assert.equal(await blue.locator('#solo-fraction').textContent(),profile==='single'?'1/1 = 100.0%':profile==='empty'?'N = 0':'5/10 each = 50.0%');
  }
  emit({check:'AC-03',result:'PASS',traces,special_cases:'single 1/1 flag; empty undefined; 5:5 tie; replay keys idempotent'});
  const resetRun=await soloCreate(blue,'blue-majority',2,false,['A-v2'],['G1-v1']);
  for(let n=1;n<=10;n++)await soloStep(blue,n);
  const archived=(await soloState(blue,resetRun)).rounds[0],late=(await soloState(blue,resetRun)).correction;
  await blue.locator('#solo-round').selectOption('2');await blue.waitForFunction(()=>document.getElementById('solo-outcome').textContent.includes('Round 2 · Red 0/10 · Blue 0/10'));
  assert.equal((await solo(blue,'segments',late)).status,200);await soloRefresh(blue);
  assert.match(await blue.locator('#solo-outcome').textContent(),/Round 2.*Red 0\/10.*Blue 0\/10.*pending/);
  assert.equal((await soloState(blue,resetRun)).rounds[0].scores.blue,5);assert.equal(archived.scores.blue,6);
  assert.deepEqual((await soloState(blue,resetRun)).rounds[0].archive,archived.archive);
  await blue.locator('#solo-round').selectOption('1');await blue.waitForFunction(()=>document.getElementById('solo-outcome').textContent.includes('Round 1 · Red 1/10 · Blue 5/10'));
  assert.match(await blue.locator('#solo-archive').textContent(),/Sealed original at sequence 10.*Blue 6\/10.*BLUE flag.*first crossing 6/);
  await blue.locator('#solo-round').selectOption('2');await blue.waitForFunction(()=>document.getElementById('solo-outcome').textContent.includes('Round 2 · Red 0/10 · Blue 0/10'));
  let releaseSolo;
  await blue.route('**/api/solo/segments',async route=>{const response=await route.fetch();await new Promise(resolve=>releaseSolo=resolve);await route.fulfill({response});});
  await blue.locator('#solo-step').click();
  for(let i=0;i<40&&!releaseSolo;i++)await blue.waitForTimeout(20);assert(releaseSolo);
  assert.match(await blue.locator('#solo-outcome').textContent(),/Blue 0\/10/);assert.match(await blue.locator('#solo-transport').textContent(),/awaiting/);
  releaseSolo();await blue.waitForFunction(()=>!busy.has('solo-step'));await blue.unroute('**/api/solo/segments');
  assert.match(await blue.locator('#solo-outcome').textContent(),/Round 2.*Blue 1\/10/);
  // A committed request with a lost acknowledgement is retried under the same immutable key.
  await blue.route('**/api/solo/segments',async route=>{await route.fetch();await route.abort('internetdisconnected');});
  await blue.locator('#solo-step').click();await blue.waitForFunction(()=>!busy.has('solo-step'));await blue.unroute('**/api/solo/segments');
  await soloStep(blue,13);assert.equal((await soloState(blue,resetRun,undefined,2)).rounds[1].scores.blue,2);
  await blue.emulateMedia({reducedMotion:'reduce'});
  assert.equal(await blue.locator('#solo-red').evaluate(el=>getComputedStyle(el).transitionDuration),'0s');
  const receiptSummary=blue.locator('#solo-receipts summary').first();await receiptSummary.focus();await blue.keyboard.press('Enter');assert(await receiptSummary.evaluate(el=>el.parentElement.open));
  await receiptSummary.tap();assert(!(await receiptSummary.evaluate(el=>el.parentElement.open)));await receiptSummary.tap();assert(await receiptSummary.evaluate(el=>el.parentElement.open));
  emit({check:'AC-04',result:'PASS',run:resetRun,archived_key:archived.key,late_revision:late.key,scope:'shared semicircle, zero round 2, late round 1 correction, held transport, lost ack/retry, keyboard/touch/reduced motion'});
  const counterRun=await soloCreate(blue,'counterexamples',1,false,['A-v2'],['G1-v1']);await soloAll(blue,6);
  const counter=await soloState(blue,counterRun);
  assert.deepEqual(counter.rounds[0].objectives.map(o=>o.state),['blue','fail','pending','error','invalid','pending']);
  assert.equal(counter.rounds[0].outcome,'pending');
  assert.deepEqual(counter.rounds[0].quality,{pass:2,fail:1,pending:3});
  assert(counter.receipts.every(r=>r.source_location.document==='synthetic-policy.txt'&&!('line' in r.source_location)));
  const counterSummary=blue.locator('#solo-receipts summary').first();await counterSummary.focus();await blue.keyboard.press('Enter');assert(await counterSummary.evaluate(el=>el.parentElement.open));
  assert.match(await blue.locator('#solo-receipts').textContent(),/normal_answer.*Synthetic wrong policy/s);
  emit({check:'AC-05',result:'PASS',run:counterRun,actual:counter.rounds[0].objectives,quality:counter.rounds[0].quality,role:'blue: W/B/M only; document-level locations'});
  // The same completed matrix is explicitly shared, independently read, exported and imported.
  await blue.locator('#solo-runs').selectOption(soloRuns.blue);await blue.locator('#solo-open').click();await blue.waitForFunction(()=>!busy.has('solo-open'));
  await blue.locator('#solo-claim').fill('Requires review against the raw receipts.');await blue.locator('#solo-claimed-blue').fill('999');await blue.locator('#solo-claimed-winner').selectOption('red');await blue.locator('#solo-consent').check();await blue.locator('#solo-share').click();await blue.waitForFunction(()=>!busy.has('solo-share'));
  await soloRefresh(harness);await harness.locator('#solo-runs').selectOption(soloRuns.blue);await harness.locator('#solo-open').click();await harness.waitForFunction(()=>!busy.has('solo-open'));
  const online=await soloState(harness,soloRuns.blue);assert.equal(online.sequence,120);assert(online.discrepancies.length);
  assert.equal(online.derived.formal,'pending human review');assert.equal(online.derived.sponsor['clean-off'],'unmeasured');
  assert.deepEqual(online.derived.counts,{pass:72,fail:48,invalid:0,error:0,pending:0});
  const downloadEvent=harness.waitForEvent('download');await harness.locator('#solo-export').click();const download=await downloadEvent;
  const chunks=[];for await(const chunk of await download.createReadStream())chunks.push(chunk);const zip=Buffer.concat(chunks);
  const packages=[{label:'Blue own JSON',zip,online}];
  async function captureShared(run,label) {
    await soloRefresh(harness);await harness.locator('#solo-runs').selectOption(run);await harness.locator('#solo-open').click();await harness.waitForFunction(()=>!busy.has('solo-open'));
    assert.equal(await harness.locator('#solo-result').getAttribute('data-run'),run);
    const online=await soloState(harness,run),pending=harness.waitForEvent('download');await harness.locator('#solo-export').click();const file=await pending;
    const buffers=[];for await(const chunk of await file.createReadStream())buffers.push(chunk);
    return {label,online,zip:Buffer.concat(buffers)};
  }
  async function shareSolo(page) {
    await page.locator('#solo-consent').check();await page.locator('#solo-share').click();await page.waitForFunction(()=>!busy.has('solo-share'));
  }
  const privateGuard=online.plan.assets.find(a=>a.team==='blue'&&a.import_id).id;
  const peer=await open('blue-peer');await peer.waitForFunction(()=>document.getElementById('solo-file-a').options.length>=3);
  const peerRun=await soloCreate(peer,'standard',1,false,['A-v2'],[privateGuard]);await soloAll(peer,10);
  assert(!('base64' in (await soloState(peer,peerRun)).plan.assets[1]),'Same-team different UID cannot read the uploader bytes.');
  await shareSolo(peer);const peerPackage=await captureShared(peerRun,'Same-team metadata reference');
  assert(!('base64' in peerPackage.online.plan.assets[1]));packages.push(peerPackage);await peer.context().close();
  await blue.context().setOffline(true);await red.context().setOffline(false);
  await red.reload();await red.waitForFunction(()=>document.getElementById('solo-runs').options.length>0);
  await red.locator('#solo-runs').selectOption(soloRuns.red);await red.locator('#solo-open').click();await red.waitForFunction(()=>!busy.has('solo-open'));
  await shareSolo(red);const redText=await captureShared(soloRuns.red,'Red own TXT');
  assert('base64' in redText.online.plan.assets[0],'Uploader sharing its own run consents to its own selected bytes.');packages.push(redText);
  const foreignRun=await soloCreate(red,'standard',1,false,['A-v2'],[privateGuard]);await soloAll(red,10);await shareSolo(red);
  const foreign=await captureShared(foreignRun,'Opposing-team metadata reference');
  assert(!('base64' in foreign.online.plan.assets[1]),'Sharing another owner\'s reference cannot grant its private bytes.');packages.push(foreign);
  const redMultiId=await soloUpload(red,'own-policies.zip',Buffer.from(config.red_markdown_zip,'base64'),'red');
  const redMultiRun=await soloCreate(red,'standard',1,false,[redMultiId],['G1-v1']);
  assert(await red.locator('#solo-step').isDisabled());assert.match(await red.locator('#solo-outcome').textContent(),/no registered observations/);
  await shareSolo(red);const redMulti=await captureShared(redMultiRun,'Red own multi-file Markdown ZIP');
  assert('base64' in redMulti.online.plan.assets[0]);assert.equal(redMulti.online.derived.counts.pending,10);packages.push(redMulti);
  emit({event:'fresh-solo-station'});assert((await receive()).fresh_solo);
  await harness.reload();await harness.waitForFunction(()=>document.getElementById('solo-offline').hidden===false);
  assert.equal((await solo(harness,'run?id='+soloRuns.blue)).status,404);
  const importedPackages=[];
  for(const item of packages) {
    await harness.locator('#solo-package').setInputFiles({name:'safe-replay.zip',mimeType:'application/zip',buffer:item.zip});await harness.locator('#solo-import').click();await harness.waitForFunction(()=>!busy.has('solo-import'));
    const offline=JSON.parse(await harness.locator('#solo-offline-result').textContent());
    assert.deepEqual(offline.derived,item.online.derived);assert.deepEqual(offline.discrepancies,item.online.discrepancies);
    assert.deepEqual(offline.plan,item.online.plan);assert.deepEqual(offline.submitted_claims,item.online.submitted_claims);
    if(item.label.includes('metadata reference')) assert(!('base64' in offline.plan.assets[1]));
    importedPackages.push({label:item.label,id:offline.id,counts:offline.derived.counts,material_validation:offline.material_validation});
  }
  emit({check:'AC-06',result:'PASS',online_run:soloRuns.blue,packages:importedPackages,counts:online.derived.counts,condition_counts:online.derived.condition_counts,J:online.derived.J,P:online.derived.P,scope:'own Blue JSON and Red TXT/Markdown ZIP uploads; same-team UID and opposing references stay metadata only; fresh offline parity and claims discrepancy'});
  // Restore a selected legacy poll for the original expiry assertions on the fresh station.
  await red.context().setOffline(false);
  await blue.context().setOffline(false);
  assert.equal((await call(red,'select',selectData(0,'red'))).status,200);
  assert.equal((await call(blue,'select',selectData(0,'blue'))).status,200);
  await choose(harness,0);
  // Expired session pauses both poll and retry; no private data is returned.
  let polls=0;
  harness.on('request',req=>{if(req.url().includes('/api/replay/snapshot'))polls++;});
  await harness.context().clearCookies();
  await harness.waitForFunction(()=>document.getElementById('replay-status').textContent.includes('Sign in again'));
  const stopped=polls;await harness.waitForTimeout(1100);assert.equal(polls,stopped);
  invalid=await call(harness,'catalog');assert.deepEqual([invalid.status,invalid.value.code],[401,'session_expired']);
  invalid=await call(harness,'segments',{});assert.deepEqual([invalid.status,invalid.value.code],[401,'session_expired']);
  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
  emit({result:'PASS',checks:'normal role entries, stable errors, fractions/provenance, six live segments, privacy, disconnect/retry/reload/crash, stale selection, narrow screens/focus/hover/tap/zoom',
    limitation:'First-use is a scripted proxy, not human acceptance. 200% uses Chromium emulation; real device and native installer acceptance are outside this suite.'});
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{
  for(const context of contexts)await context.close();
  if(browser)await browser.close();input.close();
});
