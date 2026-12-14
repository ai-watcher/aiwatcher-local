# AIWatcher Local

See what your local AI coding tools are doing before the invoice, incident, or
runaway session surprises you.

AIWatcher Local is the open-source individual tier of AIWatcher. It gives one
developer a private, zero-code-change view of Claude Code, Codex CLI, Cursor,
and other local AI coding activity. The implementation includes a scanner that
opens supported histories read-only, a CLI, JSON export, and browser dashboard,
but the product promise
is bigger than collection:

> Local visibility for individual developers. Enterprise control for teams.

## What Developers Get

- Prompt preflight with intent-preserving execution briefs.
- Native prompt hooks on coding-agent surfaces that invoke the configured
  lifecycle event, with explicit fallbacks where desktop chat does not.
- Live local watch signals for cost, context growth, and loop-like behavior.
- A local dashboard at `http://127.0.0.1:8765`.
- A CLI for fast terminal checks and agent forwarding.
- Click-through local project and session drill-down.
- Useful, rework, and abandoned outcomes stored only on the laptop.
- Privacy-safe intervention history using prompt hashes rather than prompt text.
- Intervention receipts linking the decision to observed session usage, risk
  reduction, and outcome.
- A local weekly report.
- Project, tool, model, session, token, and API-equivalent value breakdowns.
- Separation between API-priced tokens and subscription/limited tokens.
- Local JSON export for personal analysis, including privacy-safe event hashes.
- A privacy contract that does not require an account.

## Privacy Contract

- Private by default.
- Supported AI-tool histories and Git evidence are opened read-only.
- AIWatcher writes its own local settings, receipts, hashes, bounded caches,
  runtime ownership records, and optional generated AI Assist output.
- Hook, wrapper, autostart, delivery-tracking, update, and restart actions can
  change local configuration or processes only after an explicit user action.
- No LLM API calls unless the user explicitly configures an optional reviewer,
  enhancer, or connected workflow.
- No phone-home telemetry by default.
- Prompt Gate receipts and ordinary persisted summaries do not retain raw
  prompt or source text. Optional AI Assist may retain bounded generated output
  in local state.
- No cloud upload by default. Optional Local AI Assist can send the disclosed,
  bounded input to a user-configured cloud provider; Enterprise is not required.

This trust boundary is the product. If AIWatcher Local cannot explain what it
reads and why, it should not read it.

Default product state lives under `~/.aiwatcher` on macOS/Linux and
`%USERPROFILE%\.aiwatcher` on Windows. `AIWATCHER_HOME` and
`AIWATCHER_STATE_FILE` can override those locations. Package uninstall does not
erase local evidence or remove third-party hooks. Disable optional features,
use the matching hook/wrapper/autostart uninstall commands, stop Companion, and
review the state directory before deleting it separately.

One explicit exception to the prompt-content rule: `resume`/`handoff
--include-prompt-excerpt` is off by default, labeled as opt-in in both the CLI
and the dashboard, and embeds the user's own highest-cost prompt from the
session into the one-time brief they copy elsewhere. It is never written to the
persisted local-state file, but it is real prompt text in that ephemeral output.

## Platform Support

AIWatcher Local is intended to run on macOS, Linux, and Windows with the same
CLI commands:

```bash
python -m aiwatcher_cli today
python -m aiwatcher_cli ui
```

Cross-platform behavior:

- The CLI and local dashboard use Python standard-library APIs and avoid
  platform-specific date formatting.
- `aiwatcher ui --restart` uses `lsof/kill` on macOS/Linux and
  `netstat/taskkill` on Windows.
- Claude Code and Codex CLI are read from home-directory history when present
  (`~/.claude`, `~/.codex`) and common Windows application-data candidates.
- Cursor, Cline, and Windsurf detection checks both macOS application-support
  paths and common `%APPDATA%` locations.

Tool coverage still depends on what each vendor stores locally on that OS.
When a tool is installed but token/cost history is not exposed, AIWatcher Local
should say so instead of guessing.

## Package Boundary

The Python SDK already owns the `ai-watcher` PyPI package and imports as
`aiwatcher`. Keep that package focused on application instrumentation.

AIWatcher Local ships separately:

- PyPI distribution: `aiwatcher-local`
- Terminal command: `aiwatcher`
- Internal module: `aiwatcher_cli`

This avoids import-name collisions while still giving developers the clean
command they expect:

```bash
pipx install aiwatcher-local
aiwatcher today
aiwatcher ui
```

Developers who intentionally want unreleased GitHub `main` can install an
isolated CLI without keeping a clone:

```bash
pipx install git+https://github.com/ai-watcher/aiwatcher-local.git
```

Users who want to install into the current Python environment can use:

```bash
python -m pip install --upgrade git+https://github.com/ai-watcher/aiwatcher-local.git
```

`pipx install aiwatcher-local` is the recommended public install path. GitHub
`main` can be newer than the published package; do not switch an existing user
to the unreleased channel without explaining that difference.

## Run From This Repo

Contributors can run everything straight from a clone (Python 3.9+):

```bash
python -m aiwatcher_cli start
python -m aiwatcher_cli today
python -m aiwatcher_cli last
python -m aiwatcher_cli timeline
python -m aiwatcher_cli resume --target codex --copy
python -m aiwatcher_cli journal
python -m aiwatcher_cli watch --once
python -m aiwatcher_cli preflight "Refactor auth and delete old credentials"
python -m aiwatcher_cli codex --dry-run "Refactor the entire codebase"
python -m aiwatcher_cli install-claude-hook
python -m aiwatcher_cli install-codex-hook
python -m aiwatcher_cli tools --days 7
python -m aiwatcher_cli projects --days 7
python -m aiwatcher_cli report --days 7
python -m aiwatcher_cli sessions --days 1
python -m aiwatcher_cli sessions --search <your-project> --days 30
python -m aiwatcher_cli export --format json --days 30
python -m aiwatcher_cli export --format json --level events --days 7
python -m aiwatcher_cli ui
```

`start` performs the first local scan, starts the dashboard in the background,
and starts the Companion by default. Use `--no-ui`, `--no-companion`, or
`--no-presence` to narrow that startup behavior.

## Lifecycle Model

AIWatcher Local follows the same lifecycle as AIWatcher Enterprise, while
keeping authority with the individual developer:

1. **Plan** — preflight work and add only the scope, checkpoint, verification,
   and safety controls relevant to the original request.
2. **Watch** — detect large contexts, repeated calls, long sessions, and unusual
   local usage while work is happening.
3. **Control** — use the execution brief, edit it, run the original, cancel,
   stop wasteful work, or start fresh when context pressure would make the next
   turn expensive.
4. **Prove** — inspect the local timeline, review inferred evidence, and record
   whether the result was useful, needed rework, or was abandoned.
5. **Improve** — compare interventions and outcomes, log a decision that never
   became a commit, then resume or start the next run with a target-ready
   Fresh Start brief.

The local state connects intervention hashes, predicted impact, session IDs,
selected-prompt risk, observed usage, and outcomes. It does not store original
or suggested prompt text. Comparisons to historical baselines are labeled as
inferences, not guaranteed counterfactual savings.

The canonical lifecycle requirements and scenario suite are owner-only release
checks. This public repository keeps the generator and workflow documented in
[`docs/README.md`](README.md) while keeping private scenario source data out of
the OSS repo.

When a session is inspected or confirmed, AIWatcher also stores a local
privacy-safe evidence snapshot: commit SHAs, hashes of file paths/test
artifacts, confidence, and inferred outcome. It does not store source diffs,
prompt text, commit subjects, or file contents.

## Automatic Preflight

Install the native prompt hooks once:

```bash
python -m aiwatcher_cli install-claude-hook --write --scope user
python -m aiwatcher_cli install-codex-hook --write --scope user
```

Use `--gate` when you want the local decision screen before risky work starts:

```bash
python -m aiwatcher_cli install-claude-hook --write --scope user --gate
python -m aiwatcher_cli install-codex-hook --write --scope user --gate
```

After installing the Codex hook, open Codex and run `/hooks` to inspect and
trust the command. Low-risk prompts pass unchanged, medium-risk prompts receive
an execution brief as additional context, and high-risk prompts pause before
execution. With Prompt Gate enabled, medium and high-risk prompts pause locally.
When the floating Companion is running it lights up first; clicking **Review
Gate** opens the one-shot localhost page with four choices:

- **Add safer brief** — add AIWatcher's scoped execution brief as controlling
  context beside the original request.
- **Add edited brief** — tune that brief locally before adding it.
- **Run original** — proceed unchanged and record that decision locally.
- **Cancel run** — stop the prompt before tools execute.

The Prompt Gate page may display the prompt while you decide, but it does not
persist prompt text. Local state stores hashes, decisions, risk findings, and
predicted impact only.

The Claude Code dangerous-command gate follows the same trust posture. When the
floating Companion is running it lights up as **Review command**; otherwise the
local decision page opens directly. The page may display the command while you
decide, but persisted receipts keep a command preview plus SHA-256 hash.
Secret-bearing substrings such as database URL credentials, token values,
password env vars, and password/API-key flags are redacted before storage or
before the hook returns a block reason to the AI tool.

Command protection is intentionally graded by surface:

- **Block** — the host exposes a verified pre-tool lifecycle event, so
  AIWatcher can pause a risky command before it runs. Today this is Claude Code
  `PreToolUse` for `Bash`, verified on Claude Code CLI.
- **Verify host** — the host may share the same hook surface, but the exact
  local app/build must prove it fired before AIWatcher calls it protected.
- **Warn + observe** — AIWatcher can steer risky intent through Prompt Gate and
  report local command/session evidence afterwards, but it cannot stop the
  command at execution time.
- **Manual/observed only** — use Companion Plan/Scan before work; AIWatcher
  should not claim interception.

This wording is deliberate. Claude's `UserPromptSubmit` hook can add context
alongside a submitted prompt or block it; it cannot replace the submitted text.
Gate installations configure a 210-second host timeout around AIWatcher's
180-second decision window. If the host terminates or disconnects anyway, the
page shows an explicit failure instead of pretending the choice was applied.

To verify whether a Codex/Claude hook actually ran, use:

```bash
python -m aiwatcher_cli hook-status
```

A recent event shows that AIWatcher ran, whether it found prompt text, and the
risk score. For Codex, compare the Desktop and CLI/TUI rows after a test prompt.
Only an event attributed to that surface through matching session metadata
counts as verification. Older or unattributed events can still confirm the hook
ran somewhere.

Verified support boundary:

- Claude Code CLI and Claude Desktop's **Code** tab invoke the Claude hook.
- General Claude Desktop chat does not expose this hook.
- Codex CLI/TUI support depends on the host build invoking
  `UserPromptSubmit`.
- Codex Desktop can invoke the hook where supported and trusted. Review it in
  Settings > Hooks and verify the specific Desktop session.
- Cursor can block a risky submission and return a scoped brief for resubmission,
  but cannot replace the editor's prompt text in place.

Use `hook-status` on each surface rather than inferring support from the vendor
name. The Prompt Companion, MCP, and explicit wrappers remain available where
the host does not provide a pre-submit lifecycle API.

## Prompt Companion for Non-Hook Surfaces

Some surfaces do not expose a prompt lifecycle hook. General Claude Desktop
chat, browser chat, editor sidebars, and vendor-specific desktop apps
cannot be silently intercepted
unless they provide an extension point.

For those, `aiwatcher ui` includes a **Prompt** tab. It gives the same preflight
logic in a local widget:

1. Draft or paste the prompt.
2. Review risk, reasons, and expected impact.
3. Edit the execution brief.
4. Copy either the brief or the original prompt into the AI tool.

This is intentionally useful on its own, and it creates the local API contract
for future extensions. Browser/editor integrations can call
`POST /api/preflight` on the local AIWatcher server and show the same decision
inside the user's current workflow.

## Updates For Early Users

There are four public install/update paths:

1. **Published package:** `pipx install aiwatcher-local`, then `pipx upgrade
   aiwatcher-local` when a new release lands.
2. **GitHub package install:** `pipx install
   git+https://github.com/ai-watcher/aiwatcher-local.git` for an isolated CLI,
   or `python -m pip install --upgrade
   git+https://github.com/ai-watcher/aiwatcher-local.git` for the current Python
   environment.
3. **uv tool install:** `uv tool install
   git+https://github.com/ai-watcher/aiwatcher-local.git`, then `uv tool
   upgrade aiwatcher-local`.
4. **Contributor or early-adopter clone:** `git clone`, `python -m pip install
   -e .`, then `aiwatcher update` to check GitHub and `aiwatcher update --apply`
   to fast-forward a clean checkout.

The initial `aiwatcher-cli` 0.1.0 distribution was renamed before wider
adoption because AIWatcher Local is primarily a local UI application, not only
a command-line tool. Existing pipx users migrate once with `pipx uninstall
aiwatcher-cli` followed by `pipx install aiwatcher-local`.

The source-checkout update path is deliberately conservative:

- `aiwatcher update` fetches GitHub only when the user runs it.
- It reports the number of updates available.
- It refuses dirty or diverged checkouts, and any checkout not on `main`, so a
  feature branch is never fast-forwarded onto `main` by accident.
- It changes nothing unless `--apply` is passed.
- After a CLI apply, it lists which running processes still hold the old code
  and how to restart each; `aiwatcher start` reuses running processes.

The dashboard top bar calls the same check and shows `Up to date` or an
updates-available badge. Applying is a separate click on the Updates card in
Settings, never from the badge itself, and only when the checkout is safe.
Package installs use the same badge: PyPI installs compare package versions,
and GitHub package installs compare the recorded installed commit with `main`.
The dashboard sends an explicit restart request only after a successful apply.
Package installs run the detected installer (`pipx`, `uv tool`, or the active
Python's `pip`) instead of pretending a source fast-forward is possible.

Settings is organized as subpages:

- **General:** Companion behavior and update details.
- **AI Assist:** the mount point for optional local-model or user-key
  configuration.
- **Trust:** privacy boundary and surface coverage.
- **Setup:** install and verification commands.

## The Wow Moment

`aiwatcher ui` should be the first thing a developer shows a friend. It answers:

- Which local AI coding tools are active?
- Which projects are driving usage?
- Which models are generating the most API-equivalent value?
- Which usage is API-priced versus subscription/limited?
- Which recent sessions are worth inspecting?
- What happened inside a session without showing prompt/source text?
- What can I learn without uploading prompts, source, or telemetry?

`aiwatcher today` is the fast terminal version of that same story.

Example CLI shape:

```text
Today - Saturday, June 20, 2026
5m of measured AI work
6 sessions · 882.5k API-priced tokens · 310.5M plan/limited tokens observed · $12.99 API-equivalent value
Projected month: ~$77.66 API-equivalent at current pace
Note: subscription plans may not bill this as incremental spend.

By tool
Tool              API value   Calls    Tokens Sessions
--------------------------------------------------------
claude-code          $12.99    1519    882.5k        3
codex-cli             $0.00       3    310.5M        3

Top project: ~/code/your-app (62% of today's API-equivalent value)
```

For the browser dashboard:

```bash
python -m aiwatcher_cli ui
```

Then open `http://127.0.0.1:8765`. The dashboard is served locally from the
standard library, uses no external assets, and exposes a read-only JSON summary
at `/api/summary`. Project rows and recent sessions are clickable for local
drill-down.

If `8765` is already in use, AIWatcher Local automatically tries the next
available port and prints the URL it selected. To restart an old local server on
the requested port:

```bash
python -m aiwatcher_cli ui --restart
```

For strict scripts that must fail instead of changing ports:

```bash
python -m aiwatcher_cli ui --no-port-fallback
```

For a weekly terminal report:

```bash
python -m aiwatcher_cli report --days 7
```

For privacy-safe event evidence:

```bash
python -m aiwatcher_cli export --format json --level events --days 7 > aiwatcher-local-events.json
python -m aiwatcher_cli export --format json --since 2026-06-01 > aiwatcher-local-export.json
```

Event exports include timestamps, models, token counts, API-equivalent value,
project paths, event types, and content hashes. They do not include prompt text
or source code. `--since` accepts ISO dates or datetimes and returns a
user-facing error when the date is invalid.

Session evidence keeps attribution and code-state authority separate:

- **Settings → General → Delivery tracking** enables automatic repository setup
  once. AIWatcher configures Git repositories observed in local session metadata
  and keeps its own marked post-commit block current. Branches and linked
  worktrees share the repository hook. Custom or pre-existing hooks are left
  unchanged and surfaced for review. Companion and dashboard refreshes process
  newly observed repositories in bounded, recent-first batches.
- Post-commit hooks persist SHA, commit time, branch, HEAD, and stable checkout
  identity even when no cost receipt can be calculated. A receipt is bound to
  a session only when an explicit session ID is available.
- Structured Claude Bash and legacy structured Codex shell records can show
  that an allowlisted test/check ran in a session. AIWatcher stores only the
  fixed runner label, result state, timestamps, and checkout identity, never
  command arguments or terminal output.
- Transcript-derived passes are historical evidence, not proof that the current
  HEAD and dirty working tree still pass. `aiwatcher run -- <command>` remains
  the path that captures a Git-state-bound verification receipt.
- Current Codex code-mode `custom_tool_call: exec` records are opaque wrappers,
  so AIWatcher discloses that coverage gap, including in mixed structured and
  opaque sessions, instead of parsing JavaScript or claiming it observed nested
  terminal commands.

Delivery reviews close this evidence loop at the remote boundary:

- `aiwatcher delivery-review` and the Prove checkout control create a local
  candidate. They never claim a push or pull request happened.
- `aiwatcher push -- [git push args]` creates a ready review only after the
  command succeeds and the configured upstream resolves to the unchanged local
  HEAD. Supported structured transcripts can provide the same paired evidence.
- Verification is shown as exact only when its receipt matches repository,
  checkout, HEAD, and dirty-tree fingerprint. Older or ambiguous runs are not
  promoted to proof.
- Persisted receipts retain objective hashes and changed-file counts, not
  objective text, changed-file paths, or hashes of changed-file paths. The
  delivery event retains the local checkout path so paths can be reconstructed
  from the immutable Git range when the Prove view is opened. A confirmed
  objective can be applied transiently in Prove before approval. Approval stores
  only the objective hash, exact evidence hash, and timestamp; copying remains
  unavailable until approval, and a changed checkout HEAD or evidence invalidates it.
- Request timing is labelled as observed agent/request time. It is not presented
  as developer productivity or time saved.

## How To Validate Locally

Use this as the first test script:

```bash
git clone https://github.com/ai-watcher/aiwatcher-local.git
cd aiwatcher-local
python -m aiwatcher_cli start
python -m aiwatcher_cli today
python -m aiwatcher_cli tools --days 7
python -m aiwatcher_cli projects --days 7 --limit 5
python -m aiwatcher_cli report --days 7
python -m aiwatcher_cli sessions --days 1 --limit 5
python -m aiwatcher_cli sessions --search aiwatcher --days 30
python -m aiwatcher_cli resume --target codex --copy
python -m aiwatcher_cli log-decision "test decision" --reasoning "why" --rejected "alternative"
python -m aiwatcher_cli install-claude-decision-log
python -m aiwatcher_cli export --format json --days 7 > aiwatcher-local-export.json
python -m aiwatcher_cli export --format json --level events --days 7 > aiwatcher-local-events.json
python -m aiwatcher_cli ui
```

What to check:

- It should not ask for an API key.
- It should not make any network calls.
- It should detect installed tools.
- It should show real local Claude Code usage if `~/.claude/projects` exists.
- It should show real project folders, not parent folders like your home directory.
- It should honestly mark tools with limited data instead of guessing.
- The JSON export should contain metadata and aggregates, not prompt text or code.
- The event export should contain hashes, not prompt text or code.
- The dashboard time-window selector should visibly update the values.
- Project rows and recent sessions should open useful detail.
- `start` should perform the first local scan and start the Companion by default.
  On macOS/Windows it should attempt a floating presence control; `--no-presence`
  should keep background watching without that control, and `--no-companion`
  should perform only the scan.
- The Home dashboard should show a Fresh Start companion for warning/critical context
  health with Fresh Start and continue-here choices, then save only local
  decision metadata.
- Copying a Fresh Start brief from the Home companion is an explicit user action and should replace the recommendation
  with a clear "paste into a fresh chat" confirmation and receipt link.
- `companion start` should watch without the dashboard, confirm a signal on two
  scans, wait for a pause, and show only the highest-value eligible session.
- `companion start` should add a collapsed always-available Companion at the
  chosen screen edge. It should show a clear state (`Watching quietly`, `Needs
  review`, `Prompt Gate`, `Fresh Start`, or `Proof pending`) plus quick **Plan**,
  current **Control**, and **Console** actions without claiming to inspect
  another app or return to an exact chat. It should be draggable, minimizable to
  a small **AIW** pill, and expandable without losing the current state.
- When a hook opens Prompt Gate, the persistent Companion should switch to
  **Review Gate** and link to that temporary localhost decision page until the
  hook receives a decision or times out.
- The native companion should not activate or steal focus from the host tool.
  When the persistent Companion is running, runtime nudges should update that
  surface rather than opening a second larger overlay. The legacy overlay may
  still be used by explicit/manual `watch --overlay` runs when no Companion
  presence is active.
- Background or stale sessions should remain visible in the dashboard but must
  not interrupt the desktop. Desktop/editor nudges require the matching host tool
  in the foreground; CLI nudges require an attached runtime or matching workspace.
- The same intervention should not appear simultaneously as a native panel,
  browser companion, and OS notification. Native UI is preferred, with browser
  fallback only when native UI is unavailable.
- AI Assist should be visible in Settings but optional. Default mode is local
  rules only. Local model assist may use an already-running provider such as
  Ollama, LM Studio, llama.cpp, or a custom local OpenAI-compatible base URL;
  cloud assist may use a pasted OpenAI/Claude/custom key or environment keys
  (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `AIWATCHER_AI_API_KEY`). Saved keys
  stay in local AIWatcher state, are redacted from dashboard/API responses, and
  can be forgotten from Settings. AIWatcher should not make hidden background
  model calls and should use assist first for Fresh Start and Prompt Plan rather
  than for a generic chat feature.
- `resume`/`handoff` without `--include-prompt-excerpt` should not contain
  prompt text; with it, the brief should contain a labeled excerpt and nothing
  else in the surrounding output should change.
- `log-decision` without `--write` on `install-claude-decision-log` should
  print the convention and touch no files; `--write` should be idempotent on a
  second run and only ever touch the user-global `~/.claude/CLAUDE.md`, never a
  project-local file.

## Current Local Sources

- Claude Code: reads `~/.claude/projects/**/*.jsonl`, uses event-level `cwd`,
  and normalizes nested folders to the git project root when possible.
- Codex: reads `~/.codex/sessions/**/*.jsonl` for reliable per-turn token events
  when present, and `~/.codex/state_5.sqlite` in read-only mode as a cumulative
  fallback.
- Cursor: detects local AI log activity where available, but cost/token detail is
  intentionally marked limited because Cursor does not reliably expose it locally.

## Current MVP Limits

- `start` covers the normal first-run product flow, and the dashboard can check
  or apply clean source-checkout updates from the top bar or Settings. Package
  installs still get copyable upgrade commands rather than source fast-forwards.
- `start` is the normal two-mode entry point: Console plus Companion by
  default, with flags to run either mode separately.
- Claude Code has the richest support today.
- Codex per-session estimates require rollout `token_count` events. Desktop or
  older records that only expose cumulative totals remain visible but are not
  used for savings estimates.
- Cursor support is intentionally conservative until local token/cost data is reliable.
- Event-level export currently has the richest support for Claude Code. Codex
  and Cursor remain session-summary first until their local event shapes are
  reliable enough to expose without guessing.

## OSS vs Enterprise Boundary

AIWatcher Local answers:

> What are my local AI coding tools doing, where is usage growing, and what is
> the API-equivalent value before the invoice arrives?

AIWatcher Enterprise answers:

> What is our company AI work doing, what should we control, and how do we prove
> what happened?

Enterprise adds team and org dashboards, hosted retention, identity/SSO/RBAC,
cost and risk controls, evidence packs, HITL approvals, anomaly detection,
budget guardrails, org policy, and integrations such as Slack, Grafana,
Datadog, and SIEM/SOC workflows. Learn more at <https://www.getaiwatcher.com>.

Enterprise should appear only when the user asks for something local OSS cannot
honestly provide — shared team history, long retention, scheduled evidence
packs, or policy enforcement. AIWatcher Local is never gated behind signup.

## Next Product Steps

The remaining OSS work completes the loop rather than adding more dashboards:

1. Polish Prompt Gate and Prompt Companion after beta feedback: remaining
   command-host quirks and copy/paste ergonomics.
2. Improve intervention-to-session matching across concurrent sessions and
   collect more beta evidence for baseline quality.
3. Move watch from periodic summaries to reliable active-session loop and
   context-growth alerts, with developer-controlled pause or stop actions.
4. Infer outcomes from tests, commits, and rework while keeping manual outcome
   correction available.
5. Turn Today into the daily control-loop home: active work, interventions,
   useful outcomes, measured impact, and one recommendation.
6. Package the Codex integration as a plugin and add browser/editor companion
   extensions that call the local `/api/preflight` endpoint where true hooks are
   unavailable.
7. Add Homebrew installation only after package release and update behavior are
   stable.
