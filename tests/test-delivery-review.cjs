const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const js = fs.readFileSync(path.join(__dirname, '../aiwatcher_cli/web/index.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '../aiwatcher_cli/web/index.html'), 'utf8');
const css = fs.readFileSync(path.join(__dirname, '../aiwatcher_cli/web/index.css'), 'utf8');

function extract(name) {
  const start = js.search(new RegExp(`^(?:async )?function ${name}\\(`, 'm'));
  assert.notEqual(start, -1, `missing ${name}`);
  const rest = js.slice(start);
  const brace = rest.indexOf('{');
  const end = rest.slice(brace).search(/\n(?:async function |function |let |const |class |\(async )/);
  return end < 0 ? rest : rest.slice(0, brace + end);
}

function review(status = 'candidate') {
  return {
    receipt_id: `receipt-${status}`,
    ready: status === 'confirmed',
    event: { status, kind: status === 'confirmed' ? 'push' : 'explicit_review', remote_ref: 'feature' },
    snapshot: {
      branch: 'feature', head_sha: 'a'.repeat(40), commit_shas: ['a'.repeat(40)],
      changed_files: ['src/app.py'], changed_file_count: 1, lines_added: 4, lines_removed: 1,
    },
    objective_label: status === 'confirmed' ? 'Objective confirmed; text is not retained' : 'Objective unavailable',
    objective: { provenance: 'user_confirmed', text: 'Deliver exact review evidence.' },
    evidence_hash: 'e'.repeat(64), current_state_matches: true, approval_valid: false,
    verifications: [
      { runner: 'unit tests', status: 'passed', scope: 'project_default', exact_state: true },
      { runner: 'old tests', status: 'passed', scope: 'project_default', exact_state: false },
    ],
    workflow: { session_count: 1, user_turns: 3, model_calls: 5, tool_calls: 8 },
    work_understanding: {
      opening_objective: 'Deliver exact review evidence.', latest_request: 'Bind approval to HEAD.',
      latest_request_differs: true, turn_count: 3, latest_turn: { model_calls: 2, tool_calls: 4 },
      commits: [{ sha: 'a'.repeat(12), subject: 'Bind approval to Git evidence', session_linked: true }],
      changed_areas: ['src'], confidence: 'medium', alignment_label: 'Confirm requirement coverage.',
      limitation: 'AIWatcher does not prove requirement completion.',
    },
    attention: ['Local candidate only; remote push and pull-request status were not confirmed.'],
    summary_text: 'AIWatcher Delivery Review',
  };
}

test('a local candidate never raises the Home ready signal', () => {
  const tile = { hidden: false, innerHTML: 'stale', className: '' };
  const ctx = vm.createContext({
    document: { getElementById: id => id === 'deliveryReviewTile' ? tile : null },
    esc: value => String(value), jsArg: value => JSON.stringify(value),
    deliveryStatusLabel: row => row.event.status,
  });
  vm.runInContext(extract('renderDeliveryReviewTile'), ctx);
  ctx.renderDeliveryReviewTile(review('candidate'));
  assert.equal(tile.hidden, true);
  assert.equal(tile.innerHTML, '');

  ctx.renderDeliveryReviewTile(review('confirmed'));
  assert.equal(tile.hidden, false);
  assert.match(tile.innerHTML, /Delivery review ready/);
  assert.match(tile.innerHTML, /1 commit/);
});

test('review cards distinguish exact verification from stale checks', () => {
  const ctx = vm.createContext({
    esc: value => String(value), jsArg: value => JSON.stringify(value),
    deliveryStatusLabel: row => row.event.status === 'confirmed' ? 'Push confirmed' : 'Local candidate',
    deliveryDestination: () => 'feature',
  });
  vm.runInContext(extract('renderWorkUnderstanding'), ctx);
  vm.runInContext(extract('deliveryReviewCard'), ctx);
  const card = ctx.deliveryReviewCard(review('confirmed'));
  assert.match(card, /Push confirmed/);
  assert.match(card, /unit tests/);
  assert.doesNotMatch(card, /old tests/);
  assert.match(card, /Deliver exact review evidence/);
  assert.match(card, /src\/app.py/);
  assert.match(card, /Bind approval to HEAD/);
  assert.match(card, /session-linked/);
  assert.match(card, /does not prove requirement completion/);
  assert.match(card, /Confirm objective &amp; approve|Confirm objective & approve/);
  assert.match(card, /<button[^>]*disabled>Copy PR summary<\/button>/);
});

test('partial delivery evidence distinguishes totals from displayed rows', () => {
  const ctx = vm.createContext({
    esc: value => String(value), jsArg: value => JSON.stringify(value),
    deliveryStatusLabel: () => 'Push confirmed', deliveryDestination: () => 'feature',
  });
  vm.runInContext(extract('renderWorkUnderstanding'), ctx);
  vm.runInContext(extract('deliveryReviewCard'), ctx);
  const item = review('confirmed');
  item.snapshot = {
    ...item.snapshot,
    commit_count_total: 201,
    commit_count_shown: 200,
    commits_complete: false,
    changed_file_count_total: 501,
    changed_file_count_shown: 500,
    files_complete: false,
  };
  const card = ctx.deliveryReviewCard(item);
  assert.match(card, /201 commits \(200 shown; HEAD preserved\)/);
  assert.match(card, /501 files \(500 shown\)/);
  assert.match(card, /1 paths omitted by the evidence limit/);
});

test('an approved exact review enables copying and removes the approval action', () => {
  const ctx = vm.createContext({
    esc: value => String(value), jsArg: value => JSON.stringify(value),
    deliveryStatusLabel: () => 'Push confirmed', deliveryDestination: () => 'feature',
  });
  vm.runInContext(extract('renderWorkUnderstanding'), ctx);
  vm.runInContext(extract('deliveryReviewCard'), ctx);
  const item = review('confirmed');
  item.approval_valid = true;
  item.approval = { approved_at: '2026-10-12T12:00:00Z' };
  const card = ctx.deliveryReviewCard(item);
  assert.doesNotMatch(card, /Confirm objective/);
  assert.match(card, /Approved for this exact evidence/);
  assert.doesNotMatch(card, /<button[^>]*disabled>Copy PR summary<\/button>/);
});

test('approval posts the exact evidence and explicit confirmation', async () => {
  const requests = [];
  const item = review('candidate');
  const updated = { ...item, approval_valid: true };
  const ctx = vm.createContext({
    fetch: async (url, options) => {
      requests.push({ url, options });
      return { ok: true, json: async () => updated };
    },
    window: { confirm: () => true },
    renderDeliveryReviews() {}, focusDeliveryReview() {}, showToast() {},
  });
  vm.runInContext("let deliveryReviewsCache = []; let deliveryReviewTransient = null; let deliveryReviewPrivacy = ''; let deliveryReviewCoverage = '';", ctx);
  vm.runInContext(extract('approveDeliveryReview'), ctx);
  ctx.item = item;
  vm.runInContext('deliveryReviewsCache.push(item)', ctx);
  await ctx.approveDeliveryReview(item.receipt_id);
  assert.equal(requests[0].url, '/api/delivery-review-approve');
  const body = JSON.parse(requests[0].options.body);
  assert.equal(body.evidence_hash, item.evidence_hash);
  assert.equal(body.objective, item.objective.text);
  assert.equal(body.confirmed, true);
});

test('checkout review renders its transient objective while a background load is active', async () => {
  const previous = review('candidate');
  previous.objective = { provenance: 'user_confirmed', text: null };
  const updated = review('candidate');
  const nodes = {
    deliveryReviewProject: { value: '/repo' },
    deliveryReviewObjective: { value: updated.objective.text },
    deliveryReviewCreateButton: { disabled: false, isConnected: true },
  };
  let rendered = null;
  const ctx = vm.createContext({
    fetch: async () => ({ ok: true, json: async () => updated }),
    document: { getElementById: id => nodes[id] || null },
    renderDeliveryReviews: data => { rendered = data; },
    renderDeliveryReviewTile() {}, focusDeliveryReview() {}, showToast() {},
  });
  vm.runInContext("let deliveryReviewsLoading = true; let deliveryReviewTransient = null; let deliveryReviewsCache = []; let deliveryReviewPrivacy = 'private'; let deliveryReviewCoverage = 'bounded';", ctx);
  ctx.previous = previous;
  vm.runInContext('deliveryReviewsCache.push(previous)', ctx);
  vm.runInContext(extract('createDeliveryCandidate'), ctx);
  await ctx.createDeliveryCandidate();
  assert.equal(rendered.reviews.length, 1);
  assert.equal(rendered.reviews[0].objective.text, updated.objective.text);
  assert.equal(nodes.deliveryReviewCreateButton.disabled, false);
});

test('loading Prove does not resolve a pending checkpoint decision', async () => {
  const confirmed = review('confirmed');
  const candidate = review('candidate');
  const marked = [];
  const nodes = {
    deliveryReviews: { hidden: true },
    deliveryReviewBody: { innerHTML: '' },
  };
  const ctx = vm.createContext({
    URLSearchParams,
    location: { search: '' },
    fetch: async () => ({ ok: true, json: async () => ({ reviews: [confirmed, candidate], latest_ready: confirmed }) }),
    deliveryReviewLauncher: () => '', deliveryReviewCard: () => '', esc: value => String(value),
    renderDeliveryReviewTile() {}, focusDeliveryReview() {},
    markDeliveryReviewViewed: async id => marked.push(id),
    document: { getElementById: id => nodes[id] || null },
  });
  vm.runInContext("let deliveryReviewsLoading = false; let deliveryReviewTransient = null; let deliveryReviewsCache = []; let deliveryReviewPrivacy = ''; let deliveryReviewCoverage = '';", ctx);
  vm.runInContext(extract('renderDeliveryReviews'), ctx);
  ctx.fetchDashboardJson = async url => (await ctx.fetch(url)).json();
  vm.runInContext(extract('loadDeliveryReviews'), ctx);
  await ctx.loadDeliveryReviews();
  assert.deepEqual(marked, []);
});

test('opening delivery details does not count as confirm or decline', () => {
  let shown = '';
  let focused = '';
  let marked = false;
  const ctx = vm.createContext({
    URL,
    location: { href: 'http://127.0.0.1:8765/?view=home' },
    history: { pushState() {} },
    showView: view => { shown = view; },
    focusDeliveryReview: id => { focused = id; },
    markDeliveryReviewViewed: () => { marked = true; },
  });
  vm.runInContext(extract('openDeliveryReview'), ctx);
  ctx.openDeliveryReview('receipt-confirmed');
  assert.equal(shown, 'receipts');
  assert.equal(focused, 'receipt-confirmed');
  assert.equal(marked, false);
});

test('a late background response cannot drop a newly created transient review', async () => {
  const stale = review('candidate');
  const transient = { ...review('candidate'), receipt_id: 'receipt-new' };
  let rendered = null;
  const nodes = {
    deliveryReviews: { hidden: true },
    deliveryReviewBody: { innerHTML: '' },
  };
  const ctx = vm.createContext({
    URLSearchParams,
    location: { search: '' },
    fetch: async () => ({ ok: true, json: async () => ({ reviews: [stale] }) }),
    deliveryReviewLauncher: () => '', deliveryReviewCard: () => '', esc: value => String(value),
    renderDeliveryReviewTile() {}, focusDeliveryReview() {}, markDeliveryReviewViewed: async () => {},
    document: { getElementById: id => nodes[id] || null },
  });
  vm.runInContext("let deliveryReviewsLoading = false; let deliveryReviewTransient = null; let deliveryReviewsCache = []; let deliveryReviewPrivacy = ''; let deliveryReviewCoverage = '';", ctx);
  ctx.transient = transient;
  vm.runInContext('deliveryReviewTransient = transient', ctx);
  vm.runInContext(extract('renderDeliveryReviews'), ctx);
  ctx.renderDeliveryReviews = data => { rendered = data; };
  ctx.fetchDashboardJson = async url => (await ctx.fetch(url)).json();
  vm.runInContext(extract('loadDeliveryReviews'), ctx);
  await ctx.loadDeliveryReviews();
  assert.equal(rendered.reviews.map(row => row.receipt_id).join(','), 'receipt-new,receipt-candidate');
});

test('refresh preserves an unchanged author objective but replaces gap evidence', async () => {
  const prior = review('candidate');
  const fresh = {...prior, objective: {text:null}, finish_check:{status:'recorded'}, change_lens:{title:'Fresh'}};
  let rendered;
  const ctx = vm.createContext({
    URLSearchParams, location:{search:''}, prior,
    fetch:async()=>({ok:true,json:async()=>({reviews:[fresh]})}),
    renderDeliveryReviews:data=>{rendered=data;}, renderDeliveryReviewTile(){},
    document:{getElementById:()=>null},
  });
  vm.runInContext('let deliveryReviewsLoading=false; let deliveryReviewTransient=prior;',ctx);
  ctx.fetchDashboardJson = async url => (await ctx.fetch(url)).json();
  vm.runInContext(extract('loadDeliveryReviews'),ctx);
  await ctx.loadDeliveryReviews();
  assert.equal(rendered.reviews[0].objective.text,prior.objective.text);
  assert.equal(rendered.reviews[0].finish_check.status,'recorded');
  fresh.current_state_matches=false;
  await ctx.loadDeliveryReviews();
  assert.equal(rendered.reviews[0].objective.text,null);
});

test('the real page and responsive stylesheet include the complete delivery surface', () => {
  assert.match(html, /id="deliveryReviewTile"/);
  assert.match(html, /id="deliveryReviews"/);
  assert.match(css, /\.delivery-review-create/);
  assert.match(css, /@media \(max-width: 560px\)[\s\S]*\.delivery-review-grid \{ grid-template-columns: 1fr; \}/);
  assert.match(js, /Objective \(kept only for this preview\)/);
  assert.match(js, /event\.status !== 'confirmed'/);
  assert.match(js, /objective\.setSelectionRange\(selectionStart, selectionEnd\)/);
  assert.doesNotMatch(extract('openDeliveryReview'), /markDeliveryReviewViewed/);
  assert.match(js, /targetTop - headerBottom - 12/);
});

test('intent-to-evidence review fits desktop and mobile without clipping', async () => {
  const { chromium } = require('playwright-core');
  const browser = await chromium.launch({
    ...(fs.existsSync(chromium.executablePath()) ? {} : { executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' }),
    headless: true,
  });
  try {
    const ctx = vm.createContext({
      esc: value => String(value), jsArg: value => JSON.stringify(value),
      deliveryStatusLabel: () => 'Push confirmed', deliveryDestination: () => 'origin/feature',
    });
    vm.runInContext(extract('renderWorkUnderstanding'), ctx);
    vm.runInContext(extract('deliveryReviewCard'), ctx);
    const item = review('confirmed');
    item.work_understanding.opening_objective = 'Implement a concise evidence-backed delivery review without claiming semantic completion. '.repeat(3);
    item.work_understanding.latest_request = 'Keep the approval tied to the exact intent and Git state. '.repeat(3);
    const card = ctx.deliveryReviewCard(item);
    for (const width of [1280, 320]) {
      const page = await browser.newPage({ viewport: { width, height: 1000 } });
      await page.setContent(`<main style="padding:16px">${card}</main>`);
      await page.addStyleTag({ content: css });
      await page.locator('.finish-evidence > summary').click();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
      assert.equal(await page.getByRole('heading', { name: 'Intent to delivery evidence' }).isVisible(), true);
      assert.equal(await page.getByText(/does not prove requirement completion/).isVisible(), true);
      if (process.env.AIWATCHER_DELIVERY_PREVIEW && width === 320) {
        await page.screenshot({ path: process.env.AIWATCHER_DELIVERY_PREVIEW, fullPage: true });
      }
      await page.close();
    }
  } finally {
    await browser.close();
  }
});
