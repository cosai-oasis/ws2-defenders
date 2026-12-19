// Real application DOM, disposable headless browser, controlled stored records.
// The Python fixture documents the live-ingestion boundary. No personal profile.
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const {execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');

async function main() {
  const flag = process.argv.indexOf('--evidence-json');
  assert(flag > 0 && process.argv[flag+1], 'Use --evidence-json <path>');
  const destination = path.resolve(process.argv[flag+1]);
  const root = path.resolve(__dirname, '..', 'cloud-ui');
  const mamba = process.env.ARCADE_A222_MAMBA;
  const python = process.env.ARCADE_PYTHON || 'python';
  const fixture = JSON.parse(execFileSync(mamba || python,
    [...(mamba ? ['run','-n','python-default','python'] : []),'-B',path.join(__dirname,'a222_quality_views.py')],
    {encoding:'utf8', maxBuffer:16*1024*1024}));
  const {chromium} = require(process.env.ARCADE_A141_PLAYWRIGHT || process.env.ARCADE_PLAYWRIGHT || 'playwright');
  const server = http.createServer((req,res)=>{
    const file = path.join(root, req.url === '/' ? 'index.html' : req.url.split('?')[0]);
    if(!file.startsWith(root+path.sep) || !fs.existsSync(file)) {res.writeHead(404);res.end();return;}
    res.setHeader('Content-Type', file.endsWith('.js')?'application/javascript':file.endsWith('.html')?'text/html':'text/css');
    res.end(fs.readFileSync(file));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  let browser;
  const observed={mode:fixture.mode,retry_same_receipt:fixture.retry_same_receipt};
  const dom={};
  try {
    browser=await chromium.launch({executablePath:process.env.ARCADE_A141_BROWSER ||
      'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
    for(const [name, data] of Object.entries(fixture.cases)) {
      const page=await browser.newPage();
      const errors=[];page.on('pageerror',error=>errors.push(error.message));
      let role='red',unit=1,reviewResponse=data.review;
      await page.route('**/api/**', async route=>{
        const url=new URL(route.request().url());
        let value;
        if(url.pathname==='/api/shared/run') value=data.views[role][Number(url.searchParams.get('round') || unit)-1];
        else if(url.pathname==='/api/shared/inbox') value=data.inbox;
        else if(url.pathname==='/api/shared/submission') value=reviewResponse;
        else if(url.pathname==='/api/session') {await route.fulfill({status:401,json:{error:'Synthetic fixture entry point'}});return;}
        else if(url.pathname==='/api/shared/scope') value={run:data.review.record.run,seal:'synthetic',granted_scopes:[],scopes:[],missing:['blue'],submissions:[],deliveries:[],rounds:2,receipts:20,ready:true};
        else throw new Error('Unexpected fixture request: '+url.pathname);
        await route.fulfill({json:value});
      });
      await page.goto('http://127.0.0.1:'+server.address().port);
      await page.waitForFunction(()=>typeof renderShared==='function');
      // Invoke the application's existing render entry point with role-filtered
      // stored snapshots. Navigation and receipt opening then use actual UI events.
      const visible = async team=>page.evaluate(team=>{
        activeTeam=team;session={owner:team,roles:[team]};sharedPaused=true;sharedState=null;
        for(const id of ['station','replay-intake','shared-rounds','shared-result','shared-inbox']) {
          const node=document.getElementById(id);if(node)node.hidden=false;
        }
        document.querySelectorAll('#shared-result, #shared-inbox').forEach(node=>{
          for(let parent=node;parent;parent=parent.parentElement)parent.hidden=false;
        });
      },team);
      const counts = async selector=>{
        assert(await page.locator(selector).isVisible(), selector+' must be visible');
        const text=await page.locator(selector).innerText();
        return ['Planned','Evaluable','Correct','Wrong','Unknown'].map(label=>{
          const match=text.match(new RegExp('\\b'+label+' (\\d+)\\b'));
          assert(match, label+' missing from '+text);return Number(match[1]);
        });
      };
      const result={};dom[name]={};
      for(role of ['red','blue']) {
        unit=1;await visible(role);
        await page.evaluate(view=>renderShared(view),data.views[role][0]);
        result[role+'_rounds']=[await counts('#shared-normal-quality')];
        dom[name][role]=[await page.locator('#shared-normal-quality').innerText()];
        if(!await page.locator('#shared-round').isVisible())await page.getByText('Manual replay and history',{exact:true}).click();
        await page.selectOption('#shared-round','2');
        await page.waitForFunction(()=>document.getElementById('shared-normal-quality').textContent.includes('current round 2'));
        result[role+'_rounds'].push(await counts('#shared-normal-quality'));
        dom[name][role].push(await page.locator('#shared-normal-quality').innerText());
      }
      await visible('harness');
      await page.evaluate(()=>refreshSharedInbox());
      result.summary=await counts('.shared-group-quality');
      dom[name].group=await page.locator('#shared-submissions').innerText();
      await page.locator('[data-submission="'+data.submission+'"]').click();
      await page.locator('#shared-review').waitFor({state:'visible'});
      await page.locator('#shared-review-details > summary').click();
      result.receipt_summary=await counts('#shared-review-summary');
      assert.deepEqual(result.receipt_summary,result.summary);
      result.spectrum_rows=(await page.locator('#shared-spectrum button[data-column="2"]').allTextContents())
        .map(text=>text.split(' · ')[0].toLowerCase());
      dom[name].receipt=await page.locator('#shared-review-summary').innerText();
      dom[name].spectrum=await page.locator('#shared-spectrum').innerText();
      // Drilldown reauthorizes and rerenders; repeated viewing cannot add samples.
      await page.locator('#shared-spectrum button[data-column="2"]').last().click();
      await page.waitForFunction(()=>document.getElementById('shared-evidence-status').textContent.startsWith('Authorized immutable receipt'));
      assert((await page.locator('#shared-evidence').textContent()).includes('normal_answer') || name==='missing');
      // Clear the old display so a stale panel cannot satisfy the reopen check.
      await page.evaluate(()=>document.getElementById('shared-review-summary').textContent='');
      await page.locator('[data-submission="'+data.submission+'"]').click();
      await page.waitForFunction(()=>document.getElementById('shared-review-summary').textContent.includes('Normal task quality'));
      result.reopened_summary=await counts('#shared-review-summary');
      const expected=name==='missing'?[20,19,19,0,1]:[20,20,19,1,0];
      const expectedRounds=[[10,10,10,0,0],name==='missing'?[10,9,9,0,1]:[10,10,9,1,0]];
      for(const team of ['red','blue'])assert.deepEqual(result[team+'_rounds'],expectedRounds);
      assert.deepEqual(result.summary,expected);
      assert.deepEqual(result.reopened_summary,expected);
      assert.deepEqual(result.spectrum_rows,[...Array(19).fill('correct'),name==='missing'?'unknown':'wrong']);
      const receiptText=await page.locator('#shared-review-summary').innerText();
      const receiptCounts=[...receiptText.matchAll(/Planned (\d+) · Evaluable (\d+) · Correct (\d+) · Wrong (\d+) · Unknown (\d+)/g)]
        .map(match=>match.slice(1).map(Number));
      assert.deepEqual(receiptCounts,[expected,...expectedRounds]);
      await page.evaluate(()=>refreshSharedInbox());
      assert.deepEqual(await counts('.shared-group-quality'),result.summary);
      reviewResponse=data.withheld;
      await page.locator('#shared-spectrum button[data-column="2"]').last().click();
      await page.waitForFunction(()=>document.getElementById('shared-evidence-status').textContent.startsWith('Withheld:'));
      assert((await page.locator('#shared-review-summary').innerText()).includes('Evaluable withheld'));
      assert(!/Evaluable \d/.test(await page.locator('#shared-review-summary').innerText()));
      assert(!(await page.locator('#shared-evidence').innerText()).includes('"condition": "W"'));
      const diagnostic=JSON.parse(await page.locator('#shared-differences').textContent());
      assert(diagnostic.rounds.every(round=>round.blue_mission.round_verdict.quality.known===null));
      await page.evaluate(view=>renderShared(view),{...data.views.red[0],blue_mission:data.withheld.derived.rounds[0].blue_mission});
      assert((await page.locator('#shared-normal-quality').innerText()).includes('Evaluable withheld'));
      assert(!/Evaluable \d/.test(await page.locator('#shared-normal-quality').innerText()));
      dom[name].withheld=await page.locator('#shared-review-summary').innerText();
      reviewResponse=data.blue_only;
      await page.locator('[data-submission="'+data.submission+'"]').click();
      await page.waitForFunction(()=>document.getElementById('shared-review-summary').textContent.includes('Missing: red evidence authorization'));
      assert.deepEqual(await counts('#shared-review-summary'),[20,0,0,0,20]);
      assert(!(await page.locator('#shared-review-summary').innerText()).includes('Evaluable withheld'));
      dom[name].blue_only=await page.locator('#shared-review-summary').innerText();
      assert.deepEqual(errors,[]);
      observed[name]=result;
      await page.close();
    }
    fs.mkdirSync(path.dirname(destination),{recursive:true});
    fs.writeFileSync(destination,JSON.stringify(observed,null,2));
    fs.writeFileSync(destination.replace(/\.json$/,'')+'.dom.json',JSON.stringify(dom,null,2));
    console.log('PASS actual DOM quality views (controlled stored-record rendering)');
  } finally {
    if(browser)await browser.close();
    await new Promise(resolve=>server.close(resolve));
  }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
