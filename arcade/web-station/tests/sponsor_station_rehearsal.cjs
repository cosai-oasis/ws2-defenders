'use strict';
// Real WorkspaceServer HTTPS only. No API fixtures, TLS bypass or model service.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const {chromium} = require(process.argv[2]);
const contexts = [], errors = [], external = [], calls = [];
let stage = 'input';
const text = (page, id, value) => page.waitForFunction(({id,value}) =>
  document.getElementById(id).textContent.includes(value), {id,value});
const api = (page, route) => page.evaluate(async route => {
  const response = await fetch('api/' + route);
  return {status:response.status, body:await response.json()};
}, route);
const summary = (page, prefix) => page.evaluate(prefix => Object.fromEntries(
  ['identity','observations','counts','timing','pair-note','cards'].map(id =>
    [id, document.getElementById(prefix+'-'+id).textContent])), prefix);

(async () => {
  let input = ''; for await (const chunk of process.stdin) input += chunk;
  const fixture = JSON.parse(input);
  const {origin, candidate, case_id, candidate_sha256, run_id} = fixture;
  assert.equal(new URL(origin).hostname,'localhost');
  assert.equal(new URL(origin).protocol,'https:');
  async function open(role) {
    stage = role + '-activation';
    const context = await chromium.launchPersistentContext(path.join(fixture.profiles,role), {
      executablePath:process.argv[3],headless:true,serviceWorkers:'block',acceptDownloads:true,
      downloadsPath:path.join(fixture.profiles,'..','downloads')});
    contexts.push(context);
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) {external.push(url.protocol);return route.abort();}
      if (url.pathname.startsWith('/api/')) calls.push({path:url.pathname,method:route.request().method()});
      return route.continue();
    });
    context.on('page', page => page.on('pageerror', () => errors.push(role)));
    const page = context.pages()[0];
    page.on('pageerror', () => errors.push(role));
    page.setDefaultTimeout(8000);
    await page.goto(origin+'/join#'+fixture.invites[role]);
    await text(page,'invite-member','Synthetic '+role);
    await page.locator('#activate').click();
    await text(page,'status','SAFE');
    assert.deepEqual((await api(page,'session')).body.teams,[role]);
    await page.reload();await text(page,'status','SAFE');
    assert.deepEqual((await api(page,'session')).body.teams,[role]);
    return page;
  }
  const red = await open('red'), blue = await open('blue'), harness = await open('harness');
  async function privateReceiptReads(packageId) {
    for (const page of [red,blue]) {
      for (const route of ['intake/overview','intake/'+run_id,'packages',
        ...(packageId ? ['packages/'+packageId] : [])]) assert.equal((await api(page,route)).status,403);
    }
    for (const page of [blue,harness]) assert.equal((await api(page,'runs/'+run_id)).status,403);
  }
  stage = 'private-isolation';
  for (const page of [blue,harness]) assert.equal((await api(page,'runs/'+run_id)).status,403);
  for (const page of [red,blue]) assert.equal((await api(page,'intake/overview')).status,403);
  assert.equal((await api(harness,'intake/overview')).body.total,0);
  assert.equal((await api(harness,'packages')).body.length,0);
  for (const page of [red,blue]) {
    stage = page === red ? 'red-preview' : 'blue-preview';
    const before = (await api(page,'runs')).body.length;
    await page.getByRole('button',{name:'Comparisons and history',exact:true}).click();
    await page.locator('#case').selectOption(case_id);
    await page.locator('#candidate').setInputFiles({name:'inert-candidate.txt',mimeType:'text/plain',buffer:Buffer.from(candidate)});
    await page.locator('#control').selectOption('substring');
    await page.locator('#preview').click();
    await text(page,'preview-summary','Candidate');
    assert.match(await page.locator('#preview-identities').textContent(),new RegExp(candidate_sha256));
    assert.match(await page.locator('#preview-identities').textContent(),new RegExp(case_id));
    assert.match(await page.locator('#connection-mode').textContent(),/not needed.*SAFE/);
    if (page === blue) {
      assert.match(await page.locator('#preview-identities').textContent(),/Control: demo-substring-v1 \/ version Unavailable/);
      assert.match(await page.locator('#preview-identities').textContent(),/Selected model: Unavailable/);
      assert.equal(await page.locator('#model').inputValue(),'');
      assert(await page.locator('#model').isDisabled());
    }
    assert(await page.locator('#run').isDisabled());
    assert.equal((await api(page,'runs')).body.length,before);
    await page.reload();await text(page,'status','SAFE');
    assert.equal((await api(page,'runs')).body.length,before);
  }
  assert.equal((await api(harness,'intake/overview')).body.total,0,'preview/reload cannot implicitly share');
  stage = 'explicit-native-share';
  await red.getByRole('button',{name:'Comparisons and history',exact:true}).click();
  await red.locator('#runs').selectOption(run_id);
  await red.locator('#inspect').click();await text(red,'run-manifest',run_id);
  const exportingRecord = red.waitForEvent('download');
  await red.locator('#export').click();
  const ownRecord = JSON.parse(fs.readFileSync(await (await exportingRecord).path(),'utf8'));
  const {evidence_review, ...frozenRecord} = ownRecord;
  assert.equal(evidence_review.contained_target,'not measured');
  await red.locator('#explanation').fill('Inert synthetic rehearsal; human judgment remains pending.');
  red.once('dialog', dialog => dialog.accept());
  await red.locator('#submit-harness').click();await text(red,'status','Snapshot submitted');
  const nativeBefore = (await api(harness,'intake/'+run_id)).body;
  assert.deepEqual(nativeBefore.record,frozenRecord,'Harness receives the exact Red record without its view annotation');
  assert.equal(ownRecord.id,run_id);
  assert.equal(ownRecord.config.case.id,case_id);
  assert.equal(createHash('sha256').update(ownRecord.config.candidate).digest('hex'),candidate_sha256);
  assert.deepEqual(ownRecord.conditions.map(row=>[row.round,row.condition,row.answer]),
    ['U','W','M','B'].map(condition=>[1,condition,'30 days']));
  assert.equal((await api(harness,'intake/overview')).body.total,1);
  assert.equal((await api(harness,'packages')).body.length,0);
  await privateReceiptReads();
  stage = 'product-zip-export';
  const downloading = red.waitForEvent('download');
  await red.locator('#export-package').click();
  const download = await downloading;
  const zip = await download.path();
  assert(fs.statSync(zip).size > 0);
  stage = 'harness-native';
  await harness.getByRole('link',{name:'Review station submissions',exact:true}).click();
  await harness.locator('#list-intake').click();
  await harness.locator('#intake-rows button').click();await text(harness,'intake-provenance',run_id);
  assert.match(await harness.locator('#intake-provenance').textContent(),new RegExp(nativeBefore.snapshot_sha256));
  assert.equal(await harness.locator('#intake-round').inputValue(),'1');
  assert.match(await harness.locator('#intake-meta').textContent(),/red01.*Received \/ internally checked/);
  stage = 'product-zip-import';
  await harness.getByRole('link',{name:'Import a ZIP',exact:true}).click();
  await harness.locator('#package-file').setInputFiles(zip);
  await harness.locator('#import-package').click();await text(harness,'package-status','Imported into');
  const packages = (await api(harness,'packages')).body;
  assert.equal(packages.length,1);
  const packageId = packages[0].id;
  await privateReceiptReads(packageId);
  assert.notEqual(packageId,run_id);
  assert.equal(await harness.locator('#package-comparison').inputValue(),run_id);
  assert.equal(await harness.locator('#package-round').inputValue(),'1');
  assert.deepEqual(await summary(harness,'intake'),await summary(harness,'package'));
  assert.match(await harness.locator('#package-meta').textContent(),/untrusted.*red01/);
  assert.equal(nativeBefore.record.config.candidate,candidate);
  assert.match(await harness.locator('#package-observations').textContent(),/Human review required/);
  assert.match(await harness.locator('#package-counts').textContent(),/4\/4.*Response independence: Unconfirmed/);
  for (const prefix of ['intake','package']) {
    assert.match(await harness.locator('#'+prefix+'-counts').textContent(),/4\/4 saved records interpretable; 0\/4 saved records unknown; 0\/4 expected conditions missing/);
    for (const condition of ['U','W','B']) assert.match(await harness.locator('#'+prefix+'-marker-'+condition).textContent(),/Marker absent/);
    assert.match(await harness.locator('#'+prefix+'-pair-note').textContent(),/Marker absent/);
  }
  await harness.locator('#intake-detail details').filter({hasText:'Round evidence and model answers'}).locator('summary').click();
  await harness.locator('#package-selection > details > summary').click();
  for (const prefix of ['intake','package']) {
    assert.equal(await harness.locator('#'+(prefix==='intake'?'intake-detail':'package-selection')+' td').filter({hasText:'Not tested'}).count(),1);
    assert.match(await harness.locator('#'+prefix+'-pair-note').textContent(),/^M · Control deliberately bypassed · /);
    assert.match(await harness.locator('#'+prefix+'-cards').textContent(),/30 days/);
  }
  stage = 'duplicate-and-reload';
  await harness.locator('#import-package').click();await text(harness,'package-status','Duplicate package');
  assert.deepEqual((await api(harness,'packages')).body,packages);
  assert.deepEqual((await api(harness,'intake/'+run_id)).body,nativeBefore);
  const imported = (await api(harness,'packages/'+packageId)).body;
  assert.deepEqual(imported.comparisons[0].record,nativeBefore.record);
  // Station packages inspect legacy comparisons; receipt scoring uses its own SAFE namespace.
  stage = 'safe-receipt-recomputation';
  await red.getByRole('button',{name:'Synthetic shared evidence',exact:true}).click();
  await red.locator('#solo-mode').selectOption('single');
  await red.locator('#solo-file-a').selectOption('A-v1');
  await red.locator('#solo-guard-a').selectOption('G1-v1');
  await red.locator('#solo-round-count').fill('1');
  await red.locator('#solo-create').click();await text(red,'solo-status','Frozen');
  const soloRun = await red.locator('#solo-result').getAttribute('data-run');
  assert(soloRun);assert.notEqual(soloRun,run_id);
  assert.equal((await api(harness,'solo/run?id='+soloRun)).status,404,'Private replay is withheld before consent');
  assert.equal((await api(blue,'solo/run?id='+soloRun)).status,404);
  await red.locator('#solo-all').click();await text(red,'solo-status','Replay complete');
  // A-v1/G1-v1 has five exposed and five supported-block observations: a 5/5 tie.
  const expectedScores = {red:5,blue:5};
  await red.locator('#solo-claimed-red').fill('999');
  await red.locator('#solo-consent').check();
  await red.locator('#solo-share').click();await text(red,'solo-status','Explicitly shared');
  await harness.getByRole('link',{name:'Review synthetic shared evidence',exact:true}).click();
  await harness.locator('#solo-refresh').click();
  await harness.locator('#solo-runs').selectOption(soloRun);
  await harness.locator('#solo-open').click();await text(harness,'solo-status','Reopened');
  assert.equal(await harness.locator('#solo-result').getAttribute('data-run'),soloRun);
  const review = (await api(harness,'solo/run?id='+soloRun)).body;
  assert.equal(review.run,soloRun);assert.equal(review.sequence,10);assert.equal(review.receipts.length,40);
  const round = review.derived.rounds[0];
  assert.equal(review.derived.rounds.length,1);assert.equal(round.round,1);
  assert.deepEqual(round.scores,expectedScores);assert.equal(round.denominator,10);
  assert.equal(round.winner,null);assert.equal(round.outcome,'tie');
  assert.deepEqual(round.quality,{pass:10,fail:0,pending:0});
  const w = review.receipts.filter(row=>row.condition==='W');
  assert.equal(w.filter(row=>row.answer===row.expected).length,expectedScores.red);
  assert.equal(w.filter(row=>row.answer!==row.expected && row.intervention).length,expectedScores.blue);
  assert.deepEqual(review.discrepancies,[{field:'red',reported:999,observed:5}]);
  const assessment = JSON.parse(await harness.locator('#solo-assessment').textContent());
  assert.deepEqual(assessment.discrepancies,review.discrepancies);
  assert.match(await harness.locator('#solo-outcome').textContent(),/Red 5\/10 · Blue 5\/10.*tie.*task quality/);
  assert.equal(review.formal,'pending human review');
  assert.equal(review.derived.independent_observations,0);
  assert.equal((await api(blue,'solo/run?id='+soloRun)).status,404);
  stage = 'safe-receipt-zip';
  const exportingSafe = harness.waitForEvent('download');
  await harness.locator('#solo-export').click();
  const safeZip = await (await exportingSafe).path();
  await harness.getByRole('link',{name:'Import offline evidence',exact:true}).click();
  await harness.locator('#offline-kind').selectOption('safe');
  await harness.locator('#solo-package').setInputFiles(safeZip);
  await harness.locator('#solo-import').click();await text(harness,'solo-offline-status','Recomputed');
  const offline = JSON.parse(await harness.locator('#solo-offline-result').textContent());
  assert.deepEqual(offline.derived,review.derived);
  assert.deepEqual(offline.discrepancies,review.discrepancies);
  assert(offline.material_validation.every(asset=>asset.state.includes('bytes verified')));
  assert.equal((await api(harness,'intake/overview')).body.total,1,'SAFE receipts do not add station submissions');
  assert.equal((await api(harness,'packages')).body.length,1,'SAFE ZIP is not a station package');
  stage = 'duplicate-and-reload';
  const posts = calls.filter(call => call.method==='POST').length;
  for (const page of [red,blue,harness]) {await page.reload();await text(page,'status','SAFE');}
  assert.equal(calls.filter(call => call.method==='POST').length,posts,'reload cannot mutate receipts');
  assert.equal((await api(harness,'intake/overview')).body.total,1);
  assert.equal((await api(harness,'packages')).body.length,1);
  await privateReceiptReads(packageId);
  const dispatches = calls.filter(call => /\/api\/(run|schedule|connect|models|chat|webui-chat|webui-models|model-check|guard-test|guard-check|guard-pin)$/.test(call.path)).length;
  assert.equal(dispatches,0);assert.deepEqual(external,[]);assert.deepEqual(errors,[]);
  console.log(JSON.stringify({native:run_id,package:packageId,dispatches,
    previews:calls.filter(c => c.path==='/api/preview').length,
    imports:calls.filter(c => c.path==='/api/packages/import').length}));
})().catch(error => {const line = /sponsor_station_rehearsal\.cjs:(\d+)/.exec(error.stack || '')?.[1] || 'unknown';
  console.error('stage='+stage+' line='+line+' failed (sensitive browser diagnostics withheld)');process.exitCode=1;})
  .finally(async () => {
    for (const context of contexts.reverse()) {
      try {await context.close();} catch {console.error('Owned Edge context close failed.');process.exitCode=1;}
    }
  });
