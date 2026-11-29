# Change Lens and Finish Check

Change Lens is a local review of an observed delivery or an explicitly
requested checkout milestone. It does not require a model or cloud account.

## Review flow

1. Open Home to see unresolved verification gaps, grouped by checkout.
2. Choose **Understand this change**, or open **Recent work** and review a checkout.
3. Read changed definitions, file outlines, parsed import links, and review focus.
4. Use Finish Check to inspect missing, stale, failed, or incomplete checks.
5. **Copy check request** refreshes evidence before preparing a request for your
   coding tool. It does not send or execute commands.
6. Run relevant checks through `aiwatcher run -- <check command>` when available.
   Refresh evidence to observe the new result.
7. **Prepare PR brief** refreshes the review and opens a Markdown preview.
   **Copy Markdown** includes Mermaid, review prompts, paths, and check scope.
   Review that content before pasting into your PR tool; nothing is posted.

The Companion opens the native Review Checkpoint card for an unread observed
delivery, including one with passing checks. Its details link opens Change Lens.
Existing blocking prompts and urgent session signals retain
their priority. Local candidates never claim a remote push was observed.

Checkpoint confirmation is a user decision bound to the goal and Git evidence,
not automatic task completion. Working-to-quiet session transitions remain
activity notices and do not create completed milestones. Change Lens displays
confirmed, declined, unconfirmed, or stale checkpoint status. New verification
results are refreshed before hashing approval evidence; a changed result makes
an old confirmation stale and requires a fresh review.

Dismissal lasts 24 hours for the evidence fingerprint. New code or verification
evidence changes that fingerprint. A fresh matching pass removes a gap unless
another check still has an unresolved failure or unknown result. Targeted
checks do not supersede one another because their arguments are not retained.

## What the map means

The map shows parsed Python imports between changed modules. An arrow means
an import exists, not that one function calls another. No diagram is emitted
when no supported relationships are found. Python definitions are compared by
syntax trees, ignoring formatting and line movement. Other languages currently
receive file outlines, not behavioral summaries. Source contents are not exported.

File paths refer to the whole Git review range, not changes since a particular
test run. Dirty checkout changes require a refreshed milestone; this version
does not reconstruct historical dirty-file snapshots or infer task boundaries
from every agent completion. Automatic capture follows the existing delivery
adapter coverage. Use an explicit checkout review where capture is unavailable.

Explicit local reviews cover the branch diff plus staged, unstaged, and untracked
files. The first readable default-branch merge base is used even when it equals
HEAD; older fallback branches must not widen an empty feature range. This is a
checkout scope, not an inferred task boundary. Refresh is required after edits.
The scope includes unrelated working edits too; inspect it before sharing.
Source analysis is transient and limited to 40 files, 1 MB per Python file,
and 16 changed top-level definitions per file. Symlinks are not followed. Partial
and unsupported analysis is labeled. A changed fingerprint during analysis
invalidates the preview. Stale and metadata-only reviews cannot export a brief.

When the original Git range cannot be read, the receipt remains in Recent work
as a stored checkpoint. It no longer takes over Companion or the active Home
inbox. Change Lens offers no map, file-based prompts, or PR export for that
unavailable evidence. It does not substitute a different checkout silently.

Passing checks do not prove requirement completion. Missing checks do not
prove testing was skipped. Evidence caps and stale checkout state remain
visible in the export. PR tools without Mermaid rendering can still read the
written brief.

## Privacy and validation

Briefs are generated on demand from local evidence. No additional prompt or
source-body storage is added. Copied briefs contain file paths and commit
subjects, which can be sensitive when shared. Existing PR-summary approval
remains a separate action; a Change Lens export is not an approval.

Focused tests:

```sh
python -m unittest tests.test_finish_check tests.test_change_lens tests.test_change_code tests.test_delivery_ui
node --test tests/test-change-lens.cjs tests/test-delivery-review.cjs
```
