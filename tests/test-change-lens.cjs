const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');
const { chromium } = require('playwright-core');
const source = fs.readFileSync(path.join(__dirname, '../aiwatcher_cli/web/index.js'), 'utf8');
const css = fs.readFileSync(path.join(__dirname, '../aiwatcher_cli/web/index.css'), 'utf8');
test('full Home startup loads reviews when the activity summary fails', async () => {
  const browser = await chromium.launch({headless:true,...(fs.existsSync(chromium.executablePath())?{}:{executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'})});
  try {
    const page = await browser.newPage();
    const html = fs.readFileSync(path.join(__dirname,'../aiwatcher_cli/web/index.html'),'utf8')
      .replace('@@INCLUDE:index.css@@',()=>css).replace('@@INCLUDE:index.js@@',()=>source);
    let reviewRequests=0;
    await page.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/') return route.fulfill({contentType:'text/html',body:html});
      if(url.pathname==='/api/summary') return route.abort();
      if(url.pathname==='/api/delivery-reviews') {
        reviewRequests++;
        return route.fulfill({json:{reviews:[]}});
      }
      return route.fulfill({json:{}});
    });
    await page.goto('http://127.0.0.1:8766/',{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>!document.getElementById('finishInbox').textContent.includes('Checking local review evidence'));
    assert.ok(reviewRequests>0);
    assert.match(await page.locator('#finishInbox').innerText(),/Start with one checkout/);
  } finally {await browser.close();}
});
function extract(name) {
  const start = source.search(new RegExp(`^(?:async )?function ${name}\\(`, 'm'));
  assert.notEqual(start, -1);
  const rest = source.slice(start);
  const end = rest.slice(rest.indexOf('{')).search(/\n(?:async function |function |let |const |class |\/\*)/);
  return end < 0 ? rest : rest.slice(0, rest.indexOf('{') + end);
}
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
function review() {
  return {receipt_id: 'receipt-1', snapshot: {branch: 'feature/checkout', checkout_id: 'repo-1'},
    finish_check: {title: 'No matching check for this code state', detail: 'Earlier checks do not match this Git state.', needs_attention: true, status: 'stale', checks: [], path_note: 'Paths are from the review range.'},
    change_lens: {status: 'Observed delivery', subjects: ['Fix checkout retries'], commit_count: 2, file_count: 3,
      title:'Fix checkout retries', files:[{path:'src/pay.py',status:'changed',analysis:'Parsed Python definitions',symbols:[{name:'retry_payment',status:'changed'}]}],
      links:[{from:'src/pay.py',to:'src/retry.py'}],
      nodes: [{id:'base',label:'Base abc1234'}, {id:'head',label:'Review def5678'}, {id:'files',label:'3 changed files'}, {id:'checks',label:'Verification needs review'}],
      areas: [{name:'src',count:2}], focus: [{title:'Inspect verification',detail:'Check the current code state.'}, {title:'Read the changed tests',detail:'Review assertions and edge cases.'}],
      mermaid:'flowchart LR\n base --> head', limitation:'Structural Git-range map, not a code dependency diagram.'}};
}
test('fresh evidence is read before copying a request', async () => {
  const calls = [];
  const context = vm.createContext({fetch: async url => {calls.push(url);return {ok:true,json:async()=>({reviews:[{receipt_id:'receipt-1',finish_check:{needs_attention:false}}]})};},
    copyText: () => assert.fail('resolved gap must not copy a stale request'), loadDeliveryReviews:async()=>{},showToast:()=>{}});
  vm.runInContext(extract('copyFinishRequest'), context);
  await context.copyFinishRequest('receipt-1');
  assert.match(calls[0], /receipt_id=receipt-1/);
});
test('home deduplicates checkouts and does not imply success when empty', () => {
  const nodes = {finishInbox:{},finishRecent:{}};
  const context = vm.createContext({document:{getElementById:id=>nodes[id]},esc,jsArg:JSON.stringify});
  for (const name of ['finishCheckCard','renderFinishInbox']) vm.runInContext(extract(name),context);
  const row = review();
  context.renderFinishInbox([row,{...row,receipt_id:'old'}]);
  assert.equal((nodes.finishInbox.innerHTML.match(/Understand this change/g)||[]).length,1);
  context.renderFinishInbox([{...row,finish_check:{...row.finish_check,needs_attention:false}}]);
  assert.match(nodes.finishInbox.innerHTML,/does not prove/);
});
test('Change Lens and Finish Check fit desktop and mobile in both themes', async () => {
  const context = vm.createContext({esc,jsArg:value=>esc(JSON.stringify(value))});
  for (const name of ['changeLensCard','finishCheckCard']) vm.runInContext(extract(name),context);
  const row = review();
  const markup = context.changeLensCard(row) + context.finishCheckCard(row);
  const browser = await chromium.launch({headless:true,...(fs.existsSync(chromium.executablePath())?{}:{executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'})});
  try {
    for (const width of [1280,320]) for (const theme of ['light','dark']) {
      const page = await browser.newPage({viewport:{width,height:1000}});
      await page.setContent(`<html data-theme="${theme}"><body><div style="max-width:1040px;margin:20px auto;padding:12px">${markup}</div></body></html>`);
      await page.addStyleTag({content:css});
      await page.addScriptTag({content:['switchLensView','openLensFile','filterLensFiles'].map(extract).join('\n')});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.equal(await page.getByRole('button',{name:'Prepare PR brief'}).isVisible(),true);
      assert.equal(await page.getByRole('button',{name:'Copy check request'}).isVisible(),true);
      await page.getByRole('button',{name:'Files',exact:true}).click();
      await page.getByRole('searchbox',{name:'Find a file'}).fill('missing-file');
      assert.equal(await page.getByText('No files match your search.',{exact:true}).isVisible(),true);
      await page.getByRole('searchbox',{name:'Find a file'}).fill('retry_payment');
      assert.equal(await page.locator('.lens-file:visible').count(),1);
      await page.getByRole('button',{name:'Overview',exact:true}).click();
      await page.locator('.lens-module').first().click();
      assert.equal(await page.locator('.lens-file[open]:visible').count(),1);
      await page.getByRole('button',{name:'Checks',exact:true}).click();
      assert.equal(await page.locator('[data-lens-panel="checks"]').isVisible(),true);
      await page.getByRole('button',{name:'Overview',exact:true}).click();
      if(process.env.AIWATCHER_LENS_PREVIEW) await page.screenshot({path:`${process.env.AIWATCHER_LENS_PREVIEW}-${width}-${theme}.png`,fullPage:true});
      await page.close();
    }
  } finally {await browser.close();}
});

test('real page opens a change, previews export, and copies without posting', async () => {
  const browser = await chromium.launch({headless:true,...(fs.existsSync(chromium.executablePath())?{}:{executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'})});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:1000}});
    const html = fs.readFileSync(path.join(__dirname,'../aiwatcher_cli/web/index.html'),'utf8')
      .replace(/<script\b[^>]*>[\s\S]*?<\/script>/g,'').replace('@@INCLUDE:index.css@@',css);
    await page.setContent(html);
    await page.evaluate(row => {
      window.testReview=row; window.copied=''; window.calls=[];
      window.fetch=async (url,options)=>{window.calls.push({url,method:options?.method||'GET'});return {ok:true,json:async()=>({reviews:[window.testReview]})};};
      window.showToast=()=>{}; window.copyText=text=>{window.copied=text;return true;};
      window.showView=()=>{document.getElementById('view-today').hidden=true;document.getElementById('view-receipts').hidden=false;};
      window.focusDeliveryReview=()=>{};
      window.openDeliveryReview=()=>window.showView();
    }, {...review(),change_lens:{...review().change_lens,markdown:'## Change Lens\n\n```mermaid\nflowchart LR\n base --> head\n```'}});
    await page.addScriptTag({content:`const esc=${esc.toString()}; const jsArg=v=>esc(JSON.stringify(v)); let changeLensExportText='';\n`+
      ['changeLensCard','finishCheckCard','renderFinishInbox','prepareChangeLensExport','copyChangeLensExport','switchLensView','openLensFile','filterLensFiles','renderDeliveryReviews'].map(extract).join('\n') + '\nlet deliveryReviewsCache=[],deliveryReviewPrivacy="",deliveryReviewCoverage=""; function deliveryReviewLauncher(){return "";} function deliveryReviewCard(row){return changeLensCard(row);}'});
    await page.evaluate(()=>{
      renderFinishInbox([testReview]);
      document.getElementById('deliveryReviews').hidden=false;
      document.getElementById('deliveryReviewBody').innerHTML=changeLensCard(testReview)+finishCheckCard(testReview);
    });
    await page.getByRole('button',{name:'Understand this change'}).click();
    await page.getByRole('button',{name:'Files',exact:true}).click();
    await page.getByRole('searchbox',{name:'Find a file'}).fill('retry_payment');
    await page.evaluate(()=>renderDeliveryReviews({reviews:[testReview]}));
    assert.equal(await page.getByRole('searchbox',{name:'Find a file'}).inputValue(),'retry_payment');
    assert.equal(await page.locator('[data-lens-panel="files"]').isVisible(),true);
    assert.equal(await page.getByRole('searchbox',{name:'Find a file'}).evaluate(e=>document.activeElement===e),true);
    await page.getByRole('button',{name:'Prepare PR brief'}).click();
    assert.equal(await page.locator('#changeLensExport').isVisible(),true);
    await page.getByRole('button',{name:'Copy Markdown'}).click();
    assert.match(await page.evaluate(()=>copied),/```mermaid/);
    assert.deepEqual(await page.evaluate(()=>calls.map(row=>row.method)),['GET']);
    await page.getByRole('button',{name:'Close',exact:true}).click();
    if(process.env.AIWATCHER_LENS_PREVIEW) await page.screenshot({path:`${process.env.AIWATCHER_LENS_PREVIEW}-full.png`,fullPage:true});
  } finally {await browser.close();}
});
