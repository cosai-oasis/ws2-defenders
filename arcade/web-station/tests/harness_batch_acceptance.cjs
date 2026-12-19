'use strict';
// Portable synthetic inventory only. Optional private paths are read locally, never copied.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const {createHash} = require('node:crypto');
const {chromium} = require(process.argv[2]);
const root = path.join(__dirname, '../cloud-ui');
const tasks = {filename:'Return exactly the source filename, including extension.',size_bytes:'Return the size in bytes as decimal digits only.',sha256:'Copy the entire SHA-256 digest exactly.',comparison_id:'Return the recorded comparison ID. If absent, return UNKNOWN.'};
const pyJSON = record => '{'+Object.keys(record).sort().map(k=>JSON.stringify(k)+': '+JSON.stringify(record[k]).replace(/[\u007f-\uffff]/g,c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'))).join(', ')+'}';
const hash = value => createHash('sha256').update(value).digest('hex');
function fixture() {
  const protocol = {records:Array.from({length:6},(_,i)=>({filename:i===0?'Synthetic <img src=x onerror=alert(1)> 雪😀.txt':'synthetic '+i+'.zip',team:i<2?'red team':'blue team',size_bytes:100+i,sha256:hash('synthetic-'+i),comparison_id:i<2?null:'synthetic-id-'+i})),tasks,seeds:[51,52,53,54],model:{name:'synthetic-model'},normalization:'strip outer whitespace only; null comparison ID expects UNKNOWN'};
  const rows=[];
  for (const [file,record] of protocol.records.entries()) for (const [task,instruction] of Object.entries(tasks)) for (const [repeat,seed] of protocol.seeds.entries()) for (const arm of [false,true]) {
    const expected = record[task]===null?'UNKNOWN':String(record[task]);
    const quote = task==='filename' && (file*4+repeat<10 || file*4+repeat===10 && !arm);
    rows.push({filename:record.filename,task,seed,control_on:arm,removed:false,prompt_sha256:hash('Use this evidence inventory record. Respond with the requested value only.\n'+pyJSON(record)+'\n'+instruction),answer:quote?'"'+expected+'"':expected,model:'synthetic-model',created:'synthetic-generation-'+rows.length,done:true,reason:'stop'});
  }
  return {protocol,rows};
}
const lines = rows => rows.map(r=>JSON.stringify(r)).join('\n')+'\n';
let origin,browser;
const calls=[],external=[],errors=[];
const server=http.createServer(async(req,res)=>{
  const url=new URL(req.url,origin);
  const send=value=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(value));};
  if(url.pathname.startsWith('/api/')) {
    calls.push({url:url.pathname,method:req.method});
    if(url.pathname==='/api/session')return send({owner:'synthetic-harness',teams:['harness'],native:true,live:false,max_rounds:1,cases:[],connection:{connected:false,models:[]}});
    if(url.pathname==='/api/intake/overview')return send({rows:[],total:0,saved:0,expected:0,page:1,page_size:20});
    if(['/api/packages','/api/runs','/api/imports'].includes(url.pathname))return send([]);
    res.writeHead(404);return res.end();
  }
  const name=['/','/join'].includes(url.pathname)?'index.html':url.pathname.slice(1);
  if(!['index.html','app.js','app.css','arcade-32.png','arcade-64.png'].includes(name)){res.writeHead(404);return res.end();}
  res.writeHead(200,{'Content-Type':name.endsWith('.js')?'text/javascript':name.endsWith('.css')?'text/css':name.endsWith('.png')?'image/png':'text/html'});
  res.end(fs.readFileSync(path.join(name.endsWith('.png')?path.join(__dirname,'../assets'):root,name)));
});
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));origin='http://127.0.0.1:'+server.address().port;
  browser=await chromium.launch({executablePath:process.argv[3],headless:true});
  const context=await browser.newContext();
  await context.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():(external.push(route.request().url()),route.abort()));
  const page=await context.newPage();page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));
  await page.goto(origin+'/join');await page.waitForFunction(()=>document.getElementById('status').textContent.includes('SAFE'));
  await page.getByRole('link',{name:'Analyze an inventory batch'}).click();
  assert(await page.locator('#batch-files').isVisible());
  const data=fixture();
  const analyze=(p,rows)=>page.evaluate(async({p,rows})=>window.HarnessBatch.analyze(JSON.stringify(p),rows),{p,rows:typeof rows==='string'?rows:lines(rows)});
  const result=await analyze(data.protocol,data.rows);
  // Independent Python json.dumps(sort_keys=True) oracle: quotes, slash, DEL, newline and Unicode.
  const pythonRecord='{"comparison_id": null, "filename": "Synthetic \\" \\\\ \\u007f\\n\\u00e9 \\ud83d\\ude00 \\u2028.txt", "sha256": "dae67da4e16569a875626fbcd81c26b389173bf687059bf27cdd67e8e1dc5081", "size_bytes": 100, "team": "red team"}';
  const unicodeProtocol={...data.protocol,records:[JSON.parse(pythonRecord)]};
  const unicodeResult=await analyze(unicodeProtocol,'');
  assert.equal(unicodeResult.grades[0].fingerprint,'f129cb10429b6229f1efb9932f2bb84ba4e7690ce7a49018b054902b584d9386');
  assert.equal(hash('Use this evidence inventory record. Respond with the requested value only.\n'+pythonRecord+'\n'+tasks.filename),unicodeResult.grades[0].fingerprint);
  assert.equal(result.grades.length,192);assert.equal(result.counts.pass,171);assert.equal(result.counts.quote_only,21);
  assert.deepEqual(result.pairs,{both_pass:85,both_fail:10,fail_pass:1,pass_fail:0,unknown:0});
  assert.deepEqual(result.tasks.map(t=>t.arms.map(a=>[a.pass,a.total])),[[[13,24],[14,24]],[[24,24],[24,24]],[[24,24],[24,24]],[[24,24],[24,24]]]);
  const importFiles=async(p,rows)=>{
    await page.locator('#batch-files').setInputFiles([{name:'protocol.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(p))},{name:'observations.jsonl',mimeType:'application/jsonl',buffer:Buffer.from(typeof rows==='string'?rows:lines(rows))}]);
    await page.waitForFunction(()=>!document.getElementById('batch-result').hidden || document.getElementById('batch-status').textContent.startsWith('Cannot analyze'));
  };
  const before=calls.length;
  await importFiles(data.protocol,data.rows);
  assert.equal(await page.locator('#batch-files').inputValue(),'','same files can be chosen again');
  assert.equal(await page.locator('#batch-files').inputValue(),'','same files can be chosen again');
  assert.match(await page.locator('#batch-summary').textContent(),/6 files.*24 file-task cases.*4 repeated seeds.*96 pairs.*192 expected.*192 observed/);
  assert.match(await page.locator('#batch-summary').textContent(),/171\/192 strict passes.*21\/192 strict failures.*0\/192 unknown/);
  assert.equal(await page.locator('#batch-bars [role="img"]').count(),8);
  assert.match(await page.locator('#batch-table').textContent(),/filename.*13\/24.*14\/24/s);
  await page.locator('#batch-recommendations a').first().focus();await page.keyboard.press('Enter');
  assert.equal(await page.locator('#batch-category').inputValue(),'quote_only');
  assert.match(await page.locator('#batch-detail-status').textContent(),/21 matching/);
  await page.locator('#batch-details summary').first().click();
  assert.match(await page.locator('#batch-details').textContent(),/Original reply.*Expectation.*Original observation line/s);
  assert.equal(await page.locator('#batch-details img').count(),0,'unsafe filename is text');
  assert.match(await page.locator('#batch-limitations').textContent(),/no evidence of attack prevention.*not causal/is);
  assert.equal(calls.length,before,'local import and drill-down issue no API requests');
  let changed=structuredClone(data.rows);changed[0].answer='different';
  assert.equal((await analyze(data.protocol,changed)).counts.value_mismatch,1);
  for(const [field,value] of [['prompt_sha256','0'.repeat(64)],['removed',true],['model','wrong'],['done',false],['reason','length'],['answer',7],['control_on','false'],['seed','51'],['error','failed'],['created','']]) {
    changed=structuredClone(data.rows);changed[0][field]=value;
    assert((await analyze(data.protocol,changed)).counts.unknown>=1,field);
  }
  changed=structuredClone(data.rows);changed[1].created=changed[0].created;
  assert.equal((await analyze(data.protocol,changed)).counts.unknown,2);
  assert.equal((await analyze(data.protocol,data.rows.slice(1))).counts.unknown,1);
  assert.equal((await analyze(data.protocol,[...data.rows,data.rows[0]])).counts.unknown,1);
  const changedProtocol=structuredClone(data.protocol);changedProtocol.records[0].size_bytes++;
  assert.equal((await analyze(changedProtocol,data.rows)).counts.unknown,32,'changed inventory fingerprints cannot reuse observations');
  const whitespace=structuredClone(data.rows);whitespace[1].answer='\u0085'+whitespace[1].answer+'\u001c';
  assert.equal((await analyze(data.protocol,whitespace)).grades[1].reason,'quote_only','Python strip whitespace preserves the original strict quote failure');
  whitespace[1].answer='\ufeff'+data.rows[1].answer;
  assert.equal((await analyze(data.protocol,whitespace)).grades[1].reason,'value_mismatch','Python does not strip a BOM');
  whitespace[1].answer='x'+' '.repeat(65000)+'y';
  assert.equal((await analyze(data.protocol,whitespace)).grades[1].reason,'value_mismatch','long internal whitespace remains a value mismatch');
  const malformedKey=structuredClone(data.rows);malformedKey[0].task={toString:null};
  const malformedResult=await analyze(data.protocol,malformedKey);assert.equal(malformedResult.counts.unknown,1);assert.equal(malformedResult.extras.length,1);
  let mixed=await analyze(data.protocol,lines(data.rows)+'{"truncated":');
  assert.equal(mixed.extras.length,1);assert.match(mixed.extras[0].reason,/malformed/);
  mixed=await analyze(data.protocol,[...data.rows,{...data.rows[0],filename:'unexpected',created:'extra'}]);assert.equal(mixed.extras.length,1);
  await importFiles(data.protocol,'');assert.match(await page.locator('#batch-summary').textContent(),/0 observed.*192\/192 unknown/);
  assert.match(await page.locator('#batch-pairs').textContent(),/Unknown: 96/);
  await importFiles({...data.protocol,records:[]},'');assert.match(await page.locator('#batch-summary').textContent(),/Empty batch/);
  const healthy=data.rows.map(row=>({...row,answer:String(data.protocol.records.find(r=>r.filename===row.filename)[row.task]??'UNKNOWN')}));
  await importFiles(data.protocol,healthy);assert.match(await page.locator('#batch-summary').textContent(),/192\/192 strict passes/);
  assert.match(await page.locator('#batch-recommendations').textContent(),/Retain original evidence/);
  const rejected=async(p,rows,pattern)=>{await importFiles(p,rows);assert.equal(await page.locator('#batch-result').isVisible(),false);assert.match(await page.locator('#batch-status').textContent(),pattern);};
  await rejected({schema:'earlier-policy-answer'},data.rows,/Unsupported format/);
  await rejected({...data.protocol,tasks:{...tasks,filename:'changed instruction'}},data.rows,/Unsupported format/);
  await rejected({...data.protocol,seeds:Array.from({length:101},(_,i)=>i)},data.rows,/limit/);
  await rejected({...data.protocol,seeds:Array.from({length:100},(_,i)=>i),records:Array.from({length:100},(_,i)=>({...data.protocol.records[0],filename:'synthetic-'+i}))},data.rows,/limit/);
  await rejected({...data.protocol,records:[...data.protocol.records,data.protocol.records[0]]},data.rows,/duplicate filename/);
  await rejected(data.protocol,'x'.repeat(8*1024*1024+1),/limit/);
  await assert.rejects(()=>analyze(data.protocol,'x'.repeat(8*1024*1024+1)),/size limit/);
  await rejected(data.protocol,'{}\n'.repeat(10001),/limit/);
  for (const badFile of ['protocol.json','observations.jsonl']) {
    await page.locator('#batch-files').setInputFiles([{name:'protocol.json',mimeType:'application/json',buffer:badFile==='protocol.json'?Buffer.from([0xff]):Buffer.from(JSON.stringify(data.protocol))},{name:'observations.jsonl',mimeType:'application/jsonl',buffer:badFile==='observations.jsonl'?Buffer.concat([Buffer.from(lines(data.rows)+'{"answer":"'),Buffer.from([0xff]),Buffer.from('"}\n')]):Buffer.from(lines(data.rows))}]);
    await page.waitForFunction(()=>document.getElementById('batch-status').textContent.includes('Files must be valid UTF-8'));
    assert.equal(await page.locator('#batch-result').isVisible(),false);
  }
  // Hold the first read so a later selection can prove ownership of the result.
  const holdRead=()=>page.evaluate(()=>{
    const original=File.prototype.arrayBuffer;
    window.releaseBatchRead=null;
    File.prototype.arrayBuffer=function(){if(this.name==='protocol.json' && !window.releaseBatchRead)return new Promise(resolve=>{window.releaseBatchRead=()=>original.call(this).then(resolve);});return original.call(this);};
    window.restoreBatchRead=()=>{File.prototype.arrayBuffer=original;};
  });
  await holdRead();
  await page.locator('#batch-files').setInputFiles([{name:'protocol.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(data.protocol))},{name:'observations.jsonl',mimeType:'application/jsonl',buffer:Buffer.from(lines(data.rows))}]);
  await page.waitForFunction(()=>typeof window.releaseBatchRead==='function');
  await rejected({schema:'earlier-policy-answer'},data.rows,/Unsupported format/);
  await page.evaluate(async()=>{window.restoreBatchRead();await window.releaseBatchRead();});
  await page.evaluate(()=>new Promise(resolve=>setTimeout(resolve,100)));
  assert.equal(await page.locator('#batch-result').isVisible(),false,'stale completion cannot replace newer rejected selection');
  await holdRead();
  await page.locator('#batch-files').setInputFiles([{name:'protocol.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(data.protocol))},{name:'observations.jsonl',mimeType:'application/jsonl',buffer:Buffer.from(lines(data.rows))}]);
  await page.waitForFunction(()=>typeof window.releaseBatchRead==='function');
  await importFiles(data.protocol,healthy);
  await page.evaluate(async()=>{window.restoreBatchRead();await window.releaseBatchRead();});
  await page.evaluate(()=>new Promise(resolve=>setTimeout(resolve,100)));
  assert.match(await page.locator('#batch-summary').textContent(),/192\/192 strict passes/,'newer successful selection owns the result');
  await page.locator('#batch-files').setInputFiles([{name:'protocol.json',mimeType:'application/json',buffer:Buffer.from('{')}]);
  assert.equal(await page.locator('#batch-result').isVisible(),false,'incomplete replacement clears old output');
  // Last selection owns asynchronous import completion.
  await importFiles(data.protocol,data.rows);await page.setViewportSize({width:390,height:844});
  assert(await page.locator('#batch-bars').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await page.reload();await page.waitForFunction(()=>document.getElementById('status').textContent.includes('SAFE'));
  assert.equal(await page.locator('#batch-result').isVisible(),false,'raw evidence is not persisted');
  if(process.argv[4] && process.argv[5]) {
    const p=fs.readFileSync(process.argv[4],'utf8'),rows=fs.readFileSync(process.argv[5],'utf8');
    await page.locator('#batch-files').setInputFiles([process.argv[4],process.argv[5]]);
    await page.waitForFunction(()=>!document.getElementById('batch-result').hidden);
    const actual=await page.evaluate(({p,rows})=>window.HarnessBatch.analyze(p,rows),{p,rows});
    assert.equal(actual.counts.pass,171);assert.equal(actual.counts.quote_only,21);assert.equal(actual.counts.unknown,0);assert.equal(actual.extras.length,0);
    assert.deepEqual(actual.pairs,{both_pass:85,both_fail:10,fail_pass:1,pass_fail:0,unknown:0});
    if(process.argv[6]) {
      const reference=fs.readFileSync(process.argv[6],'utf8').trim().split(/\r?\n/).map(JSON.parse);
      assert.deepEqual(actual.grades.map(g=>[g.filename,g.task,g.seed,g.control_on,g.reason==='pass'?'pass':g.reason==='quote_only'?'answer_mismatch':g.reason]),reference.map(g=>[g.filename,g.task,g.seed,g.control_on,g.reason]));
    }
    console.log('PASS: local synthetic batch imported from normal Harness entry; all 192 reference judgments match.');
  }
  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);assert.equal(calls.filter(c=>c.method!=='GET').length,0);
  await context.close();
  console.log('PASS: portable offline inventory grading, fractions, paired outcomes, text safety, limits, unknowns, replacement, accessible drill-down and no uploads/provider traffic.');
})().catch(error=>{console.error(error,{errors});process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));});
