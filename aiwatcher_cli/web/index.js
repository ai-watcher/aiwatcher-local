// The window the tile sparklines were last drawn for.
let tileSparkWindow = null;

// These are product names, not ids. The buttons used to render the raw target
// key, so the row read "Generic claude codex cursor vscode".
const HANDOFF_TARGET_LABELS = {
  generic: 'Generic',
  claude: 'Claude Code',
  codex: 'Codex',
  cursor: 'Cursor',
  vscode: 'VS Code',
};
const HANDOFF_TYPES = [
  { id: 'coding', label: 'Coding continuation' },
  { id: 'product', label: 'Product/strategy continuation' },
  { id: 'review', label: 'Review continuation' },
  { id: 'bugbash', label: 'Bug bash continuation' },
  { id: 'investigation', label: 'Investigation continuation' },
  { id: 'general', label: 'General work continuation' },
];
const UPDATE_AUTO_CHECK_MS = 6 * 60 * 60 * 1000;
const UPDATE_CACHE_KEY = 'aiw-update-status-v1';
let updateState = { status: 'unknown', data: null, checkedAt: 0 };
function maxValue(rows, key = 'api_value_usd') {
  return Math.max(0.000001, ...rows.map(r => Number(r[key] || 0)));
}
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
  }[ch]));
}
function jsArg(value) {
  return `'${String(value ?? '')
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/\r/g, '\\r')
    .replace(/\n/g, '\\n')}'`;
}
let receiptCache = [];
function riskFlow(receipt) {
  const original = `<span class="risk-chip ${esc(receipt.original_risk)}">${esc(receipt.original_risk)} · ${esc(riskScore(receipt.original_score))}</span>`;
  if (receipt.selected_score === null || receipt.selected_score === undefined) return `<div class="risk-flow">${original}</div>`;
  return `<div class="risk-flow">${original}<span class="risk-arrow">→</span><span class="risk-chip ${esc(receipt.selected_risk || 'low')}">${esc(receipt.selected_risk || 'unknown')} · ${esc(riskScore(receipt.selected_score))}</span><span class="pill">${esc(receipt.risk_points_reduced || 0)} points reduced</span></div>`;
}
function predictedStats(receipt) {
  const p = receipt.predicted || {};
  if (!p.available) return `<div class="empty">Scenario comparison unavailable. ${esc(p.basis || 'More comparable local history is required.')}</div>`;
  return `<div class="empty"><strong>Directional heuristic only.</strong> A scoped prompt is modeled to use less execution pressure than the broad prompt. Magnitude is not shown because there is no linked before/after outcome evidence.</div><p class="receipt-note">Basis: ${esc(p.basis || 'local history')}. Not measured savings or a billing forecast.</p>`;
}
function actionRow(item) {
  const meta = (item.meta || []).map(value => `<span class="pill">${esc(value)}</span>`).join('');
  return `<div class="action-row ${esc(item.severity || 'medium')}">
    <div>
      <div class="action-title"><span>${esc(item.title)}</span><span class="pill">${esc(item.evidence || 'local evidence')}</span></div>
      <p>${esc(item.body)}</p>
      ${meta ? `<div class="action-meta">${meta}</div>` : ''}
    </div>
    <div class="actions">${(item.actions || []).map(action => `<button class="${esc(action.primary ? 'btn-primary' : 'btn-quiet')}" onclick="${esc(action.onclick)}">${esc(action.label)}</button>`).join('')}</div>
  </div>`;
}
function renderReceiptRows(receipts) {
  if (!receipts.length) return '<tr><td colspan="6"><div class="empty">No interventions recorded in this window.</div></td></tr>';
  return receipts.map(receipt => `<tr class="clickable" onclick="openReceipt('${esc(receipt.id)}')">
    <td>${esc(dateLabel(receipt.created_at))}</td>
    <td><strong>${esc(receipt.tool)}</strong><br><span class="sub" title="${esc(projectTitle(receipt))}">${esc(projectName(receipt))}</span></td>
    <td>${esc(receipt.decision_label)}</td>
    <td>${esc(riskScore(receipt.original_score))} → ${esc(riskScore(receipt.selected_score))}</td>
    <td>${esc(receipt.outcome || receipt.session_status)}</td>
    <td><button class="row-action">Review</button></td>
  </tr>`).join('');
}
function handoffDecisionLabel(value) {
  const labels = {
    new_chat: 'Prepared Fresh Start',
    continue_here: 'Continued in current session',
    copy_handoff: 'Copied Fresh Start brief',
    dismissed: 'Dismissed'
  };
  return labels[value] || value || 'unknown';
}
function renderHandoffDecisionRows(decisions) {
  if (!decisions.length) return '<tr><td colspan="6"><div class="empty">No Fresh Start receipts recorded yet.</div></td></tr>';
  return decisions.map(decision => {
    const relatedId = decision.next_session_id || decision.candidate_session_id || '';
    const relatedLabel = decision.next_session_id ? 'next' : (decision.candidate_session_id ? 'candidate' : 'next');
    // "waiting" in the row whose status says the window closed read as a
    // follow-up still to come.
    const expired = decision.followup && decision.followup.state === 'expired';
    const relatedEmpty = expired ? 'none observed' : 'waiting';
    return `<tr>
    <td>${esc(dateLabel(decision.created_at))}</td>
    <td>${esc(handoffDecisionLabel(decision.decision))}</td>
    <td>${esc(decision.expected_saved_context_label ? `~${decision.expected_saved_context_label}` : '—')}</td>
    <td><strong>${esc(decision.proof_status || 'Proof pending')}</strong>${(() => {
      // The generic pending reason was the same 22 words on every pending row.
      // It is stated once in the card subtitle now; the cell keeps anything
      // specific to that row.
      const specific = decision.observed_followup ? decision.observed_followup.label
        : (decision.proof_status && decision.proof_status !== 'Proof pending'
            ? decision.proof_reason || decision.outcome || decision.inferred_outcome || decision.proof_confidence
            : decision.outcome || decision.inferred_outcome);
      return specific ? `<br><span class="sub">${esc(specific)}</span>` : '';
    })()}${decision.proof_evidence ? `<br><span class="sub">${esc(decision.proof_evidence.label)} · ${esc(decision.proof_evidence.commits)} commits · ${esc(decision.proof_evidence.tests)} tests</span>` : ''}</td>
    <td><span class="sub">source</span> ${esc(decision.source_session_id || decision.session_id || 'unknown')}<br><span class="sub">${esc(relatedLabel)}</span> ${esc(relatedId || relatedEmpty)}</td>
    <td>${relatedId ? `<button class="row-action" onclick="selectSession('${esc(relatedId)}')">Inspect ${decision.next_session_id ? 'next' : 'candidate'}</button>` : decision.source_session_id ? `<button class="row-action" onclick="selectSession('${esc(decision.source_session_id)}')">Inspect source</button>` : ''}</td>
  </tr>`;
  }).join('');
}
function openReceipt(receiptId) {
  const receipt = receiptCache.find(item => item.id === receiptId);
  if (!receipt) return;
  openDrawer('Intervention receipt');
  const actual = receipt.actual
    ? `<section class="detail-section"><h3>Observed session</h3>
       <div class="mini-grid">
         <div class="mini"><span class="label">Tokens</span><strong>${esc(receipt.actual.tokens_label)}</strong></div>
         <div class="mini"><span class="label">Model calls</span><strong>${esc(receipt.actual.model_calls)}</strong></div>
         <div class="mini"><span class="label">Tool calls</span><strong>${esc(receipt.actual.tool_calls)}</strong></div>
         <div class="mini"><span class="label">API value</span><strong>${esc(receipt.actual.api_value_label)}</strong></div>
       </div>${receipt.actual.reliable ? '' : `<p>${esc(receipt.actual.reason)}</p>`}
       ${receipt.session_id ? `<button class="btn-quiet" onclick="selectSession('${esc(receipt.session_id)}')">Open resulting session</button>` : ''}
      </section>`
    : `<section class="detail-section"><h3>Observed session</h3><div class="empty">Waiting for a matching local session. Refresh after the agent finishes.</div></section>`;
  const inferred = receipt.inferred
    ? `<section class="detail-section"><h3>${esc(receipt.inferred.label)}</h3>
       <p>${esc(receipt.inferred.disclaimer)}</p></section>`
    : '';
  setDrawerContent(`<section class="detail-section">
    <h2>${esc(receipt.decision_label)}</h2>
    <p>${esc(receipt.tool)} · ${esc(receipt.project)} · ${esc(dateLabel(receipt.created_at))}</p>
    ${riskFlow(receipt)}
    <div class="pill-row"><span class="pill">${esc(receipt.session_status)}</span>${outcomePill(receipt.outcome)}</div>
  </section><section class="detail-section"><h3>Predicted before execution</h3>${predictedStats(receipt)}</section>${actual}${inferred}
  <section class="detail-section"><h3>Privacy evidence</h3><p>Prompt text is not stored. This receipt contains hashes, policy findings, aggregate usage, and your outcome only.</p></section>`);
}
// Feedback lands on the button that was pressed. The toast renders bottom-right,
// which on this layout is up to 750px from the control -- far enough that a
// successful copy read as nothing happening, and two copy buttons fired no
// toast at all, so "no visible feedback" did not reliably mean failure.
function flashCopied(button, text = 'Copied') {
  if (!button || button.dataset.copyRestore !== undefined) return false;
  button.dataset.copyRestore = button.textContent;
  button.textContent = text;
  button.classList.add('copied');
  window.setTimeout(() => {
    button.textContent = button.dataset.copyRestore;
    delete button.dataset.copyRestore;
    button.classList.remove('copied');
  }, 2000);
  return true;
}

// The pressed button is recorded on the way down, because window.event is only
// set while a synchronous handler runs -- and several copy paths await a fetch
// first, by which time it is gone. Capture phase, so it fires before the
// handler.
let lastPressedButton = null;
document.addEventListener('click', event => {
  const node = event.target && event.target.closest ? event.target.closest('button') : null;
  lastPressedButton = node || null;
  if (node && node.dataset.aiAssistMode) {
    event.preventDefault();
    setAiAssistPreset(node.dataset.aiAssistMode, node.dataset.aiAssistProvider || '');
  }
  if (node && node.dataset.aiAssistCopyCommand) {
    event.preventDefault();
    copyText(node.dataset.command || '', 'Setup command copied');
  }
}, true);

document.addEventListener('change', event => {
  const node = event.target && event.target.closest ? event.target.closest('[data-ai-assist-provider]') : null;
  if (node) {
    aiAssistFormDirty = true;
    updateAiAssistFormVisibility();
  }
}, true);

document.addEventListener('input', event => {
  const node = event.target && event.target.closest ? event.target.closest('#aiAssistSettingsMount input, #aiAssistSettingsMount select') : null;
  if (node) aiAssistFormDirty = true;
}, true);

function pressedButton() {
  const button = lastPressedButton;
  // Ignore a button that has since been re-rendered out of the document.
  return button && button.isConnected ? button : null;
}

async function copyText(value, label = 'Copied') {
  const button = pressedButton();
  try {
    await navigator.clipboard.writeText(value || '');
    // Falls back to the toast when there is no button to write on.
    if (!flashCopied(button)) showToast(label);
    return true;
  } catch (error) {
    flashCopied(button, 'Copy failed');
    showToast('Copy failed. Select the text manually.', 'error');
    return false;
  }
}
async function copyOptimizeRuntimeCommand(command, button = null) {
  lastPressedButton = button || pressedButton();
  const copied = await copyText(command || 'aiwatcher processes --stale-only', 'Review command copied');
  if (copied) {
    const row = button && button.closest ? button.closest('.runtime-review-card') : null;
    if (row) row.classList.add('review-command-copied');
  }
}
let optimizeCopyRequestToken = 0;
async function copyOptimizeCleanupPrompt(candidateId = '', button = null) {
  const token = ++optimizeCopyRequestToken;
  const label = button?.textContent || 'Copy cleanup prompt';
  if (button) { button.disabled = true; button.textContent = 'Checking evidence…'; }
  try {
    const result = await postJson('/api/optimize-review', {
      candidate_id: candidateId, all: !candidateId,
      days: Number(document.getElementById('days')?.value || 7),
    });
    if (token !== optimizeCopyRequestToken) return;
    if (result.error) throw new Error(result.error);
    if (!result.cleanup_prompt) throw new Error('Review packet unavailable. Refresh Optimize.');
    await copyText(result.cleanup_prompt, candidateId ? 'Current cleanup prompt copied' : 'Current review queue copied');
  } catch (error) { showToast(error.message || 'Could not check Optimize evidence', 'error'); }
  finally { if (button) { button.disabled = false; button.textContent = label; } }
}
let pendingOptimizeReview = null;
let optimizeReviewRequestToken = 0;
function closeOptimizeReview() {
  optimizeReviewRequestToken++;
  pendingOptimizeReview = null;
  document.getElementById('optimizeReview').close();
}
function formatOptimizeTime(value) {
  const date = new Date(value || '');
  return Number.isNaN(date.getTime()) ? 'Unknown' : date.toLocaleString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  });
}
async function resolveUnlandedChange(button, decision) {
  // Settles one commit for good. These findings come from git history, which
  // never ages out, so the 24-hour receipt the rest of Optimize uses would hand
  // the user the same row again tomorrow with nothing they could do about it.
  const sha = button?.dataset?.sha;
  if (!sha) return;
  const row = button.closest('tr');
  button.disabled = true;
  try {
    const res = await fetch('/api/unlanded-resolution', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: decision === 'undo'
        ? JSON.stringify({ sha, undo: true })
        : JSON.stringify({ sha, decision, branch: button.dataset.branch || '', reason: 'Checked from the dashboard.' }),
    });
    if (!res.ok) {
      const payload = await res.json().catch(() => ({}));
      throw new Error(payload.error || 'save failed');
    }
    if (decision === 'undo') {
      if (row) row.innerHTML = `<td colspan="3">Re-opened: <code>${esc(sha)}</code> will appear again after the next refresh.</td>`;
      return;
    }
    if (row) {
      row.style.opacity = '.45';
      row.innerHTML = `<td colspan="3">Checked: <code>${esc(sha)}</code> will not be raised again. <button class="btn-quiet" data-sha="${esc(sha)}" onclick="resolveUnlandedChange(this, 'undo')">Undo</button></td>`;
    }
  } catch (err) {
    button.disabled = false;
    showToast(err.message || 'Could not save the resolution', 'error');
  }
}
function renderOptimizeReviewEvidence(item, expanded = false) {
  const activity = item.project_activity || {};
  const rows = item.sessions || [];
  const changes = item.changes || [];
  const workspace = item.workspace_evidence || {};
  const workspaceLine = Object.keys(workspace).length ? `<div class="optimize-workspace-facts">
    <p><strong>Git:</strong> ${esc(workspace.branch || 'unknown branch')} · ${esc(workspace.git_status || 'status unknown')}${workspace.main_ref ? ` · against ${esc(workspace.main_ref)}` : ''}${workspace.unlanded_commit_count !== null && workspace.unlanded_commit_count !== undefined ? ` · ${esc(workspace.unlanded_commit_count)} unlanded commit(s)` : ''}</p>
    <p><strong>Activity:</strong> ${esc(workspace.runtime_status || 'runtime unknown')}${workspace.recent_session_active ? ' · recent linked session' : ''}${workspace.recent_file_active ? ' · recent file activity' : ''}</p>
  </div>` : '';
  return `<div class="optimize-review-context">
    <p><strong>Why review:</strong> ${esc(item.selection_rule || item.why_inactive || item.summary || '')}</p>
    ${activity.session_id ? `<p><strong>Latest project activity:</strong> ${esc(activity.title || activity.session_id)} · ${esc(formatOptimizeTime(activity.last_activity))}<br>${esc(activity.status || '')}</p>` : ''}
    <p><strong>Review scope:</strong> ${esc(item.review_scope || `${item.session_count || 0} items`)}${item.excluded_internal_count ? ` · ${esc(item.excluded_internal_count)} internal approval/session logs excluded` : ''}</p>
    ${workspaceLine}
    ${rows.length ? `<details class="aiw-details" ${expanded ? 'open' : ''}><summary>Inspect ${rows.length} exact sessions and ownership</summary><div class="optimize-session-table"><table><thead><tr><th>Exact session</th><th>Owner / role</th><th>Last observed state</th></tr></thead><tbody>${rows.map(row => `<tr>
      <td><strong>${esc(row.title || 'Untitled session')}</strong><br><code>${esc(row.session_id)}</code><br><button class="btn-quiet" data-session="${esc(row.session_id)}" onclick="selectSession(this.dataset.session)">Inspect session</button></td>
      <td>${esc(row.tool)} · ${esc(row.surface || 'unknown')}<br>${esc(row.session_role || 'unknown')}${row.parent_session_id ? `<br>Parent: <code>${esc(row.parent_session_id)}</code><br>${esc(row.parent_title || 'Parent title unavailable')}` : ''}</td>
      <td>${esc(formatOptimizeTime(row.last_activity))}<br>Turn: ${esc(row.last_turn_status || 'unknown')}<br>${row.final_response_observed ? 'Final response event observed; text needs review' : 'Final response unverified'}<br>${esc(row.runtime_status || 'Live state unverified')}</td>
    </tr>`).join('')}</tbody></table></div></details>` : ''}
    ${changes.length ? `<details class="aiw-details" ${expanded ? 'open' : ''}><summary>Inspect ${changes.length} exact change${changes.length === 1 ? '' : 's'} and where each one is</summary><div class="optimize-session-table"><table><thead><tr><th>Change</th><th>Where it is</th><th>What main is missing</th></tr></thead><tbody>${changes.map(change => `<tr>
      <td><strong>${esc(change.subject || 'No commit subject')}</strong><br><code>${esc(change.sha)}</code><br>${esc(formatOptimizeTime(change.committed_at))}</td>
      <td><code>${esc(change.branch)}</code>${(change.merged_into || []).length ? `<br>Merged into:<br>${(change.merged_into || []).map(ref => `<code>${esc(ref)}</code>`).join('<br>')}` : '<br>No other branch contains it'}</td>
      <td><strong>${esc(change.lines_absent)} of ${esc(change.lines_added)} added lines</strong> not in main<br>${esc(change.present_pct === null ? 'not measurable' : `${change.present_pct}% still present`)}<br>${esc(change.confidence || '')}<br><button class="btn-quiet" data-sha="${esc(change.sha)}" data-branch="${esc(change.branch)}" onclick="resolveUnlandedChange(this, 'resolved')">Mark checked</button></td>
    </tr>`).join('')}</tbody></table></div></details>` : ''}
    ${item.unmerged_anywhere_count ? `<p class="receipt-note">${esc(item.unmerged_anywhere_count)} further change(s) sit on branches no other branch merged. Those are more often experiments dropped on purpose, so they are counted here and not listed.</p>` : ''}
    ${item.omitted_change_count ? `<p class="receipt-note">${esc(item.omitted_change_count)} further change(s) are outside this bounded review. No recommendation applies to them.</p>` : ''}
    ${item.omitted_session_count ? `<p class="receipt-note">${esc(item.omitted_session_count)} older sessions are outside this bounded review. No recommendation applies to them.</p>` : ''}
    <p class="receipt-note">${esc(item.reward_basis || 'Resource savings are unmeasured. Review in the owning app before any separate cleanup action.')}</p>
  </div>`;
}
async function openOptimizeReview(candidateId) {
  const token = ++optimizeReviewRequestToken;
  try {
    const days = Number(document.getElementById('days')?.value || 7);
    const item = await postJson('/api/optimize-review', { candidate_id: candidateId, days });
    if (token !== optimizeReviewRequestToken) return;
    if (item.error) throw new Error(item.error);
    pendingOptimizeReview = { item, days };
    const dialog = document.getElementById('optimizeReview');
    document.getElementById('optimizeReviewBody').innerHTML = `<h3>${esc(item.title)}</h3>
      <p>Confirm the review of this exact snapshot. This records a review and quiets this unchanged item for 24 hours. It does not archive chats, remove workspaces, stop runtimes or mark work complete.</p>
      ${renderOptimizeReviewEvidence(item, true)}
      <p><strong>Before any cleanup:</strong> verify the latest ask and final response, parent activity, actual checkout and live runtime in the owning app. Missing checks stay unknown; a completed turn does not prove completed work.</p>`;
    dialog.showModal();
  } catch (error) { showToast(error.message || 'Could not load review', 'error'); }
}
async function confirmOptimizeReview(button) {
  if (!pendingOptimizeReview) return;
  const {item, days} = pendingOptimizeReview;
  button.disabled = true;
  const saved = await recordOptimizeDecision('reviewed', item.project_full || '', item.impact_label || '', null, item, true, days);
  button.disabled = false;
  if (saved && pendingOptimizeReview?.item === item) {
    closeOptimizeReview();
    pendingOptimizeReview = null;
    const card = Array.from(document.querySelectorAll('[data-optimize-id]')).find(row => row.dataset.optimizeId === item.id);
    if (card) card.remove();
  }
}
async function recordOptimizeDecision(decision, project = '', impact = '', button = null, item = null, confirmed = false, days = null) {
  item = item || (currentData?.optimize?.candidates || []).find(row => row.id === button?.dataset.candidate);
  try {
    const res = await fetch('/api/optimize-decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision, project, candidate_id: item?.id, evidence_hash: item?.evidence_hash, confirmed, days: days || Number(document.getElementById('days')?.value || 7), reason: decision === 'skipped' ? 'User skipped workspace cleanup nudge.' : 'User confirmed the review summary; cleanup not performed.' }),
    });
    if (!res.ok) {
      const payload = await res.json().catch(() => ({}));
      throw new Error(payload.error || 'save failed');
    }
    const row = button && button.closest ? button.closest('.action-row') : null;
    if (row) {
      row.style.opacity = '.45';
      row.style.pointerEvents = 'none';
      window.setTimeout(() => row.remove(), 180);
    }
    const reward = document.getElementById('optimizeReward');
    if (reward) {
      reward.hidden = false;
      reward.className = decision === 'skipped' ? 'verdict-card' : 'verdict-card low';
      reward.innerHTML = `<h3>${decision === 'skipped' ? 'Nudge skipped' : 'Review saved'}</h3>
        <p>${decision === 'skipped' ? 'AIWatcher will quiet this Optimize nudge for 24 hours.' : 'AIWatcher recorded that you reviewed this item and will quiet it for 24 hours.'}</p>
        ${impact ? `<div class="pill-row"><span class="pill">${esc(impact)}</span><span class="pill">No deletion performed</span></div>` : '<div class="pill-row"><span class="pill">No deletion performed</span></div>'}`;
      reward.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    showToast(decision === 'skipped' ? 'Optimize nudge skipped for 24 hours' : 'Optimize review saved for 24 hours');
    return true;
  } catch (error) {
    showToast(`Could not save Optimize decision: ${error.message || 'unknown error'}`, 'error');
    return false;
  }
}
function optimizeAiAssistReady() {
  const status = currentData && currentData.ai_assist ? currentData.ai_assist : {};
  return !!(status.ready && (status.mode || 'off') !== 'off');
}
function optimizeAiButton(candidateId) {
  if (!optimizeAiAssistReady()) return '';
  return `<button class="btn-quiet" onclick="composeOptimizeCleanupPrompt(${jsArg(candidateId)}, this)">Compose AI cleanup prompt</button>`;
}
function renderOptimizeCleanupPrompt(result) {
  const candidate = result.candidate || {};
  const ai = result.ai_assist_result || {};
  const status = ai.status || 'local_fallback';
  const statusLabel = status === 'cached'
    ? 'Cached AI Assist'
    : status === 'used'
      ? 'AI Assist'
      : status === 'failed' || status === 'skipped'
        ? 'Local fallback'
        : 'Local rules';
  const provider = [ai.provider, ai.model].filter(Boolean).join(' / ');
  return `<section class="detail-section">
    <h2>Cleanup prompt</h2>
    <p>Review this prompt, then paste it into your AI tool only if you want help classifying stale local work. It does not authorize cleanup.</p>
    <div class="ai-assist-run-card ${status === 'used' || status === 'cached' ? 'ready' : status === 'failed' || status === 'skipped' ? 'needs-setup' : ''}">
      <div>
        <strong>${esc(statusLabel)}</strong>
        <p>${provider ? esc(provider) + ' · ' : ''}${status === 'cached' ? 'Reused cached output for the same evidence hash.' : status === 'used' ? 'Composed from local Optimize evidence after confirmation.' : esc(ai.reason || 'Using deterministic local cleanup prompt.')}</p>
      </div>
      <span class="confidence-chip observed">${esc((result.ai_assist || {}).config?.source_access || 'metadata_only')}</span>
    </div>
    <div class="fresh-preview">
      <div class="fresh-preview-head">
        <div><h3>${esc(candidate.title || 'Optimize review')}</h3><p>${esc(candidate.summary || candidate.why_inactive || 'Local cleanup evidence.')}</p></div>
        <span class="confidence-chip observed">${esc(candidate.evidence_label || 'Observed')}</span>
      </div>
      <div class="fresh-preview-grid">
        <div class="fresh-preview-row"><strong>Full path</strong><p>${esc(candidate.project_full || 'Local machine')}</p></div>
        <div class="fresh-preview-row"><strong>Last activity</strong><p>${esc(candidate.last_activity || candidate.updated_label || 'unknown')}</p></div>
        <div class="fresh-preview-row"><strong>Tool</strong><p>${esc(candidate.tool || (Array.isArray(candidate.tools) ? candidate.tools.join(', ') : 'local AI metadata'))}</p></div>
        <div class="fresh-preview-row"><strong>Observed scale</strong><p>${esc(candidate.impact_label || 'No measured resource impact')}</p></div>
      </div>
    </div>
    <div class="brief-focus">
      <div class="brief-focus-head">
        <div><h3>Prompt to paste</h3><p>It asks for buckets: safe to archive/review, keep active, unknown, and next action.</p></div>
        <span class="confidence-chip observed">${esc(statusLabel)}</span>
      </div>
      <textarea id="optimizeCleanupPrompt" class="brief-box">${esc(result.prompt || result.local_prompt || '')}</textarea>
      <div class="copy-row"><button class="btn-primary" onclick="copyText(document.getElementById('optimizeCleanupPrompt').value, 'Cleanup prompt copied')">Copy cleanup prompt</button></div>
    </div>
    <details class="aiw-details">
      <summary>Local fallback and evidence hash</summary>
      <div class="details-body">
        <p class="receipt-note">Evidence hash: ${esc(result.evidence_hash || '')}</p>
        <textarea class="brief-box" readonly>${esc(result.local_prompt || '')}</textarea>
      </div>
    </details>
  </section>`;
}
async function composeOptimizeCleanupPrompt(candidateId, button = null) {
  const status = currentData && currentData.ai_assist ? currentData.ai_assist : {};
  const config = status.config || {};
  let confirmed = false;
  if (config.require_confirmation !== false) {
    const label = status.active_label || 'AI Assist';
    confirmed = window.confirm(`${label} will make one small model call to compose a safe Optimize cleanup review prompt. Continue?`);
    if (!confirmed) return;
  }
  const token = ++drawerRequestToken;
  if (button) {
    button.dataset.copyRestore = button.textContent;
    button.textContent = 'Composing...';
    button.disabled = true;
  }
  try {
    const daysEl = document.getElementById('days');
    const result = await postJson('/api/optimize-ai-assist', {
      candidate_id: candidateId,
      days: Number(daysEl ? daysEl.value : 7) || 7,
      confirmed,
    });
    if (button) {
      button.disabled = false;
      button.textContent = button.dataset.copyRestore || 'Compose AI cleanup prompt';
      delete button.dataset.copyRestore;
    }
    if (token !== drawerRequestToken) return;
    if (result.error) {
      showToast(result.error, 'error');
      return;
    }
    openDrawer('Cleanup prompt');
    setDrawerContent(renderOptimizeCleanupPrompt(result));
    const ai = result.ai_assist_result || {};
    showToast(ai.status === 'cached' ? 'Cached AI cleanup prompt ready' : ai.status === 'used' ? 'AI cleanup prompt ready' : 'Cleanup prompt ready');
  } catch (error) {
    if (button) {
      button.disabled = false;
      button.textContent = button.dataset.copyRestore || 'Compose AI cleanup prompt';
      delete button.dataset.copyRestore;
    }
    if (token !== drawerRequestToken) return;
    showToast(`Could not compose cleanup prompt: ${error.message || 'unknown error'}`, 'error');
  }
}
// Scoped to the textarea. It used to wipe the Route result too -- the route,
// risk score, findings, suggestions and paste-ready brief -- with no
// confirmation, from a quiet button sitting 20px from the primary action. An
// accidental press now costs the prompt text and nothing else; the analysis
// stands until the next Plan run replaces it.
function clearPromptCompanion() {
  document.getElementById('promptInput').value = '';
  document.getElementById('promptInput').focus();
}
function renderPlanAction(action) {
  const route = action || {};
  const kind = route.kind || 'continue';
  const primaryUrl = route.primary_url || '';
  const primary = primaryUrl
    ? `<button class="btn-primary" onclick="location.href='${esc(primaryUrl)}'">${esc(route.primary_label || 'Open')}</button>`
    : `<button class="btn-primary" onclick="copyText(document.getElementById('promptBrief').value, 'Execution brief copied — paste it into your AI tool now')">${esc(route.primary_label || 'Copy brief')}</button>`;
  return `<div class="plan-route-card ${esc(kind)}">
    <span class="pill plan-label">${esc(route.label || 'Continue')} · ${esc(route.confidence || 'observed')}</span>
    <h3>${esc(route.title || 'Continue in this chat')}</h3>
    <p>${esc(route.why || 'AIWatcher did not find a reason to interrupt.')}</p>
    <p class="plan-next-step"><strong>Next:</strong> ${esc(route.next_step || 'Continue with a scoped checkpoint.')}</p>
    <div class="copy-row">${primary}</div>
  </div>`;
}
/* The Plan result is three zones, in this order, and the order is the point.
   It used to be one undifferentiated block, which read as though the whole
   thing had been worked out from the prompt. It had not: diffing two unrelated
   prompts produced identical output apart from the tool name, which comes from
   a dropdown. Separating what was derived from what is house advice is the
   honesty fix, and it ships before there is anything to put in zone A. */

// Zone A. Anything actually derived from this specific prompt. Empty until a
// second opinion exists to fill it -- but never silent, because an empty zone
// that says why is what makes the difference between the zones legible.
function derivedZoneShell(chipClass, chipLabel, body) {
  return `<section class="detail-section plan-zone plan-zone-derived" id="planDerivedZone">
    <div class="section-title">
      <div><h3>From your prompt</h3><p>Worked out from what you wrote, not from a template.</p></div>
      <span class="confidence-chip ${esc(chipClass)}">${esc(chipLabel)}</span>
    </div>
    ${body}
  </section>`;
}
function renderDerivedZone(data) {
  const second = data.second_opinion || {};
  if (second.pending) {
    // Spec 4.2: zones B and C are complete and usable throughout, so this waits
    // in place rather than holding the panel. A real run takes about 30s.
    return derivedZoneShell('unknown', 'asking',
      `<p class="zone-empty">Asking your own agent for a second opinion. Zones below are complete already.</p>
       <div class="ai-loading-bar" aria-hidden="true"></div>`);
  }
  const gatePassed = Number(data.score || 0) >= RISK_MEDIUM_AT;
  const reason = second.reason
    || (gatePassed
        ? 'Local signals reached the medium band, but no analyst is configured on this build.'
        : 'Nothing in this prompt matched a signal worth a second opinion.');
  return derivedZoneShell('unknown', 'unavailable', `<p class="zone-empty">${esc(reason)}</p>`);
}
// Zone A, filled. Every heading here maps to one schema field, so a reader can
// see that this was extracted rather than composed -- and an empty field is
// omitted rather than rendered as a heading with nothing under it.
function renderSecondOpinion(second) {
  if (second && second.needs_consent) {
    // Spec 7: asked once per project, with the cost in the question. Nothing
    // has been spawned at this point and nothing will be until this is answered.
    return derivedZoneShell('unknown', 'your call',
      `<p class="zone-empty">${esc(second.reason)}</p>
       <div class="copy-row">
         <button class="btn-primary" data-project="${esc(second.project_path || '')}"
           onclick="answerSecondOpinionConsent(this.dataset.project, true)">Ask my agent (${esc(second.estimate_label || 'about $0.04')})</button>
         <button class="btn-quiet" data-project="${esc(second.project_path || '')}"
           onclick="answerSecondOpinionConsent(this.dataset.project, false)">Not for this project</button>
       </div>`);
  }
  if (!second || !second.available || !second.analysis) {
    const budget = second && second.budget;
    const note = second && second.capped && budget
      ? `<p class="second-opinion-cost mono">${esc(budgetLabel(budget))}</p>`
      : '';
    return derivedZoneShell('unknown', 'unavailable',
      `<p class="zone-empty">${esc((second && second.reason) || 'Second opinion unavailable.')}</p>${note}`);
  }
  const a = second.analysis;
  const list = (items) => `<ul class="prompt-list">${items.map(item => `<li>${esc(item)}</li>`).join('')}</ul>`;
  const removals = (a.removals || []).filter(item => item && item.requested);
  const parts = [
    `<h4>What this asks for</h4><p>${esc(a.outcome)}</p>`,
    `<h4>Done when</h4><p>${esc(a.success_check)}</p>`,
  ];
  if ((a.scope_paths || []).length) {
    parts.push(`<h4>Likely in scope</h4>${list(a.scope_paths)}`);
  }
  if ((a.unresolved_nouns || []).length) {
    // The highest-value line in the block: a noun with no file behind it is
    // usually the thing that makes the task bigger than it looks.
    parts.push(`<h4>Could not locate</h4><div class="pill-row">${a.unresolved_nouns.map(noun =>
      `<span class="signal-chip sensitive">${esc(noun)}</span>`).join('')}</div>`);
  }
  if (removals.length) {
    // Above the guardrails, always: a bullet telling the agent to avoid cleanup
    // must never sit above the deletion the prompt actually asked for.
    parts.push(`<h4>Requested removals</h4><ul class="prompt-list">${removals.map(item =>
      `<li>${esc(item.what)}${item.path ? ` <span class="sub">${esc(item.path)}</span>` : ''}</li>`).join('')}</ul>`);
  }
  if ((a.ambiguities || []).length) {
    parts.push(`<h4>Worth deciding before you send</h4>${list(a.ambiguities)}`);
  }
  parts.push(`<h4>First checkpoint</h4><p>${esc(a.first_checkpoint)}</p>`);
  if (a.dropped_paths) {
    parts.push(`<p class="receipt-note">${esc(a.dropped_paths)} path(s) the analyst named do not exist in this repository and were dropped. Confidence lowered a step.</p>`);
  }
  parts.push(secondOpinionCost(second));
  if (second.budget) {
    // The counter is visible before the cap bites, not only once it has.
    parts.push(`<p class="second-opinion-cost mono">${esc(budgetLabel(second.budget))}</p>`);
  }
  // Everything in this zone came from a model, so the dot says "inferred" --
  // never "observed", which is zone B's word for things read off the machine.
  // Low confidence means more than half the prompt's nouns resolved to nothing,
  // which is nearer to unknown than to inferred, and is the one case where the
  // colour should stop a reader leaning on it.
  const tone = a.confidence === 'low' ? 'unknown' : 'inferred';
  return derivedZoneShell(tone, a.confidence, parts.join(''));
}
// Two ceilings, because one of them cannot bind on every host: Codex prices its
// runs at nothing we can read, so a dollars-only counter would sit at $0.00
// however many analysts had run. Both are shown, and either one stops the next.
function budgetLabel(budget) {
  const spent = `${moneyLabel(budget.spent_usd)} of ${moneyLabel(budget.cap_usd)}`;
  const runs = `${formatCount(budget.runs)} of ${formatCount(budget.run_cap)} runs`;
  return `this month: ${spent} · ${runs}`;
}
// Spec 5. On the screen the money was spent on, not buried in Settings.
//
// Codex reports no machine-readable cost, and printing "$0.00" for it would
// claim the run was free -- true for a subscription, false for anyone on an API
// key, and the local logs cannot tell those two apart. So a host that does not
// price its own runs says so instead of being given a number it never gave us.
function secondOpinionCost(second) {
  const priced = second.cost_reported !== false && Number.isFinite(second.cost_usd);
  const bits = [
    'second opinion',
    second.cli_label || second.cli || 'local agent',
    second.model ? String(second.model) : '',
    Number.isFinite(second.tokens) && second.tokens ? `${formatCount(second.tokens)} tokens` : '',
    priced ? moneyLabel(second.cost_usd) : 'cost not reported by this CLI',
    // Spec 7. "contents: on" is the state the user opted into. With it off the
    // chip says which kind of off: a rule this CLI enforced, or an instruction
    // it was given and followed. Codex cannot deny its own shell, so on that
    // host it is the weaker one and does not get to claim the stronger.
    second.contents ? 'contents: on'
      : (second.contents_enforced ? 'contents: blocked' : 'contents: not requested'),
  ].filter(Boolean);
  return `<p class="second-opinion-cost mono">${esc(bits.join(' · '))}</p>`;
}
// Answering yes spends money, so it is a button the reader pressed, not a
// consequence of having opened the Plan screen.
async function answerSecondOpinionConsent(project, allowed) {
  try {
    await postJson('/api/second-opinion-consent', { project_path: project, allowed });
  } catch (error) {
    showToast('Could not record that choice.', 'error');
    return;
  }
  if (!allowed) {
    const node = document.getElementById('planDerivedZone');
    if (node) node.outerHTML = renderSecondOpinion({ reason: 'Second opinion is turned off for this project.' });
    return;
  }
  const node = document.getElementById('planDerivedZone');
  if (node) node.outerHTML = derivedZoneShell('unknown', 'asking',
    `<p class="zone-empty">Asking your own agent for a second opinion.</p>
     <div class="ai-loading-bar" aria-hidden="true"></div>`);
  loadSecondOpinion(document.getElementById('promptInput').value,
                    document.getElementById('promptTool').value, project);
}
// Spec 4.2 again: if the reader copies the brief before this lands, the copy
// says so rather than quietly omitting a zone they were told was coming.
async function loadSecondOpinion(prompt, tool, cwd) {
  const node = document.getElementById('planDerivedZone');
  if (!node) return;
  let second;
  try {
    second = await postJson('/api/second-opinion', { prompt, tool, cwd });
  } catch (error) {
    second = { available: false, reason: 'Could not reach the local AIWatcher server.' };
  }
  const current = document.getElementById('planDerivedZone');
  // The reader may have re-run Plan while this was in flight.
  if (!current || current !== node) return;
  current.outerHTML = renderSecondOpinion(second);
}

// Zone B. Stage 1: local, lexical and free, so it never has an unavailable
// state. Everything here was read out of the prompt on this machine.
function renderObservedZone(data, riskTone) {
  const signals = data.signals || {};
  // Every point in the score, itemised. The gate that decides whether to pay
  // for a second opinion reads this number, so it has to be accountable.
  const blast = ((data.blast || {}).reasons) || [];
  const removals = (data.removals || []).filter(item => item && item.requested);
  const chips = [
    ...(signals.destructive_verbs || []).map(v => ['destructive', v]),
    ...(signals.sensitive_keywords || []).map(v => ['sensitive', v]),
    ...(signals.breadth_words || []).map(v => ['breadth', v]),
    ...(signals.terse ? [['terse', `${signals.word_count} words`]] : []),
  ];
  return `<section class="detail-section plan-zone risk-card ${esc(riskTone)}">
    <div class="section-title">
      <div><h3>Observed locally</h3><p>Read from your prompt on this machine. No file was opened and nothing was sent anywhere.</p></div>
      <span class="confidence-chip observed">observed</span>
    </div>
    <p><strong>Risk: ${esc(data.risk)} · ${esc(riskScore(data.score))}</strong> <span class="risk-scale">(${esc(RISK_SCALE_NOTE)})</span></p>
    ${blast.length ? `<ul class="prompt-list blast-list">${blast.map(r =>
      `<li><span class="blast-points ${Number(r.points) < 0 ? 'down' : ''}">${Number(r.points) > 0 ? '+' : ''}${esc(r.points)}</span> ${esc(r.text || r.detail || r.signal)}</li>`).join('')}</ul>` : ''}
    <p>${esc(data.impact_label)}</p>
    ${chips.length ? `<div class="pill-row signal-row">${chips.map(([kind, word]) =>
      `<span class="signal-chip ${esc(kind)}">${esc(kind)}: ${esc(word)}</span>`).join('')}</div>` : ''}
    ${removals.length ? `<h4>Requested removals</h4><ul class="prompt-list">${removals.map(item =>
      `<li>${esc(item.what)}${item.path ? ` <span class="sub">${esc(item.path)}</span>` : ''}</li>`).join('')}</ul>` : ''}
    <h4>Findings</h4>
    <ul class="prompt-list">${(data.findings || []).map(item => `<li>${esc(item)}</li>`).join('')}</ul>
  </section>`;
}

// Zone C. The same advice every prompt gets. Collapsed, and labelled as what it
// is -- it used to sit beside the derived material with nothing separating them.
function renderGuardrailZone(data) {
  const suggestions = data.suggestions || [];
  if (!suggestions.length) return '';
  return `<details class="detail-section plan-zone plan-zone-guardrails">
    <summary>Standard execution guardrails (${suggestions.length})</summary>
    <div class="details-body">
      <p>House advice applied to every prompt of this shape. Not derived from yours.</p>
      <ul class="prompt-list">${suggestions.map(item => `<li>${esc(item)}</li>`).join('')}</ul>
    </div>
  </details>`;
}

async function preflightPrompt() {
  const prompt = document.getElementById('promptInput').value;
  const tool = document.getElementById('promptTool').value;
  const cwd = document.getElementById('promptCwd').value;
  const resultNode = document.getElementById('promptResult');
  if (!prompt.trim()) {
    resultNode.innerHTML = '<div class="empty">Write or paste a prompt first.</div>';
    return;
  }
  resultNode.innerHTML = '<div class="loading">Choosing the safest route for this prompt...</div>';
  try {
    const res = await fetch('/api/preflight', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt, tool, cwd })
    });
    const data = await res.json();
    if (!res.ok || data.error) {
      resultNode.innerHTML = `<div class="empty">${esc(data.error || 'Could not preflight prompt.')}</div>`;
      return;
    }
    const riskTone = data.risk || 'low';
    resultNode.innerHTML = `${renderPlanAction(data.plan_action)}
    ${renderDerivedZone(data)}
    ${renderObservedZone(data, riskTone)}
    ${renderGuardrailZone(data)}
    <div class="detail-section">
      <h3>Paste-ready brief</h3>
      <textarea id="promptBrief" class="brief-box">${esc(data.suggested_prompt)}</textarea>
      <div class="copy-row">
        <button class="btn-primary" onclick="copyText(document.getElementById('promptBrief').value, 'Execution brief copied — paste it into your AI tool now')">Copy execution brief</button>
        <button class="btn-quiet" onclick="copyText(document.getElementById('promptInput').value, 'Original prompt copied — paste it into your AI tool now')">Copy my prompt</button>
      </div>
      <p style="margin-top:10px">Paste whichever you choose as the next message in your AI tool. If the recommended route is Fresh Start or Fork, open that route first and paste the brief there.</p>
      <p style="margin-top:6px">${esc(data.privacy)}</p>
    </div>`;
    // Stage 1 is on screen and complete before the expensive half is even
    // asked for. The gate decided this, not the click: nothing spawns unless
    // the free local score reached the medium band.
    if ((data.second_opinion || {}).pending) loadSecondOpinion(prompt, tool, cwd);
  } catch (error) {
    resultNode.innerHTML = '<div class="empty">Could not reach the local AIWatcher server.</div>';
  }
}
let toastTimer;
function showToast(message, kind = 'success') {
  const toast = document.getElementById('toast');
  const text = String(message || '');
  toast.textContent = text.length > 220 ? `${text.slice(0, 217)}...` : text;
  toast.className = `toast ${kind === 'error' ? 'error' : ''} show`;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => { toast.className = 'toast'; }, 3200);
}
function askAiAssistReady(status = null) {
  const current = status || (currentData && currentData.ai_assist ? currentData.ai_assist : {});
  const config = current.config || {};
  const workflows = Array.isArray(config.enabled_workflows) ? config.enabled_workflows : [];
  return !!(current.ready && current.mode !== 'off' && workflows.includes('ask_aiwatcher'));
}
function updateAskAiAssistControl(status = null) {
  const row = document.getElementById('askAiAssistRow');
  if (!row) return;
  const current = status || (currentData && currentData.ai_assist ? currentData.ai_assist : {});
  const config = current.config || {};
  const ready = askAiAssistReady(current);
  row.hidden = !ready;
  const hint = document.getElementById('askAiAssistHint');
  if (hint) {
    const label = current.active_label || 'AI Assist';
    const sourceAccess = config.source_access || 'metadata_only';
    const evidenceScope = sourceAccess === 'metadata_only'
      ? 'metadata only'
      : 'prompt excerpts allowed by Settings';
    hint.textContent = `${label}: ${evidenceScope}; one small optional model call cached when evidence is unchanged.`;
  }
  const checkbox = document.getElementById('askUseAiAssist');
  if (checkbox && !ready) checkbox.checked = false;
}
let askInsightKey = null;
function openAskPanel(question = '', insightKey = null) {
  askInsightKey = insightKey;
  document.getElementById('askBackdrop').classList.add('open');
  document.getElementById('askPanel').classList.add('open');
  document.getElementById('askPanel').setAttribute('aria-hidden', 'false');
  updateAskAiAssistControl();
  const input = document.getElementById('askInput');
  if (question) input.value = question;
  window.setTimeout(() => input.focus(), 50);
}
function closeAskPanel() {
  document.getElementById('askBackdrop').classList.remove('open');
  document.getElementById('askPanel').classList.remove('open');
  document.getElementById('askPanel').setAttribute('aria-hidden', 'true');
  const params = new URLSearchParams(location.search);
  if (params.has('ask')) {
    params.delete('ask');
    const query = params.toString();
    history.replaceState(null, '', `${location.pathname}${query ? `?${query}` : ''}${location.hash || ''}`);
  }
}
function appendAskMessage(kind, html) {
  const node = document.getElementById('askMessages');
  const item = document.createElement('div');
  item.className = `ask-message ${kind}`;
  item.innerHTML = html;
  node.appendChild(item);
  node.scrollTop = node.scrollHeight;
}
function renderAskResponse(data) {
  const ai = data.ai_assist_result || {};
  const assisted = ['used', 'cached'].includes(ai.status);
  const failed = ai.status === 'failed' || ai.status === 'skipped';
  const prefix = assisted ? (ai.status === 'cached' ? 'Cached AI Assist' : 'AI Assist') : (failed ? 'Local fallback' : 'Local summary');
  const provider = assisted && (ai.provider || ai.model)
    ? `<p class="receipt-note">${esc(ai.provider || 'provider')} / ${esc(ai.model || 'model')} · ${esc(ai.source_access || 'metadata_only')}</p>`
    : '';
  const failure = failed && ai.reason
    ? `<p class="receipt-note">${esc(ai.reason)}</p>`
    : '';
  const bullets = (data.bullets || []).length
    ? `<ul>${data.bullets.map(item => `<li>${esc(item)}</li>`).join('')}</ul>`
    : '';
  const actions = (data.actions || []).length
    ? `<div class="ask-actions">${data.actions.map(action => `<a href="${esc(action.url || '/')}" onclick="closeAskPanel()">${esc(action.label || 'Open')}</a>`).join('')}</div>`
    : '';
  appendAskMessage(
    assisted ? 'aiw ai-assisted' : 'aiw',
    `<strong>${esc(prefix)} · ${esc(data.confidence || 'Local answer')}</strong><p>${esc(data.answer || 'No answer available.')}</p>${bullets}${actions}${provider}${failure}<p class="receipt-note">${esc(data.privacy || 'Local metadata only.')}</p>`
  );
}
function askTemplate(question) {
  openAskPanel(question);
  askAIWatcher();
}
function handleAskKey(event) {
  if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
    event.preventDefault();
    askAIWatcher();
  }
}
async function askAIWatcher() {
  const input = document.getElementById('askInput');
  const button = document.getElementById('askSendButton');
  const question = input.value.trim();
  const checkbox = document.getElementById('askUseAiAssist');
  const useAi = !!(checkbox && checkbox.checked && askAiAssistReady());
  if (!question) {
    showToast('Ask a question first.', 'error');
    return;
  }
  const config = ((currentData || {}).ai_assist || {}).config || {};
  if (useAi && config.require_confirmation !== false) {
    const ok = window.confirm('Use AI Assist for this Ask answer? This makes one small configured model call unless cached.');
    if (!ok) return;
  }
  appendAskMessage('user', `<p>${esc(question)}</p>`);
  input.value = '';
  button.disabled = true;
  button.textContent = useAi ? 'Asking AI...' : 'Checking...';
  try {
    const res = await fetch('/api/ask-aiwatcher', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, days: Number(document.getElementById('days').value || 7), ai_assist: useAi, confirmed: useAi, insight_key: askInsightKey }),
    });
    const data = await res.json();
    if (!res.ok || data.error) {
      appendAskMessage('aiw', `<strong>Local answer unavailable</strong><p>${esc(data.error || 'AIWatcher could not answer from local evidence.')}</p>`);
      return;
    }
    renderAskResponse(data);
  } catch (error) {
    appendAskMessage('aiw', '<strong>Local answer unavailable</strong><p>Could not reach the local AIWatcher server.</p>');
  } finally {
    button.disabled = false;
    button.textContent = 'Ask';
  }
}
async function requestRuntimeReturn(sessionId) {
  return fetch('/api/runtime-return', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({session_id: sessionId})
  });
}
async function returnToRuntime(sessionId) {
  try {
    const res = await requestRuntimeReturn(sessionId);
    const data = await res.json();
    if (!res.ok || data.error) {
      showToast(data.error || 'Could not find this local session.', 'error');
      return;
    }
    showToast(data.message || 'Return action requested.', data.ok ? 'success' : 'error');
  } catch (error) {
    showToast('Could not reach the local AIWatcher server.', 'error');
  }
}
// Resume reopens the CONVERSATION in a new terminal via the tool's own
// `--resume`. It is offered whatever the live-attachment tier above says,
// because it is the one return path that survives a closed terminal -- and on
// Windows it is the only one that can fire at all.
//
// Launching a terminal is the convenience; copying the command always works.
// A failed launch therefore falls back to the clipboard rather than reporting
// a window that never opened.
async function resumeSession(sessionId, launch = true) {
  try {
    const res = await fetch('/api/session-resume', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({session_id: sessionId, launch})
    });
    const data = await res.json();
    if (!res.ok || data.error) {
      showToast(data.error || 'Could not find this local session.', 'error');
      return;
    }
    if (!data.available) {
      showToast(data.message || 'This tool has no local resume command.', 'error');
      return;
    }
    if (data.ok && launch) {
      showToast(data.message || 'Opened a terminal running this session.', 'success');
      return;
    }
    const copied = await copyText(data.command, 'Resume command copied — paste it in a terminal');
    if (copied && launch) showToast(data.message || 'Could not open a terminal; command copied instead.', 'error');
  } catch (error) {
    showToast('Could not reach the local AIWatcher server.', 'error');
  }
}
function setDrawerSubtitle(value) {
  const node = document.getElementById('drawerSubtitle');
  if (node) node.textContent = value || 'Local metadata only';
}
let drawerRequestToken = 0;
function isCurrentDrawer(token) {
  return token === drawerRequestToken && document.getElementById('detailDrawer').classList.contains('open');
}
function openDrawer(title, subtitle = 'Local metadata only') {
  const token = ++drawerRequestToken;
  const content = document.getElementById('detailContent');
  if (content) content.aiwSettled = null;
  document.getElementById('drawerTitle').textContent = title;
  setDrawerSubtitle(subtitle);
  document.getElementById('drawerBackdrop').classList.add('open');
  document.getElementById('detailDrawer').classList.add('open');
  document.getElementById('detailDrawer').setAttribute('aria-hidden', 'false');
  document.body.classList.add('drawer-open');
  return token;
}
function closeDrawer() {
  ++drawerRequestToken;
  document.getElementById('drawerBackdrop').classList.remove('open');
  document.getElementById('detailDrawer').classList.remove('open');
  document.getElementById('detailDrawer').setAttribute('aria-hidden', 'true');
  document.body.classList.remove('drawer-open');
}
// A drawer populates in up to three writes: a loading line at ~0ms, a fast
// summary, then full evidence anywhere from 200ms to 4.5s later. Each write
// replaced the node wholesale, so the populated state landed as a jump.
// Fading the whole node instead makes the last write blink the hero, which is
// byte-identical across the summary -> detail swap and has already settled.
// So diff against what is on screen and animate only the blocks that changed.
// prefers-reduced-motion is honoured by the global reduce block in index.css,
// which collapses the animation to nothing.
function drawerArrivalBlocks(node) {
  // A session review wraps everything in one .session-review-shell, so the
  // blocks that arrive independently sit one level further down.
  const children = Array.from(node.children);
  if (children.length === 1 && children[0].children.length > 1) return Array.from(children[0].children);
  return children;
}
/* Context health for the session the drawer opened.
 *
 * This is the diagnosis the Watch lead card used to carry: the verdict, the
 * meter against the limit, the shape of the climb, and the two scopes of the
 * facts strip. Watch answers "which one first" and this answers "what is going
 * on in it", which is the drawer's job -- the same split the rest of the
 * restructure runs on.
 *
 * Emitted with the same data-meter / data-trend hooks the load loop paints, so
 * the drawing code did not have to learn a second place to look.
 */
function renderSessionContextHealth(sessionId) {
  const row = (contextHealthCache || []).find(item => item.session_id === sessionId);
  if (!row || !row.chart) return '';
  const verdict = runwayVerdict(row.chart);
  return `<section class="detail-section session-health">
    <h2>Indexed context history</h2><p class="tool-link-note">From the last analysis. The decision above rechecks the selected session; these historical charts may describe an earlier state.</p>
    ${verdict ? `<p class="health-verdict"><strong>${esc(verdict.headline)}</strong> &mdash; ${esc(verdict.detail)}</p>` : ''}
    <div class="meter-host" data-meter="${esc(row.session_id)}"></div>
    <div class="trend-host" data-trend="${esc(row.session_id)}"></div>
    <p class="health-facts">${healthFacts(row).map(group => `<span>${esc(group)}</span>`).join('')}</p>
    ${row.intent_summary || row.context_summary ? `<div class="health-evidence">
      ${row.intent_summary ? `<div class="label">Suggested next step</div><p>${esc(row.intent_summary)}</p>` : ''}
      ${row.context_summary ? `<div class="label">Recorded context evidence</div><p>${esc(row.context_summary)}</p>` : ''}
    </div>` : ''}
  </section>`;
}
/* Paint whatever health placeholders the drawer just wrote. The load loop does
 * this for the page; a drawer opened between loads has to do it for itself or
 * the meter and the trend stay empty until the next refresh. */
function paintDrawerHealth(sessionId) {
  const row = (contextHealthCache || []).find(item => item.session_id === sessionId);
  if (!row) return;
  const scope = document.getElementById('detailContent');
  if (!scope) return;
  drawMeter(scope.querySelector('[data-meter]'), row.chart);
  drawTrend(scope.querySelector('[data-trend]'), row.chart);
}
function setDrawerContent(html) {
  const node = document.getElementById('detailContent');
  if (!node) return null;
  const settled = node.aiwSettled || new Set();
  node.innerHTML = html;
  const blocks = drawerArrivalBlocks(node);
  // Recorded before the class is added, so the next write compares against
  // pristine markup rather than markup carrying a leftover .aiw-arrive.
  node.aiwSettled = new Set(blocks.map(el => el.outerHTML));
  // The arrival animation fills backwards, so a pending one holds the block at
  // opacity 0. This page spends most of its life hidden on a second monitor,
  // where animations never start -- so a write that lands while hidden is left
  // alone rather than parked invisible. Nobody is watching it resolve anyway.
  if (document.hidden) return node;
  blocks.forEach(el => { if (!settled.has(el.outerHTML)) el.classList.add('aiw-arrive'); });
  return node;
}
function outcomePill(outcome) {
  const value = outcome || 'not marked';
  const tone = outcome || '';
  return `<span class="pill outcome-pill ${tone}">Outcome: ${esc(value)}</span>`;
}
function outcomeEvidencePill(session) {
  if (!session || session.outcome) return '';
  if (session.inferred_outcome === 'churned') return '<span class="pill outcome-pill rework">Evidence: reverted/rewritten</span>';
  if (session.inferred_outcome === 'useful') return '<span class="pill outcome-pill useful">Evidence: likely useful</span>';
  if (session.inferred_outcome === 'needs_review') return '<span class="pill outcome-pill rework">Evidence: review changes</span>';
  if (session.evidence_captured) return '<span class="pill outcome-pill evidence">Evidence captured</span>';
  return '';
}
function healthPill(health) {
  if (!health) return '<span class="health-pill limited">Limited data</span>';
  return `<span class="health-pill ${esc(health.tone || health.status || 'limited')}">${esc(health.label || 'Review')}</span>`;
}
function sessionStatePill(state) {
  if (!state) return '';
  return `<span class="session-state ${esc(state.status || 'unknown')}">${esc(state.label || state.status || 'unknown')}</span>`;
}
function shortSessionId(value) {
  const text = String(value || '');
  return text.length > 12 ? `${text.slice(0, 8)}...${text.slice(-4)}` : text || 'unknown';
}
function identityTone(runtime) {
  const level = (runtime || {}).identity_level || (runtime || {}).level || 'historical_log';
  if (level === 'exact_session' || level === 'active_process') return 'active';
  if (level === 'likely_workspace' || level === 'app' || level === 'workspace') return 'recent';
  return 'ended';
}
function renderIdentityStrip(item, runtime, sourcePath) {
  runtime = runtime || {};
  const sessionId = item.session_id || runtime.session_id || '';
  const project = item.project || item.project_short || runtime.project_path || sourcePath || 'unknown';
  const surface = runtime.surface || item.surface || 'unknown surface';
  const tool = item.tool || runtime.tool || 'unknown tool';
  const identityLabel = runtime.identity_label || runtime.label || 'Historical log only';
  return `<div class="session-identity-card">
    <div class="session-identity-row">
      <span class="confidence-chip ${esc(identityTone(runtime))}">${esc(identityLabel)}</span>
      <span class="session-id-chip" title="${esc(sessionId)}">session ${esc(shortSessionId(sessionId))}</span>
    </div>
    <div class="session-identity-main">${esc(tool)} · ${esc(surface)}</div>
    <div class="session-identity-path" title="${esc(project)}">${esc(project)}</div>
  </div>`;
}
function confidenceLabel(s) {
  if (s.outcome) return { label: 'User-marked outcome', tone: 'verified' };
  if (s.inferred_outcome) return { label: 'Inferred outcome', tone: 'inferred' };
  if (s.evidence_captured) return { label: 'Observed evidence', tone: 'observed' };
  return { label: 'Local metadata', tone: 'unknown' };
}
function runtimeReturnPanel(runtime, sourcePath) {
  runtime = runtime || {};
  const available = !!runtime.available;
  const level = runtime.level || 'unavailable';
  const targetLabel = available
    ? (level === 'app' ? 'App return available' : level === 'active_process' ? 'Workspace return available' : 'Workspace available')
    : 'Log only';
  const reason = runtime.reason || 'AIWatcher found a local session log, but no live process, window handle, or platform deep link for this exact chat.';
  const exactLabel = runtime.exact_return_label || 'Exact chat unavailable';
  const exactReason = runtime.exact_return_reason || 'Exact chat return needs a verified app window, terminal pane, or host deep link.';
  const source = sourcePath || 'unknown';
  const identityReason = runtime.identity_reason || runtime.reason || 'AIWatcher found local session evidence, but no verified exact chat attachment.';
  const updated = runtime.updated_at || runtime.updated_at_label || '';
  const action = available
    ? `<button class="btn-quiet" data-session="${esc(runtime.session_id || '')}" onclick="returnToRuntime(this.dataset.session)">${esc(runtime.action_label || 'Open workspace')}</button>`
    : `<span class="action-note">No exact return — ${esc(exactReason)}</span>`;
  // "Resume in terminal", never "Return to session": this reopens the
  // conversation somewhere new, and the label has to say which.
  const resumeAction = runtime.resume_available
    ? `<button class="btn-quiet" data-session="${esc(runtime.session_id || '')}" onclick="resumeSession(this.dataset.session)">${esc(runtime.resume_label || 'Resume in terminal')}</button>`
      + `<button class="btn-quiet" data-session="${esc(runtime.session_id || '')}" onclick="resumeSession(this.dataset.session, false)">Copy resume command</button>`
    : '';
  return `<section class="detail-section runtime-return">
    <details class="aiw-details">
      <summary>Return, share, and source log</summary>
      <div class="details-body">
        <div class="section-title">
          <div><h3>Return target</h3><p>${esc(reason)}</p></div>
          <span class="session-state ${available ? 'active' : 'ended'}">${esc(targetLabel)}</span>
        </div>
        <div class="copy-row">${resumeAction}${action}<button class="btn-quiet" data-source="${esc(source)}" onclick="copyText(this.dataset.source, 'Session log path copied')">Copy log path</button></div>
        <div class="runtime-source">
          <strong>Resume</strong><span>${esc(runtime.resume_reason || 'No local resume command for this tool.')}</span>
          <strong>Last activity</strong><span>${esc(updated ? dateLabel(updated) : 'unknown')}</span>
          <strong>Identity</strong><span>${esc(identityReason)}</span>
          <strong>Session log</strong><span>${esc(source)}</span>
        </div>
        <p class="tool-link-note"><strong>${esc(exactLabel)}:</strong> ${esc(exactReason)}</p>
      </div>
    </details>
  </section>`;
}
let watcherCommand = 'aiwatcher companion start';
let currentData = null;
let deliveryReviewsCache = [];
let deliveryReviewsLoading = false;
let deliveryReviewTransient = null;
let deliveryReviewPrivacy = '';
let deliveryReviewCoverage = '';
// The dropdown defaulted to whichever option came first in the markup, which
// was Codex, while every observed session on this machine is claude-code. Set
// it from the most recent session instead, and only before the user has touched
// it -- re-picking on every 10s poll would fight them mid-edit.
let promptToolTouched = false;

function setDefaultPromptTool(data) {
  const select = document.getElementById('promptTool');
  if (!select || promptToolTouched) return;
  const recent = (data.recent_sessions || [])[0];
  const tool = String((recent && recent.tool) || '').toLowerCase();
  const match = tool.includes('claude') ? 'claude'
    : tool.includes('codex') ? 'codex'
    : tool.includes('cursor') ? 'cursor'
    : null;
  // Falls back to Claude Code rather than to the first option in the list.
  select.value = match || 'claude';
}

function renderWatcher(watcher) {
  const pill = document.getElementById('watcherPill');
  const start = document.getElementById('watcherStart');
  const commandText = document.getElementById('watcherCommandText');
  if (watcher && watcher.command) watcherCommand = watcher.command;
  const status = watcher && watcher.status ? watcher.status : 'unknown';
  const label = watcher && watcher.label ? watcher.label : 'Watcher status unavailable';
  if (status === 'running' && watcher.running) {
    pill.className = 'cache-pill fresh';
    pill.textContent = label;
    start.hidden = true;
    return;
  }
  if (status === 'unknown') {
    pill.className = 'cache-pill refreshing';
    pill.textContent = label;
    start.hidden = true;
    return;
  }
  // Stopped is a warning, not a neutral state: every screen is reporting on
  // data the watcher is not currently collecting. It used to read in the same
  // blue as "building".
  pill.className = 'cache-pill refreshing';
  pill.textContent = label;
  commandText.textContent = watcherCommand;
  start.hidden = !watcher || !watcher.command;
}
// ---------------------------------------------------------------------------
// What is running right now.
//
// The strip states sessions, never sub-agents: a sub-agent runs inside its
// parent's session, so counting it here would inflate the one number this line
// exists to give. It also only ever sees this machine -- another computer, or a
// cloud session, writes nothing locally -- which is why the copy says "on this
// machine" rather than implying a total.
//
// Nothing live means nothing rendered. A permanent "0 running" would be a row
// of zeros on an idle machine, and this strip is on every view.
// ---------------------------------------------------------------------------
function presenceText(presence) {
  const tools = (presence && presence.tools) || [];
  return tools
    .filter(tool => tool.live > 0)
    .map(tool => {
      const bits = [];
      if (tool.waiting) bits.push(tool.waiting + ' waiting');
      if (tool.working) bits.push(tool.working + ' working');
      if (tool.quiet) bits.push(tool.quiet + ' quiet');
      // AIWatcher spawns its own sessions for Second Opinion. Counted --
      // hiding what a feature costs is the thing this product refuses to do --
      // but named on the tool it belongs to. Floated to the end of the line it
      // read as a comment on whichever tool happened to be listed last.
      const mine = Number(tool.analyst_runs) || 0;
      const note = mine
        ? ' <span class="presence-note">(' + mine + " is AIWatcher's own)</span>"
        : '';
      return esc(tool.label || tool.tool) + ' ' + bits.join(', ') + note;
    })
    .join('  ·  ');
}

// A session that has stopped and cannot continue without you. This is the only
// state here that does not come from a timestamp -- the tool reports it through
// a hook -- which is why it is the only one allowed to say "it needs you"
// rather than "it went quiet". Everything else on this line is an observation;
// this one is a request.
//
// It leads, ahead of even the shared-tree warning: that one predicts work you
// might lose, this one is time you are losing now.
function waitingMarkup(presence) {
  const blocked = ((presence && presence.sessions) || [])
    .filter(row => row.state === 'waiting')
    .sort((a, b) => (b.idle_seconds || 0) - (a.idle_seconds || 0));
  if (!blocked.length) return '';
  // The longest wait, not the count of them: how long you have been the
  // bottleneck is the part that should make you go and look.
  const longest = esc(String(blocked[0].label || 'waiting on you').replace('waiting ', ''));
  const text = blocked.length === 1
    ? 'waiting on you ' + longest
    : blocked.length + ' waiting on you, longest ' + longest;
  return '<span class="presence-alert">' + text + '</span>  ·  ';
}

// Two live sessions in one checkout can overwrite each other with no git
// conflict to show for it -- one working tree, last writer wins. It leads the
// line rather than trailing it: the line ellipsises from the right, and the one
// clause here that predicts lost work must not be the first thing dropped.
function collisionMarkup(presence) {
  const clashes = (presence && presence.collisions) || [];
  if (!clashes.length) return '';
  const first = clashes[0];
  const more = clashes.length > 1 ? ' +' + (clashes.length - 1) + ' more' : '';
  const why = first.live + ' live sessions share this working tree ('
    + (first.tools || []).join(', ') + '). Edits from one can overwrite the '
    + "other's, and git sees one tree so nothing conflicts.";
  return '<span class="presence-clash" title="' + esc(why) + '">'
    + first.live + ' sharing ' + esc(first.label) + esc(more) + '</span>  ·  ';
}

function renderPresence(presence) {
  const node = document.getElementById('presenceStrip');
  if (!node) return;
  const live = Number(presence && presence.live) || 0;
  if (!live) {
    node.hidden = true;
    node.textContent = '';
    return;
  }
  // Total first, breakdown after. This line ellipsises on a narrow window --
  // the normal case for a dashboard sharing a screen with an editor -- and with
  // the breakdown leading, the truncation swallowed the second tool whole and
  // read as though the first was all of it. Leading with the total means
  // running out of room costs detail, never the headline.
  // Skipped at one session, where "1 live · Claude 1 working" says it twice.
  const lead = live > 1 ? live + ' live  ·  ' : '';
  // Scope trails, after its own separator: mid-line it read as a qualifier on
  // whichever tool happened to be listed last rather than on the whole count.
  const markup = waitingMarkup(presence) + collisionMarkup(presence) + lead + presenceText(presence)
    + '  <span class="presence-note presence-scope">·  on this machine</span>';
  if (node.dataset.markup === markup) return;
  node.dataset.markup = markup;
  node.innerHTML = markup;
  node.hidden = false;
}

function renderCacheStatus(cache) {
  const status = document.getElementById('cacheStatus');
  if (!cache) {
    status.textContent = 'Local data loaded';
    return;
  }
  const source = cache.source === 'disk' ? 'cached local index' : cache.source === 'memory' ? 'memory cache' : 'local scan';
  status.textContent = cache.refreshing
    ? `Showing ${source}; updating evidence in background...`
    : `Showing ${source}`;
}
function copyWatcherCommand() {
  copyText(watcherCommand, 'Copied. Paste in a terminal to start the watcher.');
}
function survivalStatus(survival) {
  // The status itself, not a rendered label: "survived" | "churned" | "unknown"
  // for the earliest bucket that has run. Callers need to tell an answer from a
  // non-answer, and "unknown (7-day check)" is a non-answer.
  if (!survival) return null;
  for (const bucket of ['7', '14', '30']) {
    if (survival[bucket]) return { status: survival[bucket], bucket };
  }
  return null;
}
function survivalLabel(survival) {
  // evidence.survival is {bucket: "survived"|"churned"|"unknown"} -- already
  // flattened server-side (see ui.py's _survival_for_session), not the raw
  // {status, checked_at} shape local_state.py stores it in.
  if (!survival) return null;
  for (const bucket of ['7', '14', '30']) {
    const status = survival[bucket];
    if (status) return `${status} (${bucket}-day check)`;
  }
  return null;
}
function renderEvidence(evidence) {
  if (!evidence) return '';
  const commits = evidence.commits || [];
  const files = evidence.changed_files || [];
  const tests = evidence.tests || [];
  const reasons = evidence.reasons || [];
  const survival = survivalLabel(evidence.survival);
  return `<section class="detail-section"><details class="aiw-details"><summary>Outcome evidence</summary><div class="details-body">
    <p>Local git/test signals. AIWatcher stores metadata, not source diffs.</p>
    <div class="mini-grid">
      <div class="mini"><span class="label">Inferred outcome</span><strong>${esc(evidence.inferred_outcome || 'not enough evidence')}</strong></div>
      <div class="mini"><span class="label">Confidence</span><strong>${esc(evidence.confidence || 'low')}</strong></div>
      <div class="mini"><span class="label">Nearby commits</span><strong>${esc(commits.length)}</strong></div>
      <div class="mini"><span class="label">Workspace changes (unattributed)</span><strong>${esc(files.length)}</strong></div>
    </div>
    ${survival ? `<div class="pill-row"><span class="pill">${esc(survival === 'survived' ? 'Still there' : survival === 'churned' ? 'Gone' : 'Not measured')}</span></div>` : ''}
    ${evidence.same_file_reprompt ? '<div class="pill-row"><span class="pill rework">A later session touched the same file(s) again soon after</span></div>' : ''}
    ${tests.length ? `<div class="pill-row"><span class="pill">${esc(tests.length)} recent test artifact${tests.length === 1 ? '' : 's'}</span></div>` : ''}
    ${reasons.length ? `<ul class="insight-list">${reasons.map(reason => `<li>${esc(reason)}</li>`).join('')}</ul>` : ''}
    ${commits.length ? `<div class="pill-row">${commits.slice(0, 4).map(commit => `<span class="pill">commit ${esc(commit.sha)}</span>`).join('')}</div>` : ''}
    ${files.length ? `<details class="aiw-details"><summary>${esc(files.length)} workspace file${files.length === 1 ? '' : 's'} (not session attribution)</summary><div class="details-body"><div class="pill-row">${files.slice(0, 12).map(file => `<span class="pill">${esc(file)}</span>`).join('')}</div></div></details>` : ''}
  </div></details></section>`;
}
function eventTypeLabel(type) {
  const labels = {
    assistant: 'Model reasoning',
    assistant_tool_use: 'Tool-driven work',
    tool_result: 'Tool results',
    user: 'User turns',
    'last-prompt': 'Prompt metadata',
    mode: 'Mode metadata'
  };
  return labels[type] || type;
}
function compactText(value, limit = 420) {
  const text = String(value || '');
  return text.length > limit ? `${text.slice(0, limit)}...` : text;
}
// A session gets judged on three separate questions, because they become
// answerable at different times and collapsing them is what broke the old
// verdict. "How much room is left" is knowable now and is the only urgent one.
// "Did it cost more than it needed to" is knowable once the session stops.
// "Was it worth it" needs its commits to age seven days before survival means
// anything (see survival.py's MIN_AGE_DAYS -- a commit from this morning scores
// ~100% because nothing has had time to touch it, not because it stuck).
//
// The old rule answered all three with one absolute token threshold, which fired
// for two sessions in three and so distinguished nothing.
function verdictLines(s) {
  const v = s.verdict || {};
  const lines = [];

  const p = v.pressure || {};
  if (p.measurable) {
    // Worded by roomVerdict, the same reading the Watch row and the drawer give.
    // context_window is null when the model's window is not known, and that is
    // said as unknown, never as another model's number.
    const room = roomVerdict(p.context_window, p.latest_turn_tokens, p.largest_prompt_growth, p.next_prompt_may_not_fit, p.resent_tokens);
    const body = `${room.headline}. ${room.detail}`;
    lines.push({ key: 'room', label: 'Room left', tone: p.severity, body });
  }

  const r = v.replay || {};
  if (r.measurable) {
    // "High" is a claim about this owner's own history, not about a fixed line,
    // so with no baseline the honest answer is that we cannot tell yet -- drawn
    // as unknown rather than as the healthy branch.
    const c = r.comparison || {};
    const spent = `${r.share_label} of what this cost went on re-sending history, ${r.replayed_cost_label} of it.`;
    let tone;
    let body;
    if (!c.available) {
      tone = 'unknown';
      body = `${spent} ${c.reason || 'There is no baseline to compare it against yet.'}`;
    } else if (r.high) {
      tone = 'warning';
      body = `${spent} That is higher than ${Math.round(c.rank_pct)}% of your other sessions, which usually run at ${Math.round(c.baseline_median_pct)}%.`;
    } else {
      tone = 'healthy';
      body = `${spent} Your sessions usually run at ${Math.round(c.baseline_median_pct)}%, so this is ordinary for you.`;
    }
    lines.push({ key: 'cost', label: 'Cost to run', tone, body });
  } else if (r.reason) {
    lines.push({ key: 'cost', label: 'Cost to run', tone: 'unknown', body: r.reason });
  }

  const evidence = s.outcome_evidence || {};
  const commits = evidence.commits || [];
  const commitScope = evidence.commit_attribution === 'session_bound' ? 'session-linked' : 'nearby';
  const commitBoundary = evidence.commit_attribution === 'session_bound'
    ? 'Commit receipts link these to the session; delivery is checked separately.'
    : 'Proximity does not prove this session authored or delivered them.';
  const checked = survivalStatus(evidence.survival);
  const plural = commits.length === 1 ? '' : 's';
  let worth;
  let tone = 'unknown';
  if (!commits.length) {
    worth = 'No nearby commit evidence is available yet; usefulness is not established.';
  } else if (checked && checked.status === 'survived') {
    tone = 'healthy';
    worth = `${commits.length} ${commitScope} commit${plural} found, and their changes were still standing at the ${checked.bucket}-day check.`;
  } else if (checked && checked.status === 'churned') {
    tone = 'warning';
    worth = `${commits.length} ${commitScope} commit${plural} found, but their changes were gone by the ${checked.bucket}-day check.`;
  } else if (checked) {
    // The check ran and could not tell. That is not a pass, and colouring it as
    // one is how a non-answer starts reading like an answer.
    worth = `${commits.length} ${commitScope} commit${plural} found. The ${checked.bucket}-day check could not tell whether the work stuck.`;
  } else {
    worth = `${commits.length} ${commitScope} commit${plural} found. ${commitBoundary} Retention can be checked after 7 days.`;
  }
  lines.push({ key: 'worth', label: 'Was it worth it', tone, body: worth });

  return lines;
}
function renderVerdict(s) {
  const lines = verdictLines(s);
  if (!lines.length) return '';
  return `<section class="detail-section verdict-lines">
    ${lines.map(line => `<div class="verdict-line tone-${esc(line.tone || 'unknown')}">
      <span class="verdict-label">${esc(line.label)}</span>
      <p>${esc(line.body)}</p>
    </div>`).join('')}
  </section>`;
}
function renderEvidenceRail(s, costliest, meaningfulEvents) {
  const evidence = s.outcome_evidence || {};
  const nodes = [
    {
      tone: 'observed',
      title: 'Session observed',
      body: `${s.tool || 'AI tool'} · ${dateLabel(s.started_at || s.updated_at)} · ${s.tokens_label || s.tokens || 'unknown'} tokens`,
    },
  ];
  if (costliest) {
    nodes.push({
      tone: 'observed',
      title: costliest.price_available === false ? 'Largest usage event (cost unavailable)' : 'Highest known event estimate',
      body: `${eventTypeLabel(costliest.event_type)} · ${costliest.tokens_label || 'unknown'} tokens · ${costliest.api_value || 'unknown value'}`,
    });
  }
  if (evidence.inferred_outcome) {
    nodes.push({
      tone: 'inferred',
      title: `Outcome inferred: ${evidence.inferred_outcome}`,
      body: evidence.explanation || 'Based on local git/test signals. Confirm manually before treating it as value.',
    });
  } else if (s.outcome) {
    nodes.push({
      tone: 'verified',
      title: `Outcome marked: ${s.outcome}`,
      body: 'User-confirmed local outcome. AIWatcher can use this in value metrics.',
    });
  } else {
    nodes.push({
      tone: 'unknown',
      title: 'Outcome not marked',
      body: 'Mark useful, needs rework, or abandoned so value metrics are about outcomes, not raw tokens.',
    });
  }
  if ((s.actions || []).some(action => action.id === 'handoff')) {
    nodes.push({
      tone: 'inferred',
      title: 'Fresh Start available',
      body: 'AIWatcher can build a continuation brief and watch for follow-up proof.',
    });
  }
  nodes.push({
    tone: meaningfulEvents && meaningfulEvents.length ? 'observed' : 'unknown',
    title: meaningfulEvents && meaningfulEvents.length ? `${meaningfulEvents.length} meaningful events` : 'No meaningful timeline yet',
    body: meaningfulEvents && meaningfulEvents.length ? 'Full event detail remains below for debugging.' : 'This surface may only expose history or metadata.',
  });
  return `<section class="detail-section">
    <details class="aiw-details"><summary>Evidence trail &mdash; what AIWatcher knows, and how confident it is</summary><div class="details-body">
    <div class="evidence-rail">${nodes.map(node => `<div class="evidence-node ${esc(node.tone)}">
      <div class="evidence-dot" aria-hidden="true"></div>
      <div class="evidence-copy"><strong>${esc(node.title)} <span class="confidence-chip ${esc(node.tone)}">${esc(node.tone)}</span></strong><p>${esc(node.body)}</p></div>
    </div>`).join('')}</div>
  </div></details></section>`;
}
function splitLines(value) {
  return String(value || '').split(/\n+/).map(item => item.trim().replace(/\s+/g, ' ')).filter(Boolean).slice(0, 8);
}
function handoffOptionsFromForm(defaultType = 'coding') {
  const typeEl = document.getElementById('handoffType');
  const objectiveEl = document.getElementById('handoffObjective');
  const nextOutcomeEl = document.getElementById('handoffNextOutcome');
  const sourceEl = document.getElementById('handoffSources');
  const constraintEl = document.getElementById('handoffConstraints');
  const acceptanceEl = document.getElementById('handoffAcceptance');
  return {
    type: typeEl ? typeEl.value : defaultType,
    objective: objectiveEl ? objectiveEl.value.trim() : '',
    next_outcome: nextOutcomeEl ? nextOutcomeEl.value.trim() : '',
    sources: splitLines(sourceEl ? sourceEl.value : ''),
    constraints: splitLines(constraintEl ? constraintEl.value : ''),
    acceptance: splitLines(acceptanceEl ? acceptanceEl.value : ''),
  };
}
function handoffPayload(sessionId, target, includePrompt, options) {
  const next = options || {};
  return {
    session_id: sessionId || '',
    target: target || 'generic',
    prompt: !!includePrompt,
    type: next.type || 'coding',
    objective: next.objective || '',
    next_outcome: next.next_outcome || '',
    source_refs: next.sources || [],
    constraints: next.constraints || [],
    acceptance_criteria: next.acceptance || [],
  };
}
async function postJson(path, payload, options = {}) {
  const timeoutMs = Number(options.timeoutMs || 0);
  const controller = timeoutMs > 0 ? new AbortController() : null;
  const timeoutId = controller ? window.setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
      signal: controller ? controller.signal : undefined,
    });
    return await res.json();
  } finally {
    if (timeoutId !== null) window.clearTimeout(timeoutId);
  }
}
function classifyUpdateStatus(data) {
  if (!data) return 'unknown';
  if (data.ok === false) return 'error';
  // Availability is the primary state for every install type. Whether this
  // checkout can apply it is an action detail, not a different headline.
  if (data.update_available) return 'available';
  if (data.ok) return 'current';
  if (data.install_kind && data.install_kind !== 'source') return 'package';
  return 'current';
}
function updateBannerLabel(status, data) {
  const count = Number((data && data.behind) || 0);
  if (status === 'checking') return 'Checking...';
  if (status === 'available' && data && data.update_unit === 'commit') {
    return `${count || ''} newer commit${count === 1 ? '' : 's'}`.trim();
  }
  if (status === 'available' && data && data.update_unit === 'version') return 'New version available';
  if (status === 'available') return `${count || ''} update${count === 1 ? '' : 's'} available`.trim();
  if (status === 'current') return 'Already up to date';
  if (status === 'package') return 'Check updates';
  if (status === 'error') return 'Update check failed';
  return 'Check updates';
}
function updateBranchLabel(data) {
  const checked = String((data && data.checked_out) || '').trim();
  return checked || 'detached HEAD';
}
function compactWorkspacePath(value) {
  const raw = String(value || '').replace(/[\\/]+$/, '');
  if (!raw) return '';
  const normalized = raw.replace(/\\/g, '/');
  const name = normalized.split('/').filter(Boolean).pop() || normalized;
  return normalized === name ? name : `…/${name}`;
}
function updateBannerTitle(status, data) {
  const sourceRoot = data && (data.source_root || data.repo);
  const source = sourceRoot ? `${data.install_kind === 'source' ? 'Source checkout' : 'Install location'}: ${sourceRoot}` : '';
  const launched = data && data.process_cwd ? `Launched from: ${data.process_cwd}` : '';
  const branch = data && data.install_kind === 'source' ? `GitHub branch: ${updateBranchLabel(data)}` : '';
  const target = data && data.remote_ref ? `Update target: ${data.remote_ref}` : '';
  const manager = data && data.install_kind !== 'source' && data.package_manager ? `Installer: ${data.package_manager}` : '';
  const channel = data && data.install_kind !== 'source' && data.update_channel
    ? `Update channel: ${data.update_channel === 'github' ? 'GitHub commits' : 'PyPI releases'}`
    : '';
  const versions = data && data.install_kind !== 'source'
    ? [`Installed: ${data.version || 'unknown'}`, data.latest_version ? `Latest: ${data.latest_version}` : ''].filter(Boolean).join('\n')
    : '';
  const details = [source, manager, channel, versions, branch, target, launched].filter(Boolean).join('\n');
  const location = details ? `\n${details}` : '';
  if (status === 'available') {
    return `Updates are available. Click to review update options.${location}`;
  }
  if (status === 'current') return `AIWatcher is already up to date. Click to check again.${location}`;
  if (status === 'package') return `Click to check for package updates${location}`;
  if (status === 'error') return `${(data && data.message) || 'Click to retry the update check'}${location}`;
  if (status === 'checking') return `Checking for AIWatcher updates${location}`;
  return `Click to check for AIWatcher updates${location}`;
}
function updateLocationLabel(data) {
  if (!data) return 'Source unknown';
  const workspace = compactWorkspacePath(data.process_cwd);
  if (data.install_kind && data.install_kind !== 'source') {
    const manager = data.package_manager || 'Package';
    const channel = data.update_channel === 'github' ? 'GitHub' : data.update_channel === 'pypi' ? 'PyPI' : '';
    if (workspace) return `${workspace} · ${channel ? `${channel}/` : ''}${manager}`;
    return `${channel ? `${channel} · ` : ''}${manager}${data.version ? ` · v${data.version}` : ''}`;
  }
  return workspace ? `${workspace} · source` : 'Source checkout';
}
function setUpdateState(status, data, checkedAt = Date.now()) {
  updateState = { status, data: data || null, checkedAt };
  const banner = document.getElementById('updateBanner');
  const label = document.getElementById('updateBannerText');
  const location = document.getElementById('updateBannerLocation');
  if (banner) {
    banner.className = `update-banner ${status}`;
    banner.disabled = status === 'checking';
    banner.hidden = false;
    banner.title = updateBannerTitle(status, data || null) + (checkedAt ? `\nLast checked: ${new Date(checkedAt).toLocaleString()}` : '');
    banner.setAttribute('aria-label', banner.title);
  }
  if (label) label.textContent = updateBannerLabel(status, data || null);
  if (location) {
    location.textContent = updateLocationLabel(data || null);
    location.title = '';
  }
  if (data && status !== 'checking') {
    try {
      localStorage.setItem(UPDATE_CACHE_KEY, JSON.stringify({ checkedAt, data }));
    } catch (error) {}
  }
}
function clearCachedUpdateState() {
  try {
    localStorage.removeItem(UPDATE_CACHE_KEY);
  } catch (error) {}
}
function restoreCachedUpdateState(context = {}) {
  const installKind = context.installKind || null;
  const sourceRoot = context.sourceRoot || '';
  const installRevision = context.installRevision || '';
  try {
    const cached = JSON.parse(localStorage.getItem(UPDATE_CACHE_KEY) || 'null');
    if (cached && cached.data) {
      const cachedKind = cached.data.install_kind || null;
      const cachedRoot = cached.data.source_root || cached.data.repo || '';
      const cachedRevision = cached.data.install_revision || '';
      if ((installKind && cachedKind && cachedKind !== installKind)
          || (sourceRoot && cachedRoot !== sourceRoot)
          || (installRevision && cachedRevision && cachedRevision !== installRevision)) {
        clearCachedUpdateState();
        setUpdateState('unknown', null, 0);
        return null;
      }
      const checkedAt = Number(cached.checkedAt || 0);
      const expired = !checkedAt || Date.now() - checkedAt >= UPDATE_AUTO_CHECK_MS;
      setUpdateState(expired ? 'unknown' : classifyUpdateStatus(cached.data), expired ? null : cached.data, checkedAt);
      return cached;
    }
  } catch (error) {}
  if (installKind && installKind !== 'source') {
    setUpdateState('package', { install_kind: installKind }, 0);
    return null;
  }
  setUpdateState('unknown', null, 0);
  return null;
}
async function fetchDashboardJson(url, timeoutMs = 15000, options = {}) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    if (!response.ok) throw new Error(`Request failed (${response.status})`);
    return await response.json();
  } finally {
    window.clearTimeout(timer);
  }
}
async function refreshHeaderUpdate(options = {}) {
  // `quiet`: no toast, because the caller reports the result itself (the
  // Settings button did, and the toast showed twice). `background`: the
  // pill does not flip to "Checking..." either, for the load-time check.
  const fetchRemote = options.fetch !== false;
  if (!options.background) setUpdateState('checking', updateState.data, updateState.checkedAt || Date.now());
  try {
    const data = await fetchDashboardJson(`/api/update-status?fetch=${fetchRemote ? '1' : '0'}`, 45000);
    setUpdateState(classifyUpdateStatus(data), data);
    if (!options.quiet) showToast(data.message || 'Update check complete', data.ok ? 'success' : 'error');
    return data;
  } catch (error) {
    const data = { ok: false, message: 'Could not reach the local AIWatcher server for update status.' };
    setUpdateState('error', data);
    if (!options.quiet) showToast('Could not check for updates.', 'error');
    return data;
  }
}
function renderUpdateStatus(update) {
  const data = update || {};
  const applyButton = document.getElementById('updateApplyButton');
  if (applyButton) applyButton.hidden = !data.can_apply;
  const guidance = Array.isArray(data.guidance) && data.install_kind !== 'source'
    ? `<div class="copy-row">${data.guidance.map(item => `<button class="btn-quiet" data-command="${esc(item.command || '')}" onclick="copyText(this.dataset.command, 'Update command copied')">${esc(item.label || 'Copy')}</button>`).join('')}</div>`
    : '';
  const meta = data.install_kind === 'source'
    ? `<div class="pill-row">
        <span class="pill">${esc(data.current || 'unknown')}</span>
        <span class="pill">${esc(data.remote_ref || 'origin/main')}</span>
        <span class="pill">${esc(data.dirty ? 'local changes present' : 'clean checkout')}</span>
      </div>`
    : data.install_kind
      ? `<div class="pill-row">
          <span class="pill">${esc(data.package_manager || 'package')}</span>
          <span class="pill">v${esc(data.version || 'unknown')}</span>
          ${data.latest_version ? `<span class="pill">latest v${esc(data.latest_version)}</span>` : ''}
          ${data.latest_commit ? `<span class="pill">latest ${esc(data.latest_commit)}</span>` : ''}
        </div>`
    : '';
  const location = data.install_kind === 'source' && (data.repo || data.process_cwd)
    ? `<div class="update-location">
        ${data.repo ? `<span><b>Source checkout</b> <code>${esc(data.repo)}</code></span>` : ''}
        ${data.process_cwd ? `<span><b>Launched from</b> <code>${esc(data.process_cwd)}</code></span>` : ''}
        ${data.checked_out !== undefined ? `<span><b>GitHub branch</b> <code>${esc(updateBranchLabel(data))}</code></span>` : ''}
        ${data.remote_ref ? `<span><b>Update target</b> <code>${esc(data.remote_ref)}</code></span>` : ''}
      </div>`
    : data.install_kind && data.install_kind !== 'source' && (data.source_root || data.process_cwd)
      ? `<div class="update-location">
          ${data.source_root ? `<span><b>Installed package</b> <code>${esc(data.source_root)}</code></span>` : ''}
          ${data.process_cwd ? `<span><b>Started from</b> <code>${esc(data.process_cwd)}</code></span>` : ''}
          <span><b>Update channel</b> <code>${esc(data.update_channel === 'github' ? 'GitHub commits' : 'PyPI releases')}</code></span>
        </div>`
      : '';
  const action = data.can_apply
    ? data.install_kind === 'source'
      ? '<p>Apply will fast-forward this clean checkout, then restart the dashboard and Companion together.</p>'
      : `<p>Apply will run <code>${esc(data.command_text || 'the package upgrade command')}</code>, then restart the dashboard and Companion together.</p>`
    : data.on_branch === false
      ? `<p>Updates apply on <code>${esc(data.branch || 'main')}</code>. Check it out to apply from here; your branch is left alone.</p>`
      : data.update_available
        ? '<p>Resolve local changes or branch divergence before applying from the UI.</p>'
        : '';
  const summary = data.install_kind && data.install_kind !== 'source'
    ? `<strong>${esc(data.message || `Package install${data.version ? ` · v${data.version}` : ''}`)}</strong>`
    : `<strong>${esc(data.message || 'Update status unavailable.')}</strong>`;
  return `<div class="update-status ${data.ok ? '' : 'warning'}">
    ${summary}
    ${data.install_kind && data.install_kind !== 'source' ? `<p>${esc(data.command_text ? `Updater: ${data.command_text}` : 'Use your installer to upgrade AIWatcher.')}</p>` : ''}
    ${location}
    ${meta}
    ${action}
    ${guidance}
  </div>`;
}
async function checkForUpdates(button, options = {}) {
  const target = document.getElementById('updateStatus');
  if (!target) return;
  const original = button ? button.textContent : '';
  if (button) {
    button.disabled = true;
    button.textContent = 'Checking...';
  }
  try {
    const data = await refreshHeaderUpdate({ fetch: options.fetch !== false, quiet: true });
    target.innerHTML = renderUpdateStatus(data);
    if (button) {
      button.textContent = !data.ok
        ? 'Retry check'
        : data.update_available
        ? updateBannerLabel('available', data)
        : 'Up to date';
    }
    showToast(data.message || 'Update check complete', data.ok ? 'success' : 'error');
  } catch (error) {
    target.innerHTML = '<div class="empty">Could not reach the local AIWatcher server for update status.</div>';
    showToast('Could not check for updates.', 'error');
    if (button) button.textContent = original || 'Check for updates';
  } finally {
    if (button) {
      window.setTimeout(() => {
        button.disabled = false;
        if (button.textContent === 'Up to date') button.textContent = 'Check again';
      }, 800);
    }
  }
}
async function applyUpdates(button, options = {}) {
  const target = document.getElementById('updateStatus');
  const original = button ? button.textContent : '';
  if (button) {
    button.disabled = true;
    button.textContent = updateState.data && updateState.data.install_kind !== 'source' ? 'Upgrading...' : 'Applying...';
  }
  setUpdateState('checking', updateState.data, updateState.checkedAt || Date.now());
  try {
    const response = await fetch('/api/update-apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ restart: !!options.restart }),
    });
    const data = await response.json();
    setUpdateState(classifyUpdateStatus(data), data);
    if (target) target.innerHTML = renderUpdateStatus(data);
    showToast(data.message || 'Update finished', response.ok ? 'success' : 'error');
    if (button) {
      button.hidden = !data.can_apply;
      button.textContent = original || 'Apply update';
    }
    if (data.restart_requested) {
      waitForDashboardRestart(data.previous_dashboard_pid);
    }
    return data;
  } catch (error) {
    const data = { ok: false, message: 'Could not reach the local AIWatcher server to apply updates.' };
    setUpdateState('error', data);
    if (target) target.innerHTML = '<div class="empty">Could not reach the local AIWatcher server to apply updates.</div>';
    showToast('Could not apply update.', 'error');
    if (button) button.textContent = original || 'Apply update';
    return data;
  } finally {
    if (button) button.disabled = false;
  }
}
async function waitForDashboardRestart(previousPid) {
  const prior = Number(previousPid || 0);
  for (let attempt = 0; attempt < 60; attempt += 1) {
    await new Promise(resolve => window.setTimeout(resolve, 500));
    try {
      const response = await fetch('/api/health', { cache: 'no-store' });
      if (!response.ok) continue;
      const health = await response.json();
      if (health.service === 'aiwatcher-local' && (!prior || Number(health.pid || 0) !== prior)) {
        window.location.reload();
        return true;
      }
    } catch (error) {
      // The brief connection gap is expected while the replacement binds.
    }
  }
  showToast('AIWatcher is still restarting. Refresh this page in a moment.', 'error');
  return false;
}
function openUpdatePanel(data) {
  const target = document.getElementById('updateStatus');
  if (target) target.innerHTML = renderUpdateStatus(data);
  showView('setup');
  showSettingsPanel('general');
  const panel = document.getElementById('updatePanel');
  if (panel) window.setTimeout(() => panel.scrollIntoView({ block: 'center' }), 50);
}
async function handleUpdateBannerClick(button) {
  // The header pill never applies. Pulling code and restarting the server is
  // a decision, and a header chip is a place for misclicks, so the pill opens
  // the Updates card and the Apply button there takes the second step.
  if (updateState.status === 'available' && updateState.data && updateState.data.can_apply) {
    openUpdatePanel(updateState.data);
    return;
  }
  // Navigation should never wait on GitHub. A fetch can take up to the Git
  // subprocess timeout, which made feature-branch clicks look broken even
  // though the button had entered its checking state. Show the cached status
  // first, then replace it with the refreshed result.
  if (updateState.data) openUpdatePanel(updateState.data);
  const data = await refreshHeaderUpdate({ fetch: true, quiet: true });
  const status = classifyUpdateStatus(data);
  if (status === 'current') {
    openUpdatePanel(data);
    return;
  }
  if (!data.ok) showToast(data.message || 'Could not check for updates.', 'error');
  openUpdatePanel(data);
}
function scheduleHeaderUpdateCheck() {
  const cached = restoreCachedUpdateState({
    installKind: currentData && currentData.update_install_kind,
    sourceRoot: currentData && currentData.update_source_root,
    installRevision: currentData && currentData.update_install_revision,
  });
  // Off by default. A fetch on page load is a GitHub call the user did not
  // make. The switch is in Settings > General and lives server-side, so a
  // fresh browser profile cannot re-enable it by having no cache.
  if (!(currentData && currentData.update_auto_check)) return;
  const last = cached ? Number(cached.checkedAt || 0) : 0;
  if (Date.now() - last < UPDATE_AUTO_CHECK_MS) return;
  window.setTimeout(() => refreshHeaderUpdate({ fetch: true, quiet: true, background: true }), 1200);
}
function renderUpdateAutoCheck(enabled) {
  const box = document.getElementById('updateAutoCheck');
  if (box) box.checked = !!enabled;
}
function renderUpdateBannerForInstall(kind) {
  // Known from the summary, before any GitHub check. Package installs still
  // keep the pill visible; their check compares against PyPI or the recorded
  // direct GitHub install commit instead of a local checkout.
  const banner = document.getElementById('updateBanner');
  if (banner) banner.hidden = false;
  const autoCheckRow = document.getElementById('updateAutoCheckRow');
  if (autoCheckRow) autoCheckRow.hidden = false;
  const checkButton = document.getElementById('updateCheckButton');
  if (checkButton && !checkButton.disabled) checkButton.textContent = 'Check for updates';
}
async function setUpdateAutoCheck(enabled) {
  const box = document.getElementById('updateAutoCheck');
  try {
    const result = await postJson('/api/update-auto-check', { enabled: !!enabled });
    if (currentData) currentData.update_auto_check = !!result.enabled;
    renderUpdateAutoCheck(result.enabled);
    showToast(result.enabled ? 'Automatic update checks on.' : 'Automatic update checks off.', 'success');
    if (result.enabled) scheduleHeaderUpdateCheck();
  } catch (error) {
    renderUpdateAutoCheck(!enabled);
    showToast('Could not save the update-check setting.', 'error');
  }
}
function renderHandoffForm(capsule) {
  const selected = capsule.handoff_type || 'coding';
  const sourceRefs = (capsule.source_refs || []).join('\n');
  const constraints = (capsule.constraints || []).join('\n');
  const acceptance = (capsule.acceptance_criteria || []).join('\n');
  return `<div class="handoff-form">
    <div class="handoff-form-head">
      <div>
        <h3>Shape the next session</h3>
        <p>Capture the request and next result, then regenerate the brief before copying. Missing intent requires a question before editing.</p>
      </div>
      <span class="pill">private</span>
    </div>
    <div class="handoff-form-grid">
      <label><span class="label">Work type</span><select id="handoffType">${HANDOFF_TYPES.map(item => `<option value="${esc(item.id)}" ${item.id === selected ? 'selected' : ''}>${esc(item.label)}</option>`).join('')}</select></label>
      <label><span class="label">Objective</span><input id="handoffObjective" value="${esc(capsule.objective || '')}" placeholder="What user request are we continuing?"></label>
      <label><span class="label">Next outcome</span><input id="handoffNextOutcome" value="${esc(capsule.next_outcome || '')}" placeholder="What concrete result should the next chat deliver?"></label>
      <label><span class="label">Source of truth</span><textarea id="handoffSources" placeholder="One file, PR, issue, or local state per line">${esc(sourceRefs)}</textarea></label>
      <label><span class="label">Constraints</span><textarea id="handoffConstraints" placeholder="Scope, privacy, files not to touch, decisions already made">${esc(constraints)}</textarea></label>
      <label><span class="label">Acceptance checks</span><textarea id="handoffAcceptance" placeholder="How should the next chat know it is done?">${esc(acceptance)}</textarea></label>
    </div>
    <div class="copy-row"><button class="btn-quiet" onclick="regenerateHandoff('${esc(capsule.session_id)}','${esc(capsule.target || 'generic')}', ${capsule.include_prompt_excerpt ? 'true' : 'false'})">Regenerate brief</button></div>
  </div>`;
}
// Everything rendered into the brief preview has to be a string first.
// Decision records are objects ({summary, reasoning, alternatives_rejected}),
// and the old `item.text || item` fell through to the object itself, so the
// preview showed "• [object Object]" where the reasoning should be. The copied
// brief was never affected -- handoff.py reads .summary correctly -- but the
// preview is what the user judges the artefact by.
// Counts are printed with separators everywhere: "12206" and "4045" were
// rendered raw next to compacted values like "55.5k" in the same column.
// The prompt risk score is an unbounded sum of penalty points, not a rating out
// of N -- cli.py's _risk_for_score bands it at >=3 medium and >=6 high, and
// nothing caps the total. So the scale is made visible by naming those bands
// rather than by inventing a denominator: writing it "2 of 5" would be a
// confident-looking figure with a made-up maximum.
const RISK_MEDIUM_AT = 3;
const RISK_HIGH_AT = 6;
const RISK_SCALE_NOTE = `medium at ${RISK_MEDIUM_AT}, high at ${RISK_HIGH_AT}`;

function riskScore(score) {
  if (score === null || score === undefined) return '—';
  return `${score} ${Math.abs(Number(score)) === 1 ? 'pt' : 'pts'}`;
}

function formatCount(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString('en-US') : String(value ?? '');
}

function briefText(item) {
  if (item == null) return '';
  if (typeof item === 'string') return item;
  if (typeof item === 'object') {
    const text = item.summary || item.text || item.label || '';
    if (!text) {
      // Drop it rather than render a placeholder. A missing bullet is
      // recoverable; a bullet reading "[object Object]" is not.
      console.error('AIWatcher: no renderable text on a brief item', item);
    }
    return text;
  }
  return String(item);
}

function listPreview(items, fallback) {
  const values = (items || []).map(briefText).filter(Boolean).filter(value => {
    // Backstop for anything stringified before it reached us, so this class of
    // bug cannot ship silently again.
    if (/\[object \w+\]/.test(value)) {
      console.error('AIWatcher: an object was stringified into the brief', value);
      return false;
    }
    return true;
  });
  if (!values.length) return esc(fallback);
  return values.slice(0, 4).map(item => `• ${esc(item)}`).join('<br>');
}
function renderFreshStartPreview(capsule) {
  const objective = capsule.objective || 'Objective not captured. Confirm the intended request before editing.';
  const decisions = capsule.decisions || [];
  const result = capsule.ai_assist_result || {};
  const structured = result.structured || {};
  const assisted = result.status === 'used';
  const nextAsk = structured.next_ask || '';
  return `<div class="fresh-preview">
    <div class="fresh-preview-head">
      <div><h3>${assisted ? 'AI handoff ready' : 'Ready to copy'}</h3><p>${assisted ? 'AI Assist composed the fresh-session brief from local evidence. Review it, then copy it into the new chat.' : 'This is the structured context the next AI session receives. Refine it above first if anything is missing.'}</p></div>
      <span class="confidence-chip observed">${assisted ? 'AI assisted' : 'Metadata only'}</span>
    </div>
    ${assisted && nextAsk ? `<div class="fresh-preview-next"><strong>Next ask</strong><p>${esc(nextAsk)}</p></div>` : ''}
    <div class="fresh-preview-grid">
      <div class="fresh-preview-row"><strong>Objective</strong><p>${esc(objective)}</p></div>
      <div class="fresh-preview-row"><strong>Next outcome</strong><p>${esc(capsule.next_outcome || 'Not captured. Confirm the next deliverable before editing.')}</p></div>
      <div class="fresh-preview-row"><strong>Source of truth</strong><p>${listPreview(capsule.source_refs, 'Repository state, local session metadata, changed files, and the source log.')}</p></div>
      <div class="fresh-preview-row"><strong>Decisions</strong><p>${listPreview(decisions, 'No explicit decisions captured; confirm decisions with the user rather than treating repository history as intent.')}</p></div>
      <div class="fresh-preview-row"><strong>Constraints</strong><p>${listPreview(capsule.constraints, 'Do not assume access to hidden chat history. Do not invent unobserved outcomes or savings.')}</p></div>
      <div class="fresh-preview-row"><strong>Done when</strong><p>${listPreview(capsule.acceptance_criteria, 'Identify the smallest next checkpoint and verify it with local evidence.')}</p></div>
    </div>
  </div>`;
}
function freshStartReceiptWidget({ reason = '', expected = '', copy = '', controls = '' } = {}) {
  return `<div class="receipt-widget">
    <div class="receipt-widget-head">
      <div><h3>Fresh Start ready</h3><p>Fresh Start receipt saved. AIWatcher will look for the follow-up before claiming improvement.</p></div>
      <span class="confidence-chip observed">Observed</span>
    </div>
    <div class="receipt-steps">
      <div class="receipt-step"><span>1</span><div><strong>Copied brief</strong><p>${esc(reason || 'Fresh Start brief copied from local session evidence.')}</p></div></div>
      <div class="receipt-step"><span>2</span><div><strong>Next user action</strong><p>${esc(copy || 'Open a fresh AI chat in the same workspace and paste the copied brief.')}</p></div></div>
      <div class="receipt-step"><span>3</span><div><strong>Proof pending</strong><p>AIWatcher may identify a possible same-project follow-up, but completion requires explicit linkage.</p></div></div>
    </div>
    <div class="pill-row"><span class="pill">${esc(expected || 'source context recorded')}</span><span class="pill">No saved-token claim yet</span><span class="pill">Fresh Start receipt saved</span></div>
    ${controls ? `<div class="actions" style="margin-top:14px">${controls}</div>` : ''}
  </div>`;
}
function renderFreshStartAiAssist(capsule) {
  if (!capsule) return '';
  const status = capsule.ai_assist || {};
  const config = status.config || {};
  const result = capsule.ai_assist_result || null;
  if (result && (result.status === 'used' || result.status === 'cached')) {
    const structured = result.structured || {};
    const nextAsk = structured.next_ask || 'Copy the AI-assisted brief into a fresh chat and keep the first checkpoint small.';
    return `<div class="ai-assist-run-card ready">
      <div>
        <strong>${result.status === 'cached' ? 'Cached AI handoff ready' : 'AI handoff ready'}</strong>
        <p>${esc(result.provider || 'provider')} / ${esc(result.model || 'model')} ${result.status === 'cached' ? 'reused a cached handoff for the same local evidence' : 'composed a paste-ready brief from local evidence'}. Next: ${esc(nextAsk)}</p>
      </div>
      <span class="confidence-chip observed">receipt saved</span>
    </div>`;
  }
  if (result && result.status) {
    return `<div class="ai-assist-run-card needs-setup">
      <div>
        <strong>AI Assist not used</strong>
        <p>${esc(result.reason || 'AI Assist was not ready for this run.')}</p>
      </div>
      <button class="btn-quiet" onclick="showView('setup'); showSettingsPanel('ai'); closeDrawer()">Settings</button>
    </div>`;
  }
  if ((status.mode || 'off') === 'off') {
    return `<div class="ai-assist-run-card">
      <div>
        <strong>Local brief only</strong>
        <p>AI Assist is off, so this handoff uses deterministic local metadata and costs nothing extra.</p>
      </div>
      <button class="btn-quiet" onclick="showView('setup'); showSettingsPanel('ai'); closeDrawer()">Configure AI Assist</button>
    </div>`;
  }
  if (!status.ready) {
    return `<div class="ai-assist-run-card needs-setup">
      <div>
        <strong>AI Assist needs setup</strong>
        <p>${esc(status.setup_hint || 'Finish AI Assist settings before using it on Fresh Start.')}</p>
      </div>
      <button class="btn-quiet" onclick="showView('setup'); showSettingsPanel('ai'); closeDrawer()">Settings</button>
    </div>`;
  }
  return '';
}
function renderHandoff(capsule) {
  const evidence = capsule.evidence || {};
  const changedFiles = evidence.changed_files || [];
  const runtime = capsule.runtime_attachment || {};
  const target = capsule.target || 'generic';
  const formOptions = JSON.stringify({type: capsule.handoff_type || 'coding', objective: capsule.objective || '',
    next_outcome: capsule.next_outcome || '', sources: capsule.source_refs || [],
    constraints: capsule.constraints || [], acceptance: capsule.acceptance_criteria || []});
  const includePrompt = !!capsule.include_prompt_excerpt;
  const canOpenRuntime = !!runtime.available;
  const aiAssist = capsule.ai_assist || {};
  const aiResult = capsule.ai_assist_result || {};
  const assisted = aiResult.status === 'used' || aiResult.status === 'cached';
  const aiReady = aiAssist.ready && (aiAssist.mode || 'off') !== 'off' && !assisted;
  const sourceAccess = ((aiAssist.config || {}).source_access || aiResult.source_access || 'metadata_only');
  const contextQuality = capsule.context_quality || {};
  const awaitingEvidence = !!capsule.basic && capsule.enrichment_status === 'loading';
  setDrawerSubtitle(assisted ? `AI-assisted handoff · ${sourceAccess}` : aiReady ? `AI Assist available · ${sourceAccess}` : 'Local metadata only');
  const enrichment = awaitingEvidence
    ? '<div class="loading">Preview ready. Loading checkout, commit, and verification evidence before copy...</div>'
    : capsule.basic
      ? '<div class="verdict-card warning"><strong>Detailed evidence unavailable</strong><p>This metadata-only fallback is labeled provisional. Verify the repository state before using it.</p></div>'
    : '';
  const primaryLabel = canOpenRuntime ? 'Copy brief + open workspace' : 'Copy brief';
  const primaryHelp = canOpenRuntime
    ? 'AIWatcher will copy the brief, open the safest available workspace or app target, and save a local Fresh Start receipt.'
    : 'AIWatcher will copy the brief and save a local Fresh Start receipt. Open the correct AI chat or workspace yourself before pasting.';
  // Say how the run actually starts: the auto-compose setting runs it with no
  // prompt, so promising confirmation there contradicts the receipt below.
  const aiConfig = aiAssist.config || {};
  const aiRunNote = aiConfig.auto_compose_fresh_start
    ? 'It runs automatically once detailed evidence is ready, because auto-compose is on.'
    : aiConfig.require_confirmation === false
      ? 'It runs when you click.'
      : 'It runs only after your confirmation.';
  const actionHelp = awaitingEvidence
    ? 'Checkout, commit, and verification evidence is still loading; copy actions are paused.'
    : aiReady
    ? `AI Assist is ready. Compose the handoff first to get a compact brief with work done, context to preserve, next ask, and acceptance checks. ${aiRunNote}`
    : primaryHelp;
  const primaryAction = awaitingEvidence
    ? '<button class="btn-primary" disabled>Loading evidence...</button>'
    : aiReady
    ? `<button class="btn-primary" onclick="improveFreshStartWithAiAssist('${esc(capsule.session_id)}','${esc(target)}', ${includePrompt ? 'true' : 'false'})">Compose AI handoff</button>`
    : `<button class="btn-primary" data-runtime="${canOpenRuntime ? '1' : '0'}" onclick="copyFreshStartFromDrawer('${esc(capsule.session_id)}', this.dataset.runtime === '1')">${esc(primaryLabel)}</button>`;
  // With a runtime attached the primary also focuses or launches it. That is
  // the wrong move when the user is leaving that tool for another one, so the
  // "Copy brief" button under the textarea below only ever copies.
  const secondaryCopy = aiReady && !awaitingEvidence
    ? `<button class="btn-quiet" onclick="copyFreshStartFromDrawer('${esc(capsule.session_id)}', false)">Copy local fallback</button>`
    : '';
  return `<section class="detail-section">
    <h2>Fresh Start</h2>
    <p>Review the handoff, then copy it into a fresh ${esc(capsule.target_label || 'AI tool')} session after the identity matches the work you intend to continue.</p>
    ${renderIdentityStrip(capsule, runtime, capsule.source_path)}
    <div id="handoffStatus" class="verdict-card useful" style="margin-top:14px">
      <h3>${aiReady ? 'Best next action: compose AI handoff' : assisted ? 'Best next action: copy AI handoff' : 'Best next action: start fresh in the same workspace'}</h3>
      <p>${esc(actionHelp)} AIWatcher may surface a later same-project session as a candidate, but will keep proof pending until linkage is explicit.</p>
      <div class="copy-row" style="margin-top:12px">
        ${primaryAction}
        ${secondaryCopy}
        <button class="btn-quiet" onclick="selectSession('${esc(capsule.session_id)}')">Inspect source session</button>
      </div>
    </div>
    ${renderFreshStartAiAssist(capsule)}
    <div class="brief-focus">
      <div class="brief-focus-head">
        <div>
          <h3>${assisted ? 'AI-assisted prompt to paste' : 'Prompt to paste'}</h3>
          <p>${awaitingEvidence ? 'This provisional preview is not copyable until detailed evidence finishes loading.' : assisted ? (aiResult.status === 'cached' ? 'This handoff was reused from the AI Assist cache for the same evidence. Review once, copy, then paste into the fresh session.' : 'This is the composed handoff. Review once, copy, then paste into the fresh session.') : 'This local brief is ready now. Compose with AI Assist first if you want a tighter handoff.'}</p>
        </div>
        <div class="pill-row">
          <span class="confidence-chip ${contextQuality.level === 'strong' ? 'observed' : 'inferred'}">${esc(contextQuality.label || 'Objective needs verification')}</span>
          <span class="confidence-chip observed">${assisted ? 'AI assisted' : 'local rules'}</span>
        </div>
      </div>
      <textarea id="handoffBrief" data-options="${esc(formOptions)}" class="brief-box" ${awaitingEvidence ? 'disabled' : ''}>${esc(capsule.next_brief || '')}</textarea>
      <div class="copy-row"><button class="btn-primary" ${awaitingEvidence ? 'disabled' : `onclick="copyFreshStartFromDrawer('${esc(capsule.session_id)}', false)"`}>${awaitingEvidence ? 'Loading evidence...' : 'Copy brief'}</button></div>
    </div>
    <!-- The brief is the focal object. Optional shaping fields stay below it
         so a first-time reader sees the paste-ready handoff before the knobs. -->
    <details class="handoff-refine">
      <summary>Refine this brief (optional)</summary>
      ${renderHandoffForm(capsule)}
    </details>
    ${renderFreshStartPreview(capsule)}
    <div class="copy-row">
      <span class="label" style="align-self:center">Format for</span>
      ${Object.entries(HANDOFF_TARGET_LABELS).map(([item, label]) => `<button class="btn-quiet" aria-pressed="${item === target ? 'true' : 'false'}" onclick="regenerateHandoff('${esc(capsule.session_id)}','${item}', ${includePrompt})">${esc(label)}</button>`).join('')}
    </div>
    <p class="tool-link-note">${esc(runtime.reason || 'Use the Fresh Start brief when the exact running chat cannot be reopened.')}</p>
    ${enrichment}
    <label class="prompt-opt-in">
      <input type="checkbox" ${includePrompt ? 'checked' : ''} onchange="regenerateHandoff('${esc(capsule.session_id)}','${target}', this.checked)">
      <span class="prompt-opt-in-label">Include prompt excerpt <span class="pill">Privacy opt-in</span></span>
      <span class="hint">Off by default: everything else in this brief is metadata (counts, hashes, file paths). This adds your actual prompt text from the costliest turn, so review it before pasting into another tool.</span>
    </label>
  </section>
  ${runtimeReturnPanel(runtime, capsule.source_path)}
  <section class="detail-section"><h3>Why start fresh now</h3>
    <ul class="insight-list">${(capsule.warnings || []).map(item => `<li>${esc(item)}</li>`).join('')}</ul>
  </section>
  ${changedFiles.length ? `<section class="detail-section"><details class="aiw-details"><summary>${esc(changedFiles.length)} changed file${changedFiles.length === 1 ? '' : 's'} to inspect</summary><div class="details-body"><div class="pill-row">${changedFiles.slice(0, 12).map(file => `<span class="pill">${esc(file)}</span>`).join('')}</div></div></details></section>` : ''}`;
}
async function copyFreshStartFromDrawer(sessionId, openRuntime = false) {
  const token = drawerRequestToken;
  const briefElement = document.getElementById('handoffBrief');
  if (briefElement?.dataset?.options && briefElement.dataset.options !== JSON.stringify(handoffOptionsFromForm())) {
    showToast('The request or next outcome changed. Regenerate the brief before copying.', 'warning');
    return;
  }
  const brief = briefElement ? briefElement.value : '';
  const copied = await copyText(brief, 'Fresh Start brief copied');
  if (!copied) return;
  await fetch('/api/handoff-decision', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      session_id: sessionId,
      decision: 'copy_handoff',
      reason: 'Fresh Start brief copied from the session drawer.',
      action_channel: 'dashboard_session',
    })
  }).catch(() => {});
  let message = 'Fresh Start receipt saved. Open a fresh chat in the same workspace and paste the brief.';
  if (openRuntime) {
    try {
      const returnRes = await requestRuntimeReturn(sessionId);
      const returned = await returnRes.json();
      if (returned && returned.ok) message = `${returned.message || 'Workspace opened.'} Paste the copied brief into a fresh chat.`;
    } catch (error) {}
  }
  const status = document.getElementById('handoffStatus');
  if (status && isCurrentDrawer(token)) {
    const controls = '<button class="btn-primary" onclick="showView(\'receipts\'); closeDrawer()">View receipt</button><button class="btn-quiet" onclick="closeDrawer()">Done</button>';
    status.outerHTML = `<div id="handoffStatus">${freshStartReceiptWidget({
      reason: 'Fresh Start brief copied from the session drawer.',
      expected: 'proof pending',
      copy: message,
      controls,
    })}</div>`;
  }
}
async function regenerateHandoff(sessionId, target = 'generic', includePrompt = false) {
  await openHandoff(sessionId, target, includePrompt, handoffOptionsFromForm('coding'));
}
const autoFreshStartCompositionsInFlight = new Set();
function freshStartAutoComposeKey(capsule) {
  const config = capsule.ai_assist && capsule.ai_assist.config ? capsule.ai_assist.config : {};
  return JSON.stringify([
    capsule.fresh_start_evidence_id || [
      capsule.session_id || '',
      capsule.updated_at || '',
      capsule.target || 'generic',
      !!capsule.include_prompt_excerpt,
      capsule.handoff_type || 'coding',
      capsule.objective || '',
      capsule.next_outcome || '',
      capsule.source_refs || [],
      capsule.constraints || [],
      capsule.acceptance_criteria || [],
    ],
    config.mode || 'off',
    config.provider || 'none',
    config.model || '',
    config.base_url || '',
  ]);
}
function maybeAutoComposeFreshStart(capsule) {
  const status = capsule && capsule.ai_assist ? capsule.ai_assist : {};
  const config = status.config || {};
  const result = capsule && capsule.ai_assist_result ? capsule.ai_assist_result : {};
  if (!capsule || capsule.basic || result.status === 'used' || result.status === 'cached') return;
  if (!status.ready || !config.auto_compose_fresh_start) return;
  if (!Array.isArray(config.enabled_workflows) || !config.enabled_workflows.includes('fresh_start')) return;
  const key = freshStartAutoComposeKey(capsule);
  if (autoFreshStartCompositionsInFlight.has(key)) return;
  autoFreshStartCompositionsInFlight.add(key);
  const release = () => autoFreshStartCompositionsInFlight.delete(key);
  improveFreshStartWithAiAssist(
    capsule.session_id,
    capsule.target || 'generic',
    !!capsule.include_prompt_excerpt,
    true,
  ).then(release, release);
}
async function improveFreshStartWithAiAssist(sessionId, target = 'generic', includePrompt = false, automatic = false) {
  const status = (typeof currentData !== 'undefined' && currentData && currentData.ai_assist) ? currentData.ai_assist : null;
  const config = status && status.config ? status.config : {};
  const label = (status && status.active_label) || 'AI Assist';
  let confirmed = false;
  if (!automatic && config.require_confirmation !== false) {
    confirmed = window.confirm(`${label} will make one small model call using your configured provider to compose this Fresh Start handoff. Continue?`);
    if (!confirmed) return;
  }
  // A new composition also supersedes pending local enrichment of this drawer.
  const token = ++drawerRequestToken;
  const options = handoffOptionsFromForm();
  const payload = handoffPayload(sessionId, target, includePrompt, options);
  payload.confirmed = confirmed;
  if (automatic) payload.automatic = true;
  const statusNode = document.getElementById('handoffStatus');
  if (statusNode) {
    statusNode.insertAdjacentHTML('afterend', `<div id="aiAssistWorking" class="ai-loading-panel">
      <div class="ai-loading-mark">AI</div>
      <div>
        <strong>${automatic ? 'Preparing your AI handoff' : 'Composing handoff'}</strong>
        <p>Detailed timeline, Git, decisions, and session evidence are ready. AI Assist is composing a compact continuation brief; the local prompt below remains available.</p>
        <div class="ai-loading-bar" aria-hidden="true"><span></span></div>
      </div>
    </div>`);
  }
  try {
    const capsule = await postJson('/api/handoff-ai-assist', payload, { timeoutMs: 30000 });
    if (!isCurrentDrawer(token)) return;
    const working = document.getElementById('aiAssistWorking');
    if (working) working.remove();
    if (capsule.error) {
      showToast(capsule.error, 'error');
      return;
    }
    setDrawerContent(renderHandoff(capsule));
    const result = capsule.ai_assist_result || {};
    if (result.status === 'used') showToast('AI handoff ready');
    else if (result.status === 'cached') showToast('Cached AI handoff ready');
    else showToast(result.reason || 'AI Assist was not used', 'error');
  } catch (error) {
    if (!isCurrentDrawer(token)) return;
    const working = document.getElementById('aiAssistWorking');
    if (working) working.remove();
    const timedOut = error && error.name === 'AbortError';
    showToast(timedOut
      ? 'AI Assist is taking too long. The local brief is still ready. The model call may still finish; if it does, Compose AI handoff reuses that result at no extra cost.'
      : 'AI Assist could not improve this brief. The local brief is still ready.', 'error');
  }
}
async function openHandoff(sessionId, target = 'generic', includePrompt = false, options = null) {
  const token = openDrawer('Fresh Start');
  const isCurrent = () => isCurrentDrawer(token);
  setDrawerContent('<div class="loading">Finding the source session before building the Fresh Start brief...</div>');
  const handoffOptions = options || handoffOptionsFromForm();
  const payload = handoffPayload(sessionId, target, includePrompt, handoffOptions);
  // Fast responses may arrive in any order; never replace a richer brief with
  // an older summary, or block the basic brief on the summary request.
  let stage = 0;
  fetch(`/api/session-summary?id=${encodeURIComponent(sessionId)}`)
    .then(res => res.json())
    .then(summary => {
      if (isCurrent() && stage === 0 && summary && !summary.error) {
        stage = 1;
        setDrawerContent(renderSessionSummary(summary, 'Building Fresh Start brief...'));
      }
    })
    .catch(() => null);
  const basicPromise = postJson('/api/handoff-basic', payload)
    .then(basic => {
      if (isCurrent() && stage < 2 && basic && !basic.error && !includePrompt) {
        stage = 2;
        setDrawerContent(renderHandoff(basic));
      }
      return basic;
    })
    .catch(() => null);
  const capsule = await postJson('/api/handoff', payload)
    .catch(() => ({ error: 'Could not load detailed Fresh Start evidence.' }));
  if (!isCurrent()) return null;
  if (capsule.error) {
    const basic = await basicPromise;
    if (!isCurrent()) return null;
    stage = 3;
    if (basic && !basic.error && !includePrompt) {
      basic.enrichment_status = 'unavailable';
      setDrawerContent(renderHandoff(basic));
      showToast('Detailed evidence is unavailable. A labeled metadata-only fallback is ready.', 'error');
      return basic;
    }
    setDrawerContent(`<div class="empty">${esc(capsule.error)}</div>`);
    return capsule;
  }
  stage = 3;
  setDrawerContent(renderHandoff(capsule));
  if (typeof maybeAutoComposeFreshStart === 'function') maybeAutoComposeFreshStart(capsule);
  return capsule;
}
async function recordHandoffDecision(bubble, decision) {
  if (!bubble || !bubble.session_id) return false;
  try {
    const response = await fetch('/api/handoff-decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: bubble.session_id,
        decision,
        reason: bubble.reason || bubble.body || '',
        expected_saved_context_tokens: bubble.expected_saved_context_tokens || null,
        source_project_path: bubble.project_full || '',
        action_channel: 'dashboard',
      })
    });
    return response.ok;
  } catch (error) {
    // Callers decide whether a failed receipt save should block their flow.
    return false;
  }
}
async function startFreshFromBubble(sessionId) {
  let capsule = null;
  try {
    capsule = await openHandoff(sessionId, 'generic', false);
  } catch (error) {
    showToast('Could not open the Fresh Start brief.', 'error');
    return;
  }
  if (!capsule) return;
  if (capsule.error) {
    showToast((capsule && capsule.error) || 'Could not open the Fresh Start brief.', 'error');
    return;
  }
  showToast('Fresh Start brief opened. Review it, compose with AI Assist if useful, then copy.');
}
async function continueFromSession(sessionId) {
  await recordHandoffDecision({
    session_id: sessionId,
    reason: 'User chose to keep working in the current session from the session drawer.',
    body: 'User chose to keep working in the current session from the session drawer.',
    expected_saved_context_tokens: null,
  }, 'continue_here');
  showToast('Fresh Start decision saved: continue here');
  closeDrawer();
  await load(false, true);
}
function dateLabel(value) {
  if (!value) return 'unknown';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}
// survival.py will not judge a change younger than this: 95% of lines from the
// last three days are still standing simply because nothing has had time to
// touch them, so a fresh commit would score as a pass it has not earned.
const SURVIVAL_MIN_AGE_DAYS = 7;

function tooYoungToJudge(row) {
  const at = Date.parse(row.committed_at || '');
  if (Number.isNaN(at)) return false;
  return (Date.now() - at) < SURVIVAL_MIN_AGE_DAYS * 86400000;
}

// Same Windows-path bug as projectName had: this matched forward slashes only,
// so a backslash path came back whole and the Changes ledger showed a full
// C:\ path beside shortened ones.
function repoLabel(row) {
  return projectName({ project_full: row.repo || row.project || '' });
}


/* A number column is read down, not across, so its unit and its precision have
   to be decided for the column rather than per cell. The Tokens column showed
   "331.2M" above "158.3k"; the $/line column showed "$1.14" above "$0.0030".
   Both are individually correct and neither can be compared with the row above
   it without re-reading the suffix. */

function tokenColumnFormatter(values) {
  const nums = values.map(Number).filter(Number.isFinite);
  const peak = nums.length ? Math.max(...nums) : 0;
  // One unit for the whole column, chosen by its largest value. A 158k row
  // reading 0.2M beside a 331.2M one is the comparison working, not precision
  // being lost -- next to a third of a billion, 158k *is* rounding error.
  const unit = peak >= 1e9 ? ['B', 1e9] : peak >= 1e6 ? ['M', 1e6] : peak >= 1e3 ? ['k', 1e3] : ['', 1];
  return value => {
    const n = Number(value);
    if (!Number.isFinite(n)) return String(value ?? '');
    if (!unit[0]) return String(Math.round(n));
    return (n / unit[1]).toFixed(1) + unit[0];
  };
}

function currencyColumnFormatter(values) {
  const nums = values.map(Number).filter(v => Number.isFinite(v) && v > 0);
  const floor = nums.length ? Math.min(...nums) : 0;
  // Two decimals everywhere, and anything that would round to zero says so
  // instead. "$0.00" claims the work was free; "<$0.01" is the same fact
  // without the lie, and keeps every cell in the column to one decimal count.
  return moneyLabel;
}
// Two decimals, and a real cost that would round to zero says so instead:
// "$0.00" claims the work was free, "<$0.01" is the same fact without the lie.
function moneyLabel(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return '—';
  if (n > 0 && n < 0.005) return '<$0.01';
  return '$' + n.toFixed(2);
}

function renderChangeRows(rows) {
  if (!rows.length) {
    return `<tr><td colspan="7" class="empty">No commits in this window, or git history could not be read.</td></tr>`;
  }
  const ordered = sortedRows(rows, changeSort);
  const perLine = currencyColumnFormatter(ordered.map(r => r.usd_per_line));
  const perSurviving = currencyColumnFormatter(ordered.map(r => r.usd_per_surviving_line));
  return ordered.map(row => `<tr>
    <td><code>${esc(row.short_sha)}</code> ${esc(row.subject)}
      <div class="session-meta">${esc(dateLabel(row.committed_at))}${row.tools.length ? ' &middot; ' + esc(row.tools.join(', ')) : ''}${row.event_count ? ' &middot; ' + esc(row.event_count) + ' model calls' : ''}${row.was_rewritten ? ' &middot; <span class="muted" title="Rebased or amended on ' + esc(dateLabel(row.rewritten_at)) + '. Cost is attributed by when the work was authored, not when it was rewritten.">rewritten</span>' : ''}</div></td>
    <td title="${esc(row.repo || row.project)}">${esc(repoLabel(row))}</td>
    <td class="num">${row.unattributed ? '<span class="muted">no spend observed</span>' : esc(row.cost_label)}</td>
    <td class="num">+${esc(row.lines_added)} / -${esc(row.lines_removed)}
      <div class="session-meta">${esc(row.files_changed)} file(s)</div></td>
    <td class="num">${row.unattributed ? '—' : esc(perLine(row.usd_per_line))}</td>
    <td class="num">${row.survival_pct === null || row.survival_pct === undefined
      ? `<span class="muted">${tooYoungToJudge(row) ? 'too new' : '—'}</span>`
      : esc(row.survival_label)}</td>
    <td class="num">${row.survival_pct === null || row.survival_pct === undefined
      ? '<span class="muted">—</span>'
      : esc(perSurviving(row.usd_per_surviving_line))}</td>
  </tr>`).join('');
}
function renderChangeTotals(rows, meta, unbanked) {
  if (!rows.length) return '';
  const foreign = (meta && meta.foreign_changes) || 0;
  const attributed = rows.filter(row => !row.unattributed);
  const cost = attributed.reduce((sum, row) => sum + row.cost_usd, 0);
  const lines = attributed.reduce((sum, row) => sum + row.lines_changed, 0);
  const measured = rows.filter(row => row.survival_pct !== null && row.survival_pct !== undefined).length;
  const tooYoung = rows.filter(row => (row.survival_pct === null || row.survival_pct === undefined) && tooYoungToJudge(row)).length;
  const survivalDetail = measured
    ? `${measured} of ${rows.length}`
    : tooYoung
      ? `none yet`
      : `0 of ${rows.length}`;
  const survivalNote = !measured && tooYoung
    ? `<span class="mini-note">every commit here is under ${SURVIVAL_MIN_AGE_DAYS} days old</span>`
    : '';
  const unbankedUsd = unbanked && unbanked.available ? Number(unbanked.unbanked_usd || 0) : 0;
  return `<div class="mini-grid" style="margin-bottom:12px">
    <div class="mini"><span class="label">Commits</span><strong>${esc(rows.length)}</strong>${foreign
      ? `<span class="mini-note">${esc(foreign)} more by other authors, excluded</span>` : ''}</div>
    <div class="mini"><span class="label">Attributed spend</span><strong>${esc(fmtMoney(cost))}</strong>${unbankedUsd > 0
      ? `<span class="mini-note">${esc(unbanked.unbanked_label)} has no commit to attach to</span>` : ''}</div>
    <div class="mini"><span class="label">Lines changed</span><strong>${esc(lines.toLocaleString())}</strong></div>
    <div class="mini"><span class="label">Kept lines measured</span><strong>${esc(survivalDetail)}</strong>${survivalNote}</div>
  </div>`;
}
function fmtMoney(value) {
  return '$' + (Math.round(value * 100) / 100).toFixed(2);
}
function optimizeIsRefreshing(optimize, cache = {}) {
  const state = optimize?.review_state;
  const outdated = (optimize?.candidates || []).some(item => item.review_contract_version !== 4);
  return state === 'refreshing' || cache.refreshing
    || ['building', 'refreshing', 'stale'].includes(cache.status) || outdated;
}
// Keep a rebuilt panel readable instead of emptying it.
//
// Evidence rebuilds take tens of seconds, and replacing the card with a status
// line for that long is the whole of "it wipes the screen to update": you lose
// your place mid-sentence and wait for the same text to come back. The numbers
// on screen are the ones the last completed check produced, so they are worth
// more than a blank panel -- but they are not current, so the controls that act
// on them are disabled until they are.
function markPanelUpdating(node, updating, message) {
  if (!node) return;
  const existing = node.querySelector(':scope > .panel-updating');
  if (!updating) {
    if (existing) existing.remove();
    node.removeAttribute('aria-busy');
    node.querySelectorAll('[data-updating-disabled]').forEach(control => {
      control.disabled = false;
      control.removeAttribute('data-updating-disabled');
    });
    return;
  }
  node.setAttribute('aria-busy', 'true');
  if (!existing && node.textContent.replace(/\s+/g, ' ').trim().length >= PANEL_UPDATING_MIN_CHARS) {
    const banner = document.createElement('div');
    banner.className = 'panel-updating';
    banner.setAttribute('role', 'status');
    banner.setAttribute('aria-live', 'polite');
    banner.textContent = message || 'Updating evidence. Showing the last completed check until it is ready.';
    node.prepend(banner);
  }
  node.querySelectorAll('button:not([disabled])').forEach(control => {
    control.disabled = true;
    control.setAttribute('data-updating-disabled', '1');
  });
}
// Only banner a panel big enough that the line is smaller than what it labels.
const PANEL_UPDATING_MIN_CHARS = 400;
// Below this share of what is already there, a render arriving mid-rebuild is
// the cache answering with nothing yet rather than with news.
const PANEL_REBUILD_KEEP_RATIO = 0.4;

function summaryIsRebuilding(cache) {
  return !!(cache && (cache.refreshing || ['building', 'refreshing', 'stale'].includes(cache.status)));
}

// Hold a panel's last answer while the summary cache rebuilds.
//
// These panels empty for a different reason than Optimize does: mid-rebuild the
// payload carries empty arrays, so the renderers correctly draw nothing and the
// panel goes blank for as long as the rebuild runs. Measured here, one refresh
// took changeRows from 5,005 characters to 60 and insightFeed from 8,521 to
// 534. Nothing announces that, so it reads as the screen wiping itself.
//
// Judged by size rather than by each renderer's own idea of "empty", because
// there are several of those and they would have to be kept in step.
function setPanelHtmlHolding(node, html, rebuilding) {
  if (!node) return;
  if (rebuilding) {
    const probe = document.createElement('div');
    probe.innerHTML = html;
    const incoming = probe.textContent.replace(/\s+/g, ' ').trim().length;
    const current = node.textContent.replace(/\s+/g, ' ').trim().length;
    if (current > 120 && incoming < current * PANEL_REBUILD_KEEP_RATIO) {
      markPanelUpdating(node, true);
      return;
    }
  }
  markPanelUpdating(node, false);
  setPanelHtml(node, html);
}
function renderOptimizeWorkspace(optimize, cache = {}) {
  const formatBytes = value => {
    const bytes = Number(value || 0);
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
    if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
    if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${bytes} B`;
  };
  const state = optimize?.review_state;
  const outdated = (optimize?.candidates || []).some(item => item.review_contract_version !== 4);
  if (state === 'error' || cache.error) {
    return `<div role="status" class="verdict-card"><h3>Optimize evidence refresh failed</h3><p>Copying is paused until the evidence is ready.</p><button onclick="load(false, true)">Retry evidence refresh</button></div>`;
  }
  if (state === 'refreshing' || cache.refreshing || ['building', 'refreshing', 'stale'].includes(cache.status) || outdated) {
    return `<div role="status" aria-live="polite" class="verdict-card"><h3>Updating Optimize evidence…</h3><p>Matching session identities and checking recent activity. Copy and review controls will appear when the packet is ready.</p></div>`;
  }
  if (!optimize) return '<div class="empty">Workspace optimization evidence is still building.</div>';
  const candidates = optimize.candidates || [];
  const checklist = optimize.checklist || '';
  if (!candidates.length) {
    return `<div class="empty">${esc(optimize.summary || 'No stale chats, worktrees, or runtime cleanup opportunities stood out.')}</div>`;
  }
  const topImpact = optimize.impact_label || 'No measured resource impact';
  const renderCandidate = item => {
    const cleanupPrompt = item.cleanup_prompt || checklist;
    const protectedWorkspace = ['preserve', 'active'].includes(item.safety_state);
    const aiCleanup = protectedWorkspace ? '' : optimizeAiButton(item.id || '');
    if (item.kind === 'stale_processes') return renderRuntimeOptimizeCard(item, cleanupPrompt);
    const fullPath = item.project_full || '';
    const pathLine = fullPath ? `<div class="optimize-full-path"><span class="label">Full path</span><code>${esc(fullPath)}</code></div>` : '';
    const activityLine = item.activity_summary ? `<p class="optimize-activity-line">${esc(item.activity_summary)}</p>` : '';
    const safety = item.safety_state ? `<span class="pill optimize-${esc(item.safety_state)}">${esc(item.safety_state)}</span>` : '';
    const actions = protectedWorkspace
      ? `<button class="btn-primary" data-candidate="${esc(item.id)}" onclick="openOptimizeReview(this.dataset.candidate)">Review evidence</button>
        <button class="btn-quiet" data-candidate="${esc(item.id)}" data-project="${esc(item.project_full || '')}" data-impact="${esc(item.impact_label || '')}" onclick="recordOptimizeDecision('skipped', this.dataset.project, this.dataset.impact, this)">Keep protected</button>`
      : `${item.view ? `<button class="btn-primary" onclick="showView('${esc(item.view)}')">${esc(item.action_label || 'Review')}</button><button class="btn-quiet" data-candidate="${esc(item.id)}" onclick="copyOptimizeCleanupPrompt(this.dataset.candidate, this)">Copy cleanup prompt</button>` : `<button class="btn-primary" data-candidate="${esc(item.id)}" onclick="copyOptimizeCleanupPrompt(this.dataset.candidate, this)">${esc(item.action_label || 'Copy cleanup prompt')}</button>`}
        ${aiCleanup}
        <button class="btn-quiet" data-candidate="${esc(item.id)}" onclick="openOptimizeReview(this.dataset.candidate)">Review decision</button>
        <button class="btn-quiet" data-candidate="${esc(item.id)}" data-project="${esc(item.project_full || '')}" data-impact="${esc(item.impact_label || '')}" onclick="recordOptimizeDecision('skipped', this.dataset.project, this.dataset.impact, this)">Skip</button>`;
    return `<div class="action-row optimize-card low" data-optimize-id="${esc(item.id)}">
      <div class="optimize-card-copy">
        <div class="action-title">${esc(item.title)} <span class="pill">${esc(item.evidence_label || 'Observed')}</span>${safety}</div>
        <p>${esc(item.why_inactive || item.summary || '')}</p>
        <div class="action-meta"><span class="pill" title="${esc(fullPath)}">${esc(item.project ? projectName({ project_full: item.project }) : 'Local machine')}</span>${item.impact_label ? `<span class="pill">${esc(item.impact_label)}</span>` : ''}<span class="pill">${esc(item.updated_label || '')}</span></div>
        ${pathLine}
        ${renderOptimizeReviewEvidence(item)}
        ${activityLine || item.evidence ? `<details class="aiw-details optimize-evidence"><summary>More evidence</summary><div class="details-body">
          ${activityLine}
          ${item.evidence ? `<p class="receipt-note">${esc(item.evidence)}</p>` : ''}
        </div></details>` : ''}
      </div>
      <div class="actions optimize-card-actions">
        ${actions}
      </div>
    </div>`;
  };
  const groups = [
    {key: 'ready', title: 'Ready to review', note: 'Clean, inactive, and patch-equivalent to local main.'},
    {key: 'preserve', title: 'Needs preservation', note: 'Dirty or unlanded work is protected.'},
    {key: 'review', title: 'Needs evidence', note: 'Ownership or landing evidence is incomplete.'},
    {key: 'active', title: 'Active · keep', note: 'Recent session, file, or process activity was observed.'},
    {key: 'other', title: 'Workflow review', note: 'Non-disk workflow or runtime evidence.'},
  ];
  const grouped = groups.map(group => {
    const items = candidates.filter(item => (item.safety_state || 'other') === group.key);
    if (!items.length) return '';
    const bytes = items.reduce((sum, item) => sum + Number(item.size_bytes || 0), 0);
    const lowerBound = items.some(item => item.size_complete === false);
    return `<section class="optimize-group optimize-group-${group.key}"><div class="optimize-group-head"><div><h3>${esc(group.title)}</h3><p>${esc(group.note)}</p></div>${bytes ? `<span class="pill">${lowerBound ? '≥ ' : ''}${esc(formatBytes(bytes))}</span>` : ''}</div><div class="action-queue">${items.map(renderCandidate).join('')}</div></section>`;
  }).join('');
  return `<div id="optimizeReward" class="verdict-card" hidden></div>
    <div class="mini-grid" style="margin-bottom:12px">
      <div class="mini"><span class="label">Status</span><strong>${esc(optimize.title || 'Optimize')}</strong></div>
      <div class="mini"><span class="label">Review scope</span><strong>${esc(topImpact)}</strong></div>
      <div class="mini"><span class="label">Evidence</span><strong>${esc(optimize.evidence_label || 'Observed')}</strong></div>
      <div class="mini"><span class="label">Items shown</span><strong>${esc(candidates.length)} of ${esc(optimize.candidate_count || candidates.length)}</strong></div>
    </div>
    <p class="receipt-note" style="margin-bottom:12px">AIWatcher cannot archive or delete anything for you. Start with one review batch. Verify current work in the owning app, then confirm the review summary. Only the unchanged item is quieted for 24 hours. Historical tokens are not cleanup savings.</p>
    <p class="receipt-note">Discovery covers known project worktrees and bounded temp/tool workspace locations, not every folder on this machine.${optimize.omitted_candidate_count ? ` ${esc(optimize.omitted_candidate_count)} additional candidates are outside this displayed batch; reviewing or skipping items allows later candidates to appear.` : ''}</p>
    ${grouped}
    <div class="copy-row" style="margin-top:12px">
      <button class="btn-quiet" onclick="copyOptimizeCleanupPrompt('', this)">Copy displayed review items</button>
    </div>`;
}
function renderRuntimeOptimizeCard(item, cleanupPrompt) {
  const steps = Array.isArray(item.safe_review_steps) && item.safe_review_steps.length
    ? item.safe_review_steps
    : ['Run: aiwatcher processes --stale-only', 'Use PID, runtime, session id, and working directory to match each row to an AI app/window.', 'Confirm each process is not attached to live AI work.', 'Report stale/orphaned runtimes you recognize for a separate user stop decision.', 'Run the command again; reclaimed RSS is the before-minus-after local memory signal.', 'Leave unknown processes alone.'];
  const command = item.review_command || 'aiwatcher processes --stale-only';
  const aiCleanup = optimizeAiButton(item.id || '');
  return `<div class="action-row optimize-card low runtime-review-card" data-optimize-id="${esc(item.id)}">
    <div class="optimize-card-copy">
      <div class="action-title">${esc(item.title || 'Review stale AI runtimes')} <span class="pill local">Local machine</span></div>
      <p>${esc(item.review_summary || item.why_inactive || 'Review local AI runtimes; identify detached ones for a separate user decision.')}</p>
      <div class="action-meta">
        <span class="pill">${esc(item.evidence_label || 'Observed')}</span>
        <span class="pill">${esc(item.impact_label || 'runtime clutter')}</span>
        <span class="pill">No auto-stop</span>
      </div>
      ${renderOptimizeReviewEvidence(item)}
      <details class="aiw-details runtime-review-details">
        <summary>Safe runtime review steps</summary>
        <div class="details-body">
          <div class="runtime-review-grid">
            <div class="mini"><span class="label">Evidence</span><strong>${esc(item.evidence_label || 'Observed')}</strong><span class="mini-note">${esc(item.evidence || 'Observed from local process metadata, not provider billing.')}</span></div>
            <div class="mini"><span class="label">Impact signal</span><strong>${esc(item.impact_label || 'runtime clutter')}</strong><span class="mini-note">${esc(item.resource_note || 'RSS/CPU are local machine resources, not model/API spend.')}</span></div>
            <div class="mini"><span class="label">Reward</span><strong>${esc(item.reward_label || 'Less RAM/CPU pressure after confirmed cleanup')}</strong><span class="mini-note">${esc(item.cost_note || 'Do not count dollar savings from process RSS alone.')}</span></div>
          </div>
          <div class="runtime-command">
            <span class="label">Review command</span>
            <code>${esc(command)}</code>
          </div>
          <ol class="runtime-review-steps">
            ${steps.map(step => `<li>${esc(step)}</li>`).join('')}
          </ol>
          <p class="receipt-note">${esc(item.privacy_note || 'This checklist uses local metadata only. It does not include prompt/source content.')}</p>
          <p class="receipt-note">Nothing is stopped from this dashboard. Make any stop a separate user decision after matching the runtime to live work.</p>
        </div>
      </details>
    </div>
    <div class="actions optimize-card-actions">
      <button class="btn-primary" onclick="copyOptimizeRuntimeCommand(${jsArg(command)}, this)">Copy command</button>
      <button class="btn-quiet" data-candidate="${esc(item.id)}" onclick="copyOptimizeCleanupPrompt(this.dataset.candidate, this)">${esc(item.action_label || 'Copy cleanup prompt')}</button>
      ${aiCleanup}
      <button class="btn-quiet" data-candidate="${esc(item.id)}" onclick="openOptimizeReview(this.dataset.candidate)">Review decision</button>
      <button class="btn-quiet" data-candidate="${esc(item.id)}" data-project="${esc(item.project_full || '')}" data-impact="${esc(item.impact_label || '')}" onclick="recordOptimizeDecision('skipped', this.dataset.project, this.dataset.impact, this)">Skip</button>
    </div>
  </div>`;
}
/* ---------------------------------------------------------------------------
   Chart core.

   Hand-rolled inline SVG, because the dashboard is one self-contained HTML
   string with no bundler and no CDN -- adding a chart library to draw a line
   would cost more than it returns. Everything below is shared by every chart on
   the page, so a new one is a data shape plus a call, not another forty lines
   of scale arithmetic.

   Conventions the whole page relies on:
   - colours come from CSS custom properties, never literals, so both themes work
   - `vector-effect="non-scaling-stroke"` keeps a 2px line 2px after the viewBox
     is scaled to the container
   - every chart ships a table view; nothing is encoded in colour alone
--------------------------------------------------------------------------- */
const SVG_NS = 'http://www.w3.org/2000/svg';
function svgEl(name, attrs) {
  const node = document.createElementNS(SVG_NS, name);
  for (const key in attrs) node.setAttribute(key, attrs[key]);
  return node;
}
function chartToken(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}
function chartScale(domainMin, domainMax, rangeMin, rangeMax) {
  const span = (domainMax - domainMin) || 1;
  return value => rangeMin + ((value - domainMin) / span) * (rangeMax - rangeMin);
}
function chartText(parent, x, y, content, opts) {
  const options = opts || {};
  const node = svgEl('text', {
    x: x, y: y,
    'text-anchor': options.anchor || 'middle',
    fill: chartToken(options.fill || '--muted'),
    'font-family': options.mono === false
      ? "system-ui, -apple-system, 'Segoe UI', sans-serif"
      : 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
    'font-size': options.size || 11,
    'font-weight': options.weight || 400,
  });
  node.textContent = content;
  parent.appendChild(node);
  return node;
}
function chartGrid(parent, plot, ticks, formatValue, yScale) {
  ticks.forEach(value => {
    const y = yScale(value);
    parent.appendChild(svgEl('line', {
      x1: plot.left, y1: y, x2: plot.right, y2: y,
      stroke: chartToken('--line'), 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke',
    }));
    chartText(parent, plot.left - 8, y + 4, formatValue(value), { anchor: 'end' });
  });
}
function chartPath(points) {
  return 'M' + points.map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join('L');
}
function chartLine(parent, points, token, opts) {
  const options = opts || {};
  parent.appendChild(svgEl('path', {
    d: chartPath(points),
    fill: 'none',
    stroke: chartToken(token),
    'stroke-width': options.width || 2,
    'stroke-linejoin': 'round',
    'stroke-linecap': 'round',
    'vector-effect': 'non-scaling-stroke',
    ...(options.dash ? { 'stroke-dasharray': options.dash } : {}),
    ...(options.opacity ? { opacity: options.opacity } : {}),
  }));
}

/* Runway: how many turns before this session reaches the action threshold.
   Two things this deliberately does NOT do. It never extrapolates across a
   context reset -- the projection uses growth since the last one, because a
   line drawn through a reset predicts a wall the session already stepped back
   from. And it draws the session peak, because severity fires on `latest > X
   OR peak > X`: a session that crossed before a reset still reads critical on
   the card while sitting well below the line now, and hiding that makes the
   card and the chart look like they disagree. */
/* Position and shape are two questions, and one chart answers them badly.
   Forcing a common y-axis across projects -- so the limit sits on one row and the
   column can be scanned -- flattened three of four series to under 5px of travel,
   because a project 690k deep barely moves in relative terms. So they split: the
   meter carries position on a scale every card shares, and the trend keeps its
   own scale, where the slope is legible. */
function drawMeter(node, chart) {
  if (!node || !chart) return;
  // One line on the track: the model's own context window. There is no amber
  // "pressure" mark any more -- it was 75% of Claude's 200k window applied to
  // every model, and nothing happens at 75% of a window. Below the window the
  // position is a fact, not a verdict; at it, or once this session's biggest
  // prompt no longer fits in what is left, red -- the same rule as roomVerdict.
  const limit = chart.context_window_n || 0;
  const latest = chart.latest_turn_tokens_n || 0;
  if (!limit) return;
  const W = 1000, H = 20, track = limit * 1.25;
  const at = value => Math.min(1, value / track) * W;
  const tone = latest >= limit || chart.next_prompt_may_not_fit ? 'var(--red)' : 'var(--green)';
  const parts = [
    `<rect x="0" y="6" width="${W}" height="9" rx="4.5" fill="var(--surface)"/>`,
    `<rect x="0" y="6" width="${at(Math.min(latest, limit)).toFixed(1)}" height="9" rx="4.5" fill="${tone}"/>`,
    `<line x1="${at(limit).toFixed(1)}" x2="${at(limit).toFixed(1)}" y1="1" y2="19" stroke="var(--red)" stroke-width="2"/>`,
  ];
  node.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="meter-svg" role="img"
    aria-label="${esc(compactTokens(latest))} per turn of a ${esc(compactTokens(limit))} window">${parts.join('')}</svg>`;
  node.setAttribute('data-over', latest > limit ? (latest / limit).toFixed(1) : '');
}

/* Context per turn against the thresholds that decide what it means.

   The old chart scaled y to the data's own min and max, which is the most
   natural thing to do and was badly wrong here. A session sitting at 819k
   against a 200k limit drew as a gentle 7% rise, because 752k-810k filled the
   canvas and the two thresholds were nowhere on it. The reader could not see
   the one fact that matters -- that this is four times over the line -- because
   the line was not drawn. Same defect as any true number answering a question
   it was not asked.

   So the y domain always contains both thresholds. A healthy session sits low
   in the frame with room above it; an overrun sits near the top with the limits
   compressed at the bottom, which is what being far past them looks like.

   Rendered 1:1 rather than through a stretched viewBox: the old one used a
   fixed 1000x60 box scaled to fit, so in a narrow card the whole plot collapsed
   into a 14px band floating in the middle of its container. */
const TREND_HEIGHT = 152;
const TREND_COMPACT_HEIGHT = 26;

/* Drawn 1:1, so it has to be redrawn when its width changes -- including the
   first time it becomes visible. A chart built while its view is still hidden
   measures zero, falls back to a default width, and is then stretched by CSS to
   whatever the container turns out to be: the old one rendered 152px tall as
   254px that way. One observer per host, redrawing only on a real width change
   so it cannot drive itself. */
const _trendObserved = new WeakSet();

function observeTrend(node) {
  if (_trendObserved.has(node) || typeof ResizeObserver === 'undefined') return;
  _trendObserved.add(node);
  const observer = new ResizeObserver(() => {
    const width = Math.round(node.getBoundingClientRect().width);
    if (!width || width === Number(node.dataset.drawnAt)) return;
    const chart = _trendCharts.get(node);
    if (chart) drawTrend(node, chart);
  });
  observer.observe(node);
}

const _trendCharts = new WeakMap();

function drawTrend(node, chart) {
  if (!node || !chart) return;
  const series = chart.turn_series || [];
  if (series.length < 2) return;
  _trendCharts.set(node, chart);
  observeTrend(node);

  const compact = node.classList.contains('health-row-trend');
  const measured = Math.round(node.getBoundingClientRect().width);
  // Hidden view: leave it for the observer rather than drawing at a guessed size.
  if (!measured && node.dataset.drawnAt) return;
  const W = Math.max(160, measured || 640);
  const H = compact ? TREND_COMPACT_HEIGHT : TREND_HEIGHT;

  const limit = Number(chart.context_window_n) || 0;

  // The scale stays the data's own, because shape is this chart's whole job --
  // the meter above it already carries position against the limit, on a scale
  // shared with every other card. Stretching y down to include a 200k threshold
  // when the session runs at 838k squeezes sixty turns of movement into six
  // percent of the frame, which is the flattening the meter/trend split was
  // made to avoid. What was missing was never the thresholds; it was any way to
  // read the magnitudes at all.
  const lo = Math.min(...series);
  const hi = Math.max(...series);
  const headroom = Math.max((hi - lo) * 0.18, hi * 0.02, 1);
  const top = hi + headroom;
  const base = Math.max(0, lo - headroom);
  const span = Math.max(1, top - base);

  const padL = compact ? 0 : 46;      // room for the y labels
  const padR = compact ? 0 : 8;
  const padT = compact ? 3 : 10;
  const padB = compact ? 3 : 18;      // room for the turn labels
  const plotW = Math.max(1, W - padL - padR);
  const plotH = Math.max(1, H - padT - padB);

  const x = i => padL + (i / (series.length - 1)) * plotW;
  const y = v => padT + (1 - (Math.min(Math.max(v, base), top) - base) / span) * plotH;

  const latest = Number(chart.latest_turn_tokens_n) || series[series.length - 1];
  const tone = limit && latest >= limit ? 'var(--red)' : 'var(--green)';

  const points = series.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
  const area = `${padL},${(padT + plotH).toFixed(1)} ${points} ${(padL + plotW).toFixed(1)},${(padT + plotH).toFixed(1)}`;
  const delta = series[series.length - 1] - series[0];

  // A threshold inside the drawn range gets a line. One outside it gets said in
  // words at the edge it fell off, because silently omitting it is how a reader
  // concludes the axis starts at zero and that they are comfortably under.
  const thresholds = [
    { value: limit, colour: 'var(--red)', name: 'window' },
  ].filter(m => m.value > 0);
  const marks = compact ? [] : thresholds.filter(m => m.value >= base && m.value <= top);
  const below = compact ? [] : thresholds.filter(m => m.value < base);

  const gridline = m => `
    <line x1="${padL}" y1="${y(m.value).toFixed(1)}" x2="${(padL + plotW).toFixed(1)}" y2="${y(m.value).toFixed(1)}"
      stroke="${m.colour}" stroke-width="1" stroke-dasharray="3 4" opacity=".55"/>
    <text x="${padL - 6}" y="${(y(m.value) + 3.5).toFixed(1)}" text-anchor="end"
      class="trend-tick" fill="${m.colour}">${esc(compactTokens(m.value))}</text>`;

  node.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" class="trend-svg" role="img"
    aria-label="Context per turn across ${series.length} turns, ${delta >= 0 ? 'rising' : 'falling'} ${esc(compactTokens(Math.abs(delta)))}, latest ${esc(compactTokens(latest))}${limit ? ` of a ${esc(compactTokens(limit))} window` : ', window unknown'}">
    ${compact ? '' : `<line x1="${padL}" y1="${(padT + plotH).toFixed(1)}" x2="${(padL + plotW).toFixed(1)}" y2="${(padT + plotH).toFixed(1)}" stroke="var(--line)" stroke-width="1"/>`}
    ${marks.map(gridline).join('')}
    <polygon points="${area}" fill="${tone}" opacity=".10"/>
    <polyline points="${points}" fill="none" stroke="${tone}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
    <circle cx="${x(series.length - 1).toFixed(1)}" cy="${y(series[series.length - 1]).toFixed(1)}" r="4"
      fill="${tone}" stroke="var(--bg)" stroke-width="2"/>
    ${compact ? '' : `
      <text x="${padL - 6}" y="${(padT + 4).toFixed(1)}" text-anchor="end" class="trend-tick">${esc(compactTokens(Math.round(top)))}</text>
      <text x="${padL - 6}" y="${(padT + plotH).toFixed(1)}" text-anchor="end" class="trend-tick">${esc(compactTokens(Math.round(base)))}</text>
      ${below.length ? `<text x="${padL}" y="${(padT + plotH - 5).toFixed(1)}" class="trend-tick" fill="${below[below.length - 1].colour}">${esc(below.map(m => compactTokens(m.value)).join(' and '))} ${below.length > 1 ? 'limits are' : 'limit is'} below this range</text>` : ''}
      <text x="${padL}" y="${H - 5}" class="trend-tick" fill="var(--faint)">turn 1</text>
      <text x="${(padL + plotW).toFixed(1)}" y="${H - 5}" text-anchor="end" class="trend-tick" fill="var(--faint)">turn ${series.length}</text>
      <text x="${(padL + plotW).toFixed(1)}" y="${Math.max(12, y(series[series.length - 1]) - 9).toFixed(1)}" text-anchor="end"
        class="trend-value" fill="${tone}">${esc(compactTokens(latest))}</text>`}
    <g class="trend-hover" hidden>
      <line class="trend-crosshair" y1="${padT}" y2="${(padT + plotH).toFixed(1)}" stroke="var(--line-strong)" stroke-width="1"/>
      <circle class="trend-cursor" r="3.5" fill="var(--bg)" stroke="${tone}" stroke-width="2"/>
    </g>
    <rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="transparent" class="trend-capture"/>
  </svg>${compact ? '' : '<div class="trend-tip" hidden></div>'}`;

  node.dataset.drawnAt = String(W);
  if (compact) return;
  attachTrendHover(node, series, { padL, plotW, padT, plotH, x, y, top });
}

/* Crosshair and tooltip. A line chart that cannot be read point by point makes
   the reader guess at the values between its endpoints. */
function attachTrendHover(node, series, geom) {
  const svg = node.querySelector('svg');
  const capture = node.querySelector('.trend-capture');
  const group = node.querySelector('.trend-hover');
  const crosshair = node.querySelector('.trend-crosshair');
  const cursor = node.querySelector('.trend-cursor');
  const tip = node.querySelector('.trend-tip');
  if (!svg || !capture || !group || !tip) return;

  const show = event => {
    const box = svg.getBoundingClientRect();
    const scale = box.width / svg.viewBox.baseVal.width || 1;
    const local = (event.clientX - box.left) / scale;
    const ratio = (local - geom.padL) / geom.plotW;
    const index = Math.max(0, Math.min(series.length - 1, Math.round(ratio * (series.length - 1))));
    const px = geom.x(index);
    const py = geom.y(series[index]);
    group.removeAttribute('hidden');
    crosshair.setAttribute('x1', px.toFixed(1));
    crosshair.setAttribute('x2', px.toFixed(1));
    cursor.setAttribute('cx', px.toFixed(1));
    cursor.setAttribute('cy', py.toFixed(1));
    tip.hidden = false;
    tip.textContent = `turn ${index + 1} · ${compactTokens(series[index])}`;
    // Flip before the tooltip runs off the right edge rather than after.
    const tipW = tip.getBoundingClientRect().width || 90;
    const left = px * scale;
    tip.style.left = `${Math.max(0, Math.min(box.width - tipW, left - tipW / 2))}px`;
  };
  const hide = () => { group.setAttribute('hidden', ''); tip.hidden = true; };

  capture.addEventListener('mousemove', show);
  capture.addEventListener('mouseleave', hide);
}


/* The runway verdict as {headline, detail, severity}, so Home and the full card
   render the same judgement from one place. Two surfaces computing "how long
   have I got" independently is how they end up disagreeing. */
function runwayVerdict(chart) {
  if (!chart || (chart.turn_series || []).length < 3) return null;
  return roomVerdict(chart.context_window_n, chart.latest_turn_tokens_n,
    chart.largest_prompt_growth_n, chart.next_prompt_may_not_fit, chart.resent_n);
}
/* How much room a session has left, worded once for the Watch row, the drawer,
   the session review and Home.

   It used to be "turns of headroom": the window left divided by average growth
   per request. A request is one call in a tool loop, not a prompt, and against a
   1M window that division passed the 40-turn cap on every session -- one at 86%
   of its window read the same "40+ turns" as one at 5%. A per-prompt pace did no
   better: on real sessions an early pace ran 2-3x high, because a few long tool
   loops carry most of the growth and nothing in the prompt predicts them.

   So this states the room as a measurement and projects nothing. Below the
   window red has one cause, decided in session_health: this session has already
   had a prompt bigger than what is left. */
function roomVerdict(limit, latest, largest, mayNotFit, resent) {
  const now = latest || 0;
  // No known window is not a wall and not room: unmeasured, said as unmeasured.
  if (!limit) {
    return {
      severity: 'unknown',
      headline: 'Context window unknown',
      detail: `${compactTokens(now)} per turn. This model's window is not on file, so there is no limit to measure room against.`,
    };
  }
  if (now >= limit) {
    return {
      severity: 'critical',
      headline: 'At the context window',
      detail: `${compactTokens(now)} per turn of a ${compactTokens(limit)} window. There is no room left.`,
    };
  }
  const headline = `${compactTokens(limit - now)} left of ${compactTokens(limit)}`;
  // What every request repeats: the latest request's cache reads, as the
  // provider counted them. Null when the source reports no cache buckets, and
  // then nothing is said -- never "re-sends 0". On a cache miss the history is
  // rewritten rather than read, so the figure dips for that one request; on
  // real sessions that was about 1% of requests.
  const resends = resent ? `Each request re-sends ${compactTokens(resent)}.` : '';
  // Null when the tool does not number its prompts, as Codex rollouts do not.
  if (largest === null || largest === undefined) {
    return {
      severity: 'healthy',
      headline,
      detail: [resends, 'This tool does not mark where one prompt ends, so only reaching the window can turn this red.']
        .filter(Boolean).join(' '),
    };
  }
  if (mayNotFit) {
    return {
      severity: 'critical',
      headline,
      detail: [`The biggest prompt in this session added ${compactTokens(largest)}, so one more like it could make the tool compact on its own.`, resends]
        .filter(Boolean).join(' '),
    };
  }
  // Healthy says only what every request repeats; the biggest prompt that
  // still fits is in the drawer's facts. Without cache figures, that fact is
  // the most useful thing left to say.
  return {
    severity: 'healthy',
    headline,
    detail: resends || (largest > 0
      ? `The biggest prompt in this session added ${compactTokens(largest)}, and that still fits.`
      : 'No prompt since the last reset has grown the context.'),
  };
}
/* Names every line on the runway chart. The caption used to carry "Amber is
   pressure, red is where action is needed" inside a conditional that dropped it
   on critical cards with no projection left -- so the explanation vanished from
   exactly the sessions in the worst state, which are the ones a reader most
   needs to be able to read. Blue was never named anywhere at all.

   Only lines that were actually drawn are listed: drawRunway omits the
   projection when there is no headroom left, and the peak line when the peak is
   the current turn, and a legend naming an absent line sends you hunting for it. */

/* Daily shape under a metric tile. Deliberately unlabelled: there are no axes,
   no ticks and no gridlines, because the tile already carries the number and
   the only question left is which way it has been going.

   Colour is inherited (currentColor) from the card's --metric, so the series
   never picks a token of its own -- see .metric-spark.

   A series may stop short of the right edge. Outcomes only exist for sessions
   somebody has judged, and drawing a line through the unjudged tail would state
   that recent work produced nothing when the truth is that nobody has looked at
   it yet. The tail is shaded and left empty instead, and the caveat says so in
   words rather than relying on the shading being noticed. */
function drawTileSpark(node, series, days) {
  if (!node || !series) return false;
  const values = series.values || [];
  if (values.length < 3) return false;
  const W = 240, H = 28, pad = 3;
  // Drawn only as far as there is a verdict; the rest of the axis is still laid
  // out, so the shaded gap is visibly a gap rather than a shorter chart.
  const through = Number.isInteger(series.judged_through) ? series.judged_through : values.length - 1;
  const drawn = values.slice(0, through + 1);
  if (drawn.length < 2) return false;
  const peak = Math.max(...drawn);
  if (!(peak > 0)) return false;

  const x = chartScale(0, values.length - 1, pad, W - pad);
  const y = chartScale(0, peak, H - pad, pad);
  const svg = svgEl('svg', {
    viewBox: `0 0 ${W} ${H}`, class: 'metric-spark-svg',
    preserveAspectRatio: 'none', role: 'img',
  });

  // A faint baseline, so the line has something to be high or low against.
  svg.appendChild(svgEl('line', {
    x1: pad, y1: H - pad, x2: W - pad, y2: H - pad,
    stroke: 'currentColor', 'stroke-width': 1, opacity: 0.25,
  }));

  if (through < values.length - 1) {
    svg.appendChild(svgEl('rect', {
      x: x(through), y: 0, width: (W - pad) - x(through), height: H,
      fill: chartToken('--line'), opacity: 0.35,
    }));
  }

  const points = drawn.map((value, index) => [x(index), y(value)]);
  const area = chartPath(points)
    + `L${x(through).toFixed(1)},${y(0).toFixed(1)}`
    + `L${x(0).toFixed(1)},${y(0).toFixed(1)}Z`;
  svg.appendChild(svgEl('path', { d: area, fill: 'currentColor', opacity: 0.16, stroke: 'none' }));
  svg.appendChild(svgEl('path', {
    d: chartPath(points), fill: 'none', stroke: 'currentColor',
    'stroke-width': 1.75, 'stroke-linejoin': 'round', 'stroke-linecap': 'round',
    'vector-effect': 'non-scaling-stroke',
  }));
  svg.appendChild(svgEl('circle', {
    cx: points[points.length - 1][0], cy: points[points.length - 1][1], r: 2.4,
    fill: 'currentColor', stroke: chartToken('--surface'), 'stroke-width': 1.5,
  }));

  // The text alternative, so nothing here is carried by the drawing alone.
  const labels = series.labels || [];
  const peakIndex = drawn.indexOf(peak);
  const summary = `Peak ${labels[peakIndex] || peak} on ${(days || [])[peakIndex] || 'the busiest day'}`
    + `, ${labels[through] || drawn[drawn.length - 1]} on ${(days || [])[through] || 'the last day drawn'}.`;
  svg.setAttribute('aria-label', summary);
  const title = svgEl('title', {});
  title.textContent = summary;
  svg.appendChild(title);

  node.innerHTML = '';
  node.appendChild(svg);
  // Always emitted, empty when there is nothing to caveat: two of the four
  // tiles carry one and two do not, which ended those two cards 17px short of
  // their neighbours. The row is meant to be read across, so every card has to
  // end in the same place whatever it happens to have to say.
  const note = document.createElement('div');
  note.className = 'metric-spark-caveat';
  note.textContent = series.caveat || '';
  node.appendChild(note);
  node.hidden = false;
  return true;
}
// Cost per surviving line, as a tile rather than a sentence inside another one.
//
// Q: what did a line of code that is still there actually cost? Unit: dollars
// per surviving line, cumulative over survival's own fixed window. Compared
// against nothing -- there is no threshold for it here, so the rail is identity
// and never status. It discriminates: it moves with both spend and churn, and
// the commit receipt already reads a 30-day median off the same figure.
//
// Survival has its own fixed window (SURVIVAL_WINDOW_DAYS, 30) and ignores the
// date picker entirely -- a commit needs to age past MIN_AGE_DAYS before
// survival means anything, so the figure cannot follow a 24h view. It sat under
// the picker looking filtered and never moved. Naming its real window is the
// honest fix; calling it "all time" would be a second wrong label on the same
// number. The window now sits in the caveat slot, where the sparklines put
// theirs, which keeps the supporting line to one line like every other card.
function renderSurvivalTile(survival) {
  const value = document.getElementById('costPerSurviving');
  const sub = document.getElementById('costPerSurvivingSub');
  const meter = document.getElementById('survivalMeter');
  if (!value || !sub || !meter) return;
  if (!survival.available) {
    // Unmeasured is its own state, not a zero and not a dash presented as an
    // answer. The reason can be a whole sentence with an instruction in it,
    // which wrapped to three lines in a 235px column and pushed the row 31px
    // taller than its measured state -- a reflow the ambient surface is not
    // allowed. So the short form goes on the one supporting line every card
    // gets, and the full reason takes the slot the meter would have used,
    // which is already 45px of reserved height.
    value.textContent = 'not yet';
    value.classList.add('value-unmeasured');
    sub.textContent = 'Not measured yet';
    const reason = String(survival.reason || '').replace(/^Not measured yet\.\s*/, '');
    meter.innerHTML = '';
    const note = document.createElement('div');
    note.className = 'survival-reason';
    note.textContent = reason || 'Reopen the dashboard to compute it.';
    meter.appendChild(note);
    meter.hidden = false;
    return;
  }
  value.textContent = survival.cost_per_surviving_line_label;
  value.classList.remove('value-unmeasured');
  sub.textContent = `${survival.survival_pct}% of ${formatCount(survival.lines_touched)} lines still standing`;
  drawSurvivalMeter(meter, survival);
}
// A meter, not a sparkline: survival is a share of a whole on a fixed 0-100%
// scale, which is position against a shared limit. A trend line would have to
// be drawn over the date picker's window, and that is a different question from
// the one the number answers.
function drawSurvivalMeter(node, survival) {
  const pct = Math.max(0, Math.min(100, Number(survival.survival_pct) || 0));
  const svg = svgEl('svg', {
    viewBox: '0 0 240 28', class: 'metric-spark-svg survival-meter',
    preserveAspectRatio: 'none', role: 'img',
  });
  svg.appendChild(svgEl('rect', { x: 0, y: 10, width: 240, height: 8, rx: 4, fill: 'currentColor', opacity: 0.18 }));
  svg.appendChild(svgEl('rect', { x: 0, y: 10, width: 240 * pct / 100, height: 8, rx: 4, fill: 'currentColor' }));
  const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
  title.textContent = `${survival.survival_pct}% of the lines measured are still standing.`;
  svg.appendChild(title);
  node.innerHTML = '';
  node.appendChild(svg);
  const note = document.createElement('div');
  note.className = 'metric-spark-caveat';
  const window_ = survival.window_days ? `last ${survival.window_days} days` : 'a fixed window';
  note.textContent = `${window_} · not the selected range`;
  node.appendChild(note);
  node.hidden = false;
}
// An empty slot rather than no slot. The Useful outcomes tile has too few judged
// points to plot at short ranges, and hiding its sparkline made that one card a
// different height from its neighbours -- the row's alignment shifted when the
// reader changed the date range, which reads as a failed load.
function drawTileSparkPlaceholder(node) {
  if (!node) return;
  const svg = svgEl('svg', {
    viewBox: '0 0 240 28', class: 'metric-spark-svg metric-spark-empty',
    preserveAspectRatio: 'none', role: 'img',
  });
  svg.appendChild(svgEl('line', { x1: 3, y1: 25, x2: 237, y2: 25, stroke: 'currentColor', 'stroke-width': 1, opacity: 0.35 }));
  const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
  title.textContent = 'Not enough data yet for a trend.';
  svg.appendChild(title);
  node.innerHTML = '';
  node.appendChild(svg);
  const note = document.createElement('div');
  note.className = 'metric-spark-caveat';
  note.textContent = 'not enough data yet';
  node.appendChild(note);
  node.hidden = false;
}

function compactTokens(n) {
  if (!n) return '0';
  // Carries past thousands: the scatter's decade ticks reach hundreds of
  // millions, and "100000K" is not a number anyone reads.
  if (n >= 1e9) return +(n / 1e9).toFixed(n >= 1e10 ? 0 : 1) + 'B';
  if (n >= 1e6) return +(n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M';
  // Lowercase k with one decimal, matching ui.py's compact_int. They disagreed:
  // Python rendered 564.2k and this rendered 564K, and both appeared in the same
  // Watch card. Four call sites had grown a  to paper over it.
  if (n >= 1000) return +(n / 1000).toFixed(1) + 'k';
  return String(Math.round(n));
}

/* One horizontal bar split by category, with the legend carrying exact values.
   Shared rather than local to the unbanked card because it is the same object
   any part-to-whole question needs. Segment colours come from the caller so
   identity stays with the entity, never with its rank in the list. */
/* Share of a whole, which the ranked bars beside it cannot show -- each of those
   is sized against the largest row, not against the total.

   Slices are separated by a stroke in the surface colour rather than a border,
   and only slices wide enough to hold one get a label inside; the rest rely on
   the legend, which carries every value in full. */
const COMPOSITION_COLOURS = ['--blue', '--cyan', '--green'];
function compositionColours(segments) {
  let index = 0;
  return segments.map(segment =>
    segment.kind === 'other' ? '--faint' : COMPOSITION_COLOURS[index++ % COMPOSITION_COLOURS.length]);
}
function drawPie(node, chart) {
  if (!node || !chart || !chart.segments || chart.segments.length < 2) return;
  const colours = compositionColours(chart.segments);
  const size = 132, r = 62, cx = size / 2, cy = size / 2;
  const svg = svgEl('svg', { viewBox: `0 0 ${size} ${size}`, class: 'pie-svg', 'aria-hidden': 'true' });
  let angle = -Math.PI / 2;

  chart.segments.forEach((segment, index) => {
    const sweep = (segment.pct / 100) * Math.PI * 2;
    const end = angle + sweep;
    const large = sweep > Math.PI ? 1 : 0;
    const x1 = cx + r * Math.cos(angle), y1 = cy + r * Math.sin(angle);
    const x2 = cx + r * Math.cos(end), y2 = cy + r * Math.sin(end);
    // A single slice covering the whole circle has identical start and end
    // points, which collapses the arc to nothing -- draw the circle instead.
    const path = sweep >= Math.PI * 2 - 0.0001
      ? svgEl('circle', { cx: cx, cy: cy, r: r, fill: chartToken(colours[index]) })
      : svgEl('path', {
          d: `M${cx},${cy}L${x1.toFixed(2)},${y1.toFixed(2)}A${r},${r} 0 ${large} 1 ${x2.toFixed(2)},${y2.toFixed(2)}Z`,
          fill: chartToken(colours[index]),
          stroke: chartToken('--surface'), 'stroke-width': 2,
        });
    svg.appendChild(path);
    if (sweep > 0.55) {
      const mid = angle + sweep / 2;
      chartText(svg, cx + r * 0.62 * Math.cos(mid), cy + r * 0.62 * Math.sin(mid) + 4,
        // 600 is --fw-med; 700 was the one weight left outside the three-step scale.
        Math.round(segment.pct) + '%', { fill: '--surface', weight: 600, size: 12 });
    }
    angle = end;
  });
  node.innerHTML = '';
  node.appendChild(svg);
}
function compositionLegend(chart) {
  if (!chart) return '';
  const colours = compositionColours(chart.segments);
  const rows = chart.segments.map((segment, index) => `<span class="bar-key"${segment.title ? ` title="${esc(segment.title)}"` : ''}>
      <span class="bar-swatch" style="background:var(${colours[index]})"></span>
      ${esc(segment.label)} <strong>${esc(segment.pct)}%</strong>
      <span class="bar-pct">${esc(segment.tokens_label)}</span>
    </span>`).join('');
  // Said rather than hidden: a chart that is one colour is a number, and the
  // reader should be told that instead of squinting at it.
  const caveat = chart.dominant
    ? `<p class="receipt-note">One slice is ${esc(chart.dominant_pct)}% of the total, so this is really a single figure rather than a breakdown.</p>`
    : '';
  return `<div class="bar-legend">${rows}</div>${caveat}`;
}

/* Markup first, SVG appended after -- the same two-step every chart here uses,
   because appending into an element that does not exist yet draws nothing. */
/* One stacked bar per tool, split by model. The colour map is built once from
   the shared legend and reused for every row, so a model keeps its colour down
   the whole chart -- the eye follows it across tools, which is the only reason
   to cross these two lists in the first place. */
/* Sessions as dots: tokens across, cost up, model by colour, landed by fill.

   Both axes are logarithmic because the data spans four orders of magnitude and
   would otherwise pile into one corner. The consequence worth knowing while
   reading it: price per token is a vertical offset here, not a slope. Two models
   at the same rate lie on the same diagonal; a dearer one sits above a cheaper
   one rather than climbing faster. */
function drawModelScatter(node, scatter) {
  if (!node || !scatter || !scatter.points || !scatter.points.length) return;
  const colours = compositionColours(scatter.legend);
  const colourFor = model => {
    const index = scatter.legend.findIndex(entry => entry.label === model);
    return colours[index < 0 ? scatter.legend.length - 1 : index];
  };

  const W = 720, H = 300, plot = { left: 54, right: 700, top: 18, bottom: 236 };
  const xs = scatter.points.map(p => Math.log10(Math.max(1, p.tokens)));
  const ys = scatter.points.map(p => Math.log10(Math.max(0.01, p.cost_usd)));
  const pad = 0.15;
  const x = chartScale(Math.min(...xs) - pad, Math.max(...xs) + pad, plot.left, plot.right);
  const y = chartScale(Math.min(...ys) - pad, Math.max(...ys) + pad, plot.bottom, plot.top);

  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, class: 'scatter-svg', 'aria-hidden': 'true' });

  // Decade gridlines, so the log scale is visible rather than implied.
  for (let decade = Math.ceil(Math.min(...ys)); decade <= Math.floor(Math.max(...ys)); decade++) {
    const yy = y(decade);
    svg.appendChild(svgEl('line', {
      x1: plot.left, y1: yy, x2: plot.right, y2: yy,
      stroke: chartToken('--line'), 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke',
    }));
    chartText(svg, plot.left - 8, yy + 4, '$' + (decade < 0 ? Math.pow(10, decade).toFixed(2) : Math.pow(10, decade)), { anchor: 'end' });
  }
  for (let decade = Math.ceil(Math.min(...xs)); decade <= Math.floor(Math.max(...xs)); decade++) {
    const xx = x(decade);
    svg.appendChild(svgEl('line', {
      x1: xx, y1: plot.top, x2: xx, y2: plot.bottom,
      stroke: chartToken('--line'), 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke',
    }));
    chartText(svg, xx, plot.bottom + 18, compactTokens(Math.pow(10, decade)));
  }
  chartText(svg, (plot.left + plot.right) / 2, plot.bottom + 38, 'tokens in session');

  const placed = scatter.points.map(point => {
    const colour = chartToken(colourFor(point.model === 'other' ? 'other models' : point.model));
    const cx = x(Math.log10(Math.max(1, point.tokens)));
    const cy = y(Math.log10(Math.max(0.01, point.cost_usd)));
    // Filled means the work landed. Hollow is deliberately the same size, so
    // the eye reads outcome and not magnitude from the difference.
    svg.appendChild(svgEl('circle', {
      cx: cx, cy: cy, r: 5,
      fill: point.landed ? colour : 'none',
      stroke: colour, 'stroke-width': 2, 'vector-effect': 'non-scaling-stroke',
      opacity: point.landed === null ? 0.35 : 1,
    }));
    return { point, cx, cy };
  });

  // Hit targets are drawn last so they sit above every dot, and are far larger
  // than the 5px mark -- a scatter you have to hit dead-centre is unusable.
  // Listeners are attached to nodes rather than written into an onclick string,
  // so a session id never has to be escaped into markup.
  placed.forEach(({ point, cx, cy }) => {
    const hit = svgEl('circle', { cx: cx, cy: cy, r: 12, class: 'scatter-hit' });
    const outcome = point.landed === null
      ? 'no evidence recorded yet'
      : (point.landed ? 'produced a commit still on the branch' : 'produced nothing that lasted');
    const title = document.createElementNS(SVG_NS, 'title');
    title.textContent =
      `${point.project} — ${point.model_label}\n${point.tokens_label} tokens · ${point.cost_label}\n${outcome}\nClick to open this session`;
    hit.appendChild(title);
    hit.addEventListener('click', () => selectSession(point.session_id));
    svg.appendChild(hit);
  });

  svg.appendChild(svgEl('line', {
    x1: plot.left, y1: plot.bottom, x2: plot.right, y2: plot.bottom,
    stroke: chartToken('--line-strong'), 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke',
  }));
  node.innerHTML = '';
  node.appendChild(svg);
}
function paintModelScatter(scatter) {
  const host = document.getElementById('modelScatter');
  if (!host) return;
  host.hidden = !scatter;
  if (!scatter) return;
  const colours = compositionColours(scatter.legend);
  // Three outcome states are drawn, so three are named. The faded key only
  // appears when something is actually faded -- a key for a mark that is not on
  // the chart invites the reader to hunt for one.
  const unexamined = scatter.unexamined > 0
    ? '<span class="bar-key"><span class="scatter-key unexamined"></span>not judged yet</span>'
    : '';
  document.getElementById('modelScatterLegend').innerHTML =
    scatter.legend.map((entry, index) =>
      `<span class="bar-key"><span class="bar-swatch" style="background:var(${colours[index]})"></span>${esc(entry.label)}</span>`).join('')
    + '<span class="bar-key"><span class="scatter-key filled"></span>work landed</span>'
    + '<span class="bar-key"><span class="scatter-key"></span>did not</span>'
    + unexamined;
  renderScatterWithheld(scatter.unpriced);
  drawModelScatter(host.querySelector('[data-scatter]'), scatter);
}

// Says what the chart is not showing, in the chart's own terms: how many
// sessions, whose, and how much work they did. Tokens rather than dollars
// because the dollars are exactly what is missing.
function renderScatterWithheld(unpriced) {
  const note = document.getElementById('modelScatterWithheld');
  if (!note) return;
  const count = unpriced && unpriced.sessions ? unpriced.sessions : 0;
  note.hidden = count === 0;
  if (!count) { note.textContent = ''; return; }
  // No esc(): this is written with textContent, which escapes for us. Passing
  // esc'd text through it would print the entities themselves.
  const tools = unpriced.tools || [];
  const whose = tools.length
    ? (tools.length === 1 ? tools[0] : tools.slice(0, -1).join(', ') + ' and ' + tools[tools.length - 1])
    : 'plan-based tools';
  note.textContent =
    `${count} ${count === 1 ? 'session' : 'sessions'} not drawn — ${unpriced.tokens_label} tokens on `
    + `${whose}, billed by a plan rather than per token. Local logs cannot price them, and a `
    + `logarithmic cost axis has no floor to put them on; drawn at the bottom they would read as `
    + `nearly free work rather than unpriced work.`;
}

function renderToolModels(breakdown) {
  if (!breakdown || !breakdown.tools || !breakdown.tools.length) return '';
  const colours = compositionColours(breakdown.legend);
  const key = breakdown.legend.map((entry, index) =>
    `<span class="bar-key"><span class="bar-swatch" style="background:var(${colours[index]})"></span>${esc(entry.label)}</span>`).join('');
  const rows = breakdown.tools.map((tool, index) => `<div class="tm-row">
      <div class="tm-head">
        <span class="tm-name">${esc(tool.tool)}</span>
        <span class="tm-total">${esc(tool.total_label)}</span>
      </div>
      <div class="tm-bar" data-tool-models="${index}"></div>
      <div class="tm-note">${tool.segments.filter(s => s.tokens > 0)
        .map(s => `${esc(s.label)} ${esc(s.pct)}%`).join(' &middot; ')}</div>
    </div>`).join('');
  return `<div class="bar-legend tm-legend">${key}</div>${rows}`;
}
function paintToolModels(breakdown) {
  const host = document.getElementById('toolModels');
  if (!host) return;
  host.hidden = !breakdown || !breakdown.tools || !breakdown.tools.length;
  host.innerHTML = renderToolModels(breakdown);
  if (host.hidden) return;
  const colours = compositionColours(breakdown.legend);
  breakdown.tools.forEach((tool, index) => {
    // Zero-token segments are dropped before drawing: a model a tool never ran
    // should contribute no sliver and no 2px gap.
    const segments = tool.segments.filter(segment => segment.tokens > 0);
    const segmentColours = segments.map(segment =>
      colours[breakdown.legend.findIndex(entry => entry.label === segment.label)]);
    const node = host.querySelector(`[data-tool-models="${index}"]`);
    if (segments.length === 1) {
      // drawStackedBar needs two segments to be a stack; one model is a solid
      // bar, which is the honest picture for a single-model tool.
      node.innerHTML = `<div class="tm-solid" style="background:var(${segmentColours[0]})"></div>`;
      return;
    }
    drawStackedBar(node, segments.map(s => ({ ...s, usd: s.tokens })), segmentColours);
  });
}

function paintComposition(name, chart) {
  const host = document.getElementById(name + 'Composition');
  if (!host) return;
  const withhold = !chart || (chart.dominant && chart.hide_when_dominant);
  host.hidden = withhold;
  if (withhold) return;
  document.getElementById(name + 'CompositionLegend').innerHTML = compositionLegend(chart);
  drawPie(host.querySelector('[data-pie]'), chart);
}

function drawStackedBar(node, segments, colours) {
  if (!node || !segments || segments.length < 2) return;
  const W = 720, H = 30, gap = 2, radius = 3;
  const total = segments.reduce((sum, item) => sum + item.usd, 0);
  if (total <= 0) return;

  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, class: 'stacked-bar', preserveAspectRatio: 'none', 'aria-hidden': 'true' });
  let x = 0;
  segments.forEach((segment, index) => {
    const full = (segment.usd / total) * W;
    // A 2px surface gap separates segments; never a border, which would read as
    // part of the data at this height.
    const width = Math.max(0, full - (index < segments.length - 1 ? gap : 0));
    svg.appendChild(svgEl('rect', {
      x: x, y: 0, width: width, height: H, rx: radius,
      fill: chartToken(colours[index]),
    }));
    x += full;
  });
  node.innerHTML = '';
  node.appendChild(svg);
}
function stackedBarLegend(segments, colours) {
  return segments.map((segment, index) => `<span class="bar-key"${segment.title ? ` title="${esc(segment.title)}"` : ''}>
      <span class="bar-swatch" style="background:var(${colours[index]})"></span>
      ${esc(segment.label)} <strong>${esc(segment.label_usd)}</strong>
      <span class="bar-pct">${esc(segment.pct)}%</span>
    </span>`).join('');
}
/* Colour follows what a segment *is*, not where it landed in the list, so a
   quiet week that drops a repo cannot repaint the survivors. Repos take the
   three non-status hues in order; the tail is neutral because it is a leftover
   rather than a project; "outside any repo" takes amber because it is the one
   segment with a different fix -- a session started in the wrong directory,
   not exploration that went nowhere. */
const UNBANKED_REPO_COLOURS = ['--blue', '--cyan', '--green'];
function unbankedColours(segments) {
  let repo = 0;
  return segments.map(segment => {
    if (segment.kind === 'outside') return '--amber';
    if (segment.kind === 'other') return '--faint';
    return UNBANKED_REPO_COLOURS[repo++ % UNBANKED_REPO_COLOURS.length];
  });
}

// The last two path segments, always. The same project appeared three ways in
// four adjacent rows: "...s/tadan/Downloads/AgentWatch/aiwatcher-local-public",
// "...ers/tadan/Downloads/..." and an untouched Windows path. The third was
// this function failing to split a Windows path -- it matched forward slashes
// only, so a backslash path came back whole. Two segments rather than one
// because the leaf alone does not separate aiwatcher-local-public from
// aiwatcher-local-pr46 at a glance.
function safeSessionTitle(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  const lowered = raw.toLowerCase();
  if (lowered.includes('the following is the codex agent history whose request action you are assessing')
      || lowered.includes('>>> transcript start')
      || lowered.includes('>>> approval request start')) {
    const match = raw.match(/reviewed codex session id:\s*([\w-]+)/i);
    return match ? `Approval review · ${shortSessionId(match[1])}` : 'Approval review';
  }
  return raw;
}

// A chat's name for the agent map, which learns it by joining the session
// index rather than by opening a transcript. Returns '' when the chat has no
// name, so the caller renders the id alone exactly as it does today -- an
// unnamed chat must not be given a label that is really its id.
function sessionName(row) {
  const title = safeSessionTitle(row && row.session_title);
  if (!title) return '';
  // The id stays in the same label (#147 keeps it there so two sessions of one
  // project cannot silently collide), so a long name is clipped rather than
  // allowed to push the id out of a narrow select.
  return title.length > 40 ? `${title.slice(0, 39)}\u2026` : title;
}

function projectName(row) {
  const full = String((row && (row.project_full || row.project)) || '');
  const parts = full.split(/[\\/]+/).filter(Boolean);
  if (!parts.length) return 'unknown';
  return parts.slice(-2).join('/');
}

function projectTitle(row) {
  return String((row && (row.project_full || row.project)) || 'unknown');
}

function healthProjectName(row) {
  return projectName(row);
}
// A chat is named by what it is called, not by its ID. The server picks the
// user's own name over the generated one; a chat with neither falls back to
// project and tool, the way the Companion bar names it.
function chatName(row) {
  const title = safeSessionTitle(row && (row.title || row.session_title));
  if (title) return title;
  return [projectName(row), row && row.tool].filter(Boolean).join(' · ') || 'Untitled chat';
}
// Names repeat -- two chats can both be "Headroom display bug" -- so a list
// shows when each started, and its short ID, only on the rows whose names match.
function duplicateChatNames(rows) {
  const counts = new Map();
  (rows || []).forEach(row => {
    const name = chatName(row);
    counts.set(name, (counts.get(name) || 0) + 1);
  });
  return new Set([...counts].filter(([, count]) => count > 1).map(([name]) => name));
}
function chatDisambiguation(row) {
  const started = row.started_at
    ? new Date(row.started_at).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    : '';
  return [started ? `started ${started}` : '', row.session_short || shortSessionId(row.session_id)].filter(Boolean).join(' · ');
}

function healthRank(row, waiting) {
  // "Which one needs you first" -- so a session that is literally waiting on
  // your input outranks a bigger one that is still making progress. Size was
  // the only key here, which answered "which is worst" instead: a session
  // blocked on a question you have not seen is the one that cannot continue
  // without you, whatever its per-turn number.
  //
  // Then red outranks green, and within each group the bigger per-turn number
  // leads. Red is the same test the meter's tone uses: at the window, or the
  // session's biggest prompt no longer fits in what is left. Ranking on the
  // window alone put a red Haiku row with 40K left below a green 1M row at
  // 300K, because 300K is bigger.
  const chart = row.chart || {};
  const limit = chart.context_window_n || Infinity;
  const latest = chart.latest_turn_tokens_n || 0;
  const red = latest >= limit || chart.next_prompt_may_not_fit;
  return [waiting && waiting.has(row.session_id) ? 1 : 0, red ? 1 : 0, latest];
}
/* Why this row sits where it does.
 *
 * The ranking is three keys deep and none of them were visible: a reader saw
 * an order and had to trust it. Each reason states the key that actually put
 * the row here, in the same precedence the sort uses, so the explanation
 * cannot drift from the ordering it explains.
 */
function healthReason(row, waitingById) {
  const entry = waitingById && waitingById.get(row.session_id);
  if (entry) {
    const mins = Math.round((entry.idle_seconds || 0) / 60);
    return mins >= 1 ? `Waiting on you for ${mins}m.` : 'Waiting on you.';
  }
  // A commit landed and most of the replay predates it: the one moment context
  // size has an action attached, and it outranks the room reading, which says
  // how much space is left but not when to act on it.
  const compact = row.compact;
  // The card charts the project's worst live session (the worst of all when none
  // is live); the nudge is for the one
  // being typed into. When they differ the sentence names which -- by the
  // title the user gave it where the tool records one.
  const compactName = compact ? (compact.title || compact.session_short || compact.session_id) : '';
  const whose = compact && compact.session_id && compact.session_id !== row.session_id
    ? ` In the live session ${esc(compactName)}:` : '';
  // A compaction under way is a fact about the log, and it outranks the
  // nudge: the command has been typed, or the boundary written, and the
  // sentence says which, so the card never asks for a thing already done.
  if (compact && compact.stage === 'compacting') {
    return `<b>Compacting${compact.session_id !== row.session_id ? ` ${esc(compactName)}` : ''}.</b> ${esc(compact.reason)}`;
  }
  if (compact && compact.stage === 'compacted') {
    return `<b>Compacted${compact.session_id !== row.session_id ? ` ${esc(compactName)}` : ''}.</b> ${esc(compact.reason)}`;
  }
  if (compact && compact.stage === 'confirmed') {
    const before = compact.before_shed_label ? `${esc(compact.before_shed_label)} → ` : '';
    const after = compact.after_shed_label || compact.latest_label;
    return `<b>Compacted: ${before}${esc(after)} per turn.</b>${whose} The receipt closed with the real number.`;
  }
  if (compact && compact.actionable && !compact.deferred) {
    return `<b>${esc(compact.dead_label)} of this turn's ${esc(compact.latest_label)} predates commit ${esc(compact.sha_short)}.</b>${whose}`
      + ` Estimated context after compaction: ${esc(compact.after_label)}; actual size may differ.`;
  }
  // Everything below waiting is a pressure verdict, and runwayVerdict is where
  // that is computed. Restating it here would be a second place the deadline
  // is worked out, which is the defect test_the_runway_deadline_is_computed_in
  // _one_place exists to stop -- and the two would drift.
  const verdict = runwayVerdict(row.chart);
  if (verdict) return `<b>${esc(verdict.headline)}</b> &mdash; ${esc(verdict.detail)}`;
  const latest = (row.chart || {}).latest_turn_tokens_n || 0;
  return latest ? `Highest per-turn here at ${esc(row.latest_turn_tokens)}.` : '';
}
/* Kept through the lead card's removal because they still have callers, not by
 * accident: headroomLabel is read by the ranked row, and healthFacts moved to
 * the drawer with the rest of the diagnosis.
 * healthActionButton and runHealthAction did not survive -- the ranked row
 * branches on can_handoff where the button is written, so the indirection was
 * carrying nothing. */
function healthFacts(row) {
  const chart = row.chart || {};
  const peakIsHistoric = chart.peak_turn_tokens_n > chart.latest_turn_tokens_n * 1.05;
  // Read by the session drawer: Watch ranks, the drawer diagnoses.
  // Two scopes used to run together in one dot-separated list, so "68% replay"
  // (the charted session) and "10 sessions" (the whole project) read as one
  // measurement. The drawer is opened for one session, so the
  // numbers have to say which of them is about the project it sits in.
  const session = [
    // The input to the red rule, so a reader can check it against the room left.
    chart.largest_prompt_growth_n ? `biggest prompt ${compactTokens(chart.largest_prompt_growth_n)}` : '',
    peakIsHistoric ? `peak ${row.peak_turn_tokens}` : '',
    row.bloat_measurable ? `${row.bloat_label} replay` : '',
    row.bloat_measurable ? `${row.replayed_cost_label} on replay` : '',
  ].filter(Boolean).join(' \u00b7 ');
  const project = [
    `${row.session_count} session${row.session_count === 1 ? '' : 's'}`,
    row.critical_sessions ? `${row.critical_sessions} critical` : '',
  ].filter(Boolean).join(' \u00b7 ');
  // Returned as groups rather than one joined string so the strip can only
  // ever break between the two scopes. Squeezed into a narrow column it broke
  // mid-phrase -- the defect that put "session . 1 critical" on a line of its
  // own -- and splitting the scopes is pointless if a wrap can still put half
  // of one underneath the other.
  return [
    session ? `this session: ${session}` : '',
    project ? `${session ? '\u2014 ' : ''}this project: ${project}` : '',
  ].filter(Boolean);
}

function headroomLabel(chart) {
  // The same room roomVerdict states in the reason beside it, as one short
  // figure. Measured, so it needs no cap: the capped "40+ turns" it replaced
  // read the same on a session at 86% of its window as on one at 5%.
  const limit = chart && chart.context_window_n;
  const latest = (chart && chart.latest_turn_tokens_n) || 0;
  if (!limit) return { big: compactTokens(latest), sub: 'per turn, window unknown' };
  if (latest >= limit) return { big: 'No room', sub: 'at the context window' };
  return { big: `${compactTokens(limit - latest)} left`, sub: `of ${compactTokens(limit)}` };
}
function healthRow(row, waitingById, index, sharedNames) {
  const reason = healthReason(row, waitingById);
  const room = headroomLabel(row.chart);
  const project = String(row.project_full || '');
  const quieted = row.fresh_start_quiet || row.actionable === false;
  // Fresh Start is a different action from opening the session, so it stops the
  // click reaching the row underneath it.
  // A compaction outranks the Fresh Start quiet: the quiet is about Fresh
  // Start for this project, and this is a different action on a live session.
  // actionable is recommend at the nudge stage only: once the log shows the
  // compaction typed or written, the buttons go and the reason says why.
  const compact = row.compact && row.compact.actionable && !row.compact.deferred ? row.compact : null;
  // The command carries the commit subject, which can hold any character --
  // a double quote in it ends an inline onclick attribute mid-expression. So
  // it is never inlined: the button's title holds it (attribute-escaped) and
  // the handler reads it back from there.
  const action = compact
    ? `<button class="btn-primary" onclick="event.stopPropagation(); openCompactReview(${esc(jsArg(compact.session_id))})">Review compact</button>
        <button class="btn-quiet" onclick="event.stopPropagation(); deferCompact(${esc(jsArg(compact.session_id))}, ${esc(jsArg(compact.sha))})">Later</button>`
    : quieted
    ? '<button class="btn-quiet" disabled title="Quieted for this project; evidence remains visible here.">Quieted 48h</button>'
    : row.can_handoff
      ? `<button class="btn-primary" onclick="event.stopPropagation(); startFreshFromBubble(${jsArg(row.session_id)})">Fresh Start</button>
        <button class="btn-quiet" onclick="event.stopPropagation(); continueFreshStartProject(${jsArg(row.session_id)}, ${jsArg(project)})">Continue 48h</button>
        <button class="btn-quiet" onclick="event.stopPropagation(); snoozeFreshStartProject(${jsArg(project)}, this)">Snooze 48h</button>`
    : `<button class="btn-quiet" onclick="event.stopPropagation(); selectSession('${esc(row.session_id)}')">Review</button>`;
  // The whole row opens the session: the reason and the numbers are as much a
  // description of it as the title is, and a target the width of the card is
  // easier to hit than a phrase inside it.
  //
  // A div rather than a button, because it contains buttons and that nesting is
  // invalid -- the old lead card was a div for the same reason. The div carries
  // the click for the mouse; the title stays a real button so the row is still
  // reachable and announced by keyboard, which a div with an onclick is not.
  // The title carries no handler of its own -- activating it, by mouse or by
  // Enter, bubbles to the row, so there is one handler rather than two that
  // could come to differ. No role on the row: it would announce a button
  // containing buttons.
  //
  // The row carries rank, severity and one reason, and nothing else. Inferred
  // intent, the context a Fresh Start would carry, the meter and the facts
  // strip all still render -- in the drawer this row opens. Watch answers
  // "which one first"; the drawer answers "what is going on in it".
  return `<div class="health-rank-row${quieted ? ' muted-card' : ''}" data-project-full="${esc(project)}" data-fresh-start-actionable="${quieted ? 'false' : 'true'}"
    data-session="${esc(row.session_id)}" onclick="selectSession(this.dataset.session)">
    <span class="rank-n">${index + 1}</span>
    <span class="rank-dot ${esc(row.severity)}"></span>
    <span class="rank-main">
      <span class="rank-who">
        <button class="link-inline rank-title" type="button" title="${esc(row.session_id)}">${esc(chatName(row))}</button>
        ${sharedNames && sharedNames.has(chatName(row)) ? `<span class="rank-id">${esc(chatDisambiguation(row))}</span>` : ''}
      </span>
      ${row.session_title ? `<span class="rank-why">${esc(healthProjectName(row))} &middot; ${esc(row.tool || 'unknown tool')}</span>` : ''}
      ${reason ? `<span class="rank-why">${reason}</span>` : ''}
      ${row.session_count > 1
        // A live session is charted ahead of a worse one that has ended, so
        // "under most pressure" is only true across the whole project when
        // nothing is live. Say which comparison the pick won.
        ? `<span class="rank-why">${esc(row.session_count)} sessions here; this is the ${row.charted_because_live ? 'live one' : 'one'} under most pressure.</span>`
        : ''}
    </span>
    <span class="rank-trend" data-trend="${esc(row.session_id)}"></span>
    <span class="rank-room">${esc(room.big)}</span>
    <span class="rank-act">${action}</span>
  </div>`;
}
function renderContextHealth(rows, statusArg, presence) {
  const status = arguments.length > 1 ? arguments[1] : 'ready';
  rows = rows || [];
  // Keyed by session so the rank and the reason read the same source; a second
  // list here would be a second thing to keep in step with presence.
  const waitingById = new Map(
    (((presence || {}).sessions) || [])
      .filter(entry => entry.state === 'waiting')
      .map(entry => [entry.session_id, entry]));
  if (status === 'pending') return '<div class="loading">Checking context health and handoff opportunities...</div>';
  if (!rows.length) return '<div class="empty">No active context-health warnings. AIWatcher will surface bloat, stale sessions, and handoff opportunities here.</div>';
  const ranked = rows.slice().sort((a, b) => {
    const keys = new Set(waitingById.keys());
    const ar = healthRank(a, keys), br = healthRank(b, keys);
    return br[0] - ar[0] || br[1] - ar[1] || br[2] - ar[2];
  });
  // Every row offering Fresh Start belongs to "all". Restricting this to
  // warning/critical rows made the button quiet two projects while five rows
  // still offered the action.
  const snoozable = ranked.filter(row => row.can_handoff && row.actionable !== false && !row.fresh_start_quiet && row.project_full);
  const snoozableProjects = [...new Set(snoozable.map(row => String(row.project_full || '')).filter(Boolean))];
  const batch = snoozableProjects.length > 1
    ? `<div class="health-batch"><button class="btn-quiet" data-projects="${esc(JSON.stringify(snoozableProjects))}" onclick="snoozeVisibleFreshStartProjects(this)">Snooze all 48h</button></div>`
    : '';
  // healthFacts carried these per project, under a card that no longer exists.
  // The severity counts are the part that was not already on Home's facts row,
  // and they belong at the top of the list they describe.
  const critical = ranked.filter(r => r.severity === 'critical').length;
  const warning = ranked.filter(r => r.severity === 'warning').length;
  const tally = [critical ? `${critical} critical` : '', warning ? `${warning} warning` : '']
    .filter(Boolean).join(' \u00b7 ');
  const head = tally
    ? `<div class="health-tally"><span class="health-severity ${critical ? 'critical' : 'warning'}">${esc(tally)}</span></div>`
    : '';
  const sharedNames = duplicateChatNames(ranked);
  return `<div class="health-stack">${head}${batch}${ranked.map((row, i) => healthRow(row, waitingById, i, sharedNames)).join('')}</div>`;
}
function coverageGate(row) {
  // The gate column answers "is anything intercepted before it runs", which is
  // a different question from how much history exists. Derived from the status
  // rather than the prose, so it cannot disagree with the pill beside it.
  const map = {
    automatic: ['Automatic', 'automatic'],
    // Not the same as unverified: the hook had recent work on this surface to
    // fire for and did not, so saying "Unknown" would understate it.
    silent: ['Not firing', 'not_detected'],
    limited: ['Unverified', 'unverified'],
    unverified: ['Unverified', 'unverified'],
    companion: ['Companion only', 'companion'],
    not_detected: ['Not detected', 'not_detected'],
    unsupported: ['Not supported', 'unsupported'],
  };
  const [label, cls] = map[row.status] || ['Unknown', 'unverified'];
  return `<span class="coverage-status ${esc(cls)}">${esc(label)}</span>`;
}
function commandProtection(row) {
  const clsMap = {
    block: 'automatic',
    verify_host: 'unverified',
    warn_observe: 'companion',
    observe_only: 'limited',
    manual: 'companion',
    unsupported: 'unsupported',
    not_detected: 'not_detected',
  };
  const cls = clsMap[row.command_protection] || 'unverified';
  return `<span class="coverage-status ${esc(cls)}">${esc(row.command_protection_label || 'Unknown')}</span>
    ${row.command_protection_detail ? `<span class="cell-note">${esc(row.command_protection_detail)}</span>` : ''}`;
}
function renderCoverage(rows) {
  if (!rows.length) return '<div class="empty">Coverage could not be determined on this machine.</div>';
  return `<div class="table-wrap"><table class="coverage-table">
    <thead><tr>
      <th>Tool</th><th>Coverage</th><th>Prompt</th><th>Command</th><th class="num">Sessions</th><th>Next</th>
    </tr></thead>
    <tbody>${rows.map(row => `<tr>
      <td>
        <strong>${esc(row.label)}</strong>
        ${row.detail ? `<span class="cell-note">${esc(row.detail)}</span>` : ''}
      </td>
      <td>
        <span class="coverage-status ${esc(row.status)}">${esc(row.status_label)}</span>
        ${row.history ? `<span class="cell-note">${esc(row.history)}</span>` : ''}
      </td>
      <td>${coverageGate(row)}</td>
      <td>${commandProtection(row)}</td>
      <td class="num">${esc(row.session_count)}</td>
      <td><span class="cell-note">${esc(row.action || '')}</span></td>
    </tr>`).join('')}</tbody>
  </table></div>
  <p class="receipt-note coverage-legend">
    <strong>Protection:</strong> <b>Automatic</b> is intercepted when the tool invokes its hook.
    <b>Unverified</b> means history is visible but interception has not been proven on this exact
    surface. <b>Companion only</b> means AIWatcher can help, but is not intercepting directly.
    <b>Warn + observe</b> means prompt intent can be steered before work and command evidence can
    be reported afterwards, but commands are not blocked before execution.
    <b>Not detected</b> and <b>Not supported</b> claim nothing.
  </p>`;
}

// Panels are rebuilt wholesale on every data refresh. An open <details> is not
// closed by that -- it is thrown away and replaced by fresh markup that starts
// shut -- so a block opened for reading survives about REFRESH_VISIBLE_MS and
// then shuts itself. Identify each block well enough to carry the user's
// open/closed choice across the rebuild.
const openDetailsByPanel = new Map();
function detailsStateEntries(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return [];
  const seen = new Map();
  const entries = [];
  for (const node of root.querySelectorAll('details')) {
    const attr = name => (typeof node.getAttribute === 'function' ? node.getAttribute(name) : null);
    let base = attr('data-details-key') || '';
    if (!base) {
      const summary = typeof node.querySelector === 'function' ? node.querySelector('summary') : null;
      // Digits collapse so a count that ticks -- "Inspect 2 exact sessions" --
      // still matches itself once the number moves.
      const label = String((summary && summary.textContent) || '')
        .replace(/\d+/g, '#').replace(/\s+/g, ' ').trim().slice(0, 80);
      // Five cards can each carry a "More evidence" block; what separates them
      // is the card they sit in, not their own markup.
      let scope = '';
      for (let el = node.parentElement; el && el !== root; el = el.parentElement) {
        const own = typeof el.getAttribute === 'function'
          ? (el.getAttribute('data-optimize-id') || el.getAttribute('data-candidate') || el.getAttribute('data-session'))
          : null;
        const id = own || el.id;
        if (id) { scope = String(id); break; }
      }
      base = `${scope}|${label}`;
    }
    // Blocks that still collide fall back to their order, which is the most
    // that can honestly be known about them.
    const seq = (seen.get(base) || 0) + 1;
    seen.set(base, seq);
    entries.push({ node, key: `${base}#${seq}` });
  }
  return entries;
}
function setPanelHtml(node, html) {
  if (!node) return;
  const panelKey = node.id || node;
  const before = detailsStateEntries(node);
  // A panel mid-rebuild renders a status line with no blocks in it at all.
  // Reading "nothing is open" off that would throw the choice away a second
  // before the evidence returns, so only a render that actually has blocks
  // updates what is remembered.
  if (before.length) {
    const open = new Set();
    for (const entry of before) if (entry.node.open) open.add(entry.key);
    if (open.size) openDetailsByPanel.set(panelKey, open);
    else openDetailsByPanel.delete(panelKey);
  }
  node.innerHTML = html;
  const remembered = openDetailsByPanel.get(panelKey);
  if (!remembered || !remembered.size) return;
  for (const entry of detailsStateEntries(node)) if (remembered.has(entry.key)) entry.node.open = true;
}
function mountAiAssistSettings(node, status) {
  setPanelHtml(node, renderAiAssistSettings(status));
}
function renderAiAssistSettings(status) {
  const s = status || {};
  const c = s.config || {};
  const mode = c.mode || 'off';
  const provider = c.provider || (mode === 'off' ? 'none' : 'auto');
  const localProviders = s.local_providers || [];
  const cloudProviders = s.cloud_providers || [];
  const storedKeys = c.stored_keys || s.stored_keys || {};
  const enabledWorkflows = Array.isArray(c.enabled_workflows) ? c.enabled_workflows : [];
  const firstLocal = localProviders.find(row => row.available);
  const cloudById = id => cloudProviders.find(row => row.id === id) || {};
  const providerDetail = id => {
    const row = [...localProviders, ...cloudProviders].find(item => item.id === id);
    return row ? row.detail : '';
  };
  const providerOptions = [
    { id: 'none', label: 'No provider', modes: ['off'], detail: 'AIWatcher will use local deterministic rules.', secretEnv: '' },
    { id: 'auto', label: 'Auto-detect local runtime', modes: ['local'], detail: 'AIWatcher chooses from detected local providers.', secretEnv: '' },
    { id: 'ollama', label: 'Ollama', modes: ['local'], detail: providerDetail('ollama') || 'Local model runtime.', secretEnv: '' },
    { id: 'lmstudio', label: 'LM Studio', modes: ['local'], detail: providerDetail('lmstudio') || 'Local OpenAI-compatible runtime.', secretEnv: '' },
    { id: 'llama_cpp', label: 'llama.cpp', modes: ['local'], detail: providerDetail('llama_cpp') || 'Local OpenAI-compatible runtime.', secretEnv: '' },
    { id: 'openai', label: 'OpenAI', modes: ['cloud'], detail: providerDetail('openai') || 'Paste an OpenAI API key below.', secretEnv: 'OPENAI_API_KEY', keyFound: !!cloudById('openai').available, keyConfigured: !!cloudById('openai').configured || !!storedKeys.openai, checkStatus: cloudById('openai').check_status || 'missing' },
    { id: 'anthropic', label: 'Claude', modes: ['cloud'], detail: providerDetail('anthropic') || 'Paste a Claude API key below.', secretEnv: 'ANTHROPIC_API_KEY', keyFound: !!cloudById('anthropic').available, keyConfigured: !!cloudById('anthropic').configured || !!storedKeys.anthropic, checkStatus: cloudById('anthropic').check_status || 'missing' },
    { id: 'openai_compatible', label: 'Custom endpoint', modes: ['cloud'], detail: providerDetail('openai_compatible') || 'Paste the key and endpoint URL below.', secretEnv: 'AIWATCHER_AI_API_KEY', keyFound: !!cloudById('openai_compatible').available, keyConfigured: !!cloudById('openai_compatible').configured || !!storedKeys.openai_compatible, checkStatus: cloudById('openai_compatible').check_status || 'missing' },
  ];
  const providerSelectOptions = providerOptions.map(row => {
    const hidden = !row.modes.includes(mode) ? ' hidden' : '';
    return `<option value="${esc(row.id)}" data-modes="${esc(row.modes.join(','))}" data-detail="${esc(row.detail || '')}" data-secret-env="${esc(row.secretEnv || '')}" data-key-found="${row.keyFound ? '1' : '0'}" data-key-configured="${row.keyConfigured ? '1' : '0'}" data-check-status="${esc(row.checkStatus || '')}" ${provider === row.id ? 'selected' : ''}${hidden}>${esc(row.label)}</option>`;
  }).join('');
  const currentProvider = providerOptions.find(row => row.id === provider) || providerOptions[0];
  const keySaved = mode === 'cloud' && !!storedKeys[provider];
  const showProvider = mode !== 'off';
  const showApiKey = mode === 'cloud';
  const showEndpoint = mode !== 'off' && provider === 'openai_compatible';
  const keyPlaceholder = keySaved ? 'Saved locally. Paste a new key to replace it.' : 'Paste API key';
  const workflowSummary = (s.workflows || [])
    .filter(row => enabledWorkflows.includes(row.id) && row.priority !== 'later')
    .map(row => esc(row.label))
    .join(' and ');
  const workflowRows = (s.workflows || []).filter(row => row.priority !== 'later');
  const workflowChecks = workflowRows.length
    ? `<div class="ai-assist-workflows" role="group" aria-label="AI Assist workflows">
        <strong>Use AI Assist for</strong>
        ${workflowRows.map(row => `<label class="workflow-check-row">
          <input type="checkbox" value="${esc(row.id)}" data-ai-assist-workflow ${enabledWorkflows.includes(row.id) ? 'checked' : ''}>
          <span><b>${esc(row.label)}</b><small>${esc(row.reason || '')} ${esc(row.cost_hint || '')}</small></span>
        </label>`).join('')}
      </div>`
    : '';
  return `<div class="ai-assist-simple mode-${esc(mode)}">
    <div class="ai-assist-status ${s.ready ? 'ready' : 'needs-setup'}">
      <div>
        <strong>${esc(s.active_label || 'Local rules only')}</strong>
        <span>${esc(s.setup_hint || 'No model calls happen from Settings.')}</span>
      </div>
      <span class="status-pill">${esc(s.status_label || 'Off')}</span>
    </div>

    <div class="ai-assist-mode-grid" role="group" aria-label="AI Assist mode">
      <button class="ai-assist-mode-card rules ${mode === 'off' ? 'selected' : ''}" data-ai-assist-mode="off" data-ai-assist-provider="none" type="button">
        <strong>Local rules</strong>
        <span>Best default. No keys, model calls, or extra spend.</span>
      </button>
      <button class="ai-assist-mode-card local ${mode === 'local' ? 'selected' : ''}" data-ai-assist-mode="local" data-ai-assist-provider="${esc((firstLocal && firstLocal.id) || 'auto')}" type="button">
        <strong>Local model</strong>
        <span>Use detected local runtimes for smarter briefs.</span>
      </button>
      <button class="ai-assist-mode-card cloud ${mode === 'cloud' ? 'selected' : ''}" data-ai-assist-mode="cloud" data-ai-assist-provider="openai" type="button">
        <strong>Cloud key</strong>
        <span>Paste an OpenAI or Claude key for confirmed AI Assist runs.</span>
      </button>
    </div>

    <input id="aiAssistMode" type="hidden" value="${esc(mode)}">

    <form class="ai-assist-fields" id="aiAssistSettingsForm" onsubmit="event.preventDefault(); saveAiAssistSettings();">
      <div class="ai-assist-provider-row" id="aiAssistProviderRow" ${showProvider ? '' : 'hidden'}>
        <label><span class="label">Provider</span><select id="aiAssistProvider" data-ai-assist-provider>${providerSelectOptions}</select></label>
        <p id="aiAssistProviderHint" class="receipt-note">${esc(currentProvider.detail || '')}</p>
      </div>

      <label id="aiAssistApiKeyRow" ${showApiKey ? '' : 'hidden'}><span class="label">API key</span><input id="aiAssistApiKey" type="password" autocomplete="off" value="" placeholder="${esc(keyPlaceholder)}"></label>
      <input id="aiAssistClearKey" type="hidden" value="0">
      <p id="aiAssistKeyStatus" class="receipt-note" ${showApiKey ? '' : 'hidden'}>${keySaved ? 'Key saved locally. Leave blank to keep it, or paste a new key to replace it.' : 'Paste once. AIWatcher stores it locally and redacts it from the UI/API.'}</p>

      <div id="aiAssistSetupBox" class="ai-assist-setup-box">
        <div>
          <strong id="aiAssistSetupTitle">No setup needed</strong>
          <p id="aiAssistSetupCopy">Save keeps AIWatcher on local rules. No provider, key, or model call is used.</p>
        </div>
        <button id="aiAssistForgetKey" class="btn-quiet" onclick="clearAiAssistSavedKey()" type="button" ${keySaved ? '' : 'hidden'}>Forget key</button>
      </div>

      <label id="aiAssistBaseUrlRow" ${showEndpoint ? '' : 'hidden'}><span class="label">Endpoint URL</span><input id="aiAssistBaseUrl" value="${esc(c.base_url || '')}" placeholder="OpenAI-compatible /v1 endpoint"></label>

      <details class="ai-assist-advanced">
        <summary>Advanced options</summary>
        <label><span class="label">Model, optional</span><input id="aiAssistModel" value="${esc(c.model || '')}" placeholder="Leave blank for provider default"></label>
        <label><span class="label">Daily spend threshold for cloud mode</span><input id="aiAssistCap" type="number" min="0" step="0.01" value="${esc(c.max_daily_usd ?? 0.25)}"><span class="hint">New calls stop once recorded spend reaches this amount. One bounded call can cross it; cache hits remain available.</span></label>
        <label><span class="label">Source access</span><select id="aiAssistSourceAccess">
          <option value="metadata_only" ${c.source_access === 'metadata_only' ? 'selected' : ''}>Metadata only</option>
          <option value="prompt_opt_in" ${c.source_access === 'prompt_opt_in' ? 'selected' : ''}>Prompt text only after confirmation</option>
          <option value="source_opt_in" ${c.source_access === 'source_opt_in' ? 'selected' : ''}>Source files only after confirmation</option>
        </select></label>
        ${workflowChecks}
        <label class="check-row"><input id="aiAssistAutoFreshStart" type="checkbox" ${c.auto_compose_fresh_start ? 'checked' : ''}> Automatically compose Fresh Start handoffs</label>
        <p class="receipt-note">Uses one bounded model call after detailed evidence is ready, without the confirmation prompt even when "Ask before every AI Assist run" is on. Reopening unchanged evidence uses the cached result at no additional model cost.</p>
        <label class="check-row"><input id="aiAssistConfirm" type="checkbox" ${c.require_confirmation !== false ? 'checked' : ''}> Ask before every AI Assist run</label>
        <div class="ai-assist-provider-strip">
          ${localProviders.map(row => `<span class="provider-chip ${row.available ? 'ready' : ''}">${esc(row.label)}: ${esc(row.detail)}</span>`).join('')}
          ${cloudProviders.map(row => `<span class="provider-chip ${row.available ? 'ready' : ''}">${esc(row.label)}: ${esc(row.detail || (row.available ? 'key found' : row.secret_env))}</span>`).join('')}
        </div>
      </details>

      <div class="copy-row"><button class="btn-primary" type="submit">Save AI Assist settings</button></div>
      <p class="receipt-note">Used first for ${esc(workflowSummary || 'Fresh Start and Prompt Plan')}. Settings only saves configuration; workflows ask before using a model.</p>
    </form>

  </div>`;
}

function setAiAssistPreset(mode, provider) {
  aiAssistFormDirty = true;
  const modeEl = document.getElementById('aiAssistMode');
  const providerEl = document.getElementById('aiAssistProvider');
  if (modeEl) modeEl.value = mode;
  if (providerEl) providerEl.value = provider || (mode === 'off' ? 'none' : 'auto');
  updateAiAssistFormVisibility();
}

function updateAiAssistFormVisibility() {
  const modeEl = document.getElementById('aiAssistMode');
  const mode = (modeEl || {}).value || 'off';
  if (modeEl && !modeEl.value) modeEl.value = mode;
  const providerEl = document.getElementById('aiAssistProvider');
  const provider = providerEl ? providerEl.value : 'none';
  document.querySelectorAll('.ai-assist-mode-card').forEach(card => {
    const label = (card.textContent || '').toLowerCase();
    const selected = (mode === 'off' && label.includes('local rules'))
      || (mode === 'local' && label.includes('local model'))
      || (mode === 'cloud' && label.includes('cloud key'));
    card.classList.toggle('selected', selected);
  });
  if (providerEl) {
    Array.from(providerEl.options).forEach(option => {
      const modes = String(option.dataset.modes || '').split(',');
      option.hidden = !modes.includes(mode);
    });
    if (mode === 'off') {
      providerEl.value = 'none';
      providerEl.disabled = true;
    } else {
      providerEl.disabled = false;
      const selected = providerEl.selectedOptions[0];
      if (!selected || selected.hidden || providerEl.value === 'none') providerEl.value = 'auto';
    }
  }
  const currentProvider = providerEl ? providerEl.value : provider;
  const selectedOption = providerEl && providerEl.selectedOptions ? providerEl.selectedOptions[0] : null;
  const selectedSecret = selectedOption ? String(selectedOption.dataset.secretEnv || '') : '';
  const keyFound = selectedOption ? selectedOption.dataset.keyFound === '1' : false;
  const keyConfigured = selectedOption ? selectedOption.dataset.keyConfigured === '1' : false;
  const checkStatus = selectedOption ? String(selectedOption.dataset.checkStatus || '') : '';
  const baseUrlRow = document.getElementById('aiAssistBaseUrlRow');
  if (baseUrlRow) baseUrlRow.hidden = mode === 'off' || currentProvider !== 'openai_compatible';
  const apiKeyRow = document.getElementById('aiAssistApiKeyRow');
  if (apiKeyRow) apiKeyRow.hidden = mode !== 'cloud';
  const clearKey = document.getElementById('aiAssistClearKey');
  if (clearKey) clearKey.value = '0';
  const setupBox = document.getElementById('aiAssistSetupBox');
  const setupTitle = document.getElementById('aiAssistSetupTitle');
  const setupCopy = document.getElementById('aiAssistSetupCopy');
  const forgetKey = document.getElementById('aiAssistForgetKey');
  const keyStatus = document.getElementById('aiAssistKeyStatus');
  const apiKeyInput = document.getElementById('aiAssistApiKey');
  if (setupBox && setupTitle && setupCopy) {
    setupBox.classList.toggle('ready', mode === 'off' || (mode === 'cloud' && keyFound));
    setupBox.classList.toggle('needs-setup', mode !== 'off' && !(mode === 'cloud' && keyFound));
    if (mode === 'off') {
      setupTitle.textContent = 'No setup needed';
      setupCopy.textContent = 'Save keeps AIWatcher on local rules. No provider, key, or model call is used.';
      if (forgetKey) forgetKey.hidden = true;
      if (keyStatus) keyStatus.hidden = true;
    } else if (mode === 'local') {
      setupTitle.textContent = currentProvider === 'auto' ? 'Use the detected local runtime' : 'Use this local runtime';
      setupCopy.textContent = 'Save persists this choice. Start the local model runtime separately when AI Assist workflows need it.';
      if (forgetKey) forgetKey.hidden = true;
      if (keyStatus) keyStatus.hidden = true;
    } else {
      const secret = selectedSecret || 'OPENAI_API_KEY';
      const saved = keyConfigured && selectedOption && String(selectedOption.dataset.detail || '').includes('saved locally');
      if (checkStatus === 'failed') {
        setupTitle.textContent = 'Cloud key rejected';
        setupCopy.textContent = 'The provider rejected this key. Paste a replacement and save before using AI Assist.';
      } else if (checkStatus === 'verified') {
        setupTitle.textContent = 'Cloud key verified';
        setupCopy.textContent = 'AIWatcher can use this provider after confirmation and within your daily spend threshold.';
      } else if (keyConfigured) {
        setupTitle.textContent = 'Cloud key saved';
        setupCopy.textContent = 'AIWatcher will test this key on the next confirmed AI Assist run.';
      } else {
        setupTitle.textContent = 'Add API key';
        setupCopy.textContent = 'Paste a key and save. It stays local to this machine.';
      }
      if (forgetKey) forgetKey.hidden = !keyConfigured;
      if (keyStatus) {
        keyStatus.hidden = false;
        if (checkStatus === 'failed') {
          keyStatus.textContent = 'OpenAI/Claude did not accept the saved key. Paste a valid replacement; AIWatcher will not show the key again.';
        } else if (keyConfigured) {
          keyStatus.textContent = saved
            ? 'Key saved locally. Leave blank to keep it, or paste a new key to replace it.'
            : `${secret} is available in the environment.`;
        } else {
          keyStatus.textContent = 'Paste once. AIWatcher stores it locally and redacts it from the UI/API.';
        }
      }
      if (apiKeyInput) {
        apiKeyInput.placeholder = keyConfigured ? 'Saved. Paste a new key to replace it.' : 'Paste API key';
      }
    }
  }
  const providerRow = document.getElementById('aiAssistProviderRow');
  if (providerRow) providerRow.hidden = mode === 'off';
  const providerHint = document.getElementById('aiAssistProviderHint');
  if (providerHint && providerEl) {
    providerHint.textContent = mode === 'off'
      ? 'AIWatcher will use local deterministic rules.'
      : (selectedOption || {}).dataset?.detail || '';
  }
}

function clearAiAssistSavedKey() {
  const clearKey = document.getElementById('aiAssistClearKey');
  const apiKeyInput = document.getElementById('aiAssistApiKey');
  if (clearKey) clearKey.value = '1';
  if (apiKeyInput) apiKeyInput.value = '';
  saveAiAssistSettings();
}

async function saveAiAssistSettings() {
  const payload = {
    mode: document.getElementById('aiAssistMode').value,
    provider: document.getElementById('aiAssistProvider').value,
    api_key: document.getElementById('aiAssistApiKey').value,
    clear_api_key: document.getElementById('aiAssistClearKey').value === '1',
    model: document.getElementById('aiAssistModel').value,
    base_url: document.getElementById('aiAssistBaseUrl').value,
    max_daily_usd: Number(document.getElementById('aiAssistCap').value || 0),
    source_access: document.getElementById('aiAssistSourceAccess').value,
    require_confirmation: document.getElementById('aiAssistConfirm').checked,
    auto_compose_fresh_start: document.getElementById('aiAssistAutoFreshStart').checked,
    enabled_workflows: Array.from(document.querySelectorAll('[data-ai-assist-workflow]:checked')).map(node => node.value),
  };
  try {
    const res = await fetch('/api/ai-assist-config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const status = await res.json();
    if (!res.ok) throw new Error(status.error || 'save failed');
    aiAssistFormDirty = false;
    if (currentData) currentData.ai_assist = status;
    const mount = document.getElementById('aiAssistSettingsMount') || document.getElementById('aiAssistSettings');
    if (mount) mountAiAssistSettings(mount, status);
    updateAiAssistFormVisibility();
    showToast('AI Assist settings saved');
  } catch (error) {
    showToast(`Could not save AI Assist settings: ${error.message || 'unknown error'}`, 'error');
  }
}

function renderCompanionSettings(prefs) {
  const settings = prefs || {};
  const blockedSessions = settings.blocked_sessions !== false;
  const finishedExpanded = settings.finished_sessions === 'expanded';
  const freshStartContext = settings.fresh_start_context !== false;
  const batchFinished = settings.batch_finished_sessions !== false;
  const motionMode = ['quiet', 'standard', 'expressive'].includes(settings.motion_mode) ? settings.motion_mode : 'standard';
  return `<form class="ai-assist-fields" id="companionSettingsForm" onsubmit="event.preventDefault(); saveCompanionSettings();">
    <fieldset class="companion-motion"><legend>Motion</legend><div class="companion-motion-options">
      ${['quiet', 'standard', 'expressive'].map(mode => `<label><input type="radio" name="companionMotion" value="${mode}" ${motionMode === mode ? 'checked' : ''}><span>${mode[0].toUpperCase() + mode.slice(1)}</span></label>`).join('')}
    </div></fieldset>
    <label class="check-row"><input id="companionBlockedSessions" type="checkbox" ${blockedSessions ? 'checked' : ''}> Waiting-on-you work alerts in Companion</label>
    <label class="check-row"><input id="companionFreshStartContext" type="checkbox" ${freshStartContext ? 'checked' : ''}> Fresh Start context reviews in Companion</label>
    <label class="check-row"><input id="companionFinishedExpanded" type="checkbox" ${finishedExpanded ? 'checked' : ''}> Open Companion when a run becomes quiet</label>
    <label class="check-row"><input id="companionBatchFinished" type="checkbox" ${batchFinished ? 'checked' : ''}> Batch recently quiet runs</label>
    <div class="copy-row"><button class="btn-primary" type="submit">Save Companion settings</button></div>
  </form>`;
}

async function saveCompanionSettings() {
  const payload = {
    blocked_sessions: document.getElementById('companionBlockedSessions').checked,
    fresh_start_context: document.getElementById('companionFreshStartContext').checked,
    finished_sessions: document.getElementById('companionFinishedExpanded').checked ? 'expanded' : 'badge_only',
    batch_finished_sessions: document.getElementById('companionBatchFinished').checked,
    motion_mode: document.querySelector('input[name="companionMotion"]:checked')?.value || 'standard',
  };
  try {
    const res = await fetch('/api/companion-preferences', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const prefs = await res.json();
    if (!res.ok) throw new Error(prefs.error || 'save failed');
    if (currentData) currentData.companion_preferences = prefs;
    const mount = document.getElementById('companionSettingsMount');
    if (mount) mount.innerHTML = renderCompanionSettings(prefs);
    showToast('Companion settings saved');
  } catch (error) {
    showToast(`Could not save Companion settings: ${error.message || 'unknown error'}`, 'error');
  }
}

function renderDeliveryTracking(status) {
  const tracking = status || {};
  const enabled = tracking.enabled === true;
  const observed = Number(tracking.observed_repositories || 0);
  const tracked = Number(tracking.tracked_repositories || 0);
  const missing = (tracking.repositories || []).filter(row => row && !row.installed);
  const coverage = observed
    ? (tracking.discovery_truncated
      ? `${tracked} of ${observed} Git repositor${observed === 1 ? 'y' : 'ies'} configured in this batch`
      : `${tracked} of ${observed} observed Git repositor${observed === 1 ? 'y' : 'ies'} configured`)
    : 'No Git repository has appeared in observed session metadata yet';
  const failures = enabled && missing.length
    ? `<details class="aiw-details"><summary>${esc(missing.length)} repositor${missing.length === 1 ? 'y needs' : 'ies need'} attention</summary><div class="details-body"><ul>${missing.slice(0, 10).map(row => `<li><strong>${esc(row.checkout_path || 'Unknown checkout')}</strong>${row.detail ? `<br>${esc(row.detail)}` : ''}</li>`).join('')}</ul></div></details>`
    : '';
  const paused = !enabled && tracked
    ? `<p class="receipt-note"><strong>Automatic setup is paused; ${esc(tracked)} installed hook${tracked === 1 ? '' : 's'} remain active and can still record commits.</strong> Remove a repository hook with <code>aiwatcher uninstall-commit-hook --repo &lt;path&gt;</code>.</p>`
    : '';
  const deferred = tracking.discovery_truncated
    ? `<p class="receipt-note"><strong>Setup is processing repositories in bounded batches.</strong> ${esc(tracking.deferred_candidate_directories || 0)} older candidate director${Number(tracking.deferred_candidate_directories || 0) === 1 ? 'y is' : 'ies are'} deferred to later Companion or dashboard refreshes.</p>`
    : '';
  return `<div class="ai-assist-fields">
    <label class="check-row"><input id="deliveryTrackingEnabled" type="checkbox" ${enabled ? 'checked' : ''} onchange="setDeliveryTracking(this.checked)"> Automatically configure commit tracking for repositories seen in AI sessions</label>
    <p class="receipt-note"><strong>${esc(coverage)}.</strong> One repository hook covers every branch and linked worktree. Automatic setup uses only the standard hook location; custom or pre-existing hooks are left unchanged for review.</p>
    <p class="receipt-note">Configuration is not execution proof. A successful receipt records commit facts; exact session linkage still depends on the AI host exposing a session ID.</p>
    ${paused}
    ${deferred}
    ${failures}
  </div>`;
}

async function setDeliveryTracking(enabled) {
  const input = document.getElementById('deliveryTrackingEnabled');
  if (input) input.disabled = true;
  const mount = document.getElementById('deliveryTrackingMount');
  if (mount) mount.innerHTML = `<div class="empty">${enabled ? 'Configuring observed repositories...' : 'Stopping automatic setup...'}</div>`;
  try {
    const response = await fetch('/api/delivery-tracking', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: Boolean(enabled) }),
    });
    const status = await response.json();
    if (!response.ok || status.error) throw new Error(status.error || 'save failed');
    if (currentData) currentData.delivery_tracking = status;
    if (mount) mount.innerHTML = renderDeliveryTracking(status);
    showToast(enabled ? 'Automatic delivery tracking enabled' : 'Automatic setup paused; installed hooks remain');
  } catch (error) {
    if (input) {
      input.disabled = false;
      input.checked = !enabled;
    }
    if (mount) mount.innerHTML = renderDeliveryTracking((currentData && currentData.delivery_tracking) || {});
    showToast(`Could not update delivery tracking: ${error.message || 'unknown error'}`, 'error');
  }
}

function renderSetup(rows) {
  if (!rows.length) return '<div class="empty">Setup checklist unavailable.</div>';
  return rows.map((row, index) => `<div class="coverage-card">
    <div class="coverage-head">
      <h3>${index + 1}. ${esc(row.title)}</h3>
      <span class="coverage-status ${esc(row.status)}">${esc(row.status)}</span>
    </div>
    <div class="coverage-detail">
      <div>${esc(row.why)}</div>
      <div><strong>Verify:</strong> run this, then refresh Settings. If no recent hook event appears, that surface is companion/history-only until proven otherwise.</div>
      <code>${esc(row.command)}</code>
      <button class="btn-quiet" data-command="${esc(row.command)}" onclick="copyText(this.dataset.command, 'Command copied')">Copy command</button>
    </div>
  </div>`).join('');
}
function costliestShare(event, session) {
  const total = Number(session.api_value_usd || 0);
  const part = Number(event.api_value_usd || 0);
  if (total <= 0 || part <= 0) return '';
  const pct = Math.round(part / total * 100);
  return pct >= 1 ? ` · ${pct}% of session cost` : '';
}
/* `weightKey` decides what the bar length means. Projects and models are asked
   about in money, so they stay on api_value_usd. Tools cannot be: a plan-based
   tool is priced at zero by design, so sizing its bar by dollars draws Codex and
   Cursor as empty stubs labelled $0.00 -- indistinguishable from a tool that was
   never opened, when the truth is that it was used and simply has no invoice.
   Tokens exist for every tool, so the tool bars are measured in those and show
   the dollar figure alongside rather than as the length. */
function bars(rows, valueKey = "api_value_label", kind = "project", weightKey = "api_value_usd") {
  if (!rows.length) return '<div class="empty">No local usage found for this window.</div>';
  const max = maxValue(rows, weightKey);
  return rows.map(row => {
    const weight = Number(row[weightKey] || 0);
    // Zero gets no bar at all. A 2% stub for something genuinely unused reads as
    // a small amount rather than as none.
    const width = weight > 0 ? Math.max(2, Math.round(weight / max * 100)) : 0;
    const id = encodeURIComponent(row.id || row.name);
    const click = kind === "project" ? `onclick="selectProject(decodeURIComponent(this.dataset.id))" data-id="${id}"` : "";
    // Both numbers, because neither works alone. A token count is not something
    // anyone can feel -- "354.7M" means nothing without an anchor -- so the
    // dollar figure leads wherever there is one. Where there is not, the tokens
    // lead and say why: plan-based, which is not the same as free or unused.
    const planBased = !row.detected_only && Number(row.tokens || 0) > 0 && Number(row.api_value_usd || 0) <= 0;
    let amount;
    if (row.detected_only) {
      amount = row.status_label || 'Detected';
    } else if (planBased) {
      amount = `${esc(row.tokens_label)}<span class="bar-note">plan-based</span>`;
    } else if (weightKey === "tokens" && row.tokens_label && row.api_value_label) {
      amount = `${esc(row.api_value_label)}<span class="bar-note">${esc(row.tokens_label)} tokens</span>`;
    } else {
      amount = esc(row[valueKey]);
    }
    // `amount` carries markup, so it is interpolated raw below -- every value
    // inside it is escaped individually above.
    return `<div class="bar-row ${kind === "project" ? "clickable" : ""}" title="${esc(row.name)}" ${click}>
      <div class="bar-label">${esc(kind === "project" ? projectName({ project_full: row.name }) : (row.short_name || row.name))}${kind === "project" && row.health ? ` ${healthPill(row.health)}` : ''}</div>
      <div class="bar-shell"><div class="bar" style="width:${width}%"></div></div>
      <div class="amount">${amount}</div>
    </div>`;
  }).join('');
}
function miniStats(totals) {
  return `<div class="mini-grid">
    <div class="mini"><span class="label">Sessions</span><strong>${esc(totals.sessions)}</strong></div>
    <div class="mini"><span class="label">API value</span><strong>${esc(totals.api_value)}</strong></div>
    <div class="mini"><span class="label">Tokens</span><strong>${esc(totals.tokens)}</strong><span class="mini-note">${esc(totals.tokens_scope_label || 'Session totals')}</span></div>
    <div class="mini"><span class="label">Tool calls</span><strong>${esc(totals.tool_calls)}</strong></div>
  </div>`;
}
function renderProjectSessionRow(s) {
  return `<tr class="clickable" onclick="selectSession('${s.session_id}')">
    <td>${esc(s.tool)}</td><td>${esc(s.model)}</td><td>${sessionStatePill(s.state)} ${outcomeEvidencePill(s)}</td><td title="${esc(s.tokens_scope_label || 'Session total')}">${esc(s.tokens_label)}<span class="match-note">${esc(s.tokens_scope_label || 'Session total')}</span></td><td><button class="row-action">Review</button></td>
  </tr>`;
}
async function selectProject(project) {
  const token = openDrawer('Project detail');
  setDrawerContent('<div class="loading">Loading project activity...</div>');
  const days = document.getElementById('days').value;
  const res = await fetch(`/api/project?days=${days}&project=${encodeURIComponent(project)}`);
  const data = await res.json();
  if (!isCurrentDrawer(token)) return;
  document.getElementById('drawerTitle').textContent = data.project_short || 'Project detail';
  setDrawerContent(`<section class="detail-section"><h2>${esc(data.project_short)}</h2>
    ${miniStats(data.totals)}
    <div class="verdict-card ${data.health && data.health.status === 'critical' ? 'high' : ''}">
      <h3>${healthPill(data.health)} ${esc(data.health ? data.health.reason : 'Review recent local sessions before optimizing.')}</h3>
      <p>The right next action is to review the sessions driving this project, then mark outcomes or create a handoff before continuing broad work.</p>
    </div>
    </section><section class="detail-section"><h3>Models used</h3>
    ${bars(data.models, "api_value_label", "model")}
    </section><section class="detail-section"><h3>Tools used</h3>
    ${bars(data.tools, "api_value_label", "tool")}
    </section><section class="detail-section"><h3>Recent sessions</h3>
    <div class="table-wrap"><table><thead><tr><th>Tool</th><th>Model</th><th>Status</th><th>Tokens</th><th></th></tr></thead>
      <tbody>${data.sessions.map(renderProjectSessionRow).join('')}</tbody></table></div></section>`);
}
function renderSessionHero(s) {
  const actions = s.actions || [];
  const action = actions.find(item => item.primary) || actions[0] || null;
  const runtime = s.runtime_attachment || {};
  const outcomeLabel = s.internal_review ? 'Developer outcome not applicable' : s.outcome ? `Outcome: ${s.outcome}` : 'Outcome not marked';
  const evidence = confidenceLabel(s);
  // The hero used to be a four-fact grid restating the next step, the return
  // target and more, each of which has its own section below it -- three
  // quarters of a screen of letterhead before the drawer said anything. What is
  // left is the identity and the pair of numbers that are read together: how
  // much this session used, and what that came to.
  return `<section class="session-hero">
    <h2 class="session-title">${esc(s.title || s.project_short || s.project || 'Session')}</h2>
    <p class="session-meta">${s.title ? `${esc(s.project_short || s.project || 'unknown project')} · ` : ''}${esc(s.tool || 'unknown tool')} · ${esc(s.model || 'unknown model')}</p>
    ${renderIdentityStrip(s, runtime, s.source_path)}
    <div class="session-hero-status">${s.internal_review ? '<span class="pill">Internal approval review · host metadata</span>' : ''}${sessionStatePill(s.state)}<span class="pill">${esc(outcomeLabel)}</span><span class="confidence-chip ${esc(evidence.tone)}">${esc(evidence.label)}</span></div>
  </section>`;
}
function renderSessionUsageTotals(s) {
  return `    <div class="session-hero-pressure">
      <span>${esc(s.tokens_scope_label || 'Session total')}</span><strong>${esc(s.tokens_label || '—')}</strong>
      <em>${esc(s.api_value || '—')} API-equivalent</em>
    </div>
`;
}
function openUsageEvidence() {
  const panel = document.getElementById('usageEvidence');
  if (!panel) return;
  panel.open = true;
  panel.scrollIntoView({ block: 'start' });
}
function openOutcomeReview() {
  const panel = document.getElementById('outcomePanel');
  if (!panel) return;
  panel.open = true;
  panel.scrollIntoView({ block: 'center' });
}
function renderSessionSummary(s, label = 'Loading detailed evidence...') {
  return `<div class="session-review-shell">${renderSessionHero(s)}${renderSessionActions(s)}
    ${renderFreshStartCompletion(s)}
    <div class="ai-loading-panel" aria-live="polite"><div><strong>${esc(label)}</strong><p>Checking the selected session; historical totals alone do not establish a live warning.</p></div></div>
  </div>`;
}
function renderFreshStartCompletion(s) {
  const completion = s.fresh_start_completion || null;
  if (!completion) return '';
  const completed = completion.status === 'completed';
  const possible = completion.status === 'possible_followup';
  // The window closed with nothing observed: settled, but not proof either way.
  const closed = completion.status === 'window_closed';
  const nextButton = completed && completion.next_session_id
    ? `<button class="btn-primary" onclick="selectSession('${esc(completion.next_session_id)}')">Open follow-up</button>`
    : '';
  return `<section class="detail-section recommended-action action-composer settled fresh-start-completion">
    <div class="action-composer-head">
      <h3>${completed ? 'Completed' : (possible ? 'Needs confirmation' : (closed ? 'Window closed' : 'In progress'))}</h3>
      <strong>${esc(completion.label || (completed ? 'Fresh Start completed' : 'Fresh Start proof pending'))}</strong>
      <p>${esc(completion.reason || '')}</p>
    </div>
    <div class="action-evidence">
      <span class="confidence-chip observed">receipt saved</span>
      ${completion.confidence ? `<span class="pill">${esc(completion.confidence)} confidence</span>` : ''}
    </div>
    <div class="action-buttons">${nextButton}<button class="btn-quiet" onclick="showView('receipts'); closeDrawer()">View receipt</button></div>
    <p class="tool-link-note">${completed ? 'This handoff has a confirmed follow-up. Any current context signal is checked separately.' : (closed ? 'The receipt stays readable as evidence that the brief was copied, but it is no longer an open to-do.' : 'The receipt remains open until an explicit follow-up link is available.')}</p>
  </section>`;
}
function renderSessionActions(s) {
  const review = s.review || {
    status: 'checking', title: 'Checking whether action is needed',
    reason: 'Rechecking this session before recommending a change.',
    benefit: 'The review will separate current context pressure from historical usage.',
  };
  const runtime = s.runtime_attachment || {};
  const status = review.status;
  const actionable = ['actionable', 'waiting'].includes(status);
  const ready = status !== 'checking';
  const origin = typeof location !== 'undefined' ? new URLSearchParams(location.search) : null;
  const fromCompanion = origin && origin.get('session') === s.session_id && origin.get('review') === 'context';
  const openAction = (s.actions || []).find(action => action.id === 'open_tool') || {};
  const returnButton = openAction.available
    ? `<button class="btn-quiet" onclick="returnToRuntime('${esc(s.session_id)}')">${esc(openAction.label || 'Open owning tool')}</button>` : '';
  return `<section class="detail-section recommended-action action-composer${actionable ? '' : ' settled'}" data-review-status="${esc(status)}">
    <div class="action-composer-head">
      <h3>${fromCompanion ? 'Why Companion brought you here' : 'Your next step'}</h3>
      <strong>${esc(review.title)}</strong>
      <p>${esc(review.reason)}</p>
    </div>
    ${review.observation ? `<p class="review-observation">${esc(review.observation)}</p>` : ''}
    <div class="review-benefit"><span class="label">What you get</span><p>${esc(review.benefit)}</p></div>
    ${ready ? `<div class="action-buttons">
      ${status === 'clear' ? '<button class="btn-primary" onclick="closeDrawer()">Keep working</button>'
        : status === 'waiting' && returnButton ? returnButton
        : status === 'advisory' ? `<button class="btn-primary" onclick="showView('prompt'); closeDrawer(); document.getElementById('promptInput').focus()">Review my next prompt</button>`
        : ['unknown', 'waiting', 'internal'].includes(status) ? '<button class="btn-primary" onclick="openUsageEvidence()">Review available evidence</button>'
        : `<button class="btn-primary" onclick="openHandoff('${esc(s.session_id)}')">Preview continuation brief</button>`}
      ${status === 'historical' ? `<button class="btn-quiet" onclick="openOutcomeReview()">Review outcome</button>` : ''}
      ${status !== 'clear' ? `<button class="btn-quiet" onclick="closeDrawer()">${status === 'internal' ? 'No action needed' : 'Not now'}</button>` : ''}
      ${status === 'internal' && review.parent_session_id ? `<button class="btn-quiet" data-parent="${esc(review.parent_session_id)}" onclick="selectSession(this.dataset.parent)">Inspect recorded parent</button>` : ''}
      ${status !== 'internal' ? `<details class="action-more"><summary>More options</summary><div class="action-more-body">
        ${['clear', 'unknown', 'advisory', 'waiting'].includes(status) ? `<button class="btn-quiet" onclick="openHandoff('${esc(s.session_id)}')">Preview continuation brief</button>` : ''}
        ${status !== 'waiting' ? returnButton : ''}
        <button class="btn-quiet" onclick="showView('prompt'); closeDrawer(); document.getElementById('promptInput').focus()">Review my next prompt</button>
      </div></details>` : ''}
    </div>` : '<p class="loading" role="status">Checking local evidence…</p>'}
    ${review.objective && ['historical', 'actionable'].includes(status) ? `<details class="aiw-details"><summary>What the brief preserves and how completion is checked</summary><div class="details-body"><p>${esc(review.objective)}</p><p>${esc(review.completion)}</p></div></details>` : ''}
    ${review.parent_note ? `<p class="tool-link-note">${esc(review.parent_note)}</p>` : ''}
    ${review.checked_at ? `<p class="tool-link-note">Checked ${esc(dateLabel(review.checked_at))}. ${esc(runtime.reason || 'Exact live return is not confirmed.')}</p>` : ''}
  </section>`;
}
// A session that has just started may not be in the index yet, so a miss is
// retried -- but each attempt is a full round trip, so three is the ceiling.
const SESSION_LOOKUP_ATTEMPTS = 3;
async function selectSession(sessionId, attempt = 0, token = null) {
  // Opening a second session while the first was still loading -- or still
  // retrying -- left whichever finished last on screen, including a retry for a
  // session you had already navigated away from. Each selection claims a token
  // and stale continuations stop writing.
  if (token === null) token = openDrawer('Session review', 'Local metadata · rechecking this session');
  const isCurrent = () => isCurrentDrawer(token);
  if (!isCurrent()) return;
  document.getElementById('drawerTitle').textContent = 'Session review';
  const node = document.getElementById('detailContent');
  setDrawerContent(attempt
    ? `<div class="loading">Still looking for this session (attempt ${attempt + 1} of ${SESSION_LOOKUP_ATTEMPTS})...</div>`
    : `<div class="loading">Loading session identity for ${esc(sessionId)}...</div>`);
  const summaryPromise = fetch(`/api/session-summary?id=${encodeURIComponent(sessionId)}`)
    .then(res => res.json())
    .catch(() => null);
  const detailPromise = fetch(`/api/session?id=${encodeURIComponent(sessionId)}`)
    .then(res => res.json())
    .catch(() => ({ error: 'Could not load local session details.' }));
  const fastSummary = await summaryPromise;
  if (!isCurrent()) return;
  if (fastSummary && !fastSummary.error) {
    setDrawerContent(renderSessionSummary(fastSummary));
    paintDrawerHealth(sessionId);
  } else {
    setDrawerContent(`<div class="loading">Loading session details for ${esc(sessionId)}...</div>`);
  }
  const s = await detailPromise;
  if (!isCurrent()) return;
  if (s.error) {
    // Retried because a session that started moments ago may not be indexed yet.
    // Each attempt costs a full round trip, so this is deliberately short: past
    // that, "not found" is the answer rather than a delay.
    if (attempt + 1 < SESSION_LOOKUP_ATTEMPTS) {
      window.setTimeout(() => {
        if (isCurrent()) selectSession(sessionId, attempt + 1, token);
      }, 1400);
      return;
    }
    setDrawerContent(`<div class="empty">${esc(s.error)}</div>`);
    return;
  }
  if (s.detail_pending) {
    if (!fastSummary || fastSummary.error) setDrawerContent(renderSessionSummary(s));
    paintDrawerHealth(sessionId);
    const pending = document.createElement('div');
    pending.className = 'loading';
    pending.textContent = s.detail_message || 'Timeline and evidence are still indexing in the background.';
    node.appendChild(pending);
    if (attempt < 8) window.setTimeout(() => {
      if (isCurrent()) selectSession(sessionId, attempt + 1, token);
    }, 1400);
    return;
  }
  document.getElementById('drawerTitle').textContent = 'Session review';
  setDrawerSubtitle('Processed locally · includes transcript excerpts');
  const summary = s.timeline_summary || {};
  const costliest = summary.costliest;
  const costliestCallout = costliest
    ? `<div class="costliest-step">
        <div class="costliest-head">${costliest.price_available === false ? 'Largest usage event (cost unavailable)' : 'Highest known event estimate'}<span class="costliest-share">${costliestShare(costliest, s)}</span></div>
        <div class="costliest-body">${esc(eventTypeLabel(costliest.event_type))} · ${esc(costliest.model)} · ${esc(costliest.tokens_label)} tokens · ${esc(costliest.api_value)}</div>
      </div>`
    : '';
  const costRows = (summary.cost_by_type || []).filter(r => r.api_value_usd > 0)
    .map(r => ({ ...r, name: eventTypeLabel(r.event_type), short_name: eventTypeLabel(r.event_type) }));
  const costBreakdown = costRows.length
    ? `<section class="detail-section"><details class="aiw-details"><summary>Cost by event type</summary>
        <div class="details-body"><p>Where this session's API-equivalent value actually went.</p>
        ${bars(costRows, "label", "type")}</div>
      </details></section>`
    : '';
  const repeats = summary.repeats || {};
  const wasteNote = repeats.duplicate_events > 0
    ? `<div class="waste-note">Possible rework: ${esc(repeats.duplicate_events)} event(s) repeated identical content${repeats.max_repeat > 2 ? ` (one appeared ${esc(repeats.max_repeat)}x)` : ''}. This often signals a retry loop or the agent re-doing work.</div>`
    : '';
  const turnPrompts = s.turn_prompts || {};
  const meaningfulEvents = (s.events || []).filter(e => Number(e.tokens || 0) > 0 || Number(e.api_value_usd || 0) > 0);
  const hiddenMetadata = Math.max(0, (s.events || []).length - meaningfulEvents.length);
  const shownEvents = meaningfulEvents.slice(0, 80);
  const truncated = meaningfulEvents.length > shownEvents.length
    ? `<p class="timeline-note">Showing first ${esc(shownEvents.length)} meaningful events of ${esc(meaningfulEvents.length)}. ${esc(hiddenMetadata)} zero-value metadata events hidden.</p>`
    : hiddenMetadata
      ? `<p class="timeline-note">${esc(hiddenMetadata)} zero-value metadata events hidden.</p>`
      : '';
  const timeline = meaningfulEvents.length
    ? `<section class="detail-section"><details class="aiw-details"><summary>Advanced timeline (${esc(meaningfulEvents.length)} meaningful events)</summary><div class="details-body">
        <p>${esc(summary.events)} total events · ${esc(summary.tokens)} tokens · ${esc(summary.api_value)} API-equivalent value</p>
        ${costliestCallout}
        ${wasteNote}
        ${truncated}
        <div class="table-wrap"><table><thead><tr><th>Turn</th><th>Event</th><th>Model</th><th>Tokens</th><th>API value</th></tr></thead>
          <tbody>${shownEvents.map(e => `<tr title="${esc(e.turn && turnPrompts[e.turn] ? 'Turn #' + e.turn + ': ' + compactText(turnPrompts[e.turn], 220) : (e.content_hash || ''))}">
            <td class="evt-turn">${e.turn ? '#' + esc(e.turn) : '—'}</td><td>${esc(eventTypeLabel(e.event_type))}</td><td>${esc(e.model)}</td><td>${esc(e.tokens_label)}</td><td>${esc(e.api_value)}</td>
          </tr>`).join('')}</tbody></table></div>
      </div></details></section>`
    : `<section class="detail-section"><details class="aiw-details"><summary>Advanced timeline</summary><div class="details-body"><p>No meaningful token/cost events are available for this tool yet.</p>${hiddenMetadata ? `<p>${esc(hiddenMetadata)} zero-value metadata events hidden.</p>` : ''}</div></details></section>`;
  const outcomeButtons = `<div class="outcome-options">
      <button data-testid="outcome-useful" class="outcome-button useful ${s.outcome === 'useful' ? 'selected' : ''}" onclick="markOutcome('${esc(s.session_id)}','useful')">${s.outcome === 'useful' ? '✓ ' : ''}Useful</button>
      <button data-testid="outcome-rework" class="outcome-button rework ${s.outcome === 'rework' ? 'selected' : ''}" onclick="markOutcome('${esc(s.session_id)}','rework')">${s.outcome === 'rework' ? '✓ ' : ''}Needs rework</button>
      <button data-testid="outcome-abandoned" class="outcome-button abandoned ${s.outcome === 'abandoned' ? 'selected' : ''}" onclick="markOutcome('${esc(s.session_id)}','abandoned')">${s.outcome === 'abandoned' ? '✓ ' : ''}Abandoned</button>
    </div>`;
  const outcomeActions = s.outcome
    ? `<details id="outcomePanel" class="aiw-details outcome-control"><summary>Outcome marked: ${esc(s.outcome)} · change if needed</summary><div class="details-body">
        <p>Changing this updates local value metrics and future cost-per-useful-outcome calculations.</p>
        <div class="outcome-help">
          <div><strong>Useful</strong> means this session moved the work forward.</div>
          <div><strong>Needs rework</strong> means the output helped but required correction or another pass.</div>
          <div><strong>Abandoned</strong> means the session did not produce useful progress.</div>
        </div>
        ${outcomeButtons}
      </div></details>`
    : `<details id="outcomePanel" class="aiw-details outcome-control"><summary>Mark this session's outcome (optional)</summary><div class="details-body">
        <p>Keep your judgement alongside the evidence. Marking an outcome does not resolve a current context warning.</p>
        <div class="outcome-help">
          <div><strong>Useful</strong> means this session moved the work forward.</div>
          <div><strong>Needs rework</strong> means the output helped but required correction or another pass.</div>
          <div><strong>Abandoned</strong> means the session did not produce useful progress.</div>
        </div>
        ${outcomeButtons}
      </div></details>`;
  // These are threshold trips phrased as guidance ("High API-equivalent value:
  // $61.16"), sitting one section away from the coaching block that names the
  // actual turn and says what to change. Kept, because occasionally one is not a
  // restatement, but collapsed so it stops competing with the real advice.
  const insights = s.insights && s.insights.length
    ? `<section class="detail-section"><details class="aiw-details"><summary>What to check next (${esc(s.insights.length)})</summary>
        <div class="details-body"><ul class="insight-list">${s.insights.map(i => `<li>${esc(i)}</li>`).join('')}</ul></div>
      </details></section>`
    : '';
  const pa = s.prompt_analysis;
  let promptReview = '';
  if (pa) {
    const opener = `<details class="aiw-details"><summary>Session opening prompt</summary><div class="details-body"><p class="prompt-opener">${esc(pa.opening_prompt)}</p></div></details>`;
    const c = pa.coaching;
    const coaching = c
      ? `<section class="detail-section"><h3>Specific prompt improvement <span class="risk-tag">${esc(c.risk)} scope/safety signal</span></h3>
          <p>Turn #${esc(c.turn)} (${esc(c.api_value)}) — the costliest ask with something to tighten.</p>
          <div class="prompt-text">${esc(compactText(c.prompt, 700))}</div>
          ${String(c.prompt || '').length > 700 ? `<details class="aiw-details"><summary>Show full prompt</summary><div class="details-body"><div class="prompt-text">${esc(c.prompt)}</div></div></details>` : ''}
          ${c.findings && c.findings.length ? `<h4>Findings</h4><ul class="insight-list">${c.findings.map(f => `<li>${esc(f)}</li>`).join('')}</ul>` : ''}
          ${c.suggestions && c.suggestions.length ? `<h4>Suggestions</h4><ul class="insight-list">${c.suggestions.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : ''}
          <h4>Suggested execution checkpoint</h4>
          <div class="prompt-suggested">${esc(compactText(c.suggested_prompt, 900))}</div>
          ${String(c.suggested_prompt || '').length > 900 ? `<details class="aiw-details"><summary>Show full checkpoint template</summary><div class="details-body"><div class="prompt-suggested">${esc(c.suggested_prompt)}</div></div></details>` : ''}
        </section>`
      : `<section class="detail-section"><h3>Prompt review</h3>
          <p>No specific prompt improvement was established. Costly prompts alone do not prove poor instructions or wasted work.</p>
        </section>`;
    // Coaching first: it names the turn, quotes the prompt and says what to
    // change. The per-prompt costs are the evidence for that, so they follow.
    promptReview = `${coaching}${renderPromptReceipts(s.prompt_receipts, s.session_id)}<section class="detail-section"><h3>Prompt context</h3>${opener}</section>`;
  }
  setDrawerContent(`<div class="session-review-shell">${renderSessionHero(s)}${s.review?.status === 'resolved' ? '' : renderSessionActions(s)}
    ${renderFreshStartCompletion(s)}
    ${renderWorkUnderstanding(s.work_understanding)}
    <section class="detail-section"><details id="usageEvidence" class="aiw-details"><summary>Usage and context evidence</summary><div class="details-body">${renderSessionUsageTotals(s)}${renderSessionContextHealth(s.session_id)}${renderVerdict(s)}</div></details></section>
    ${s.internal_review ? '' : outcomeActions}
    <section class="detail-section"><details class="aiw-details"><summary>Prompt analysis and usage breakdown</summary><div class="details-body">${promptReview}</div></details></section>
    <div id="evidencePanel">${renderEvidence(s.outcome_evidence)}</div>
    ${renderEvidenceRail(s, costliest, meaningfulEvents)}
    ${insights}
    ${costBreakdown}
    ${runtimeReturnPanel(s.runtime_attachment, s.source_path)}
    <section class="detail-section"><details class="aiw-details"><summary>Session metadata</summary><div class="details-body">
      <table><tbody>
        <tr><th>Started</th><td>${esc(dateLabel(s.started_at))}</td></tr>
        <tr><th>Updated</th><td>${esc(dateLabel(s.updated_at))}</td></tr>
        <tr><th>Source</th><td>${esc(s.source_path || 'unknown')}</td></tr>
        <tr><th>Privacy</th><td>${esc(s.privacy)}</td></tr>
      </tbody></table>
    </div></details></section>
    ${timeline}</div>`);
  paintDrawerHealth(s.session_id);
}
// Where the open session's money went, and which prompts spent it. Replaced
// the collapsed "Expensive asks" (top five by a cost that counted every copied
// usage line). Open, because the first version -- collapsed, opening on the
// latest and cheapest prompts, "mostly re-sending" on nearly every row -- buried
// the figures it existed to show (Danny, 2026-09-15). Question: where did this
// chat's list-price dollars go? Scope: this session only. The total is not
// restated as a figure of its own; the hero already carries it. No status
// colour: a costly prompt is not a failure.
const PROMPT_RECEIPT_ROWS = 12;
let promptReceiptView = { sessionId: null, sort: 'cost', all: false, data: null };
function renderPromptReceipts(receipts, sessionId) {
  if (!receipts || !receipts.rows || !receipts.rows.length) return '';
  if (promptReceiptView.sessionId !== sessionId) promptReceiptView = { sessionId, sort: 'cost', all: false, data: null };
  promptReceiptView.data = receipts;
  const total = Number(receipts.total_usd || 0);
  const pct = value => total > 0 ? Math.round(100 * Number(value || 0) / total) : 0;
  const parts = [
    ['resent', 'Re-sent the chat', receipts.resent_usd, receipts.resent_label, 'Read back from the cache on every request.'],
    ['recached', 'Re-cached it', receipts.recached_usd, receipts.recached_label, 'Written into the cache again, mostly after breaks.'],
    ['new', 'New work', receipts.new_usd, receipts.new_label, "What the prompts added, plus Claude's replies."],
  ];
  const split = total > 0
    ? `<div class="receipts-bar" aria-hidden="true">${parts.filter(([, , value]) => Number(value) > 0).map(([name, , value]) =>
        `<span class="receipt-part-${name}" style="width:${(100 * Number(value) / total).toFixed(1)}%"></span>`).join('')}</div>
      <div class="receipts-parts">${parts.map(([name, label, value, valueLabel, copy]) => `<div class="receipts-part" title="${esc(copy)}">
        <span class="receipts-part-name"><span class="receipt-key receipt-part-${name}"></span>${esc(label)}</span>
        <span class="receipts-part-value">${esc(valueLabel)}<small>${pct(value)}%</small></span></div>`).join('')}</div>`
    : '';
  const breaks = receipts.breaks || {};
  const gaps = (breaks.gaps || []).slice(0, 3).join(', ') + ((breaks.gaps || []).length > 3 ? ', …' : '');
  // The advice says how the cost works, not how much would have been saved:
  // that would be an estimate nothing here measures.
  const breakCallout = breaks.count
    ? `<div class="receipts-break"><strong>${esc(breaks.count)} prompt${breaks.count === 1 ? '' : 's'} cost ${esc(breaks.usd_label)} mostly writing the chat back into the cache after a break</strong> (${esc(gaps)} away).
        <span class="receipts-advice">Coming back to a long chat after a break writes all of it to the cache again. Compact before you step away, or start a fresh chat, so there is less to write back.</span></div>`
    : '';
  const costliest = receipts.costliest || [];
  const topRows = costliest.map((row, index) => {
    const meta = [row.added_label ? `${row.added_label} added` : '', `${row.requests} request${row.requests === 1 ? '' : 's'}`, row.took_label || '', row.note || ''].filter(Boolean).join(' · ');
    return `<li><span class="receipts-rank">${index + 1}</span>
      <div class="receipts-top-body"><div class="receipts-top-line"><span class="receipts-top-cost">${esc(row.api_value)}</span><span class="receipts-top-prompt">${esc(row.prompt)}</span></div>
      <div class="receipts-top-meta">${esc(meta)}</div></div>${promptReceiptSplit(row)}</li>`;
  }).join('');
  const topBlock = costliest.length && receipts.prompts > costliest.length
    ? `<h4 class="receipts-subhead">Costliest prompts</h4><ol class="receipts-top">${topRows}</ol>
      <p class="receipts-note-line">These ${esc(costliest.length)} were ${esc(receipts.top_share_pct)}% of the chat's cost.</p>`
    : '';
  const unpriced = receipts.unpriced_prompts
    ? `<p class="receipts-note-line">${esc(receipts.unpriced_prompts)} prompt(s) used a model with no list price and are not in these figures.</p>`
    : '';
  const heading = total > 0 ? `Where this chat's ${esc(receipts.total_label)} went` : 'What each prompt cost';
  return `<section class="detail-section receipts-section"><div class="receipts-head"><h3>${heading}</h3><span class="receipts-tag">API list prices · recorded prompt segments, not a bill. This subtotal can differ from indexed session totals when events are not assigned to a prompt.</span></div>
    ${split}${breakCallout}${topBlock}${unpriced}
    <details class="aiw-details receipts-all"><summary>See all ${esc(receipts.prompts)} prompts</summary><div class="details-body" id="promptReceipts">${promptReceiptsBody(receipts)}</div></details></section>`;
}
function setPromptReceiptView(change) {
  promptReceiptView = { ...promptReceiptView, ...change };
  const node = document.getElementById('promptReceipts');
  if (node && promptReceiptView.data) node.innerHTML = promptReceiptsBody(promptReceiptView.data);
}
function promptReceiptSplit(row) {
  const cost = Number(row.cost_usd || 0);
  if (!row.priced || cost <= 0) return '';
  const parts = [['resent', row.resent_usd, 'Re-sent the chat'], ['recached', row.recached_usd, 'Re-cached the chat'], ['new', row.new_usd, 'New work']]
    .filter(([, value]) => Number(value) > 0);
  const title = parts.map(([, value, label]) => `${label} $${Number(value).toFixed(2)}`).join(' · ');
  return `<span class="receipt-split" title="${esc(title)}">${parts.map(([name, value]) =>
    `<span class="receipt-part-${name}" style="width:${(100 * Number(value) / cost).toFixed(1)}%"></span>`).join('')}</span>`;
}
function promptReceiptsBody(receipts) {
  const view = promptReceiptView;
  const rows = receipts.rows.slice();
  if (view.sort === 'cost') rows.sort((a, b) => Number(b.cost_usd ?? -1) - Number(a.cost_usd ?? -1));
  const hidden = Math.max(0, rows.length - PROMPT_RECEIPT_ROWS);
  const shown = view.all || !hidden ? rows : view.sort === 'cost' ? rows.slice(0, PROMPT_RECEIPT_ROWS) : rows.slice(-PROMPT_RECEIPT_ROWS);
  const days = new Set(receipts.rows.map(row => String(row.at || '').slice(0, 10)));
  const when = (at) => {
    if (!at) return '—';
    const date = new Date(at);
    return days.size > 1
      ? date.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
      : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  };
  const toggle = (sort, label) => `<button type="button" class="btn-quiet${view.sort === sort ? ' is-active' : ''}" aria-pressed="${view.sort === sort}" onclick="setPromptReceiptView({ sort: '${sort}' })">${label}</button>`;
  // No hover box on the prompt text: it covered the row beneath it.
  const body = shown.map(row => {
    const text = String(row.prompt || '');
    // When it was sent sits under the prompt, not in a column: a chat spanning
    // days needs "Sep 9, 06:00 PM", and that column pushed the costs out of the
    // 619px drawer.
    return `<tr class="${row.after_break ? 'receipt-break-row' : ''}">
      <td class="receipt-prompt">${esc(text.length > 110 ? text.slice(0, 110) + '…' : text)}<span class="receipt-meta">${esc(when(row.at))}${row.note ? ` · <span class="receipt-note">${esc(row.note)}</span>` : ''}</span></td>
      <td class="receipt-cost">${row.priced ? esc(row.api_value) : '<span title="This model has no list price.">no price</span>'}${promptReceiptSplit(row)}</td>
      <td class="receipt-num">${row.added_label ? esc(row.added_label) : `<span title="${esc(row.added_reason || '')}">—</span>`}</td>
      <td class="receipt-num">${esc(row.requests)}</td>
      <td class="receipt-num">${row.took_label ? esc(row.took_label) : `<span title="${esc(row.took_reason || '')}">—</span>`}</td>
    </tr>`;
  }).join('');
  const guide = receipts.breaks && receipts.breaks.count
    ? 'Highlighted rows re-cached the chat after a break. Each bar splits that prompt’s cost the same three ways.'
    : 'Each bar splits that prompt’s cost the same three ways.';
  return `<div class="receipts-toolbar"><span>${guide}</span>
      <span class="receipts-sort">Order ${toggle('cost', 'Cost')}${toggle('time', 'Time')}</span></div>
    <div class="table-wrap"><table class="receipts-table"><thead><tr><th>Prompt</th><th>Cost</th><th>Added</th><th>Requests</th><th>Took</th></tr></thead>
      <tbody>${body}</tbody></table></div>
    ${hidden ? `<button type="button" class="btn-quiet receipts-more" onclick="setPromptReceiptView({ all: ${!view.all} })">${view.all ? `Show ${view.sort === 'cost' ? 'the costliest' : 'the latest'} ${PROMPT_RECEIPT_ROWS}` : `Show all ${esc(rows.length)} prompts`}</button>` : ''}`;
}
async function markOutcome(sessionId, outcome) {
  const buttons = document.querySelectorAll('.outcome-button');
  buttons.forEach(button => { button.disabled = true; });
  try {
    const res = await fetch('/api/outcome', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, outcome })
    });
    if (!res.ok) {
      const error = await res.json().catch(() => ({ error: 'Could not save outcome' }));
      showToast(error.error || 'Could not save outcome', 'error');
      return;
    }
    await Promise.all([selectSession(sessionId), load(false)]);
    const labels = { useful: 'Useful', rework: 'Needs rework', abandoned: 'Abandoned' };
    showToast(`Outcome saved: ${labels[outcome]}. Continue only if there is a clear next checkpoint.`);
  } catch (error) {
    showToast('Could not reach the local AIWatcher server.', 'error');
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}
function renderTodayDigest(digest) {
  if (!digest) return '<div class="empty">Not enough local history yet to build a weekly digest.</div>';
  const o = digest.outcomes;
  const tally = [
    o.useful ? `${o.useful} useful` : '',
    o.rework ? `${o.rework} rework` : '',
    o.abandoned ? `${o.abandoned} abandoned` : '',
  ].filter(Boolean).join(', ');
  const survival = digest.survival && digest.survival.available
    ? `<span class="pill">${esc(digest.survival.cost_per_surviving_line_label)} per surviving line &middot; ${esc(digest.survival.survival_pct)}% still standing</span>`
    : '';
  return `<div class="insight"><strong>${esc(digest.recommendation)}</strong></div>
    <div class="pill-row">
      ${tally ? `<span class="pill">${esc(tally)}</span>` : ''}
      ${digest.command_gate.commands_blocked ? `<span class="pill">${esc(digest.command_gate.commands_blocked)} dangerous commands blocked</span>` : ''}
      ${digest.prompt_gate.modified ? `<span class="pill">${esc(digest.prompt_gate.modified)} risky prompts modified</span>` : ''}
      ${survival}
    </div>`;
}
function renderReport(report) {
  const digest = report.digest;
  if (!digest) {
    return `<p>${esc(report.title)}</p>
      <div class="pill-row">${report.summary.map(item => `<span class="pill">${esc(item)}</span>`).join('')}</div>
      ${report.highlights.map(item => `<div class="insight"><strong>${esc(item)}</strong></div>`).join('')}
      <p>${esc(report.next_checks.join(' '))}</p>`;
  }
  const sections = [];
  const o = digest.outcomes;
  const outcomeTotal = o.useful + o.rework + o.abandoned + o.inferred_useful + o.inferred_churned;
  if (outcomeTotal > 0) {
    sections.push(`<div class="detail-section">
      <h2>Outcomes</h2>
      <div class="mini-grid">
        ${o.useful ? `<div class="mini"><span class="label">Useful</span><strong>${esc(o.useful)}</strong></div>` : ''}
        ${o.rework ? `<div class="mini"><span class="label">Rework</span><strong>${esc(o.rework)}</strong></div>` : ''}
        ${o.abandoned ? `<div class="mini"><span class="label">Abandoned</span><strong>${esc(o.abandoned)}</strong></div>` : ''}
        ${o.inferred_useful ? `<div class="mini"><span class="label">Inferred useful</span><strong>${esc(o.inferred_useful)}</strong></div>` : ''}
        ${o.inferred_churned ? `<div class="mini"><span class="label">Inferred churned</span><strong>${esc(o.inferred_churned)}</strong></div>` : ''}
      </div>
    </div>`);
  }
  if (digest.highest_cost_useful_session) {
    const h = digest.highest_cost_useful_session;
    sections.push(`<div class="detail-section">
      <h2>Highest-cost useful session</h2>
      <p>${esc(h.project)} &middot; ${esc(h.tool)} &middot; ${esc(h.model)} &mdash; <span class="mono">${esc(h.api_value_label)}</span></p>
    </div>`);
  }
  if (digest.top_sessions && digest.top_sessions.length) {
    // The share is what turns a ranking into a decision: a top five worth most of
    // the window means reviewing five sessions is the whole job, and a top five
    // worth a tenth of it means the money is spread out and this list is the wrong
    // place to look. Same five rows either way, so the number has to be on screen.
    const share = digest.top_sessions_share_pct;
    const cover = share === null || share === undefined
      ? ''
      : `<p class="muted">These ${digest.top_sessions.length} cover ${share}% of the ${esc(digest.top_sessions_window_total_label)} spent this window.</p>`;
    sections.push(`<div class="detail-section">
      <h2>Costliest sessions</h2>
      ${cover}
      ${digest.top_sessions.map(s => `<div class="digest-row${s.session_id ? ' clickable' : ''}" ${s.session_id ? `onclick="selectSession('${esc(s.session_id)}')"` : ''}>
        <span class="digest-row-label">${esc(s.project)} &middot; ${esc(s.tool)} &middot; ${esc(s.model)}</span>
        <span class="mono">${esc(s.api_value_label)}${s.share_pct === null || s.share_pct === undefined ? '' : ` &middot; ${s.share_pct}%`}</span>
        ${s.outcome ? `<span class="outcome-pill ${esc(s.outcome)}">${esc(s.outcome)}</span>` : '<span class="pill">unreviewed</span>'}
      </div>`).join('')}
    </div>`);
  }
  const candidates = [
    ...digest.loop_candidates.map(c => ({ ...c, kind: 'Loop' })),
    ...digest.velocity_candidates.map(c => ({ ...c, kind: 'Runaway pace' })),
  ];
  if (candidates.length) {
    sections.push(`<div class="detail-section">
      <h2>Loop &amp; runaway signals</h2>
      ${candidates.map(c => `<div class="insight"><strong>${esc(c.kind)} &middot; ${esc(c.project)} (${esc(c.tool)})</strong><p>${esc(c.diagnosis || c.ratio_label)}</p></div>`).join('')}
    </div>`);
  }
  if (digest.command_gate.gates_fired > 0 || digest.prompt_gate.flagged > 0) {
    sections.push(`<div class="detail-section">
      <h2>Guardrails this window</h2>
      <div class="pill-row">
        ${digest.command_gate.gates_fired ? `<span class="pill">${esc(digest.command_gate.commands_blocked)} of ${esc(digest.command_gate.gates_fired)} dangerous commands blocked</span>` : ''}
        ${digest.prompt_gate.flagged ? `<span class="pill">${esc(digest.prompt_gate.modified)} of ${esc(digest.prompt_gate.flagged)} risky prompts modified</span>` : ''}
      </div>
    </div>`);
  }
  if (digest.survival && digest.survival.available) {
    const s = digest.survival;
    sections.push(`<div class="detail-section">
      <h2>Cost per surviving line</h2>
      <div class="mini-grid">
        <div class="mini"><span class="label">Still standing</span><strong>${esc(s.survival_pct)}%</strong></div>
        <div class="mini"><span class="label">$/line written</span><strong>${esc(s.cost_per_line_label)}</strong></div>
        <div class="mini"><span class="label">$/surviving line</span><strong>${esc(s.cost_per_surviving_line_label)}</strong></div>
        <div class="mini"><span class="label">Changes measured</span><strong>${esc(s.changes_measured)}</strong></div>
      </div>
      <p class="receipt-note">${esc(s.lines_intact)} of ${esc(s.lines_touched)} lines still in the code, across
        ${esc(s.cost_coverage_pct)}% of spend in the last ${esc(s.window_days)} days.
        ${s.changes_too_recent ? `${esc(s.changes_too_recent)} newer change(s) worth ${esc(s.too_recent_label)} are not old enough to judge yet.` : ''}
        A floor, not a verdict: reformatting and refactoring move attribution away from the original change.</p>
    </div>`);
  }
  return `<div class="verdict-card"><h3>${esc(digest.recommendation)}</h3></div>
    <div class="pill-row" style="margin-top:14px">${report.summary.map(item => `<span class="pill">${esc(item)}</span>`).join('')}</div>
    ${sections.join('')}
    <p class="receipt-note">API-equivalent value, not invoice spend. Outcomes are inferred from local signals, not guaranteed truth. Based on local logs only, not live provider quota.</p>`;
}
/* How far this repo is from its last commit.
 *
 * Present tense, which is what Home asks for, and deliberately not a verdict.
 * The tempting figure here is "how much of today's spend is unbanked", and it
 * cannot honestly exist: the ledger banks an event against the first commit at
 * or after it, so everything inside the 12-hour lookback is provisionally
 * unbanked and flips the moment you commit. A tile built on that would fire on
 * every developer every afternoon for the ordinary state of having uncommitted
 * work, and a signal that fires for everyone sorts nothing.
 *
 * Distance is answerable now. It states a fact and leaves the judgment to the
 * reader -- except where there is a real baseline to compare against, and that
 * baseline is the developer's own median spend between commits, never a round
 * number someone picked. No status rail either way: being far from a commit is
 * a normal part of a working afternoon.
 */
/* The screen a machine sees once, before anything is gated.
 *
 * Two cases, and designing for only one fails the other. AIWatcher reads
 * history that already exists, so an established user meets everything at once
 * at the moment they understand least; a genuinely new one meets nine empty
 * states, none of which say when anything will appear. The first gets a finding
 * about themselves, the second a status report about their machine.
 *
 * No sample data in either. Inventing figures to make an empty first screen
 * look impressive would contradict the one thing this product sells, on the
 * very first thing anyone sees.
 */
/* Theme.
 *
 * Follows the operating system until the reader chooses, and then keeps that
 * choice -- a dashboard left open on a second monitor should not flip when the
 * OS crosses its own sunset. The stored value is the only state; the attribute
 * on <html> is derived from it on every load, so a second window opened later
 * agrees with the first.
 *
 * Set before first paint in the inline bootstrap below, not here, or the page
 * renders dark and then snaps to light in front of the reader.
 */
function currentTheme() {
  try {
    const stored = localStorage.getItem('aiw-theme');
    if (stored === 'light' || stored === 'dark') return stored;
  } catch (error) {
    // Private windows and blocked site data throw on access rather than
    // returning null. Following the OS is the right answer there anyway.
  }
  return window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches
    ? 'light' : 'dark';
}
function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  const button = document.getElementById('themeToggle');
  if (!button) return;
  // The label is the action, not the state: a button reading "Light" while the
  // page is light gives the reader nothing to press for.
  button.textContent = theme === 'light' ? 'Dark' : 'Light';
  button.setAttribute('aria-pressed', theme === 'light' ? 'true' : 'false');
}
function toggleTheme() {
  const next = currentTheme() === 'light' ? 'dark' : 'light';
  try { localStorage.setItem('aiw-theme', next); } catch (error) { /* choice lasts this page */ }
  applyTheme(next);
}
function renderFirstRun(card) {
  const host = document.getElementById('firstRunBody');
  if (!host) return;
  const readable = (card.readable || []).map(esc).join(', ');
  const unmeasured = (card.unmeasured || [])
    .map(row => `<li><b>${esc(row.tool)}</b> — ${esc(row.why)}</li>`).join('');

  const finding = card.kind === 'has_history'
    ? `<p class="first-run-find">You have spent <b>${esc(card.spend_label)}</b> in the
         ${esc(String(card.window_label || '').toLowerCase())}, across
         <b>${esc(card.sessions)}</b> sessions.${card.replayed_spend_share_pct
           ? ` <b>${esc(Math.round(card.replayed_spend_share_pct))}%</b> of it went on re-sending
               context you had already sent.` : ''}${card.unbanked_label
           ? ` <b>${esc(card.unbanked_label)}</b> never reached a commit.` : ''}</p>
       <p class="first-run-note">Read from history already on this machine. Nothing was uploaded
         and nothing was configured to produce it.</p>`
    : `<p class="first-run-find">AIWatcher is reading this machine.</p>
       <ul class="first-run-list">
         ${readable ? `<li><b>${readable}</b> — readable here.</li>` : ''}
         ${unmeasured}
         ${card.repos ? `<li><b>${esc(card.repos)}</b> git repos found.</li>` : ''}
         <li>No AI sessions recorded yet.</li>
       </ul>
       <p class="first-run-note">Cost and kept-line figures appear after a few sessions. Measuring
         what is still there needs commits about a week old before it means anything.</p>`;

  host.innerHTML = `<span class="eyebrow">First run</span>
    ${finding}
    <div class="first-run-gate">
      <b>Nothing is reviewed before it runs yet.</b>
      Turning on the gate is what lets AIWatcher stop the next expensive prompt instead of
      reporting on it afterwards.
    </div>
    <div class="actions">
      <button class="btn-primary" onclick="showView('setup'); showSettingsPanel('setup'); dismissFirstRun()">Show me how</button>
      <button class="btn-quiet" onclick="dismissFirstRun(true)">Skip to the dashboard</button>
    </div>`;
}
/* Dismissal is recorded on the server, not in this tab.
 *
 * A timestamp in local state, so a second window does not re-show what the
 * first one just dismissed and a restart does not either. It is also why the
 * decision survives: the screen is meant to be seen once, and "once" cannot be
 * kept in a variable that dies with the page.
 */
async function dismissFirstRun(goHome) {
  try {
    await fetch('/api/first-run-dismissed', { method: 'POST' });
  } catch (error) {
    // Never block leaving the screen on a write. The worst case is seeing it
    // again, which is better than being stuck on it.
  }
  if (goHome) showView('today');
}
/* Control's strip: three facts that each end in something you can do.
 *
 * Every value here is already in the payload -- the handoff bubble knows what a
 * Fresh Start is reviewing, coverage knows whether anything is gated, totals
 * knows how many decisions this window produced. What was missing was a place
 * to read them together, which is what the stage is for.
 */
function renderControlStrip(data) {
  const bubble = data.handoff_bubble || null;
  const fresh = document.getElementById('freshStartTile');
  if (fresh) {
    const replayedContext = bubble && (bubble.replayed_context_label || bubble.saved_context_label);
    if (bubble && replayedContext) {
      fresh.className = 'card metric-card '
        + (bubble.severity === 'critical' ? 'metric-red' : 'metric-amber');
      fresh.hidden = false;
      fresh.innerHTML = `<div class="label">Fresh Start review</div>
        <div class="value">${esc(replayedContext)}</div>
        <div class="sub">replayed context observed; actual reduction unmeasured &middot;
          <button class="link-inline" onclick="startFreshFromBubble('${esc(bubble.session_id)}')">review brief</button></div>`;
    } else { fresh.hidden = true; }
  }

  const gate = document.getElementById('gateTile');
  if (gate) {
    const coverage = data.coverage || [];
    const gated = coverage.filter(row => row.status === 'automatic').length;
    // Off is the state worth colouring: nothing is being reviewed before it
    // runs, which is the one thing this stage exists to change.
    gate.className = 'card metric-card ' + (gated ? 'metric-green' : 'metric-amber');
    gate.hidden = !coverage.length;
    gate.innerHTML = `<div class="label">Gate</div>
      <div class="value">${gated ? 'On' : 'Off'}</div>
      <div class="sub">${gated
        ? `${esc(gated)} of ${esc(coverage.length)} tools gated automatically`
        : 'Nothing is reviewed before it runs &middot; <button class="link-inline" onclick="showView(\'setup\')">see coverage</button>'}</div>`;
  }

  const decisions = document.getElementById('decisionsTile');
  if (decisions) {
    const n = Number((data.totals || {}).preflight_decisions) || 0;
    decisions.hidden = !n;
    // No colour. A count of decisions is neither good news nor bad.
    decisions.className = 'card metric-card metric-neutral';
    decisions.innerHTML = `<div class="label">Decisions made</div>
      <div class="value">${esc(n)}</div>
      <div class="sub">${esc((data.totals || {}).window_label || 'this window')} &middot;
        <button class="link-inline" onclick="showView('receipts')">receipts on Prove</button></div>`;
  }
}
function renderCheckpoint(card) {
  const host = document.getElementById('checkpoint');
  if (!host) return;
  if (!card || (!card.available && !card.reason)) { host.hidden = true; return; }
  if (!card.available) {
    // No live session is not worth a permanent tile; an unmeasurable one is,
    // because then the reader is looking at a session and the gap needs a
    // reason rather than a blank.
    if (/no live session/i.test(card.reason || '')) { host.hidden = true; return; }
    host.hidden = false;
    host.innerHTML = `<div class="label">Since last commit</div>
      <div class="value">--</div>
      <div class="sub">${esc(card.reason)}</div>`;
    return;
  }
  const baseline = card.baseline || {};
  const sub = baseline.available && baseline.ratio
    ? `${esc(card.spend_label)} spent &middot; <b>${esc(baseline.ratio)}×</b> your usual ${esc(baseline.median_label)}`
    // The full reason is a sentence and belongs where there is room for one.
    // In a tile it just makes this one taller than its neighbours, and the row
    // is meant to be read across.
    : `${esc(card.spend_label)} spent &middot; no usual distance yet`
      + (baseline.changes !== undefined
          ? ` (${esc(baseline.changes)} costed commits, needs 4)` : '');
  // Amber only once past the usual distance. Below it this is an ordinary
  // working afternoon, and a rail would assert a judgment nothing supports.
  host.className = 'card metric-card '
    + (baseline.available && baseline.ratio >= 2 ? 'metric-amber' : 'metric-neutral');
  host.hidden = false;
  host.innerHTML = `<div class="label">Since last commit</div>
    <div class="value">${esc(card.elapsed_label)}</div>
    <div class="sub">${sub}</div>`;
}
/* What is running, right now.
 *
 * presence has carried this since the session-badges work; Home never showed
 * it. "Waiting on you" leads when there is one, because a blocked session is
 * the only state here that cannot continue without the reader.
 */
function renderPresenceTile(presence) {
  const host = document.getElementById('presenceTile');
  if (!host) return;
  const live = Number(presence && presence.live) || 0;
  if (!live) { host.hidden = true; return; }
  const waiting = Number(presence.waiting) || 0;
  const working = Number(presence.working) || 0;
  const quiet = Number(presence.quiet) || 0;
  const parts = [];
  if (waiting) parts.push(`<b>${esc(waiting)} waiting on you</b>`);
  if (working) parts.push(`${esc(working)} working`);
  if (quiet) parts.push(`${esc(quiet)} quiet`);
  host.className = 'card metric-card ' + (waiting ? 'metric-amber' : 'metric-blue');
  host.hidden = false;
  host.innerHTML = `<div class="label">Running now</div>
    <div class="value">${esc(live)}</div>
    <div class="sub">${parts.join(' &middot; ')}</div>`;
}
/* Waste sitting around: stale chats, pending Fresh Starts, abandoned worktrees,
 * runtime clutter. A signal here and the queue on Control -- a review queue is
 * a sit-down task and does not belong on a surface read from four feet away,
 * but the fact that it has items in it is present tense.
 */
function renderWasteTile(optimize) {
  const host = document.getElementById('wasteTile');
  if (!host) return;
  const items = ((optimize && optimize.candidates) || []).length;
  if (!optimize || !items) { host.hidden = true; return; }
  const impact = optimize.impact_label ? esc(optimize.impact_label) : 'no measured resource impact';
  host.className = 'card metric-card '
    + (optimize.status === 'needs_action' ? 'metric-amber' : 'metric-neutral');
  host.hidden = false;
  host.innerHTML = `<div class="label">Worth cleaning up</div>
    <div class="value">${esc(items)}</div>
    <div class="sub">${impact} &middot; <button class="link-inline" onclick="showView('control')">review on Control</button></div>`;
}

function deliveryReviewProjects() {
  const values = [];
  const seen = new Set();
  const add = value => {
    const path = String(value || '').trim();
    if (!path || path === '__unattributed__' || seen.has(path)) return;
    seen.add(path);
    values.push(path);
  };
  ((currentData && currentData.projects) || []).forEach(row => add(row.name || row.project_full));
  ((currentData && currentData.recent_sessions) || []).forEach(row => add(row.project_full || row.raw_cwd));
  return values;
}

function deliveryStatusLabel(review) {
  const event = review.event || {};
  if (event.status !== 'confirmed') return 'Local candidate';
  if (event.kind === 'pull_request') return 'Pull request confirmed';
  if (event.kind === 'push') return 'Push confirmed';
  return 'Delivery confirmed';
}

function deliveryDestination(review) {
  const event = review.event || {};
  const snapshot = review.snapshot || {};
  return event.pull_request_url || event.remote_ref || snapshot.upstream || 'Remote destination unknown';
}

function renderWorkUnderstanding(review, delivery = false) {
  if (!review) return '';
  const latest = review.latest_request_differs && review.latest_request
    ? `<div><h4>Latest request</h4><p>${esc(review.latest_request)}</p></div>`
    : '';
  const commits = (review.commits || []).filter(row => row && (row.subject || row.sha));
  const commitList = commits.length
    ? `<ul>${commits.map(row => `<li>${row.subject ? esc(row.subject) : 'Commit'}${row.sha ? ` <span class="sub">${esc(row.sha)}</span>` : ''} <span class="sub">${row.session_linked ? 'session-linked' : 'range only'}</span></li>`).join('')}</ul>`
    : '<p>No commit subject was observed for this review.</p>';
  const areas = (review.changed_areas || []).length
    ? `<p class="sub">Changed areas: ${review.changed_areas.map(esc).join(', ')}</p>`
    : '';
  const turn = review.latest_turn || {};
  const metrics = [
    review.turn_count ? `${review.turn_count} user turn${review.turn_count === 1 ? '' : 's'}` : '',
    turn.model_calls ? `${turn.model_calls} model call${turn.model_calls === 1 ? '' : 's'} in latest turn` : '',
    turn.tool_calls ? `${turn.tool_calls} tool call${turn.tool_calls === 1 ? '' : 's'} in latest turn` : '',
    turn.duration_label ? `${turn.duration_label} observed latest-turn duration` : '',
  ].filter(Boolean).map(value => `<span class="pill">${esc(value)}</span>`).join('');
  return `<section class="work-understanding${delivery ? ' delivery-understanding' : ' detail-section'}">
    <div class="section-title"><div><h3>${delivery ? 'Intent to delivery evidence' : 'What this run appears to contain'}</h3><p>${esc(review.alignment_label || 'Confirm the observed intent against the code evidence.')}</p></div><span class="confidence-chip inferred">${esc(review.confidence || 'low')} confidence</span></div>
    <div class="work-understanding-grid">
      <div><h4>Opening objective</h4><p>${esc(review.opening_objective || 'Unavailable from this tool surface.')}</p></div>
      ${latest}
      <div><h4>Observed code evidence</h4>${commitList}${areas}</div>
    </div>
    ${metrics ? `<div class="pill-row">${metrics}</div>` : ''}
    <p class="evidence-limit">${esc(review.limitation || '')}</p>
  </section>`;
}

function changeLensCard(review) {
  const lens = review.change_lens;
  if (!lens) return '';
  if (lens.available === false) return '<section class="change-lens"><span class="label">STORED CHECKPOINT</span><h2>Original checkout unavailable</h2><p>' + esc(lens.reason) + '</p><p class="sub">This is history, not a review of your current work.</p></section>';
  if (lens.export_available === false || !lens.files) return '<section class="change-lens lens-refresh"><span class="label">REVIEW NEEDS REFRESH</span><h2>Start with the code you have now</h2><p>Refresh to include branch changes and working edits.</p><button class="btn-primary" onclick="refreshFinishCheckout(' + jsArg(review.receipt_id || '') + ')">Review current checkout</button></section>';
  const files = lens.files || [], links = lens.links || [], gap = review.finish_check || {};
  const groups = new Map();
  links.forEach(link => { if (!groups.has(link.from)) groups.set(link.from, []); groups.get(link.from).push(link.to); });
  const fileButton = path => {
    const index = files.findIndex(file => file.path === path);
    return index < 0 ? '<code>' + esc(path) + '</code>' : '<button class="lens-module" onclick="openLensFile(this,' + index + ')"><strong>' + esc(path.split('/').pop()) + '</strong><span>' + esc(path) + '</span></button>';
  };
  const map = [...groups].map(([from, targets]) => '<div class="lens-flow">' + fileButton(from) + '<span class="lens-flow-label">imports →</span><div class="lens-targets">' + targets.map(fileButton).join('') + '</div></div>').join('');
  const definitions = files.reduce((sum, file) => sum + (file.symbols || []).length, 0);
  const checkpoints = (gap.checks || []).map(check => '<li><strong>' + esc(check.runner) + '</strong><span>' + esc(check.status) + ' · ' + esc(check.scope) + '</span></li>').join('');
  return '<section class="change-lens lens-studio" data-lens-receipt="' + esc(review.receipt_id || '') + '">' +
    '<header class="lens-heading"><div><span class="label">CHANGE LENS / ' + esc(lens.status) + '</span><h2>' + esc(lens.title) + '</h2><p class="lens-branch">' + esc((review.snapshot || {}).branch || 'Current checkout') + '</p></div><button class="btn-primary" onclick="prepareChangeLensExport(' + jsArg(review.receipt_id || '') + ')">Prepare PR brief</button></header>' +
    '<div class="lens-facts"><span><strong>' + esc(lens.file_count) + '</strong> changed files</span><span><strong>' + definitions + '</strong> shown definitions</span><span><strong>' + links.length + '</strong> import links</span><span class="lens-evidence-state">' + esc(gap.title || 'Check evidence') + '</span></div>' +
    '<nav class="lens-switcher" aria-label="Change review sections">' + ['Overview','Files','Checks'].map((name,index) => '<button type="button" aria-pressed="' + (index === 0) + '" data-lens-view="' + name.toLowerCase() + '" onclick="switchLensView(this,\'' + name.toLowerCase() + '\')">' + name + '</button>').join('') + '</nav>' +
    '<div data-lens-panel="overview"><div class="lens-overview-grid"><div><h3>Follow the change</h3><p class="sub">Select a module to inspect its changed definitions.</p>' +
    (map || '<div class="lens-no-map"><strong>No supported code links yet</strong><p>Open Files to inspect the available outline. A diagram is shown only when code supports it.</p></div>') +
    '<p class="sub">Python imports, not runtime order or proof of behavior.</p></div><aside class="lens-review-rail"><span class="label">YOUR REVIEW PATH</span>' +
    (lens.focus || []).map((item,index) => '<article><span class="lens-step">' + (index + 1) + '</span><h4>' + esc(item.title) + '</h4><p>' + esc(item.detail) + '</p></article>').join('') +
    '<button class="btn-quiet" onclick="switchLensView(this,\'checks\')">Inspect checks</button></aside></div></div>' +
    '<div data-lens-panel="files" hidden><div class="lens-files-toolbar"><div><h3>Inspect the changed files</h3><p class="sub">Definitions are parsed from Python. Other files have an outline.</p></div><label>Find a file<input type="search" placeholder="Path or definition…" oninput="filterLensFiles(this)"></label></div>' +
    files.map((file,index) => '<details class="lens-file" data-file-index="' + index + '"><summary><span class="pill">' + esc(file.status) + '</span> <code>' + esc(file.path) + '</code><span class="lens-file-count">' + (file.symbols || []).length + ' definitions</span></summary><div>' +
      ((file.symbols || []).map(symbol => '<div class="lens-symbol"><code>' + esc(symbol.name) + '</code><span>' + esc(symbol.status) + '</span></div>').join('') || '<p class="sub">' + esc(file.analysis) + '. Inspect the diff in your editor.</p>') +
      (file.symbols_omitted ? '<p class="sub">' + esc(file.symbols_omitted) + ' additional definitions omitted.</p>' : '') + '</div></details>').join('') +
    '<p class="lens-no-results" hidden>No files match your search.</p>' + (!files.length ? '<p>No changed files in this scope.</p>' : '') + '</div>' +
    '<div data-lens-panel="checks" hidden><h3>' + esc(gap.title || 'Verification evidence') + '</h3><p>' + esc(gap.detail || 'No matching check evidence available.') + '</p><ul class="lens-check-list">' + (checkpoints || '<li>No checks recorded for this review.</li>') + '</ul><p class="sub">A passing check is not proof that the task is complete.</p>' +
    (gap.needs_attention ? '<button class="btn-primary" onclick="copyFinishRequest(' + jsArg(review.receipt_id || '') + ')">Copy check request</button>' : '') + '</div>' +
    '<footer class="lens-footnote"><details><summary>Scope and evidence limits' + (lens.partial ? ' · Partial evidence' : '') + '</summary><p>' + esc(lens.limitation) + '</p><p>' + esc(lens.checkpoint_label || 'Checkpoint not confirmed') + '</p>' +
    (lens.mermaid ? '<details><summary>Portable Mermaid source</summary><pre class="lens-source">' + esc(lens.mermaid) + '</pre></details>' : '') + '</details></footer></section>';
}

function switchLensView(element, name) {
  const root = element.closest('.lens-studio');
  if (!root || !['overview','files','checks'].includes(name)) return;
  root.querySelectorAll('[data-lens-panel]').forEach(panel => { panel.hidden = panel.dataset.lensPanel !== name; });
  root.querySelectorAll('[data-lens-view]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.lensView === name)));
}

function openLensFile(element, index) {
  const root = element.closest('.lens-studio');
  switchLensView(element, 'files');
  const search = root.querySelector('input[type="search"]');
  search.value = '';
  filterLensFiles(search);
  const file = root.querySelector('[data-file-index="' + index + '"]');
  if (file) { file.open = true; file.querySelector('summary').focus(); file.scrollIntoView({block:'nearest'}); }
}

function filterLensFiles(input) {
  const root = input.closest('.lens-studio'), query = input.value.trim().toLowerCase();
  let shown = 0;
  root.querySelectorAll('.lens-file').forEach(file => { file.hidden = !file.textContent.toLowerCase().includes(query); if (!file.hidden) shown++; });
  root.querySelector('.lens-no-results').hidden = shown > 0 || !query;
}

let changeLensExportText = '';
async function prepareChangeLensExport(receiptId) {
  changeLensExportText = '';
  try {
    const response = await fetch(`/api/delivery-reviews?receipt_id=${encodeURIComponent(receiptId)}`);
    if (!response.ok) throw new Error('refresh failed');
    const data = await response.json();
    const review = (data.reviews || []).find(row => row.receipt_id === receiptId);
    if (!review || !review.change_lens || review.change_lens.export_available === false) throw new Error('review unavailable');
    changeLensExportText = review.change_lens.markdown;
    document.getElementById('changeLensExportText').textContent = changeLensExportText;
    document.getElementById('changeLensExport').showModal();
  } catch (error) { showToast('Could not refresh this change. No brief was prepared.', 'error'); }
}

function copyChangeLensExport() {
  if (changeLensExportText) return copyText(changeLensExportText, 'Markdown copied. Review it before posting to your PR tool.');
}

function finishCheckCard(review, compact = false) {
  const gap = review.finish_check;
  if (!gap) return '';
  if (gap.status === 'unavailable') return `<section class="finish-card"><h3>Original checkout unavailable</h3><p>The saved review cannot be checked against its original files.</p><p class="sub">Recorded checkout: ${esc(gap.project_path || 'Unknown')}</p><button class="btn-quiet" onclick="loadDeliveryReviews()">Retry evidence</button></section>`;
  const id = review.receipt_id || '';
  if (compact && gap.status === 'changed') return `<section class="finish-card finish-work-row"><div><span class="label">WORKING COPY · NEEDS REFRESH</span><h3>${esc((review.snapshot || {}).branch || 'Current work')}</h3><p>New edits are ready to inspect. Build a fresh view of this checkout.</p></div><div class="actions"><button class="btn-primary" onclick="refreshFinishCheckout(${jsArg(id)})">Review current checkout</button><button class="btn-quiet" onclick="openDeliveryReview(${jsArg(id)})">View saved review</button></div></section>`;
  if (compact) return `<section class="finish-card finish-work-row"><div><span class="label">${esc(gap.title)}</span><h3>${esc((review.snapshot || {}).branch || 'Current work')}</h3><p>${esc(gap.detail)}</p></div><div class="actions"><button class="btn-primary" onclick="openDeliveryReview(${jsArg(id)})">Understand this change</button>${gap.needs_attention && !gap.dismissed ? `<button class="btn-quiet" onclick="dismissFinishCheck(${jsArg(id)})">Dismiss for 24 hours</button>` : ''}</div></section>`;
  const checks = (gap.checks || []).map(row => `<li>${esc(row.runner || 'Check')}: ${esc(row.status)} <span class="sub">(${esc(row.scope || 'unknown scope')})</span></li>`).join('');
  return `<section class="finish-card ${gap.needs_attention ? 'finish-attention' : 'finish-recorded'}">
    <div class="label">${esc((review.snapshot || {}).branch || 'Checkout')} · ${compact ? 'Change Lens' : 'Finish Check'}</div>
    <h3>${esc(gap.title)}</h3><p>${esc(gap.detail)}</p>
    ${compact ? '' : `<p class="sub">${esc(gap.path_note)}</p>${checks ? `<ul>${checks}</ul>` : ''}`}
    <div class="actions">${compact
      ? `<button class="btn-primary" onclick="openDeliveryReview(${jsArg(id)})">Understand this change</button>`
      : `${gap.needs_attention ? `<button class="btn-primary" onclick="copyFinishRequest(${jsArg(id)})">Copy check request</button>` : ''}<button class="btn-quiet" onclick="loadDeliveryReviews()">Refresh evidence</button>${gap.status === 'changed' && gap.project_path ? `<button class="btn-quiet" onclick="refreshFinishCheckout(${jsArg(id)})">Review current checkout</button>` : ''}`}
      ${gap.needs_attention && !gap.dismissed ? `<button class="btn-quiet" onclick="dismissFinishCheck(${jsArg(id)})">Dismiss for 24 hours</button>` : ''}
    </div>${gap.dismissed ? '<p class="sub">Dismissed for this evidence. New evidence can surface again.</p>' : ''}
  </section>`;
}

function renderFinishInbox(reviews) {
  const inbox = document.getElementById('finishInbox');
  const recent = document.getElementById('finishRecent');
  if (!inbox || !recent) return;
  const seen = new Set();
  const latest = reviews.filter(row => {
    const key = (row.snapshot || {}).checkout_id || row.receipt_id;
    if (row.superseded_by || seen.has(key)) return false;
    seen.add(key); return true;
  });
  const attention = latest.filter(row => row.finish_check && row.finish_check.status !== 'unavailable' && row.finish_check.needs_attention && !row.finish_check.dismissed);
  inbox.innerHTML = attention.length ? attention.map(row => finishCheckCard(row, true)).join('')
    : `<div class="finish-empty"><h3>${reviews.length ? 'No open Finish Checks' : 'Start with one checkout'}</h3><p>${reviews.length ? 'This only reflects recorded evidence. It does not prove your work is complete.' : 'Review a checkout to see which checks match its code state.'}</p><button class="btn-quiet" onclick="showView('receipts')">Review a checkout</button></div>`;
  recent.innerHTML = latest.length ? latest.map(row => `<div class="finish-recent-row"><span>${esc((row.snapshot || {}).branch || 'Checkout')} · ${esc((row.finish_check || {}).title || 'Evidence unavailable')}</span><button class="btn-quiet" onclick="openDeliveryReview(${jsArg(row.receipt_id || '')})">View evidence</button></div>`).join('') : '<p class="empty">No local review has been requested or delivery observed yet.</p>';
}

async function copyFinishRequest(receiptId) {
  try {
    const response = await fetch(`/api/delivery-reviews?receipt_id=${encodeURIComponent(receiptId)}`);
    if (!response.ok) throw new Error('refresh failed');
    const data = await response.json();
    const review = (data.reviews || []).find(row => row.receipt_id === receiptId);
    if (!review || !review.finish_check) throw new Error('review unavailable');
    if (review.finish_check.status === 'unavailable') throw new Error('review unavailable');
    if (!review.finish_check.needs_attention) {
      await loadDeliveryReviews();
      showToast('A passing check is now recorded. Review its scope.'); return;
    }
    copyText(review.finish_check.request, 'Check request copied. Paste it into your coding tool.');
  } catch (error) { showToast('Could not refresh evidence. Nothing was copied.', 'error'); }
}

async function dismissFinishCheck(receiptId) {
  const review = deliveryReviewsCache.find(row => row.receipt_id === receiptId);
  if (!review || !review.finish_check) return;
  try {
    const response = await fetch('/api/companion-skip', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({state: 'finish_check', receipt_id: receiptId, key: review.finish_check.key})});
    if (!response.ok) throw new Error('dismiss failed');
    await loadDeliveryReviews();
  } catch (error) { showToast('Evidence changed or dismissal failed. Refresh and try again.', 'error'); }
}

async function refreshFinishCheckout(receiptId) {
  const review = deliveryReviewsCache.find(row => row.receipt_id === receiptId);
  const project = review && review.finish_check && review.finish_check.project_path;
  if (!project) return;
  try {
    const response = await fetch('/api/delivery-review', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project_path: project})});
    const next = await response.json();
    if (!response.ok || next.error) throw new Error('review failed');
    deliveryReviewTransient = null;
    await loadDeliveryReviews();
    openDeliveryReview(next.receipt_id);
  } catch (error) { showToast('Could not review the current checkout.', 'error'); }
}

function deliveryReviewCard(review) {
  const event = review.event || {};
  const snapshot = review.snapshot || {};
  const workflow = review.workflow || {};
  const checks = (review.verifications || []).filter(row => row && row.exact_state);
  const files = snapshot.changed_files || [];
  const commitShown = Number(snapshot.commit_count_shown ?? (snapshot.commit_shas || []).length);
  const commitTotal = Number(snapshot.commit_count_total ?? commitShown);
  const fileShown = Number(snapshot.changed_file_count_shown ?? files.length);
  const fileTotal = Number(snapshot.changed_file_count_total ?? snapshot.changed_file_count ?? fileShown);
  const commitScope = snapshot.commits_complete === false ? `${commitTotal} commits (${commitShown} shown; HEAD preserved)` : `${commitTotal} commits`;
  const fileScope = snapshot.files_complete === false ? `${fileTotal} files (${fileShown} shown)` : `${fileTotal} files`;
  const branch = snapshot.branch || 'detached HEAD';
  const statusClass = event.status === 'confirmed' ? 'active' : 'ended';
  const objectiveClaim = review.objective || {};
  const objectiveText = objectiveClaim.text || review.objective_label || 'Objective unavailable';
  const objective = objectiveClaim.provenance === 'inferred'
    ? `${objectiveText} (${objectiveClaim.inference_basis === 'commit_subject' ? 'drafted from commit subject' : 'inferred from linked session'}; confirm before sharing)`
    : objectiveText;
  const objectiveAvailable = Boolean(objectiveClaim.text);
  const approved = review.approval_valid === true;
  const hadApproval = Boolean((review.approval || {}).approved_at);
  const approvalButton = approved
    ? ''
    : `<button class="btn-primary" onclick="approveDeliveryReview(${jsArg(review.receipt_id || '')})" ${objectiveAvailable && review.current_state_matches ? '' : 'disabled'}>${hadApproval ? 'Reapprove changed summary' : 'Confirm objective & approve'}</button>`;
  const copyDisabled = approved && objectiveAvailable ? '' : 'disabled';
  const approvalStatus = approved
    ? (objectiveAvailable ? 'Approved for this exact evidence' : 'Approved; re-enter the objective to copy the summary')
    : (review.current_state_matches ? (objectiveAvailable ? 'Approval required before copying' : 'Enter or infer an objective before approval') : 'Checkout changed; regenerate this review');
  const verification = checks.length
    ? `<ul>${checks.slice(0, 5).map(row => `<li><strong>${esc(row.runner || 'Check')}</strong>: ${esc(row.status || 'result unknown')} <span class="sub">(${esc(row.scope || 'unknown scope')})</span></li>`).join('')}</ul>`
    : '<p>No verification is bound to this exact Git state.</p>';
  const contribution = workflow.session_count
    ? `<p>${esc(workflow.session_count)} linked session${workflow.session_count === 1 ? '' : 's'} · ${esc(workflow.user_turns || 0)} user turns · ${esc(workflow.model_calls || 0)} model calls · ${esc(workflow.tool_calls || 0)} tool calls</p>`
    : '<p>No session is linked by an exact commit receipt.</p>';
  const fileList = files.length
    ? `<ul>${files.slice(0, 6).map(path => `<li>${esc(path)}</li>`).join('')}${fileShown > 6 ? `<li>+${esc(fileShown - 6)} more shown path${fileShown - 6 === 1 ? '' : 's'}</li>` : ''}${fileTotal > fileShown ? `<li>+${esc(fileTotal - fileShown)} paths omitted by the evidence limit</li>` : ''}</ul>`
    : `<p>${snapshot.evidence_available === false ? 'The local Git range is no longer available.' : 'No changed paths were observed.'}</p>`;
  const attention = review.attention || [];
  return `<article class="delivery-review-item" data-delivery-receipt="${esc(review.receipt_id || '')}" tabindex="-1">
    ${typeof changeLensCard === 'function' ? changeLensCard(review) : ''}
    ${typeof finishCheckCard === 'function' ? finishCheckCard(review) : ''}
    <details class="finish-evidence"><summary>View delivery evidence and PR summary</summary>
    <div class="delivery-review-title">
      <div><h3>${esc(branch)}</h3><p>${esc(deliveryDestination(review))} · ${esc(String(snapshot.head_sha || '').slice(0, 12))}</p></div>
      <span class="session-state ${statusClass}">${esc(deliveryStatusLabel(review))}</span>
    </div>
    <div class="delivery-review-grid">
      <div class="delivery-review-block"><h4>Objective</h4><p>${esc(objective)}</p></div>
      <div class="delivery-review-block"><h4>Delivered range</h4><p><strong>${esc(commitScope)}</strong> · <strong>${esc(fileScope)}</strong> · +${esc(snapshot.lines_added || 0)}/-${esc(snapshot.lines_removed || 0)}</p></div>
      <div class="delivery-review-block"><h4>Verification</h4>${verification}</div>
      <div class="delivery-review-block"><h4>Workflow evidence</h4>${contribution}</div>
    </div>
    ${renderWorkUnderstanding(review.work_understanding, true)}
    <details class="delivery-review-evidence"><summary>Changed paths and evidence limits</summary>
      <div class="delivery-review-grid delivery-review-detail-grid">
        <div class="delivery-review-block"><h4>Changed paths</h4>${fileList}</div>
        <div class="delivery-review-block"><h4>Needs attention</h4>${attention.length ? `<ul>${attention.map(item => `<li>${esc(item)}</li>`).join('')}</ul>` : '<p>No evidence gaps recorded.</p>'}</div>
      </div>
    </details>
    <div class="delivery-review-actions">
      ${approvalButton}
      <button class="btn-quiet" onclick="copyDeliverySummary(${jsArg(review.receipt_id || '')})" ${copyDisabled}>Copy PR summary</button>
      ${event.pull_request_url ? `<a class="btn-quiet" href="${esc(event.pull_request_url)}" target="_blank" rel="noreferrer">Open pull request</a>` : ''}
      <span class="sub">${esc(approvalStatus)}${event.status === 'confirmed' ? '' : ' · Local candidate; remote delivery is not confirmed'}</span>
    </div>
    </details>
  </article>`;
}

function deliveryReviewLauncher() {
  const projects = deliveryReviewProjects();
  const options = projects.map(path => `<option value="${esc(path)}">${esc(projectName({ project_full: path }))}</option>`).join('');
  return `<div class="delivery-review-create">
    <select id="deliveryReviewProject" aria-label="Checkout to review" ${projects.length ? '' : 'disabled'}>
      ${options || '<option value="">No Git checkout observed</option>'}
    </select>
    <input id="deliveryReviewObjective" type="text" maxlength="2000" aria-label="Objective for this review" placeholder="Objective (kept only for this preview)">
    <button class="btn-quiet" id="deliveryReviewCreateButton" onclick="createDeliveryCandidate()" ${projects.length ? '' : 'disabled'}>Review checkout</button>
  </div>`;
}

function renderDeliveryReviews(data) {
  const section = document.getElementById('deliveryReviews');
  const body = document.getElementById('deliveryReviewBody');
  if (!section || !body) return;
  const lensStates = new Map([...(body.querySelectorAll ? body.querySelectorAll('.lens-studio') : [])].map(root => [root.dataset.lensReceipt, {
    view: root.querySelector('[data-lens-view][aria-pressed="true"]')?.dataset.lensView || 'overview',
    search: root.querySelector('input[type="search"]')?.value || '',
    focused: root.querySelector('input[type="search"]') === document.activeElement,
    open: [...root.querySelectorAll('.lens-file[open]')].map(file => file.dataset.fileIndex),
  }]));
  const oldProject = document.getElementById('deliveryReviewProject');
  const oldObjective = document.getElementById('deliveryReviewObjective');
  const projectValue = oldProject ? oldProject.value : '';
  const objectiveValue = oldObjective ? oldObjective.value : '';
  const restoreObjectiveFocus = oldObjective && document.activeElement === oldObjective;
  const selectionStart = restoreObjectiveFocus ? oldObjective.selectionStart : null;
  const selectionEnd = restoreObjectiveFocus ? oldObjective.selectionEnd : null;
  section.hidden = false;
  deliveryReviewsCache = (data && data.reviews) || [];
  renderFinishInbox(deliveryReviewsCache);
  deliveryReviewPrivacy = (data && data.privacy) || deliveryReviewPrivacy;
  deliveryReviewCoverage = (data && data.automatic_coverage) || deliveryReviewCoverage;
  const list = deliveryReviewsCache.length
    ? `<div class="delivery-review-list">${deliveryReviewsCache.map(deliveryReviewCard).join('')}</div>`
    : '<div class="empty">No delivery evidence recorded yet.</div>';
  body.innerHTML = `${deliveryReviewLauncher()}${list}<p class="delivery-review-privacy">${esc(deliveryReviewPrivacy || 'Objective text is not retained in AIWatcher state.')}</p>${deliveryReviewCoverage ? `<p class="delivery-review-privacy">${esc(deliveryReviewCoverage)}</p>` : ''}`;
  for (const root of (body.querySelectorAll ? body.querySelectorAll('.lens-studio') : [])) {
    const saved = lensStates.get(root.dataset.lensReceipt);
    if (!saved) continue;
    switchLensView(root.querySelector('[data-lens-view]'), saved.view);
    const search = root.querySelector('input[type="search"]');
    search.value = saved.search;
    filterLensFiles(search);
    root.querySelectorAll('.lens-file').forEach(file => { file.open = saved.open.includes(file.dataset.fileIndex); });
    if (saved.focused && saved.view === 'files') search.focus({preventScroll:true});
  }
  const project = document.getElementById('deliveryReviewProject');
  const objective = document.getElementById('deliveryReviewObjective');
  if (project && [...project.options].some(option => option.value === projectValue)) project.value = projectValue;
  if (objective) objective.value = objectiveValue;
  if (restoreObjectiveFocus && objective) {
    objective.focus({ preventScroll: true });
    if (selectionStart !== null && selectionEnd !== null) objective.setSelectionRange(selectionStart, selectionEnd);
  }
}

function renderDeliveryReviewTile(review) {
  const host = document.getElementById('deliveryReviewTile');
  if (!host) return;
  if (!review || !review.ready || (review.event || {}).status !== 'confirmed') {
    host.hidden = true;
    host.innerHTML = '';
    return;
  }
  const snapshot = review.snapshot || {};
  const commitCount = Number(snapshot.commit_count_total ?? (snapshot.commit_shas || []).length);
  host.hidden = false;
  host.className = 'card metric-card metric-green';
  host.innerHTML = `<div class="label">Delivery review ready</div>
    <div class="value">${esc(commitCount)} commit${commitCount === 1 ? '' : 's'}</div>
    <div class="sub">${esc(deliveryStatusLabel(review))} · <button class="link-inline" onclick="openDeliveryReview(${jsArg(review.receipt_id || '')})">review evidence</button></div>`;
}

function focusDeliveryReview(receiptId) {
  if (!receiptId) return;
  const target = [...document.querySelectorAll('[data-delivery-receipt]')]
    .find(node => node.dataset.deliveryReceipt === receiptId);
  if (!target) return;
  window.setTimeout(() => {
    target.scrollIntoView({ block: 'center', behavior: 'auto' });
    const header = document.querySelector('header');
    if (header) {
      const targetTop = target.getBoundingClientRect().top;
      const headerBottom = header.getBoundingClientRect().bottom;
      if (targetTop < headerBottom + 12) {
        window.scrollBy({ top: targetTop - headerBottom - 12, behavior: 'auto' });
      }
    }
    target.focus({ preventScroll: true });
  }, 30);
}

async function markDeliveryReviewViewed(receiptId) {
  const review = deliveryReviewsCache.find(row => row.receipt_id === receiptId);
  if (!review || !review.ready) return;
  try {
    const response = await fetch('/api/delivery-review-viewed', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ receipt_id: receiptId }),
    });
    if (!response.ok) throw new Error('save failed');
    review.ready = false;
    review.viewed_at = new Date().toISOString();
    renderDeliveryReviewTile(deliveryReviewsCache.find(row => row.ready));
    renderDeliveryReviews({
      reviews: deliveryReviewsCache,
      privacy: deliveryReviewPrivacy,
      automatic_coverage: deliveryReviewCoverage,
    });
    focusDeliveryReview(receiptId);
  } catch (error) {
    showToast('Could not mark the delivery review as viewed.', 'error');
  }
}

async function approveDeliveryReview(receiptId) {
  const review = deliveryReviewsCache.find(row => row.receipt_id === receiptId);
  const objective = review && review.objective ? String(review.objective.text || '').trim() : '';
  if (!review || !objective) {
    showToast('Enter or infer an objective before approval.', 'error');
    return;
  }
  const ok = window.confirm('Approve this objective and exact Git evidence for the PR summary?');
  if (!ok) return;
  try {
    const response = await fetch('/api/delivery-review-approve', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        receipt_id: receiptId,
        evidence_hash: review.evidence_hash,
        objective,
        confirmed: true,
      }),
    });
    const updated = await response.json();
    if (!response.ok || updated.error) throw new Error(updated.error || 'approval failed');
    deliveryReviewTransient = updated;
    deliveryReviewsCache = deliveryReviewsCache.map(row => row.receipt_id === receiptId ? updated : row);
    renderDeliveryReviews({
      reviews: deliveryReviewsCache,
      privacy: deliveryReviewPrivacy,
      automatic_coverage: deliveryReviewCoverage,
    });
    focusDeliveryReview(receiptId);
    showToast('PR summary approved for this exact evidence.');
  } catch (error) {
    showToast(`Could not approve this summary: ${error.message || 'unknown error'}`, 'error');
  }
}

async function loadDeliveryReviews() {
  if (deliveryReviewsLoading) {
    return;
  }
  deliveryReviewsLoading = true;
  try {
    const selectedReceipt = new URLSearchParams(location.search).get('delivery');
    const reviewUrl = selectedReceipt
      ? `/api/delivery-reviews?receipt_id=${encodeURIComponent(selectedReceipt)}`
      : '/api/delivery-reviews?limit=5&compact=1';
    const data = await fetchDashboardJson(reviewUrl);
    if (deliveryReviewTransient) {
      const rows = data.reviews || [];
      const includesTransient = rows.some(row =>
        row.receipt_id === deliveryReviewTransient.receipt_id);
      data.reviews = includesTransient
        ? rows.map(row => {
          const prior = deliveryReviewTransient;
          if (row.receipt_id !== prior.receipt_id || !row.current_state_matches) return row;
          // Keep an in-memory author objective only while its underlying review
          // is unchanged. Always use freshly computed Finish Check and Lens.
          const sameEvidence = ['snapshot', 'verifications', 'contributions'].every(
            key => JSON.stringify(row[key]) === JSON.stringify(prior[key]));
          return sameEvidence ? {...prior, finish_check: row.finish_check,
            change_lens: row.change_lens, current_state_matches: row.current_state_matches} : row;
        })
        : [deliveryReviewTransient, ...rows];
    }
    renderDeliveryReviews(data);
    renderDeliveryReviewTile(data.latest_ready);
    const requested = new URLSearchParams(location.search).get('delivery');
    if (requested) focusDeliveryReview(requested);
  } catch (error) {
    renderDeliveryReviewTile(null);
    const inbox = document.getElementById('finishInbox');
    if (inbox) inbox.innerHTML = '<p class="empty">Finish Check could not refresh. Evidence is unavailable.</p><button class="btn-quiet" onclick="loadDeliveryReviews()">Retry</button>';
    const section = document.getElementById('deliveryReviews');
    const body = document.getElementById('deliveryReviewBody');
    if (section) section.hidden = false;
    if (body) body.innerHTML = `${deliveryReviewLauncher()}<div class="empty">Delivery evidence could not be loaded. Try again in a moment.</div>`;
  } finally {
    deliveryReviewsLoading = false;
  }
}

async function createDeliveryCandidate() {
  const select = document.getElementById('deliveryReviewProject');
  const objective = document.getElementById('deliveryReviewObjective');
  const button = document.getElementById('deliveryReviewCreateButton');
  if (!select || !select.value) return;
  if (button) button.disabled = true;
  try {
    const response = await fetch('/api/delivery-review', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_path: select.value, objective: objective ? objective.value : '' }),
    });
    const review = await response.json();
    if (!response.ok || review.error) throw new Error(review.error || 'review failed');
    deliveryReviewTransient = review;
    const existing = deliveryReviewsCache.findIndex(row => row.receipt_id === review.receipt_id);
    deliveryReviewsCache = existing >= 0
      ? deliveryReviewsCache.map((row, index) => index === existing ? review : row)
      : [review, ...deliveryReviewsCache];
    renderDeliveryReviews({
      reviews: deliveryReviewsCache,
      privacy: deliveryReviewPrivacy,
      automatic_coverage: deliveryReviewCoverage,
    });
    renderDeliveryReviewTile(deliveryReviewsCache.find(row => row.ready));
    focusDeliveryReview(review.receipt_id);
    showToast(
      (review.event || {}).status === 'confirmed'
        ? 'Objective applied to this confirmed review without retaining its text.'
        : 'Local candidate reviewed. Remote delivery is not yet confirmed.'
    );
  } catch (error) {
    showToast(`Could not review this checkout: ${error.message || 'unknown error'}`, 'error');
  } finally {
    if (button && button.isConnected) button.disabled = false;
  }
}

function copyDeliverySummary(receiptId) {
  const review = deliveryReviewsCache.find(row => row.receipt_id === receiptId);
  if (!review || !review.approval_valid || !(review.objective || {}).text) {
    showToast('Approve the exact summary and keep its objective visible before copying.', 'error');
    return false;
  }
  return copyText(review.summary_text || '', 'PR summary copied');
}

function openDeliveryReview(receiptId) {
  const url = new URL(location.href);
  url.searchParams.set('view', 'receipts');
  url.searchParams.set('delivery', receiptId);
  history.pushState({ view: 'receipts' }, '', url);
  showView('receipts', false);
  focusDeliveryReview(receiptId);
}
/* Prove's claim, and the coverage behind it.
 *
 * The surface was two tables of receipts: a log, which answers "what happened",
 * and not an argument, which is what "was any of this worth it" needs. The
 * argument was already written and rendering nowhere near here -- the server
 * builds `unbanked.headline` and its caption in _unbanked_card, and the caption
 * is careful about the thing that matters: uncommitted work in progress looks
 * exactly like exploration that went nowhere, and this cannot tell them apart.
 *
 * Coverage leads rather than trails. On a surface whose job is to be believed,
 * "80% of spend is measured and the rest is too recent to judge" is not a
 * hedge to bury under the tables -- it is the reason to trust the figures above
 * it. A proving surface that only reports its wins is the one nobody believes.
 */
function renderProveClaim(unbanked, survival) {
  const parts = [];

  if (unbanked && unbanked.available && unbanked.headline) {
    // The sentence carries the figure, so it is not also set beside it as a
    // headline number: the server's headline already opens with the amount,
    // and a figure next to it printed "$64.52 -- $64.52 of the last 7 days
    // has no commit behind it". One labelled statement of a number.
    //
    // No status rail. There is no baseline for how much unbanked spend is too
    // much -- exploration that goes nowhere is how the work gets done -- and
    // colouring it would assert a judgment nothing here can support.
    // The claim, and the split it is a claim about, side by side. Stating a
    // share without showing it makes the reader take the number on trust on the
    // one surface whose whole job is to be believed.
    const pct = Number(unbanked.unbanked_pct) || 0;
    parts.push(`<div class="claim-pair">
      <div class="verdict-card">
        <h3>${esc(unbanked.headline)}</h3>
        <p>${esc(unbanked.caption || '')}</p>
      </div>
      <div class="claim-evidence">
        <span class="claim-figure">${esc(unbanked.unbanked_label)}</span>
        <div class="split-bar" role="img" aria-label="${esc(unbanked.banked_label)} reached a commit, ${esc(unbanked.unbanked_label)} did not">
          <i style="width:${(100 - pct).toFixed(1)}%;background:var(--blue)"></i>
          <i style="width:${pct.toFixed(1)}%;background:var(--amber)"></i>
        </div>
        <div class="split-legend">
          <span><i style="background:var(--blue)"></i>Reached a commit &middot; ${esc(unbanked.banked_label)}</span>
          <span><i style="background:var(--amber)"></i>No commit behind it &middot; ${esc(unbanked.unbanked_label)}</span>
        </div>
        <p class="receipt-note">A commit banks the spend that preceded it, within
          ${esc(unbanked.max_lookback_hours || 12)} hours. Anything with no commit after it, or whose
          next commit came too late, stays unbanked.</p>
      </div>
    </div>`);
  } else {
    // Unmeasurable is its own state, with the reason, never a zero.
    parts.push(`<div class="empty">${esc((unbanked && unbanked.reason)
      || 'Spend cannot be attributed to commits in this window yet.')}</div>`);
  }

  if (survival && survival.available) {
    const tooRecent = survival.changes_too_recent
      ? ` ${esc(survival.changes_too_recent)} newer `
        + (survival.changes_too_recent === 1 ? 'change is' : 'changes are')
        + ` not old enough to judge yet, worth ${esc(survival.too_recent_label)}.`
      : '';
    parts.push(`<p class="receipt-note"><strong>What this is based on.</strong>
      ${esc(survival.cost_coverage_pct)}% of spend in the last ${esc(survival.window_days)} days is
      measured, across ${esc(survival.changes_measured)} changes old enough to judge.${tooRecent}
      Survival is a floor, not a verdict: reformatting and refactoring move attribution away from
      the original change, so the true figure is at least this good and never worse.</p>`);
  } else if (survival && survival.reason) {
    parts.push(`<p class="receipt-note"><strong>What this is based on.</strong>
      ${esc(survival.reason)}</p>`);
  }

  return parts.join('');
}
function renderInsightHeadline(totals) {
  const tokenScope = esc(totals.tokens_scope_label || 'Session totals');
  const split = totals.replayed_tokens_label && totals.replayed_share_pct
    ? `<span class="pill">${esc(totals.new_tokens_label)} new &middot; ${esc(totals.replayed_tokens_label)} replayed (${esc(totals.replayed_share_pct)}%) &middot; ${tokenScope}</span>`
    : `<span class="pill">${esc(totals.tokens_label)} tokens &middot; ${tokenScope}</span>`;
  return `<div class="headline">
    <span class="headline-figure">${esc(totals.api_value_label)}</span>
    <span class="headline-sub">${esc(totals.window_label)} &middot; ${esc(totals.sessions)} sessions</span>
    ${split}
  </div>`;
}
/* Replay compounding: cost per turn, split into what bought new work and what
   re-sent history you had already paid for. Stacked rather than two free lines,
   because the height of the stack is the turn's real cost -- the reader needs
   the total and the composition, and a stack gives both.

   Priced at the cache-read rate upstream, which is why the band stays modest in
   dollars even when it is most of the tokens. */
/* Daily spend against a trailing band of the user's own recent days.

   The band's edges are drawn soft, and that is not decoration. Resampling this
   distribution moves an edge by roughly half the band's own width even with a
   month of history -- daily AI spend is erratic enough that no realistic amount
   of data pins a quartile down. A crisp boundary would claim a precision that
   does not exist and invite reading "just above the line" as a finding.

   For the same reason nothing is marked for merely clearing the edge. Only days
   at least spike_multiple past it are flagged, which is the point where the
   verdict survives resampling 95%+ of the time. Nothing is ever marked for
   falling *below* the band: a low day may be a quiet day, a day off, or simply
   a day that is not over yet.

   Bars rather than a line, because a line has to pass through days with no
   activity at some height, and there is no honest height for a day that did not
   happen. A missing bar is the only mark that means "nothing here". */
function drawDailySpend(node, chart) {
  if (!node || !chart) return;
  const values = chart.values || [];
  if (values.length < 3) return;
  const W = 640, H = 190, padL = 52, padR = 12, padT = 12, padB = 26;
  const plot = { left: padL, right: W - padR, top: padT, bottom: H - padB };

  const ceiling = Math.max(...values, ...chart.band_high.filter(v => v != null)) * 1.08 || 1;
  const x = chartScale(0, values.length, plot.left, plot.right);
  const y = chartScale(0, ceiling, plot.bottom, plot.top);
  const svg = svgEl('svg', {
    viewBox: `0 0 ${W} ${H}`, class: 'runway-svg', role: 'img',
  });

  chartGrid(svg, plot, [0, ceiling / 2, ceiling], v => '$' + Math.round(v), y);

  // The band, as a soft ribbon. Segments are broken wherever the baseline is
  // unavailable, so the earliest days of a window simply have no backdrop
  // rather than borrowing a later one.
  let run = [];
  const flushBand = () => {
    if (run.length > 1) {
      const top = run.map(i => [x(i + 0.5), y(chart.band_high[i])]);
      const bottom = run.map(i => [x(i + 0.5), y(chart.band_low[i])]).reverse();
      svg.appendChild(svgEl('path', {
        d: chartPath(top) + 'L' + bottom.map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join('L') + 'Z',
        fill: chartToken('--line'), opacity: 0.55, stroke: 'none',
      }));
      chartLine(svg, run.map(i => [x(i + 0.5), y(chart.band_mid[i])]),'--line-strong', { width: 1, dash: '3 3' });
    }
    run = [];
  };
  values.forEach((_, index) => {
    if (chart.band_high[index] == null) flushBand();
    else run.push(index);
  });
  flushBand();

  const barWidth = Math.max(2, (x(1) - x(0)) * 0.62);
  values.forEach((value, index) => {
    if (!chart.active[index]) return;
    const height = Math.max(1, y(0) - y(value));
    svg.appendChild(svgEl('rect', {
      x: x(index + 0.5) - barWidth / 2, y: y(value), width: barWidth, height: height,
      fill: chartToken(chart.spikes[index] ? '--cyan' : '--blue'),
      opacity: index === chart.partial_index ? 0.55 : 1,
      rx: 1,
    }));
    if (chart.spikes[index]) {
      svg.appendChild(svgEl('circle', {
        cx: x(index + 0.5), cy: y(value) - 6, r: 2.2, fill: chartToken('--cyan'),
      }));
    }
  });

  // A full-height column per day, transparent, added last so it takes the
  // pointer. Same reasoning as the scatter's oversized hit circles: a 6px bar
  // you must hit dead-centre is not a target, and a day with no bar at all has
  // nothing to aim at otherwise -- which is exactly the day whose tooltip has
  // something worth saying.
  values.forEach((value, index) => {
    const hit = svgEl('rect', {
      x: x(index), y: plot.top, width: x(1) - x(0), height: plot.bottom - plot.top,
      class: 'spend-hit',
    });
    const lines = [chart.day_labels[index]];
    if (!chart.active[index]) {
      lines.push('No recorded activity');
    } else if (index === chart.partial_index) {
      lines.push(`${chart.labels[index]} so far — today is still in progress`);
    } else {
      lines.push(chart.labels[index]);
    }
    lines.push(chart.band_labels[index]
      ? `Usual for you then: ${chart.band_labels[index]}`
      : 'Not enough history yet to say what was usual');
    if (chart.spikes[index]) {
      lines.push(`At least ${chart.spike_multiple}x past the top of that`);
    }
    const title = document.createElementNS(SVG_NS, 'title');
    title.textContent = lines.join('\n');
    hit.appendChild(title);
    svg.appendChild(hit);
  });

  // Ends only. A tick under every day turns into a smear at thirty.
  const first = (chart.days[0] || '').slice(5);
  const last = (chart.days[chart.days.length - 1] || '').slice(5);
  chartText(svg, x(0.5), plot.bottom + 16, first, { anchor: 'start' });
  chartText(svg, x(values.length - 0.5), plot.bottom + 16, last, { anchor: 'end' });

  const summary = `Daily spend over ${values.length} days against a typical range of `
    + `${chart.band_label}. ${chart.spike_count} day${chart.spike_count === 1 ? '' : 's'} `
    + `at least ${chart.spike_multiple}x past the top of it.`;
  svg.setAttribute('aria-label', summary);
  const title = svgEl('title', {});
  title.textContent = summary;
  svg.appendChild(title);

  node.innerHTML = '';
  node.appendChild(svg);
}
function dailySpendCaption(chart) {
  if (!chart) return '';
  const parts = [];
  if (chart.spike_count) {
    parts.push(`<strong>${chart.spike_count}</strong> day${chart.spike_count === 1 ? '' : 's'} ran at least ${chart.spike_multiple}x past the top of your usual range`);
  }
  if (chart.quiet_days) {
    parts.push(`${chart.quiet_days} day${chart.quiet_days === 1 ? '' : 's'} had no recorded activity, drawn as a gap rather than a zero`);
  }
  if (chart.partial_index != null) parts.push('today is still in progress');
  // One span for the whole sentence: .feed-chart-note is a flex row, so loose
  // text either side of a <strong> would wrap as separate blocks.
  return `<p class="feed-chart-note"><span class="swatch-blue"></span>Daily spend
    <span class="swatch-cyan"></span>Well past your usual
    <span class="swatch-line"></span>Your middle half
    <span class="feed-chart-sentence">${esc(chart.band_label)} a day, around ${esc(chart.median_label)}${parts.length ? ' — ' + parts.join('; ') : ''}. The band describes your habits, not a budget.</span></p>`;
}

const REPLAY_MONTHS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
/* Turn times arrive as one start plus a seconds offset each, so they are
   assembled here rather than shipped as nine hundred formatted strings. */
function replayTurnTime(chart, index) {
  if (!chart || !chart.started_at) return '';
  const offset = (chart.second_offsets || [])[index] || 0;
  const at = new Date(new Date(chart.started_at).getTime() + offset * 1000);
  if (isNaN(at.getTime())) return '';
  const pad = value => String(value).padStart(2, '0');
  return `${at.getDate()} ${REPLAY_MONTHS[at.getMonth()]} ${pad(at.getHours())}:${pad(at.getMinutes())}`;
}
/* Three decimals. Turns here sit around forty cents and differ by fractions of
   one, so money()'s two would print a turn's total and its replayed part as the
   same number. */
function turnMoney(value) {
  return '$' + (value || 0).toFixed(3);
}
function drawReplaySplit(node, chart) {
  if (!node || !chart) return;
  const fresh = chart.fresh_usd || [], replayed = chart.replayed_usd || [];
  if (fresh.length < 3) return;

  const W = 640, H = 150, plot = { left: 52, right: 596, top: 12, bottom: 112 };
  // A cache-write turn is billed at a premium and can cost several times an
  // ordinary one. Scaling to the maximum lets two such turns flatten every other
  // turn into an unreadable strip along the axis, hiding the thing the chart
  // exists to show. So the axis is clipped near the top of the ordinary range and
  // the overflow is stated in the caption -- clipped, never silently truncated.
  const written = chart.written_usd || fresh.map(() => 0);
  const totals = fresh.map((v, i) => v + written[i] + replayed[i]);
  const ranked = totals.slice().sort((a, b) => a - b);
  const percentile = ranked[Math.floor(ranked.length * 0.9)] || ranked[ranked.length - 1];
  const ceiling = Math.max(percentile * 1.25, 0.01);
  const clipped = totals.filter(v => v > ceiling).length;
  const x = chartScale(0, fresh.length - 1, plot.left, plot.right);
  const y = chartScale(0, ceiling, plot.bottom, plot.top);
  const clamp = value => Math.max(plot.top, y(value));

  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, class: 'runway-svg', 'aria-hidden': 'true' });
  chartGrid(svg, plot, [0, ceiling / 2, ceiling], v => '$' + v.toFixed(2), y);

  const freshTop = fresh.map((v, i) => [x(i), clamp(v)]);
  const writeTop = fresh.map((v, i) => [x(i), clamp(v + written[i])]);
  const stackTop = fresh.map((v, i) => [x(i), clamp(v + written[i] + replayed[i])]);
  // Mark every turn that runs off the top, so a clipped peak reads as clipped
  // rather than as a turn that happened to touch the ceiling.
  totals.forEach((value, i) => {
    if (value <= ceiling) return;
    svg.appendChild(svgEl('circle', {
      cx: x(i), cy: plot.top, r: 2.5, fill: chartToken('--muted'),
    }));
  });
  node.dataset.clipped = String(clipped);
  const baseline = fresh.map((v, i) => [x(i), plot.bottom]);
  const area = (top, bottom) =>
    chartPath(top) + 'L' + bottom.slice().reverse().map(p => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join('L') + 'Z';

  // Three bands now, bottom to top: work actually done, the conversation being
  // written to cache, and the conversation being read back. Only the first is
  // new -- the other two are the same history paid for twice over, which is the
  // claim this card makes and could not previously show.
  svg.appendChild(svgEl('path', { d: area(stackTop, writeTop), fill: chartToken('--amber'), opacity: 0.22 }));
  svg.appendChild(svgEl('path', { d: area(writeTop, freshTop), fill: chartToken('--cyan'), opacity: 0.22 }));
  svg.appendChild(svgEl('path', { d: area(freshTop, baseline), fill: chartToken('--blue'), opacity: 0.22 }));
  // A 2px gap in the surface colour separates the bands -- never a border.
  chartLine(svg, freshTop, '--surface', { width: 4 });
  chartLine(svg, freshTop, '--blue');
  chartLine(svg, writeTop, '--surface', { width: 4 });
  chartLine(svg, writeTop, '--cyan');
  chartLine(svg, stackTop, '--amber');

  svg.appendChild(svgEl('line', {
    x1: plot.left, y1: plot.bottom, x2: plot.right, y2: plot.bottom,
    stroke: chartToken('--line-strong'), 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke',
  }));
  // Time, not turn numbers. A session this long runs across days, and "turn 400"
  // locates nothing a person remembers; "15 Aug 09:12" does.
  chartText(svg, plot.left, plot.bottom + 18, replayTurnTime(chart, 0), { anchor: 'start' });
  chartText(svg, plot.right, plot.bottom + 18, replayTurnTime(chart, fresh.length - 1), { anchor: 'end' });

  // Hover in two parts, because at nine hundred turns one column per turn is
  // two thirds of a pixel wide -- unhittable, and not worth hitting either,
  // since turn 437 and turn 438 have nothing to tell apart.
  //
  // The trend is sampled at a readable width instead: each column reports the
  // real turn nearest its centre, so the numbers are exact rather than averaged.
  // Averaging was the alternative and it would have flattened the one thing
  // worth stopping on -- a cache write is a single turn costing twenty times its
  // neighbours, and a mean across fifteen turns turns it into a bump.
  const replayAhead = [];
  let ahead = 0;
  for (let i = replayed.length - 1; i >= 0; i--) { replayAhead[i] = ahead; ahead += replayed[i]; }

  const addTip = (node, index, writeTokens) => {
    const lines = [`Turn ${(chart.first_turn_no || 1) + index} · ${replayTurnTime(chart, index)}`];
    const total = fresh[index] + written[index] + replayed[index];
    if (writeTokens) {
      lines.push(`${turnMoney(total)} — writing ${compactTokens(writeTokens)} tokens to cache`);
      lines.push('Storing the conversation so later turns read it back cheaply, not new work being done');
    } else {
      lines.push(`${turnMoney(total)}, of which ${turnMoney(replayed[index])} re-sent history`);
      lines.push(`${compactTokens((chart.resent_tokens || [])[index] || 0)} tokens of conversation re-sent`);
    }
    if (index < fresh.length - 1) {
      lines.push(`${'$' + replayAhead[index].toFixed(2)} more on replay over the ${fresh.length - 1 - index} turns after this`);
    }
    const title = document.createElementNS(SVG_NS, 'title');
    title.textContent = lines.join(String.fromCharCode(10));
    node.appendChild(title);
  };

  const span = plot.right - plot.left;
  const columns = Math.max(2, Math.floor(span / 18));
  for (let c = 0; c < columns; c++) {
    const left = plot.left + (span * c) / columns;
    const width = span / columns;
    const index = Math.min(fresh.length - 1, Math.max(0, Math.round(
      ((left + width / 2 - plot.left) / span) * (fresh.length - 1))));
    const hit = svgEl('rect', {
      x: left, y: plot.top, width: width, height: plot.bottom - plot.top, class: 'spend-hit',
    });
    addTip(hit, index, 0);
    svg.appendChild(hit);
  }

  // Cache writes get their own mark and their own target, added last so they win
  // the pointer. About one turn in seventy, and the only ones whose story the
  // shape of the line does not already tell.
  (chart.write_turns || []).forEach(write => {
    const top = clamp(fresh[write.i] + written[write.i] + replayed[write.i]);
    svg.appendChild(svgEl('circle', {
      cx: x(write.i), cy: Math.max(plot.top + 2, top - 5), r: 2.6,
      fill: chartToken('--cyan'), stroke: chartToken('--surface'), 'stroke-width': 1.5,
    }));
    const hit = svgEl('rect', {
      x: x(write.i) - 6, y: plot.top, width: 12, height: plot.bottom - plot.top, class: 'spend-hit',
    });
    addTip(hit, write.i, write.tokens);
    svg.appendChild(hit);
  });

  node.innerHTML = '';
  node.appendChild(svg);
}
function feedChartCaption(chart) {
  if (!chart) return '';
  return chart.kind === 'daily_spend' ? dailySpendCaption(chart) : replaySplitCaption(chart);
}
function replaySplitCaption(chart) {
  if (!chart) return '';
  // The share of the session's cost that was replay, which is the claim the card
  // above makes -- stated here so the chart and the sentence cannot drift.
  const share = chart.session_total_usd > 0
    ? Math.round(100 * chart.replayed_total_usd / chart.session_total_usd) : 0;
  const written = chart.session_total_usd > 0
    ? Math.round(100 * (chart.written_total_usd || 0) / chart.session_total_usd) : 0;
  // Writes are stated separately rather than folded into the replay figure. Both
  // are the same conversation being paid for again, but one is storing it and
  // one is reading it back, and they behave differently: writes are a few large
  // spikes, reads are every single turn.
  const writeNote = written >= 1
    ? ` A further <strong>${written}%</strong> went on writing it to cache.` : '';
  return `<p class="feed-chart-note"><span class="feed-chart-legend"><span class="swatch-blue"></span>New context
    <span class="swatch-cyan"></span>Written to cache
    <span class="swatch-amber"></span>Read back</span>
    <span class="feed-chart-sentence"><strong>${share}%</strong> of what this session cost across ${chart.turns} turns
    went on re-sent history.${writeNote} ${chart.session_turns > chart.turns
      ? `Showing the last ${chart.turns} of this session's ${chart.session_turns} turns.` : ''}
    <span data-clip-note></span></span></p>`;
}
/* Clipping is decided while drawing, so the note is filled in afterwards rather
   than guessed at caption time. */
function annotateClipping(node) {
  if (!node) return;
  const note = node.parentElement && node.parentElement.querySelector('[data-clip-note]');
  const clipped = Number(node.dataset.clipped || 0);
  if (!note) return;
  note.textContent = clipped
    ? `${clipped} cache-write turn${clipped === 1 ? ' runs' : 's run'} past the top of the axis.`
    : '';
}

/* One recommendation, and the rest on request.
 *
 * The screen is called Improve and its job is "what is the one behaviour I
 * should change next". Seven findings ranked by money is a ranking, not an
 * answer: a list of everything is advice about nothing, and the reader has to
 * do the choosing the ranking was supposed to do for them.
 *
 * _insight_feed already orders by impact_usd, so the first card is the one the
 * money says matters. Nothing is dropped -- the remainder folds, with its count
 * in the summary, because a fold with a bare title hides whether there is
 * anything behind it. The threshold for reading further should be a click, not
 * a scroll past six things you did not ask about.
 */
function renderInsightFeed(insights) {
  if (!insights || !insights.length) {
    return '<div class="empty">No notable local signals yet. Keep using AI tools and check back after a few sessions.</div>';
  }
  const [first, ...rest] = insights;
  const lead = renderInsightRows([first]);
  if (!rest.length) return lead;
  return lead + `<details class="aiw-details">
    <summary><span>${rest.length} more signal${rest.length === 1 ? '' : 's'}, ranked below this one</span></summary>
    <div class="details-body">${renderInsightRows(rest)}</div>
  </details>`;
}
function renderInsightRows(insights) {
  return insights.map(card => `<div class="feed-row ${esc(card.severity || 'info')}">
      <div class="feed-main${card.chart ? ' has-evidence' : ''}">
        <div class="feed-says">
          <strong>${esc(card.title)}</strong>
          <p>${esc(card.body)}</p>
          ${card.evidence_key ? `<p class="receipt-note">${esc(card.scope_note)} ${esc(card.rank_reason || '')}</p>
          <div class="improve-actions">
            <button class="btn-primary" data-key="${esc(card.evidence_key)}" onclick="reviewImprovement(this.dataset.key)">${esc(card.action_label)}</button>
            <label>Feedback <select data-key="${esc(card.evidence_key)}" onchange="saveImproveFeedback(this)">
              <option value="">Choose...</option>
              ${[['later','Later (24h)'],['expected','Expected'],['helpful','Helpful'],['not_helpful','Not helpful']].map(([value,label]) => `<option value="${value}" ${card.feedback === value ? 'selected' : ''}>${label}</option>`).join('')}
            </select></label>
          </div>` : ''}
          ${card.session_id && card.session_label ? `<p class="feed-session">Charted: <button class="link-inline" data-session="${esc(card.session_id)}" onclick="event.stopPropagation(); selectSession(this.dataset.session)">${esc(card.session_label)}</button></p>` : ''}
        </div>
        ${card.chart ? `<div class="feed-shows"><div class="feed-chart" data-feed-chart="${esc(card.id)}"></div>${feedChartCaption(card.chart)}</div>` : ''}
      </div>
      ${card.impact_label ? `<span class="feed-impact mono">${esc(card.impact_label)}</span>` : ''}
    </div>`).join('');
}
async function recordImproveDecision(key, decision) {
  const response = await fetch('/api/improve-decision', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({insight_key: key, decision, days: Number(document.getElementById('days').value || 7)})});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Could not save feedback.');
}
async function saveImproveFeedback(control) {
  if (!control.value) return;
  control.disabled = true;
  try {
    await recordImproveDecision(control.dataset.key, control.value);
    await load(false);
    showToast('Feedback saved locally.');
  } catch (error) { showToast(error.message, 'error'); }
  finally { control.disabled = false; }
}
function reviewImprovement(key) {
  const card = (currentData?.insights || []).find(item => item.evidence_key === key);
  if (!card) { showToast('Refresh Improve to get current evidence.', 'error'); return; }
  const dialog = document.getElementById('improveReview');
  dialog.innerHTML = `<div class="section-title"><h2 id="improveReviewTitle">${esc(card.action_label)}</h2>
    <button onclick="document.getElementById('improveReview').close()" aria-label="Close review">Close</button></div>
    <p>${esc(card.body)}</p><p class="receipt-note">${esc(card.scope_note)}</p>
    ${(card.next_steps || []).length ? `<ol>${card.next_steps.map(step => `<li>${esc(step)}</li>`).join('')}</ol>` : ''}
    <p>${(card.evidence || []).length} shown of ${card.evidence_total || 0} evidence sessions. Estimated session costs, not invoice spend.</p>
    <div class="improve-session-list">${(card.evidence || []).map(row => `<div class="improve-session">
      <div><strong>${esc(row.project)}</strong><p>${esc(row.tool)}${row.model ? ` · ${esc(row.model)}` : ''} · ${esc(row.session_id)} · $${Number(row.cost_usd || 0).toFixed(2)}</p></div>
      <button data-session="${esc(row.session_id)}" onclick="document.getElementById('improveReview').close(); selectSession(this.dataset.session)">Review session</button>
    </div>`).join('') || '<p>No matching sessions remain in this evidence snapshot.</p>'}</div>
    <div class="improve-actions"><button data-key="${esc(key)}" onclick="explainImprovement(this.dataset.key)">Ask about this signal</button></div>
    <p class="receipt-note">Local explanation by default. Optional AI Assist receives this finding and your question, not session paths, transcripts or source files.</p>`;
  dialog.showModal();
  recordImproveDecision(key, 'reviewed').catch(error => showToast(error.message, 'error'));
}
function explainImprovement(key) {
  document.getElementById('improveReview').close();
  openAskPanel('What should I do next for this signal, and how can I check whether it helped?', key);
  const checkbox = document.getElementById('askUseAiAssist');
  if (checkbox) checkbox.checked = false;
}
function renderImproveResults(results) {
  const rows = (results || []).map(item =>
    `<div class="improve-result"><strong>${esc(item.title)}</strong><p>${esc(item.body)}</p>
    <p class="receipt-note">${esc(item.at || '')}${item.session_id ? ` · ${esc(item.session_id)}` : ''}</p>
    ${item.session_id ? `<button data-session="${esc(item.session_id)}" onclick="selectSession(this.dataset.session)">Review evidence</button>` : ''}</div>`
  );
  return `<h3>Recent follow-up results</h3>${rows.length ? rows.slice(0, 3).join('') +
    (rows.length > 3 ? `<details class="aiw-details"><summary>${rows.length - 3} earlier results</summary>${rows.slice(3).join('')}</details>` : '')
    : '<p class="receipt-note">No compaction measurements or Fresh Start follow-ups recorded yet.</p>'}`;
}
// One decision per page load; see the call site.
let firstRunRouted = false;
let sessionsLoadedForDays = null;
let agentHierarchyLoadedForDays = null;
let reportLoadedForDays = null;
let reportLoading = false;
let freshStartReceiptsMarkedViewed = false;
let activeSettingsPanel = new URLSearchParams(location.search).get('settings') || 'general';
let aiAssistFormDirty = false;
// context_health rows, kept so the session drawer can show the health of the
// session it opened. Watch ranks; the drawer diagnoses -- and the diagnosis
// lives in this payload, not in /api/session.
let contextHealthCache = [];
let sessionRowsCache = [];
let agentHierarchyCache = { sessions: [] };
let agentHierarchyError = '';
let selectedAgentSessionId = '';
let selectedAgentId = '';
let agentMapMode = 'all';
let sessionsViewMode = new URLSearchParams(location.search).get('sessions_mode') === 'agents' ? 'agents' : 'list';
// Branch open/closed choices the reader made, keyed by session and agent so a
// 10s refresh re-renders the tree without undoing them.
let agentBranchChoices = new Map();
let agentHierarchyToken = 0;
let changeRowsCache = [];
let sessionSort = { key: 'updated_at', dir: 'desc' };
// The server returns rows already ordered -- by relevance when there is a search
// term, by recency otherwise. Re-sorting on arrival threw the relevance away, so
// a project search still looked unranked. The client only takes over once the
// reader picks a column.
let sessionSortChosen = false;
let changeSort = { key: 'cost_usd', dir: 'desc' };
async function markFreshStartReceiptsViewed() {
  if (freshStartReceiptsMarkedViewed) return;
  freshStartReceiptsMarkedViewed = true;
  try {
    await fetch('/api/handoff-receipts-viewed', { method: 'POST' });
  } catch (error) {
    // Receipt review acknowledgments should never block reading Evidence.
  }
}
async function quietFreshStartReminders() {
  try {
    await fetch('/api/companion-skip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ state: 'proof_pending' }),
    });
    freshStartReceiptsMarkedViewed = true;
    // A toggle that does not show its own state leaves the reader pressing it
    // again to find out whether the first press worked.
    const button = pressedButton();
    if (button) {
      button.setAttribute('aria-pressed', 'true');
      button.textContent = 'Reminders quieted';
      button.disabled = true;
    }
    showToast('Fresh Start reminders quieted. Receipts stay available here.');
  } catch (error) {
    showToast('Could not quiet Fresh Start reminders yet.', 'error');
  }
}
async function snoozeFreshStartProjects(projects, message) {
  const clean = [...new Set((projects || []).filter(Boolean))];
  if (!clean.length) {
    showToast('No reliable project path found to snooze.', 'error');
    return false;
  }
  try {
    const response = await fetch('/api/companion-skip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ state: 'control_recommended_group', projects: clean }),
    });
    if (!response.ok) throw new Error('snooze failed');
    const result = await response.json();
    const affected = Number(result.projects) || clean.length;
    showToast(message || `Fresh Start snoozed for ${affected} project${affected === 1 ? '' : 's'} for 48h.`);
    await load(true, true);
    return true;
  } catch (error) {
    showToast('Could not snooze Fresh Start projects yet.', 'error');
    return false;
  }
}
async function snoozeFreshStartProject(project, button) {
  const ok = await snoozeFreshStartProjects([project], 'Fresh Start snoozed for this project for 48h.');
  if (ok && button) {
    const row = button.closest('[data-project-full]');
    if (row) {
      row.classList.add('muted-card');
      row.dataset.freshStartActionable = 'false';
    }
  }
}
// The compact nudge's two verbs. Copy is the action -- the command carries the
// keep/drop focus built from the files touched since the commit -- and the
// receipt records that it happened. Later hides this commit's nudge; the next
// commit is a new one.
function copyTextFallback(text) {
  // The async clipboard API needs a secure context and a fresh user gesture;
  // a hidden textarea plus execCommand still works where it does not.
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (error) { ok = false; }
  area.remove();
  return ok;
}
// A same-session preparation message is distinct from the native command.
function renderCompactReview(item) {
  const active = ['nudge', 'copied'].includes(item.stage);
  const status = { nudge: 'Ready to review', copied: 'Command copied; compaction not yet observed. Monitoring continues.', compacting: 'Compaction command observed; waiting for completion.', compacted: 'Compaction boundary observed; waiting for the next measured reply.', confirmed: 'New context size observed.' }[item.stage] || 'Status unknown; refresh before acting.';
  return `<section class="detail-section compact-review">
    <h3>${esc(item.title || item.name || item.session_id)}</h3>
    <p><strong>Target:</strong> ${esc(item.tool_name || item.tool)} / ${esc(item.model || 'model unknown')} · ${esc(item.project || '')} · ${esc(item.session_id)}</p>
    <p><strong>Checkout:</strong> <code>${esc(item.checkout || 'unknown')}</code></p>
    <p><strong>Checkpoint:</strong> ${esc(item.sha_short)} · ${esc(item.subject || 'subject unavailable')} · ${esc(item.committed_at || 'time unknown')}</p>
    <p><strong>Why now:</strong> ${esc(item.dead_label)} of ${esc(item.latest_label)} observed context predates checkpoint ${esc(item.sha_short)}. A commit is an anchor; unfinished work may still exist.</p>
    <p><strong>Potential benefit:</strong> estimated ${esc(item.after_label)} context after compaction. This is a heuristic, not measured savings, reclaimed RAM, or disk space.</p>
    <p><strong>Status:</strong> ${esc(status)}</p>
    ${item.stage === 'confirmed' ? `<p><strong>Observed result:</strong> ${esc(item.before_shed_label || 'previous size unknown')} → ${esc(item.after_shed_label || item.latest_label)} context per reply.</p>` : ''}
    ${active ? `<ol>
      <li>Open this exact chat and wait for its current turn to finish. Confirm the identity above.</li>
      <li>Optional: paste the preservation brief below as a normal message. Review its summary before compacting.</li>
      <li>Copy the native command separately, paste it into that same chat, and submit it. Supported commands depend on your tool and surface.</li>
      <li>Continue when the tool finishes. AIWatcher watches for a log boundary and the next measured reply; missing evidence remains unconfirmed.</li>
    </ol>
    <details class="aiw-details"><summary>Session-specific preservation brief</summary><div class="details-body"><pre class="prompt-text">${esc(item.preservation_prompt)}</pre></div></details>
    <div class="copy-row">
      <button class="btn-quiet" data-text="${esc(item.preservation_prompt)}" onclick="copyText(this.dataset.text, 'Preservation brief copied. Paste as a normal message first.')">Copy preservation brief</button>
      <button class="btn-primary" title="${esc(item.command)}" onclick="copyCompactCommand(${esc(jsArg(item.session_id))}, ${esc(jsArg(item.sha))}, this.title, this)">Copy native command</button>
    </div>
    <p>Copying does not execute either step. The Companion clears its copy acknowledgement after 10 seconds and keeps monitoring.</p>` : '<p>No command is offered while compaction is underway or already observed.</p>'}
    <button class="btn-quiet" onclick="openCompactReview(${esc(jsArg(item.session_id))})">Refresh status</button>
    <button class="btn-quiet" onclick="selectSession(${esc(jsArg(item.session_id))})">Inspect session evidence</button>
  </section>`;
}
async function openCompactReview(sessionId) {
  const token = openDrawer('Compact this chat', 'Local evidence · actions stay in the owning app');
  setDrawerContent('<div class="loading">Checking the current compact evidence…</div>');
  try {
    const response = await fetch('/api/companion-state');
    if (!response.ok) throw new Error('Could not refresh compact evidence.');
    const state = await response.json();
    if (!isCurrentDrawer(token)) return;
    const item = ((state.compact || {}).sessions || []).find(row => row.session_id === sessionId);
    setDrawerContent(item ? renderCompactReview(item)
      : '<div class="empty">This chat no longer has a current compact recommendation. No command was copied. Review its session evidence if needed.</div>');
  } catch (error) {
    if (isCurrentDrawer(token)) setDrawerContent(`<div class="empty">${esc(error.message)} Reopen Review to retry. No command was copied.</div>`);
  }
}
async function copyCompactCommand(sessionId, sha, command, button) {
  let copied = false;
  try {
    await navigator.clipboard.writeText(command);
    copied = true;
  } catch (error) {
    copied = copyTextFallback(command);
  }
  if (!copied) {
    showToast('Could not reach the clipboard. The command is in the button\'s tooltip.', 'error');
    return;
  }
  showToast('Command copied. Paste into the reviewed chat; compaction is not yet confirmed.');
  if (button) {
    const label = button.textContent;
    button.textContent = 'Copied';
    button.disabled = true;
    window.setTimeout(() => { button.textContent = label; button.disabled = false; }, 2000);
  }
  try {
    await fetch('/api/compact-decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, sha, decision: 'copied', action_channel: 'dashboard' }),
    });
  } catch (error) {
    // The clipboard write is the outcome; a lost receipt is not worth a toast.
  }
}
async function deferCompact(sessionId, sha) {
  try {
    const response = await fetch('/api/compact-decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, sha, decision: 'later', action_channel: 'dashboard' }),
    });
    if (!response.ok) throw new Error('later failed');
    showToast('Compact nudge hidden until the next commit.');
    await load(true, true);
  } catch (error) {
    showToast('Could not save Later yet.', 'error');
  }
}
function visibleFreshStartProjects(button) {
  // Use the same list that made the batch button visible. Re-querying the DOM
  // after rendering let eligibility and identity drift between label and click.
  try {
    const projects = JSON.parse((button && button.dataset.projects) || '[]');
    return [...new Set((Array.isArray(projects) ? projects : []).filter(Boolean))];
  } catch (error) {
    return [];
  }
}
async function snoozeVisibleFreshStartProjects(button) {
  const projects = visibleFreshStartProjects(button);
  const ok = await snoozeFreshStartProjects(projects);
  if (ok && button) button.disabled = true;
}
async function continueFreshStartProject(sessionId, project) {
  const saved = await recordHandoffDecision({
    session_id: sessionId,
    project_full: project,
    reason: 'User chose to continue this project from the context review list.',
    body: 'User chose to continue this project from the context review list.',
    expected_saved_context_tokens: null,
  }, 'continue_here');
  if (!saved) {
    showToast('Could not save the Fresh Start decision yet.', 'error');
    return;
  }
  const quieted = await snoozeFreshStartProjects(
    [project],
    'Context review quieted for this project for 48h.'
  );
  if (!quieted) await load(true, true);
}
function setSessionsView(mode, updateUrl = true) {
  sessionsViewMode = mode === 'agents' ? 'agents' : 'list';
  const listPanel = document.getElementById('sessionListPanel');
  const agentPanel = document.getElementById('agentMapPanel');
  const listTab = document.getElementById('sessionsListTab');
  const agentTab = document.getElementById('sessionsAgentsTab');
  if (!listPanel || !agentPanel || !listTab || !agentTab) return;
  const showAgents = sessionsViewMode === 'agents';
  listPanel.hidden = showAgents;
  agentPanel.hidden = !showAgents;
  listTab.classList.toggle('active', !showAgents);
  agentTab.classList.toggle('active', showAgents);
  listTab.setAttribute('aria-selected', showAgents ? 'false' : 'true');
  agentTab.setAttribute('aria-selected', showAgents ? 'true' : 'false');
  listTab.tabIndex = showAgents ? -1 : 0;
  agentTab.tabIndex = showAgents ? 0 : -1;
  if (showAgents && agentHierarchyLoadedForDays !== document.getElementById('days').value) {
    loadAgentHierarchy();
  }
  if (updateUrl) {
    const url = new URL(location.href);
    if (showAgents) url.searchParams.set('sessions_mode', 'agents');
    else url.searchParams.delete('sessions_mode');
    history.replaceState({}, '', url);
  }
}
function handleSessionsTabKey(event) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  event.preventDefault();
  const ids = ['sessionsListTab', 'sessionsAgentsTab'];
  const current = Math.max(0, ids.indexOf(event.currentTarget && event.currentTarget.id));
  let next = current;
  if (event.key === 'Home') next = 0;
  else if (event.key === 'End') next = ids.length - 1;
  else next = (current + (event.key === 'ArrowRight' ? 1 : -1) + ids.length) % ids.length;
  const target = document.getElementById(ids[next]);
  setSessionsView(next === 1 ? 'agents' : 'list');
  target.focus();
}
function showView(view, updateUrl = true) {
  document.querySelectorAll('.view').forEach(node => {
    node.hidden = node.id !== `view-${view}`;
  });
  // The first-run screen hides the rail rather than merely going unhighlighted
  // in it. It is shown once and left once; a sidebar behind it would invite
  // wandering off before the one action it exists for, and every destination
  // in that rail is still empty on the machine it is shown to.
  const rail = document.querySelector('.product-nav');
  if (rail) rail.hidden = view === 'first-run';
  // Views swap in place while the window keeps its scroll offset, so arriving
  // from a card partway down one page dropped you the same distance into the
  // next one -- "Open Watch" sits well down Home and landed 774px past the
  // Context health section it was pointing at. Every caller here is a
  // navigation, and a navigation starts at the top of where it went.
  // Instant rather than smooth: this is a page change, not a scroll, and
  // animating a thousand pixels of a page the user never asked to see is worse
  // than simply being there.
  window.scrollTo(0, 0);
  // Every view has its own nav entry, so each highlights itself. Coverage used
  // to borrow this one -- it was a separate page duplicating what Settings
  // already showed, and it is gone.
  const activeView = view;
  const moreTools = document.querySelector('.finish-tools');
  if (moreTools && !['today', 'receipts', 'setup', 'first-run'].includes(view)) moreTools.open = true;
  document.querySelectorAll('.nav-tab').forEach(node => {
    node.classList.toggle('active', node.dataset.view === activeView);
  });
  if (updateUrl) {
    const url = new URL(location.href);
    const viewParam = view === 'today' ? 'home' : view;
    const previousParam = url.searchParams.get('view') || 'home';
    url.searchParams.set('view', viewParam);
    url.hash = '';
    if (previousParam !== viewParam) history.pushState({ view }, '', url);
    else history.replaceState({ view }, '', url);
  }
  const days = document.getElementById('days').value;
  if (view === 'sessions' && sessionsLoadedForDays !== days) loadSessions();
  if (view === 'sessions') setSessionsView(sessionsViewMode, false);
  if (view === 'receipts' && reportLoadedForDays !== days) loadReport();
  if (view === 'receipts') {
    markFreshStartReceiptsViewed();
    loadDeliveryReviews();
  }
}
function showSettingsPanel(panel) {
  const selected = panel || 'general';
  activeSettingsPanel = selected;
  document.querySelectorAll('[data-settings-panel-content]').forEach(node => {
    node.hidden = node.dataset.settingsPanelContent !== selected;
  });
  document.querySelectorAll('.settings-tab').forEach(node => {
    const active = node.dataset.settingsPanel === selected;
    node.classList.toggle('active', active);
    node.setAttribute('aria-selected', active ? 'true' : 'false');
  });
}
function changeWindow() {
  sessionsLoadedForDays = null;
  agentHierarchyLoadedForDays = null;
  reportLoadedForDays = null;
  const sessionsView = document.getElementById('view-sessions');
  if (sessionsView && !sessionsView.hidden && sessionsViewMode === 'list') {
    loadSessions();
  }
  if (sessionsView && !sessionsView.hidden && sessionsViewMode === 'agents') {
    agentHierarchyCache = { sessions: [] };
    agentHierarchyError = '';
    const body = document.getElementById('agentMapBody');
    const select = document.getElementById('agentSessionSelect');
    const coverage = document.getElementById('agentMapCoverage');
    const status = document.getElementById('agentMapStatus');
    if (body) body.innerHTML = '<div class="agent-map-empty"><strong>Loading agent relationships...</strong></div>';
    if (select) {
      select.innerHTML = '<option value="">Loading sessions...</option>';
      select.disabled = true;
    }
    if (coverage) coverage.textContent = 'Loading';
    if (status) status.textContent = 'Refreshing for the selected window...';
    loadAgentHierarchy();
  }
  load();
}
let sessionSearchTimer = null;
let sessionSearchController = null;
let sessionSearchToken = 0;
const SESSION_SEARCH_TIMEOUT_MS = 15000;

function cancelSessionSearch() {
  clearTimeout(sessionSearchTimer);
  sessionSearchTimer = null;
  sessionSearchToken += 1;
  if (sessionSearchController) sessionSearchController.abort();
  sessionSearchController = null;
}

function renderSessionSearchState(message, retry = false) {
  const rows = document.getElementById('sessionRows');
  const note = document.getElementById('sessionResultsNote');
  sessionRowsCache = [];
  if (note) note.textContent = message;
  if (!rows) return;
  rows.setAttribute('aria-busy', retry ? 'false' : 'true');
  rows.innerHTML = `<tr><td colspan="5"><div class="empty">${esc(message)}${retry
    ? ' <button type="button" class="row-action" onclick="loadSessions()">Retry</button> <button type="button" class="row-action" onclick="clearSessionFilters()">Clear filters</button>'
    : ''}</div></td></tr>`;
}

function debounceSessionSearch() {
  cancelSessionSearch();
  const token = sessionSearchToken;
  renderSessionSearchState('Searching local sessions...');
  sessionSearchTimer = setTimeout(() => loadSessions(token), 250);
}
function clearSessionFilters() {
  cancelSessionSearch();
  document.getElementById('sessionSearch').value = '';
  document.getElementById('sessionOutcomeFilter').value = '';
  document.getElementById('sessionStateFilter').value = '';
  loadSessions();
}

function agentStatusLabel(status) {
  return ({ running: 'Working', completed: 'Returned', idle: 'Idle', stale: 'Stale', interrupted: 'Interrupted', unknown: 'Unknown' })[status] || status || 'Unknown';
}

function agentEventLabel(eventName) {
  return ({ working: 'working', returned: 'returned findings', idle: 'latest turn complete', stale: 'last start is stale', started: 'started without fresh activity', interrupted: 'interrupted', archived: 'archived; outcome unknown', completed: 'completed', relationship_closed: 'relationship closed; outcome unknown', scan_limited: 'lifecycle scan limited', clock_skew: 'timestamp is in the future', unknown: 'unknown' })[eventName] || eventName || 'unknown';
}

function agentEvidenceLabel(source) {
  const labels = {
    rollout_lifecycle: 'rollout lifecycle',
    last_activity: 'rollout write',
    thread_metadata: 'thread metadata',
    spawn_edge: 'spawn relationship',
    clock_skew: 'clock-skew guard',
    rollout_scan_budget: 'rollout scan limit',
  };
  return String(source || 'unknown').split('+').map(part => labels[part] || part).join(' + ');
}

function agentSessionKind(session) {
  if (session.is_launch_session && session.status === 'running') return 'This task';
  if (session.is_launch_session) return 'Launch task';
  if (session.status === 'running') return 'Working';
  if (session.status === 'stale') return 'Stale';
  if (['idle', 'completed', 'interrupted'].includes(session.status)) return 'History';
  return 'Observed';
}

function shortAgentSessionId(sessionId) {
  return String(sessionId || '').slice(0, 8) || 'unknown';
}

function updateAgentHierarchyStatus() {
  const status = document.getElementById('agentMapStatus');
  if (!status) return;
  if (agentHierarchyError) {
    status.textContent = agentHierarchyError;
    return;
  }
  const checkedAt = new Date(agentHierarchyCache.generated_at || Date.now()).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  const evidenceTimes = (selectedAgentSession()?.agents || []).map(agent => Date.parse(agent.evidence_at || '')).filter(value => !Number.isNaN(value));
  const latestEvidence = evidenceTimes.length ? dateLabel(new Date(Math.max(...evidenceTimes)).toISOString()) : '';
  status.textContent = `Checked ${checkedAt}${latestEvidence ? ` · Selected session evidence ${latestEvidence}` : ''}`;
}

function selectedAgentSession() {
  const sessions = agentHierarchyCache.sessions || [];
  return sessions.find(session => session.selection_id === selectedAgentSessionId) || sessions[0] || null;
}

function selectAgentSession(sessionId) {
  selectedAgentSessionId = sessionId;
  selectedAgentId = '';
  renderAgentHierarchy();
}

function selectAgentNode(agentId) {
  selectedAgentId = agentId;
  renderAgentHierarchy();
}

function setAgentMapMode(mode) {
  agentMapMode = mode === 'all' ? 'all' : 'active';
  document.querySelectorAll('[data-agent-mode]').forEach(button => {
    const active = button.dataset.agentMode === agentMapMode;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  renderAgentHierarchy();
}

function visibleAgentNodes(session) {
  const agents = session.agents || [];
  if (agentMapMode === 'all') return agents;
  if (!session.active_count) return [];
  const byId = new Map(agents.map(agent => [agent.agent_id, agent]));
  const visible = new Set(agents.filter(agent => agent.status === 'running').map(agent => agent.agent_id));
  agents.filter(agent => agent.parent_agent_id === null).forEach(agent => visible.add(agent.agent_id));
  [...visible].forEach(agentId => {
    let current = byId.get(agentId);
    const seen = new Set();
    while (current && current.parent_agent_id && !seen.has(current.agent_id)) {
      seen.add(current.agent_id);
      visible.add(current.parent_agent_id);
      current = byId.get(current.parent_agent_id);
    }
  });
  return agents.filter(agent => visible.has(agent.agent_id));
}

// A Claude Code session that fans out to a dozen subagents printed every one of
// them, pushing the rest of the Sessions view off screen. Wide branches start
// closed; 6 is a layout default (about one screen of rows), not a measurement.
// A branch hiding a running agent starts open, since that is the row worth
// seeing, and a choice the reader made always wins.
const AGENT_BRANCH_AUTO_COLLAPSE_CHILDREN = 6;

function agentBranchKey(agentId) {
  return `${selectedAgentSessionId}|${agentId}`;
}

function agentBranchHasRunning(agent, agents, seen = new Set()) {
  if (seen.has(agent.agent_id)) return false;
  seen.add(agent.agent_id);
  return agents.some(child => child.parent_agent_id === agent.agent_id
    && (child.status === 'running' || agentBranchHasRunning(child, agents, seen)));
}

function agentBranchOpen(agent, children, agents) {
  const key = agentBranchKey(agent.agent_id);
  if (agentBranchChoices.has(key)) return agentBranchChoices.get(key);
  return children.length <= AGENT_BRANCH_AUTO_COLLAPSE_CHILDREN || agentBranchHasRunning(agent, agents);
}

function toggleAgentBranch(agentId, open) {
  agentBranchChoices.set(agentBranchKey(agentId), open);
  renderAgentHierarchy();
  const toggle = Array.from(document.querySelectorAll('[data-agent-toggle]')).find(node => node.dataset.agentToggle === agentId);
  if (toggle) toggle.focus();
}

function renderAgentBranch(agent, agents, ancestors = new Set()) {
  if (!agent || ancestors.has(agent.agent_id)) return '';
  if (ancestors.size >= 32) return '<li>Deeper relationships omitted from this view.</li>';
  const nextAncestors = new Set(ancestors);
  nextAncestors.add(agent.agent_id);
  const children = agents
    .filter(candidate => candidate.parent_agent_id === agent.agent_id)
    .sort((left, right) => Date.parse(left.created_at || '') - Date.parse(right.created_at || ''));
  const open = children.length ? agentBranchOpen(agent, children, agents) : false;
  const childLabel = `${children.length} subagent${children.length === 1 ? '' : 's'}`;
  const toggle = children.length
    ? `<button type="button" class="agent-branch-toggle" data-agent-toggle="${esc(agent.agent_id)}" onclick="toggleAgentBranch(this.dataset.agentToggle, ${open ? 'false' : 'true'})" aria-expanded="${open ? 'true' : 'false'}" aria-label="${open ? 'Collapse' : 'Expand'} ${esc(childLabel)} under ${esc(agent.name)}"><span class="agent-branch-chevron" aria-hidden="true"></span></button>`
    : '<span class="agent-branch-toggle-spacer" aria-hidden="true"></span>';
  return `<li>
    <div class="agent-branch-row">
      ${toggle}
      <button type="button" class="agent-node${selectedAgentId === agent.agent_id ? ' selected' : ''}" data-agent="${esc(agent.agent_id)}" onclick="selectAgentNode(this.dataset.agent)" aria-pressed="${selectedAgentId === agent.agent_id ? 'true' : 'false'}">
        <span class="agent-state-dot ${esc(agent.status)}" aria-hidden="true"></span>
        <span class="agent-node-copy"><strong>${esc(agent.name)}</strong><small>${esc(agent.role)} · ${esc(agentEventLabel(agent.latest_event))}${children.length && !open ? ` · ${esc(childLabel)} collapsed` : ''}</small></span>
        <span class="agent-status ${esc(agent.status)}">${esc(agentStatusLabel(agent.status))}</span>
      </button>
    </div>
    ${children.length && open ? `<ul>${children.map(child => renderAgentBranch(child, agents, nextAncestors)).join('')}</ul>` : ''}
  </li>`;
}

function renderAgentHierarchy() {
  const body = document.getElementById('agentMapBody');
  const select = document.getElementById('agentSessionSelect');
  const coverage = document.getElementById('agentMapCoverage');
  if (!body || !select || !coverage) return;
  const sessions = agentHierarchyCache.sessions || [];
  if (!agentHierarchyCache.available) {
    select.innerHTML = '<option value="">No agent sessions</option>';
    select.disabled = true;
    coverage.textContent = 'Unavailable';
    body.innerHTML = `<div class="agent-map-empty"><strong>Agent relationships unavailable</strong><p>${esc(agentHierarchyCache.reason || 'No supported local relationship metadata is available.')}</p></div>`;
    return;
  }
  if (!sessions.length) {
    select.innerHTML = '<option value="">No delegated sessions</option>';
    select.disabled = true;
    coverage.textContent = 'Observed';
    body.innerHTML = '<div class="agent-map-empty"><strong>No recorded agent relationships in this window</strong></div>';
    return;
  }
  if (!sessions.some(session => session.selection_id === selectedAgentSessionId)) {
    const selectedSession = (
      sessions.find(session => session.is_launch_session && session.status === 'running')
      || sessions.find(session => session.status === 'running')
      || sessions.find(session => session.is_launch_session)
      || sessions[0]
    );
    selectedAgentSessionId = selectedSession.selection_id;
  }
  const session = selectedAgentSession();
  const allAgents = session.agents || [];
  const agents = visibleAgentNodes(session);
  const runningCount = allAgents.filter(agent => agent.status === 'running').length;
  const returnedCount = allAgents.filter(agent => agent.status === 'completed').length;
  const staleCount = allAgents.filter(agent => agent.status === 'stale').length;
  const interruptedCount = allAgents.filter(agent => agent.status === 'interrupted').length;
  const idleCount = allAgents.filter(agent => agent.status === 'idle').length;
  const unknownCount = allAgents.filter(agent => agent.status === 'unknown').length;
  const staleRecordCount = Number(session.stale_record_count || 0);
  if (!agents.some(agent => agent.agent_id === selectedAgentId)) {
    selectedAgentId = (
      agents.find(agent => agent.agent_id === session.launch_agent_id)
      || agents.find(agent => agent.parent_agent_id === null)
      || agents[0]
      || {}
    ).agent_id || '';
  }
  const agent = agents.find(candidate => candidate.agent_id === selectedAgentId) || agents[0];
  const parent = agent ? allAgents.find(candidate => candidate.agent_id === agent.parent_agent_id) : null;
  const childCount = agent ? allAgents.filter(candidate => candidate.parent_agent_id === agent.agent_id).length : 0;
  const roots = agents.filter(candidate => candidate.parent_agent_id === null || !agents.some(parentCandidate => parentCandidate.agent_id === candidate.parent_agent_id));
  select.disabled = false;
  select.innerHTML = sessions.map(item => {
    const identity = sessionName(item) || projectName(item);
    return `<option value="${esc(item.selection_id)}"${item.selection_id === session.selection_id ? ' selected' : ''}>${esc(agentSessionKind(item))} · ${esc(identity)} · ${esc(shortAgentSessionId(item.session_id))} · ${esc(item.active_count)}/${esc(item.agent_count)} working</option>`;
  }).join('');
  coverage.textContent = `${sessions.length} session${sessions.length === 1 ? '' : 's'} observed`;
  body.innerHTML = `<div class="agent-map-summary" aria-label="Agent status summary">
      <span><strong>${esc(session.agent_count)}</strong> observed</span>
      <span><strong>${esc(runningCount)}</strong> working</span>
      <span><strong>${esc(returnedCount)}</strong> returned</span>
      ${idleCount ? `<span><strong>${esc(idleCount)}</strong> idle</span>` : ''}
      ${interruptedCount ? `<span><strong>${esc(interruptedCount)}</strong> interrupted</span>` : ''}
      ${staleCount ? `<span><strong>${esc(staleCount)}</strong> stale</span>` : ''}
      ${unknownCount ? `<span><strong>${esc(unknownCount)}</strong> unknown</span>` : ''}
      ${staleRecordCount ? `<span><strong>${esc(staleRecordCount)}</strong> stale record${staleRecordCount === 1 ? '' : 's'}</span>` : ''}
      ${agentMapMode === 'active' && session.agent_count > agents.length ? `<span><strong>${esc(session.agent_count - agents.length)}</strong> hidden</span>` : ''}
      <span class="agent-map-source">${session.tool === 'codex-cli' ? 'Lifecycle evidence + topology' : 'Recorded relationships'}</span>
    </div>
    <p class="receipt-note">${esc(session.relationship_note || 'Recorded delegation links; execution and successful return are unverified.')}</p>
    <p class="receipt-note">${esc(session.tool)} · Project: ${esc(session.project_full)} · Session: ${sessionName(session) ? `${esc(sessionName(session))} · ` : ''}${esc(session.session_id)}</p>
    <div class="agent-map-layout">
      <div class="agent-tree-pane">
        ${!agents.length ? '<p>No verified running agents. Choose All to inspect recorded relationships.</p>' : ''}
        <ul class="agent-tree" aria-label="Agent delegation hierarchy">${roots.map(root => renderAgentBranch(root, agents)).join('')}</ul>
      </div>
      <aside class="agent-detail-pane" aria-label="Selected agent detail">
        ${agent ? `<div class="agent-detail-title"><div><span>Selected agent</span><h4>${esc(agent.name)}</h4></div><span class="agent-status ${esc(agent.status)}">${esc(agentStatusLabel(agent.status))}</span></div>
          <dl>
            <dt>Role</dt><dd>${esc(agent.role)}</dd>
            <dt>Latest event</dt><dd>${esc(agentEventLabel(agent.latest_event))}</dd>
            <dt>Parent</dt><dd>${esc(parent ? parent.name : 'Root agent')}</dd>
            <dt>Children</dt><dd>${esc(childCount)}</dd>
            <dt>Evidence</dt><dd>${esc(agentEvidenceLabel(agent.evidence_source))}</dd>
            <dt>Confidence</dt><dd>${esc(String(agent.confidence || 'unknown').replace(/^./, value => value.toUpperCase()))}</dd>
            <dt>Last evidence</dt><dd>${esc(dateLabel(agent.evidence_at || agent.updated_at))}</dd>
            <dt>Relationship</dt><dd>${esc(agent.relationship_status || 'Root')}</dd>
            ${agent.metadata_warning === 'stale_open_edge' ? '<dt>Record</dt><dd>Open relationship is stale</dd>' : ''}
            ${agent.stale_after ? `<dt>Stale after</dt><dd>${esc(dateLabel(agent.stale_after))}</dd>` : ''}
          </dl>` : '<div class="empty">Select an agent.</div>'}
      </aside>
    </div>`;
  updateAgentHierarchyStatus();
}

async function loadAgentHierarchy(force = false) {
  const days = document.getElementById('days').value;
  const button = document.getElementById('agentMapRefresh');
  const status = document.getElementById('agentMapStatus');
  const focusedElement = document.activeElement;
  const focusedAgent = focusedElement && focusedElement.dataset ? focusedElement.dataset.agent : '';
  const token = ++agentHierarchyToken;
  if (button) {
    button.disabled = true;
    button.textContent = 'Refreshing...';
  }
  try {
    const res = await fetchDashboardJson(`/api/agent-hierarchy?days=${encodeURIComponent(days)}`, 15000, { cache: 'no-store' });
    const data = res;
    if (token !== agentHierarchyToken) return;
    const changed = JSON.stringify(data.sessions || []) !== JSON.stringify(agentHierarchyCache.sessions || [])
      || data.available !== agentHierarchyCache.available
      || data.reason !== agentHierarchyCache.reason;
    agentHierarchyCache = data;
    agentHierarchyError = '';
    agentHierarchyLoadedForDays = days;
    const restoreFocus = focusedAgent && document.activeElement === focusedElement;
    if (changed || force) renderAgentHierarchy();
    if (restoreFocus && (changed || force)) {
      const replacement = Array.from(document.querySelectorAll('[data-agent]')).find(node => node.dataset.agent === focusedAgent);
      if (replacement) replacement.focus();
    }
    updateAgentHierarchyStatus();
    const coverageNote = document.getElementById('agentMapCoverageNote');
    if (coverageNote) coverageNote.textContent = [
      ...(data.coverage || []).map(item => `${item.tool}: ${item.available ? 'relationship metadata available' : 'unavailable'}`),
      `Other tools: relationship coverage not yet available`,
      data.truncated ? 'Partial results: scan limit reached.' : '',
      data.partial ? 'Some local metadata is unavailable.' : '',
      data.undated_count ? `${data.undated_count} undated groups excluded from this window.` : '',
    ].filter(Boolean).join(' · ');
  } catch (error) {
    if (token !== agentHierarchyToken) return;
    const message = error && error.message ? error.message : 'Agent relationships could not be refreshed.';
    agentHierarchyError = message;
    if (agentHierarchyLoadedForDays !== days || !agentHierarchyCache.available) {
      agentHierarchyCache = { available: false, reason: message, sessions: [] };
      agentHierarchyLoadedForDays = days;
      renderAgentHierarchy();
    }
    if (status) status.textContent = message;
  } finally {
    if (button && token === agentHierarchyToken) {
      button.disabled = false;
      button.textContent = 'Refresh';
    }
  }
}
function compareValues(a, b, key) {
  const av = a && a[key] !== undefined && a[key] !== null ? a[key] : '';
  const bv = b && b[key] !== undefined && b[key] !== null ? b[key] : '';
  if (typeof av === 'number' || typeof bv === 'number') return Number(av || 0) - Number(bv || 0);
  const at = Date.parse(av);
  const bt = Date.parse(bv);
  if (!Number.isNaN(at) || !Number.isNaN(bt)) return (Number.isNaN(at) ? 0 : at) - (Number.isNaN(bt) ? 0 : bt);
  return String(av).localeCompare(String(bv), undefined, { sensitivity: 'base' });
}
function sortedRows(rows, sort) {
  return [...(rows || [])].sort((a, b) => {
    const result = compareValues(a, b, sort.key);
    return sort.dir === 'asc' ? result : -result;
  });
}
function updateSortIndicators(prefix, sort, keys) {
  keys.forEach(key => {
    const node = document.getElementById(`sort-${prefix}-${key}`);
    if (node) node.textContent = sort.key === key ? (sort.dir === 'asc' ? '▲' : '▼') : '';
  });
}
function setSessionSort(key) {
  sessionSortChosen = true;
  sessionSort = { key, dir: sessionSort.key === key && sessionSort.dir === 'desc' ? 'asc' : 'desc' };
  renderSessionRows(sessionRowsCache, Boolean(
    document.getElementById('sessionSearch').value.trim()
    || document.getElementById('sessionOutcomeFilter').value
    || document.getElementById('sessionStateFilter').value
  ));
}
function setChangeSort(key) {
  changeSort = { key, dir: changeSort.key === key && changeSort.dir === 'desc' ? 'asc' : 'desc' };
  document.getElementById('changeRows').innerHTML = renderChangeRows(changeRowsCache);
  updateSortIndicators('change', changeSort, ['committed_at', 'project', 'cost_usd', 'lines_changed', 'usd_per_line', 'survival_pct', 'usd_per_surviving_line']);
}
function renderSessionRows(rows, filtered) {
  updateSortIndicators('session', sessionSortChosen ? sessionSort : { key: null, dir: 'desc' },
    ['title', 'project', 'model', 'tokens_value']);
  const ordered = sessionSortChosen ? sortedRows(rows, sessionSort) : rows;
  const tokens = tokenColumnFormatter(ordered.map(s => s.tokens_value));
  const sharedNames = duplicateChatNames(rows);
  document.getElementById('sessionRows').innerHTML = rows.length
    ? ordered.map(s => `<tr class="clickable" onclick="selectSession('${esc(s.session_id)}')">
        <td><span class="session-chat-name" title="${esc(chatName(s))}">${esc(chatName(s))}</span>${sharedNames.has(chatName(s)) ? `<span class="match-note">${esc(chatDisambiguation(s))}</span>` : ''}<br>${sessionStatePill(s.state)} ${s.outcome ? outcomePill(s.outcome) : outcomeEvidencePill(s)}</td>
        <td title="${esc(projectTitle(s))}">${esc(projectName(s))}<span class="match-note">${esc(s.tool)}</span>${s.match_field ? `<span class="match-note">matched on ${esc(s.match_field)}</span>` : ''}</td>
        <td>${esc(s.model)}</td>
        <td class="mono num" data-label="Tokens" title="${esc(s.tokens_scope_label || 'Session total')}">${esc(s.tokens_value === null || s.tokens_value === undefined ? s.tokens : tokens(s.tokens_value))}<span class="match-note">${esc(s.tokens_scope_label || 'Session total')}</span></td>
        <td class="session-row-action" data-label="Action"><button class="row-action" aria-label="Review ${esc(chatName(s))}">Review</button></td>
      </tr>`).join('')
    : `<tr><td colspan="5"><div class="empty">${filtered
        ? 'No sessions match those filters. Try clearing the search or choosing a different session state.'
        : 'No local sessions found for this window.'}</div></td></tr>`;
}
async function loadSessions(expectedToken = null) {
  clearTimeout(sessionSearchTimer);
  sessionSearchTimer = null;
  if (expectedToken !== null && expectedToken !== sessionSearchToken) return;
  if (expectedToken === null) cancelSessionSearch();
  const token = sessionSearchToken;
  const days = document.getElementById('days').value;
  const search = document.getElementById('sessionSearch').value.trim();
  const outcome = document.getElementById('sessionOutcomeFilter').value;
  const state = document.getElementById('sessionStateFilter').value;
  const params = new URLSearchParams({ days });
  if (search) params.set('search', search);
  if (outcome) params.set('outcome', outcome);
  if (state) params.set('state', state);
  // Topic fallback can inspect per-session git evidence and take seconds. The
  // previous rows stop being authoritative as soon as the query changes.
  renderSessionSearchState('Searching local sessions...');
  const controller = new AbortController();
  sessionSearchController = controller;
  let timedOut = false;
  const timeoutId = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, SESSION_SEARCH_TIMEOUT_MS);
  try {
    const res = await fetch(`/api/sessions?${params.toString()}`, { signal: controller.signal });
    if (!res.ok) throw new Error(`Request failed (${res.status})`);
    const data = await res.json();
    if (token !== sessionSearchToken) return;
    const filtered = Boolean(search || outcome || state);
    document.getElementById('sessionResultsNote').textContent = filtered
      ? `${data.total_matched} matching session${data.total_matched === 1 ? '' : 's'} of ${data.total_scanned} in this window.`
      : `${data.total_scanned} session${data.total_scanned === 1 ? '' : 's'} in this window.`;
    sessionRowsCache = data.sessions || [];
    renderSessionRows(sessionRowsCache, filtered);
    sessionsLoadedForDays = days;
  } catch (error) {
    if (token !== sessionSearchToken) return;
    if (error && error.name === 'AbortError' && !timedOut) return;
    renderSessionSearchState(timedOut
      ? 'Session search took too long. Retry or clear the filters.'
      : 'Session search could not be completed. Retry or clear the filters.', true);
  } finally {
    window.clearTimeout(timeoutId);
    if (token === sessionSearchToken) {
      sessionSearchController = null;
      const rows = document.getElementById('sessionRows');
      if (rows) rows.setAttribute('aria-busy', 'false');
    }
  }
}
async function loadReport() {
  const days = document.getElementById('days').value;
  if (reportLoading || reportLoadedForDays === days) return;
  reportLoading = true;
  document.getElementById('report').innerHTML = '<div class="loading">Building local spend and outcome evidence...</div>';
  try {
    const reportRes = await fetch(`/api/report?days=${days}`);
    const report = await reportRes.json();
    if (document.getElementById('days').value !== days) return;
    const todayDigest = document.getElementById('todayDigest');
    if (todayDigest) todayDigest.innerHTML = renderTodayDigest(report.digest);
    document.getElementById('report').innerHTML = renderReport(report);
    reportLoadedForDays = days;
  } catch (error) {
    document.getElementById('report').innerHTML = '<div class="empty">Spend evidence is still building. Try again in a moment.</div>';
  } finally {
    reportLoading = false;
  }
}
// ---------------------------------------------------------------------------
// The ambient surface.
//
// Five slots in a fixed order: hero number, meter, one sentence, one action, a
// fact row. There are two states -- a session is running, or nothing is -- and
// they deliberately use the same five slots. A surface that relaid itself out
// every time you started or stopped coding would catch your eye every time, and
// catching your eye is the one thing an always-open tool must not do.
//
// Every number here is server-computed. The limit in particular comes from
// chart.context_window_n -- the session model's own window, null when unknown --
// rather than being repeated as a constant, so this surface cannot disagree
// with the runway chart below it.
// ---------------------------------------------------------------------------
let ambientMarkup = null;

function meterSvg(segments, marks, trackMax) {
  // One track, drawn to a caller-supplied maximum. The maximum has to be dynamic:
  // a session well past the critical threshold (334k against a 200k limit) would
  // otherwise push its own fill and peak marker off the end of the track.
  const W = 1000, H = 34, y = 8, h = 14;
  const at = value => Math.max(0, Math.min(1, value / trackMax)) * W;
  const parts = ['<rect x="0" y="' + y + '" width="' + W + '" height="' + h + '" rx="7" fill="var(--surface)"/>'];
  let cursor = 0;
  segments.forEach(seg => {
    const width = at(seg.value);
    if (width > 2) {
      // 2px surface gap between touching fills, rather than a stroke around them.
      parts.push('<rect x="' + cursor.toFixed(1) + '" y="' + y + '" width="' + (width - 2).toFixed(1)
        + '" height="' + h + '" rx="7" fill="' + seg.colour + '"/>');
    }
    cursor += width;
  });
  marks.forEach(mark => {
    const x = at(mark.value);
    if (mark.dot) {
      parts.push('<circle cx="' + x.toFixed(1) + '" cy="' + (y + h / 2) + '" r="5" fill="' + mark.colour
        + '" stroke="var(--bg)" stroke-width="2"/>');
    } else {
      parts.push('<line x1="' + x.toFixed(1) + '" x2="' + x.toFixed(1) + '" y1="2" y2="' + (H - 2)
        + '" stroke="' + mark.colour + '" stroke-width="2"/>');
    }
  });
  return '<svg class="ambient-meter" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none"'
    + ' role="img" aria-hidden="true">' + parts.join('') + '</svg>';
}

function ambientScaleLabels(items) {
  return '<div class="ambient-scale">'
    + items.map(item => '<span class="' + item.tone + '">' + esc(item.label) + '</span>').join('')
    + '</div>';
}

// `presence` is passed in so the panel can admit it is talking about one
// session out of several. It picked the worst reachable one and said nothing
// about the rest, which reads as "this is what is happening" when it is
// really "this is the worst of what is happening".
function ambientRunning(card, presence) {
  const chart = card.chart || {};
  const liveCount = Number(presence && presence.live) || 0;
  const latest = chart.latest_turn_tokens_n || 0;
  const peak = chart.peak_turn_tokens_n || latest;
  const limit = chart.context_window_n || 0;
  const trackMax = Math.max(limit, peak, latest) * 1.08 || 1;
  const severity = card.severity === 'critical' ? 'critical' : 'healthy';
  const tone = { critical: 'var(--red)', healthy: 'var(--green)' }[severity];

  const marks = [];
  if (limit) marks.push({ value: limit, colour: 'var(--red)' });
  if (peak > latest) marks.push({ value: peak, colour: 'var(--red)', dot: true });

  // compactTokens returns "200K"; the server's turn labels are "350.2k". Match the
  // hero rather than the other chart, so this component is internally consistent.
  const scaleLabel = value => compactTokens(value);
  const scale = [];
  if (limit) scale.push({ label: scaleLabel(limit) + ' window', tone: 'red' });
  else scale.push({ label: 'window unknown', tone: 'muted' });
  if (peak > latest) scale.push({ label: 'peaked ' + card.peak_turn_tokens, tone: 'muted' });

  // Room wording follows roomVerdict, so Home cannot state a different amount of
  // room than the drawer. Kept to one short clause: this row shares an
  // equal-height contract with the idle state, and a second sentence wraps it.
  const room = roomVerdict(limit, latest, chart.largest_prompt_growth_n, chart.next_prompt_may_not_fit);
  const runway = !limit || latest >= limit
    ? esc(room.detail)
    : room.severity === 'critical'
      ? '<b>' + esc(compactTokens(limit - latest)) + ' left</b>, less than this session\'s biggest prompt ('
        + esc(compactTokens(chart.largest_prompt_growth_n)) + ').'
      : '<b>' + esc(compactTokens(limit - latest)) + ' left</b> of this model\'s ' + esc(compactTokens(limit)) + ' window.';
  // Scope. These two figures are not the same scope and the old wording put
  // them under one unscoped "it": bloat_label is ONE session's ratio -- ui.py
  // builds it from health.bloat_ratio, the representative session -- while
  // replayed_cost_label is a project total, summed across the whole group in
  // _context_health_card. Sitting directly under a hero that is also one
  // session, "86% of what it has cost ... $791.49 so far" read as a single
  // measurement of a single thing; on live data the percentage covered one
  // session and the dollars covered thirteen.
  //
  // The percentage stays and says whose it is. The project-wide dollar moves
  // out rather than being relabelled: it is already in the facts row below as
  // "on replay", and one sentence cannot honestly carry both scopes without
  // getting long enough to wrap to a third line, which the equal-height
  // contract does not have room for.
  const bloat = card.bloat_measurable && card.bloat_label
    ? " <b>" + esc(card.bloat_label) + "</b> of this session's spend went on re-sending history."
    : '';

  return {
    state: severity,
    hero: esc(card.latest_turn_tokens || ''),
    heroUnit: 'tokens / turn',
    // This row still does not say *which* session the hero belongs to. The
    // original of this commit added "worst active of N here" from
    // card.session_count, which answers that; it is deliberately not taken
    // here, because the row is one line and already carries a count.
    //
    // The two counts are different scopes -- liveCount is sessions running
    // right now, card.session_count is sessions in this project -- so printing
    // both would sit two denominators side by side with nothing saying which
    // is which. That is the defect this very commit exists to fix, so it is
    // not worth introducing a second instance of it to close the first.
    //
    // Which of the two this row should carry is a product decision, tracked
    // with the surface restructure rather than settled by whoever merged last.
    context: esc(card.project || '') + (card.tool ? ' &middot; <b>' + esc(card.tool) + '</b>' : '')
      + (liveCount > 1 ? ' &middot; 1 of ' + liveCount + ' live' : ''),
    meter: meterSvg([{ value: latest, colour: tone }], marks, trackMax) + ambientScaleLabels(scale),
    sentence: runway + bloat,
    // Says the recommendation was already acted on, in the one place the
    // reader would click to act on it again. A label swap, not a new line:
    // the facts row below already wraps at 880px, and a card that grows
    // here breaks the equal-height contract between the ambient states.
    // The button stays live -- a copied brief is not a finished handoff.
    actions: (card.can_handoff
      ? '<button class="' + (card.handoff_decision ? 'btn-quiet' : 'btn-primary') + '" onclick="startFreshFromBubble(\'' + esc(card.session_id) + '\')">'
        + (card.handoff_decision
            ? 'Brief copied ' + esc(card.handoff_decision.age_label || '')
            : 'Review Fresh Start')
        + '</button>'
      : '')
      + '<button class="btn-quiet" onclick="selectSession(\'' + esc(card.session_id) + '\')">Inspect session</button>',
    facts: [
      peak > latest && card.peak_turn_tokens ? ['peak', card.peak_turn_tokens] : null,
      // turns_since_reset, not the session total: after a /compact the two
      // diverge and a bare "turns" overstates the context actually in play.
      // Kept short: longer labels wrapped this row to two lines at 880px and
      // broke the equal-height contract between the two ambient states.
      chart.turns_since_reset ? ['context turns', String(chart.turns_since_reset)] : null,
      // The only project-scoped figure in this row. "sessions here" left the
      // reader to guess whether "here" meant this session or this project.
      card.session_count ? ['project sessions', String(card.session_count)] : null,
      card.efficiency_label ? ['new context', card.efficiency_label] : null,
      card.replayed_cost_label ? ['on replay', card.replayed_cost_label] : null,
    ],
  };
}

function ambientQuiet(data) {
  const totals = data.totals || {};
  const liveCount = Number(data.presence && data.presence.live) || 0;
  // Spend-weighted, because the sentence below says "of what they cost". The
  // token-weighted figure reads ~98% for every window and would make that
  // sentence wrong by about thirty points.
  const replayed = Number(totals.replayed_spend_share_pct);
  const hasSplit = !Number.isNaN(replayed) && replayed > 0;
  const needsReview = Number(totals.needs_review_outcomes) || 0;

  const segments = hasSplit
    ? [{ value: replayed, colour: 'var(--amber)' }, { value: 100 - replayed, colour: 'var(--green)' }]
    : [];
  const scale = hasSplit
    ? [{ label: Math.round(replayed) + '% replayed', tone: 'amber' },
       { label: (100 - Math.round(replayed)) + '% new', tone: 'green' }]
    : [];

  // The Sessions observed tile sits about 150px below this and states the
  // count with a label on it. Saying it here too was the third copy of one
  // number on one screen; the sentence leads with what the tile cannot say.
  const sessions = Number(totals.sessions) || 0;
  let sentence = sessions ? '' : 'No local sessions in this window yet.';
  if (hasSplit) {
    sentence += (sentence ? ' ' : '')
      + '<b>' + Math.round(replayed) + '%</b> of what this window cost went on re-sending history.';
  }
  if (needsReview) {
    sentence += ' <b>' + needsReview + '</b> ' + (needsReview === 1 ? 'is' : 'are')
      + ' still waiting on you to say whether the work was useful.';
  }

  const last = (data.recent_sessions || [])[0] || null;
  return {
    state: 'idle',
    hero: last ? esc(last.tokens) : esc(totals.tokens_label || '-'),
    heroUnit: last
      ? (last.tokens_scope === 'cumulative_thread' ? 'cumulative thread tokens' : 'tokens in the last session')
      : esc(totals.tokens_scope_label || 'Session totals'),
    // "no session running" was asserted from the absence of a *chartable*
    // session, not from the absence of a session. A Codex thread exposes a
    // running total and no per-turn numbers, so it is live and unplottable at
    // once -- and this line called it idle. Say what is true instead.
    context: liveCount
      ? liveCount + (liveCount === 1 ? ' session running' : ' sessions running')
        + ' · no per-turn numbers to show'
      : last
        ? 'no session running · last was ' + esc(last.tool || 'a local tool')
        : 'no session running',
    meter: segments.length ? meterSvg(segments, [], 100) + ambientScaleLabels(scale) : '',
    sentence: sentence,
    actions: (needsReview
      ? '<button class="btn-primary" onclick="showView(\'sessions\')">Review ' + needsReview + ' outcome'
        + (needsReview === 1 ? '' : 's') + '</button>'
      : '')
      + '<button class="btn-quiet" onclick="showView(\'insights\')">Open Improve</button>',
    facts: [
      // No 'sessions' entry: the sentence directly above already says
      // "N sessions in this window", and the Sessions observed tile below says
      // it a third time. One labelled statement of a number per screen.
      // The hero is the last session's tokens; this is every session in the
      // window. Two token totals 200px apart, and only one of them was scoped.
      totals.tokens_label ? [totals.tokens_scope_label || 'session totals', totals.tokens_label] : null,
      totals.useful_outcomes ? ['useful', String(totals.useful_outcomes)] : null,
      // Frozen across every range because it is a rate, not a window total.
      totals.projected_month_label ? ['projected month', totals.projected_month_label] : null,
    ],
  };
}

function renderAmbient(data) {
  const node = document.getElementById('ambient');
  if (!node) return;
  const live = liveHealthCard(data);
  const model = live ? ambientRunning(live, data.presence || null) : ambientQuiet(data);
  const facts = (model.facts || []).filter(Boolean)
    .map(pair => '<span>' + esc(pair[0]) + ' <b>' + esc(pair[1]) + '</b></span>').join('');

  const markup = '<div class="ambient-top"><span>' + model.context + '</span>'
      + '<span id="ambientFreshness"></span></div>'
    + '<div class="ambient-hero">' + model.hero
      + '<u>' + model.heroUnit + '</u></div>'
    + (model.meter ? '<div class="ambient-meter-wrap">' + model.meter + '</div>' : '')
    + (model.sentence ? '<p class="ambient-say">' + model.sentence + '</p>' : '')
    + '<div class="ambient-acts">' + model.actions + '</div>'
    + (facts ? '<div class="ambient-facts">' + facts + '</div>' : '');

  // Only touch the DOM when something actually changed. Rewriting every ten
  // seconds would blow away focus on the buttons and repaint for no reason.
  if (markup === ambientMarkup) return;
  ambientMarkup = markup;
  node.dataset.state = model.state;
  node.innerHTML = markup;
  node.hidden = false;
}

// ---------------------------------------------------------------------------
// Live state.
//
// The dashboard is meant to sit open in a tab while you code, which means it
// spends most of its life as a favicon and a truncated title behind other tabs.
// So the tab is updated first and the page second.
//
// Context per turn only moves when a turn completes -- every thirty seconds to
// several minutes in real work -- so polling faster than that just re-renders an
// identical number. Browsers also throttle background timers to roughly one wake
// a minute, and the background case is the case that matters here, so 60s is
// chosen rather than inherited. Switching to the tab refreshes immediately:
// without that, the first thing you see after switching is always up to a minute
// old, which is exactly when being wrong is most expensive.
// ---------------------------------------------------------------------------
const REFRESH_VISIBLE_MS = 10000;
const REFRESH_HIDDEN_MS = 60000;
const REFRESH_CATCHUP_MS = 1800;   // first poll after the watcher starts rebuilding
const REFRESH_CATCHUP_FACTOR = 1.5;

const FAVICON_REST_BLUE = '#0052F5';
// idle drops out: the resting mark is the brand's own blue, not a grey dot.
const TAB_COLOURS = { critical: '#f2778f', warning: '#f2bf6b', healthy: '#43d9a3' };

let refreshTimer = null;
let freshnessTimer = null;
let loadInFlight = false;
let lastLoadedAt = null;
let catchupDelay = REFRESH_CATCHUP_MS;

function scheduleRefresh(ms) {
  window.clearTimeout(refreshTimer);
  refreshTimer = window.setTimeout(refreshTick, ms);
}

function refreshTick() {
  // A scheduled tick never stacks on a load that is still running -- it waits and
  // tries again. User-initiated loads are not gated by this.
  if (loadInFlight) { scheduleRefresh(REFRESH_CATCHUP_MS); return; }
  const sessionsView = document.getElementById('view-sessions');
  if (sessionsView && !sessionsView.hidden && sessionsViewMode === 'agents') loadAgentHierarchy();
  load(false, false);
}

function nextRefreshDelay(data, forceRefresh) {
  const idle = document.hidden ? REFRESH_HIDDEN_MS : REFRESH_VISIBLE_MS;
  if (data && data.cache && data.cache.refreshing) {
    // Poll quickly at first so a rebuild that finishes in a second or two shows
    // up immediately, then back off to the idle cadence. A flat 1.8s here meant
    // a long rebuild fired a request every 1.8s for as long as it ran.
    const delay = Math.min(catchupDelay, idle);
    catchupDelay = Math.min(catchupDelay * REFRESH_CATCHUP_FACTOR, idle);
    return delay;
  }
  catchupDelay = REFRESH_CATCHUP_MS;
  return idle;
}

/* The mark, with the blue ring carrying the state colour.
 *
 * The favicon is not decoration here: it is the only part of the tab that reads
 * at a glance when the title is truncated to twenty characters. So the shape
 * became the logo without giving that up -- the ring that is brand blue at rest
 * is the ring that turns amber or red, rather than a status dot competing with
 * the mark at 16px.
 *
 * The ink ring inverts on its own. A favicon sits on the browser's tab strip
 * rather than on the page, so it cannot follow the page's theme -- and drawn in
 * the brand's near-black it disappeared entirely on a dark strip, leaving half
 * a mark. Browsers that do not resolve the query fall back to the near-black,
 * which is what the light strips they ship by default want.
 */
const FAVICON_INK = '<style>.ink{stroke:#141314}'
  + '@media(prefers-color-scheme:dark){.ink{stroke:#DCE6F6}}</style>';

function faviconFor(state) {
  const colour = TAB_COLOURS[state] || FAVICON_REST_BLUE;
  const svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='-10 -10 449 369' fill='none'>"
    + FAVICON_INK
    + "<rect x='20' y='20' width='260' height='220' rx='65' stroke='" + colour + "' stroke-width='40'/>"
    + "<rect class='ink' x='149' y='137' width='260' height='192' rx='65' stroke-width='40'/></svg>";
  return 'data:image/svg+xml,' + encodeURIComponent(svg);
}

function liveHealthCard(data) {
  const cards = data.context_health || [];
  return cards.find(card => card.charted_because_live) || null;
}

function waitingSessions(data) {
  return ((data.presence && data.presence.sessions) || [])
    .filter(row => row.state === 'waiting')
    .sort((a, b) => (b.idle_seconds || 0) - (a.idle_seconds || 0));
}

function tabStateFor(data) {
  // A session waiting on you outranks context pressure. Pressure is a cost you
  // are choosing; a blocked session is a stop, and this tab is behind an editor
  // most of the day -- if anything is going to interrupt from there, it is this.
  if (waitingSessions(data).length) return 'critical';
  // Severity comes from the handoff bubble when there is one, because that is the
  // same judgement the page itself leads with -- the tab must never disagree with
  // the surface behind it.
  const live = liveHealthCard(data);
  const severity = (data.handoff_bubble && data.handoff_bubble.severity)
    || (live && live.severity) || null;
  if (severity === 'critical') return 'critical';
  if (severity === 'warning' || severity === 'warn') return 'warning';
  return live ? 'healthy' : 'idle';
}

function renderTabState(data) {
  const state = tabStateFor(data);
  const live = liveHealthCard(data);
  const totals = data.totals || {};
  const blocked = waitingSessions(data);
  let title;
  if (blocked.length) {
    // Front-loaded: a browser tab shows perhaps twenty characters, and the
    // whole point is that this reads without switching to it.
    const wait = String(blocked[0].label || 'waiting').replace('waiting ', '');
    title = blocked.length === 1
      ? `Waiting ${wait} · AIWatcher`
      : `${blocked.length} waiting · AIWatcher`;
  } else if (live && live.latest_turn_tokens) {
    const mark = state === 'critical' ? '⚠ ' : '';
    title = mark + live.latest_turn_tokens + '/turn · AIWatcher';
  } else if (totals.api_value_label) {
    title = 'AIWatcher · ' + totals.api_value_label + ' ' + (totals.window_label || '');
  } else {
    title = 'AIWatcher Local';
  }
  document.title = title.trim();
  const icon = document.getElementById('favicon');
  if (icon) icon.setAttribute('href', faviconFor(state));
}

function freshnessLabel(millis) {
  // Coarse buckets on purpose. A counter that ticks every second is motion in the
  // corner of your eye, which is the thing an always-open tool must not be.
  const seconds = Math.round(millis / 1000);
  if (seconds < 10) return 'updated just now';
  if (seconds < 60) return 'updated ' + (Math.floor(seconds / 10) * 10) + 's ago';
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return 'updated ' + minutes + 'm ago';
  return 'updated ' + Math.floor(minutes / 60) + 'h ago';
}

function renderFreshness() {
  if (updateState.checkedAt && Date.now() - updateState.checkedAt >= UPDATE_AUTO_CHECK_MS
      && ['current', 'available', 'branch', 'blocked'].includes(updateState.status)) {
    setUpdateState('unknown', null, updateState.checkedAt);
  }
  const label = lastLoadedAt ? freshnessLabel(Math.max(0, Date.now() - lastLoadedAt)) : 'Data freshness unavailable';
  ['freshness', 'ambientFreshness'].forEach(id => {
    const node = document.getElementById(id);
    if (node) node.textContent = label;
  });
}

function startLiveRefresh() {
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { scheduleRefresh(REFRESH_HIDDEN_MS); return; }
    refreshTick();
  });
  window.clearInterval(freshnessTimer);
  freshnessTimer = window.setInterval(renderFreshness, 5000);
}

// The button label, the in-flight flag and the next scheduled poll are restored
// by load()'s finally, never in here. Everything below this line is allowed to
// throw: one bad field used to leave the button stuck on "Updating...",
// loadInFlight pinned true, and no refresh ever scheduled again -- an ambient
// dashboard silently frozen on stale data with no visible error.
async function loadOnce(resetDetail, forceRefresh) {
  const days = document.getElementById('days').value;
  let data;
  try {
    data = await fetchDashboardJson(`/api/summary?days=${days}${forceRefresh ? '&refresh=1' : ''}`);
    currentData = data;
  } catch (error) {
    // Keep trying on the normal cadence: a dashboard that gives up after one
    // failed poll looks identical to one showing current data.
    showToast('Could not load local AIWatcher data.', 'error');
    return null;
  }
  renderWatcher(data.watcher || null);
  renderUpdateAutoCheck(data.update_auto_check);
  renderUpdateBannerForInstall(data.update_install_kind);
  setDefaultPromptTool(data);
  renderCacheStatus(data.cache || null);
  renderPresence(data.presence || null);
  const totals = data.totals;
  document.getElementById('apiValue').textContent = totals.api_value_label;
  document.getElementById('sessions').textContent = totals.sessions;
  document.getElementById('usefulOutcomes').textContent = totals.useful_outcomes;
  // "value", not "cost": this is API-equivalent, so for anyone on a
  // subscription no money moved -- the same distinction the metric-neutral rail
  // on the API-equivalent tile exists to protect. Shortened from "Value per
  // useful change: X" so it holds one line at a 235px column, which is what
  // lets four tiles sit across a 1280px window instead of stacking 2x2 and
  // costing the page 193px of height.
  document.getElementById('costPerUseful').textContent =
    `${totals.cost_per_useful_change} value each${totals.inferred_useful_outcomes ? ` · ${totals.inferred_useful_outcomes} to confirm` : ''}`;
  renderSurvivalTile(data.survival || {});
  renderCheckpoint(data.checkpoint);
  renderPresenceTile(data.presence);
  renderWasteTile(data.optimize);
  renderControlStrip(data);
  // Routed from the payload rather than a stored client flag: the server
  // already knows whether anything is gated and whether the screen was
  // dismissed, and a second source of truth here would drift from it. Only on
  // the first paint of a page load -- re-showing it under someone mid-session
  // because a refresh arrived would be the opposite of "shown once".
  if (!firstRunRouted) {
    firstRunRouted = true;
    const firstRun = data.first_run || {};
    if (firstRun.show) { renderFirstRun(firstRun); showView('first-run'); }
  }
  // Prove's claim reads the same two objects the Changes ledger and the
  // survival tile already read: no new payload, just the argument they were
  // always evidence for, stated where it is asked.
  document.getElementById('proveClaim').innerHTML =
    renderProveClaim(data.unbanked, data.survival);
  // Same two-step contract as the runway charts: the tiles' numbers are set
  // first, then SVG is appended into nodes collected by attribute. Absent on
  // the fast shell payload, so every tile is reset rather than left showing the
  // previous window's shape while the full refresh is still running.
  const tileTrends = data.tile_trends || null;
  // A fast shell payload carries no tile_trends, and a forced refresh always
  // returns the shell -- so clearing on "no data present" meant pressing
  // "Refresh data" emptied every sparkline and left the tiles collapsed until
  // some later poll happened to bring them back. The row visibly changed shape
  // on a button whose whole promise is that nothing changes but the numbers.
  //
  // The original worry is still handled: showing the previous window's shape
  // would be worse than showing none, so a window change still clears. What no
  // longer clears is a payload that simply has not finished computing.
  const sparkDays = String(document.getElementById('days').value);
  const windowChanged = sparkDays !== tileSparkWindow;
  if (tileTrends || data.summary_complete || windowChanged) {
    tileSparkWindow = sparkDays;
    document.querySelectorAll('[data-tile-spark]').forEach(node => {
      node.innerHTML = '';
      node.hidden = true;
      const series = tileTrends && tileTrends.series
        ? tileTrends.series[node.getAttribute('data-tile-spark')]
        : null;
      if (!series || !drawTileSpark(node, series, tileTrends.days)) {
        drawTileSparkPlaceholder(node);
      }
    });
  }
  receiptCache = data.intervention_receipts || [];
  const handoffDecisions = data.handoff_decisions || [];
  document.getElementById('receiptRows').innerHTML = renderReceiptRows(receiptCache);
  document.getElementById('handoffDecisionRows').innerHTML = renderHandoffDecisionRows(handoffDecisions);
  // Each card's inline count is written beside the rows it counts, from the
  // same array that renders them, so neither number can drift from its table.
  // The preflight count and the window label used to head the Fresh Start
  // card, where they described a different feature over a different span: it
  // read "7 preflight decisions / Last 7 days" above nine August receipts.
  // preflight_decisions counts the interventions that matched the window; this
  // table renders at most thirty of them, so say so when more matched.
  document.getElementById('windowLabel').textContent = totals.window_label;
  const preflightShown = receiptCache.length;
  const preflightMatched = Number(totals.preflight_decisions || 0);
  document.getElementById('preflightDecisions').textContent =
    preflightMatched > preflightShown ? `${preflightShown} of ${preflightMatched}` : preflightShown;
  // Fresh Start receipts are not window-filtered -- recent_handoff_decisions
  // takes a limit and no date filter -- so the scope has to say whether older
  // receipts exist rather than borrow the window above.
  const freshStartShown = handoffDecisions.length;
  const freshStartStored = Math.max(Number(totals.fresh_start_receipts_stored || 0), freshStartShown);
  document.getElementById('freshStartReceiptCount').textContent = freshStartShown;
  document.getElementById('freshStartReceiptScope').textContent = freshStartStored > freshStartShown
    ? `of ${freshStartStored} Fresh Start receipts · newest first, not filtered by the window above`
    : 'Fresh Start receipts · every one stored, newest first';
  const rebuilding = summaryIsRebuilding(data.cache);
  setPanelHtmlHolding(document.getElementById('sessionContextHealth'),
    renderContextHealth(data.context_health || [], data.context_health_status || 'ready', data.presence), rebuilding);
  const optimizePanel = document.getElementById('optimizeWorkspaceBody');
  // A rebuild keeps whatever the last completed check rendered. Only a panel
  // with real cards in it is worth holding: with nothing there yet, the status
  // line is the most honest thing to show.
  if (optimizeIsRefreshing(data.optimize || null, data.cache || {}) && optimizePanel?.querySelector('.action-queue')) {
    markPanelUpdating(optimizePanel, true);
  } else {
    markPanelUpdating(optimizePanel, false);
    setPanelHtml(optimizePanel, renderOptimizeWorkspace(data.optimize || null, data.cache || {}));
  }
  // The summary has to carry the count, or a collapsed card hides the fact that
  // there is anything in it at all.
  const optimizeSummary = document.getElementById('optimizeWorkspaceSummary');
  if (optimizeSummary) {
    const pending = ((data.optimize || {}).candidates || []).length;
    optimizeSummary.textContent = pending
      ? `Optimize workspace (${pending} to review)`
      : 'Optimize workspace';
  }
  // SVG is built after the markup lands: the cards are assembled as an HTML
  // string, and appending nodes into elements that do not exist yet silently
  // draws nothing. Nodes are collected by attribute rather than looked up by a
  // selector built from the session id, which is scanner-supplied and would need
  // escaping to be safe inside one. Runs after both context-health renderers so
  // it finds the placeholders wherever they were emitted.
  const meterNodes = {};
  document.querySelectorAll('[data-meter]').forEach(node => {
    (meterNodes[node.getAttribute('data-meter')] ||= []).push(node);
  });
  const trendNodes = {};
  document.querySelectorAll('[data-trend]').forEach(node => {
    (trendNodes[node.getAttribute('data-trend')] ||= []).push(node);
  });
  contextHealthCache = data.context_health || [];
  (data.context_health || []).forEach(row => {
    (meterNodes[row.session_id] || []).forEach(node => drawMeter(node, row.chart));
    (trendNodes[row.session_id] || []).forEach(node => drawTrend(node, row.chart));
  });
  changeRowsCache = data.changes || [];
  setPanelHtmlHolding(document.getElementById('changeRows'), renderChangeRows(changeRowsCache), rebuilding);
  setPanelHtmlHolding(document.getElementById('changeTotals'),
    renderChangeTotals(changeRowsCache, data.changes_meta, data.unbanked), rebuilding);
  updateSortIndicators('change', changeSort, ['committed_at', 'project', 'cost_usd', 'lines_changed', 'usd_per_line', 'survival_pct', 'usd_per_surviving_line']);
  const coverage = data.coverage || [];
  setPanelHtml(document.getElementById('coverageRowsSettings'), renderCoverage(coverage));
  const aiAssistNode = document.getElementById('aiAssistSettingsMount') || document.getElementById('aiAssistSettings');
  if (aiAssistNode && !(aiAssistFormDirty && activeSettingsPanel === 'ai')) {
    mountAiAssistSettings(aiAssistNode, data.ai_assist || {});
    updateAiAssistFormVisibility();
  }
  const companionNode = document.getElementById('companionSettingsMount');
  if (companionNode) {
    setPanelHtml(companionNode, renderCompanionSettings(data.companion_preferences || {}));
  }
  const deliveryTrackingNode = document.getElementById('deliveryTrackingMount');
  if (deliveryTrackingNode) {
    setPanelHtml(deliveryTrackingNode, renderDeliveryTracking(data.delivery_tracking || {}));
  }
  updateAskAiAssistControl(data.ai_assist || {});
  const settingsVisible = !document.getElementById('view-setup').hidden;
  if (settingsVisible) showSettingsPanel(activeSettingsPanel);
  // Counts on both headings. Setup steps is still folded, and a folded section
  // with a bare title hides whether there is anything inside. Coverage is not
  // folded any more -- it sits under the privacy card, whose promise it
  // qualifies -- but the count earns its place there for a different reason:
  // "2 of 4 gated automatically" is the honest headline, and a bare "Surface
  // coverage" would let a reader assume the four are covered.
  const gated = coverage.filter(row => row.status === 'automatic').length;
  const coverageSummary = document.getElementById('coverageSummary');
  if (coverageSummary) {
    coverageSummary.textContent = coverage.length
      ? `Surface coverage (${gated} of ${coverage.length} gated automatically)`
      : 'Surface coverage';
  }
  const setup = data.setup || [];
  document.getElementById('setupRows').innerHTML = renderSetup(setup);
  const recommended = setup.filter(step => step.status === 'recommended').length;
  const setupSummary = document.getElementById('setupSummary');
  if (setupSummary) {
    setupSummary.textContent = recommended
      ? `Setup steps (${recommended} recommended, ${setup.length - recommended} optional)`
      : 'Setup steps';
  }
  paintComposition('tools', data.tools_composition);
  paintToolModels(data.tool_models);
  paintModelScatter(data.model_scatter);
  document.getElementById('models').innerHTML = bars(data.models, "api_value_label", "model");
  document.getElementById('tools').innerHTML = bars(data.tools, "tokens_label", "tool", "tokens");
  document.getElementById('privacy').innerHTML = data.privacy.map(p => `<div class="privacy-item"><span class="privacy-check">&#10003;</span><span>${esc(p)}</span></div>`).join('');
  document.getElementById('projectWindow').textContent = totals.window_label;
  document.getElementById('projectRows').innerHTML = data.projects.length
    ? data.projects.map(p => `<tr class="clickable" data-id="${encodeURIComponent(p.id)}">
        <td title="${esc(p.name || '')}"><button class="row-open" onclick="selectProject(decodeURIComponent(this.closest('tr').dataset.id))">${esc(projectName({ project_full: p.name || p.short_name }))}</button></td>
        <td>${healthPill(p.health)}</td>
        <td class="mono">${esc(p.sessions)}</td>
        <td class="mono" title="${esc(p.tokens_scope_label || 'Session totals')}">${esc(p.tokens_label)}<span class="match-note">${esc(p.tokens_scope_label || 'Session totals')}</span></td>
        <td class="mono">${esc(p.calls)}</td>
        <td class="mono">${esc(p.api_value_label)}</td>
      </tr>`).join('')
    : '<tr><td colspan="6"><div class="empty">No local project usage found for this window.</div></td></tr>';
  document.getElementById('insightHeadline').innerHTML = renderInsightHeadline(data.totals);
  // Always rendered, including at zero. A line that only appears once it has
  // something to admit is one nobody believes when it does appear.
  const overhead = data.analyst_overhead || null;
  document.getElementById('analystOverhead').textContent = overhead
    ? `${overhead.label} — ${overhead.detail}`
    : '';
  setPanelHtmlHolding(document.getElementById('insightFeed'), renderInsightFeed(data.insights), rebuilding);
  setPanelHtml(document.getElementById('improveResults'), renderImproveResults(data.improve_results));
  // Same two-step as the runway charts: markup first, SVG appended after, and
  // nodes collected by attribute rather than by a selector built from data.
  const feedChartNodes = {};
  document.querySelectorAll('[data-feed-chart]').forEach(node => {
    feedChartNodes[node.getAttribute('data-feed-chart')] = node;
  });
  (data.insights || []).forEach(card => {
    if (!card.chart) return;
    // Dispatch on the chart's own kind. The replay chart predates the field and
    // carries none, so an absent kind still means that one.
    if (card.chart.kind === 'daily_spend') {
      drawDailySpend(feedChartNodes[card.id], card.chart);
      return;
    }
    drawReplaySplit(feedChartNodes[card.id], card.chart);
    annotateClipping(feedChartNodes[card.id]);
  });
  if (reportLoadedForDays !== days) {
    const todayDigest = document.getElementById('todayDigest');
    if (todayDigest) todayDigest.innerHTML = '<div class="empty">Open Improve for the evidence-backed weekly digest.</div>';
  }
  if (resetDetail && document.getElementById('detailDrawer').classList.contains('open')) closeDrawer();
  renderAmbient(data);
  renderTabState(data);
  const generatedAt = Date.parse((data.cache && data.cache.generated_at) || data.generated_at || '');
  lastLoadedAt = data.summary_complete !== false && Number.isFinite(generatedAt) ? generatedAt : null;
  renderFreshness();
  return data;
}

async function load(resetDetail = true, forceRefresh = false) {
  // Home reviews must load even when the unrelated activity summary fails.
  loadDeliveryReviews();
  const refreshButton = document.getElementById('refreshButton');
  if (refreshButton) {
    refreshButton.disabled = true;
    refreshButton.textContent = forceRefresh ? 'Refreshing...' : 'Updating...';
  }
  loadInFlight = true;
  let data = null;
  try {
    data = await loadOnce(resetDetail, forceRefresh);
  } catch (error) {
    // A render fault must not read as fresh data. Say the screen is stale, and
    // put the reason somewhere a developer can find it.
    console.error('AIWatcher: could not render the dashboard', error);
    const detail = error && error.message ? ` ${String(error.message).slice(0, 160)}` : '';
    showToast(`Refresh failed.${detail} Showing the data already on screen.`, 'error');
  } finally {
    if (refreshButton) {
      refreshButton.disabled = false;
      // Restored to a literal, never to whatever the label happened to say. The
      // 10s poll also drives this button: capturing the current text meant a
      // tick landing mid-refresh saved "Updating..." and restored that forever.
      refreshButton.textContent = 'Refresh data';
    }
    loadInFlight = false;
    scheduleRefresh(nextRefreshDelay(data, forceRefresh));
  }
}
document.addEventListener('keydown', event => { if (event.key === 'Escape') closeDrawer(); });
function applyHashTarget(requestedView) {
  const hashTarget = location.hash ? document.getElementById(location.hash.slice(1)) : null;
  if (!hashTarget) return null;
  const owner = hashTarget.closest('.view');
  const ownerView = owner ? owner.id.replace(/^view-/, '') : '';
  if (owner && (!requestedView || ownerView === requestedView)) {
    showView(ownerView, false);
    return hashTarget;
  }
  if (owner && requestedView && ownerView !== requestedView) {
    const url = new URL(location.href);
    url.hash = '';
    history.replaceState({ view: requestedView }, '', url);
  }
  return null;
}
(async () => {
  startLiveRefresh();
  // The attribute is already set by the inline bootstrap; this syncs the
  // button's label to it, which the bootstrap cannot do because the button
  // does not exist yet.
  applyTheme(currentTheme());
  await load();
  scheduleHeaderUpdateCheck();
  const requestedViewParam = new URLSearchParams(location.search).get('view');
  const requestedView = requestedViewParam === 'home' ? 'today' : requestedViewParam;
  // Every view id, or a ?view= deep link at one of them silently does nothing.
  // test_deep_link_allowlist_covers_every_view pins this against the markup so
  // adding a section cannot quietly leave it unreachable by link.
  if (requestedView && ['today','prompt','watch','sessions','control','projects','changes','receipts','insights','setup','first-run'].includes(requestedView)) {
    showView(requestedView, false);
    if (requestedView === 'setup') {
      const requestedPanel = new URLSearchParams(location.search).get('settings') || 'general';
      if (['general','ai','trust','setup'].includes(requestedPanel)) showSettingsPanel(requestedPanel);
    }
    if (requestedView === 'prompt') {
      document.getElementById('promptInput').focus();
    }
  }
  // Deep links carry a #target as well as ?view=: the Companion's nudges point
  // at the card that explains the nudge, not merely the page holding it.
  //
  // Native anchor scrolling cannot do this. Every view is hidden at load and
  // only revealed once showView runs, so the browser looks for the target,
  // finds nothing, and has stopped caring by the time it exists. #contextHealth
  // was emitted by seven links and never worked for exactly that reason -- and
  // for a second one, since no element carried that id at all.
  //
  // The owning view is derived from the element rather than kept in a mapping
  // beside it: a second list is a second thing to forget when a card moves, and
  // cards have moved. This also replaces the hand-written #optimizeWorkspace
  // branch, which was the only target that ever worked because it was the only
  // one someone had written a special case for.
  const hashTarget = applyHashTarget(requestedView);
  if (hashTarget) {
    // After the view is visible, or there is nothing laid out to scroll to.
    window.setTimeout(() => hashTarget.scrollIntoView({ block: 'start' }), 50);
  }
  if (new URLSearchParams(location.search).get('ask') === '1') {
    openAskPanel();
  }
  // Deep link from `aiwatcher watch --notify` (issue #31): ?session=<id>
  // opens straight to that session's review instead of the overview.
  const deepLinkSession = new URLSearchParams(location.search).get('session');
  const compactSession = new URLSearchParams(location.search).get('compact');
  if (compactSession) openCompactReview(compactSession);
  else if (deepLinkSession) selectSession(deepLinkSession);
})();
window.addEventListener('popstate', () => {
  const requestedParam = new URLSearchParams(location.search).get('view') || 'home';
  const requested = requestedParam === 'home' ? 'today' : requestedParam;
  if (['today','prompt','watch','sessions','control','projects','changes','receipts','insights','setup','first-run'].includes(requested)) {
    showView(requested, false);
  }
});
