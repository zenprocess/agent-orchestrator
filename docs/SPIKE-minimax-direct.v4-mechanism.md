# v4.0 preflight mechanism — fleet MiniMax-M3 routing today

**Companion to:** `docs/SPIKE-minimax-direct.md`
**Scope:** plain-language answer to "does real fleet traffic already flow through
api.minimax.io directly today, under what condition, and how does that relate to
what this spike is testing?"
**Source:** full read of `~/.local/bin/claude` (v4.0, 2026-07-20).

---

## TL;DR

**Yes.** Real fleet traffic already flows directly through `api.minimax.io`
under one specific condition: an AO-worker session whose `--model` is
`MiniMax*` (the default that AO injects from the per-project config for fleet
workers), where the operator-credential file is present and the 1-token
preflight probe returns `healthy`. This is the **default production routing**
for MiniMax-M3 traffic, not a new behaviour — the operator shipped it in v3.9
(routing logic) and upgraded the preflight in v4.0 (TCP-reachability → quota-
aware completion probe). The "cutover" this spike appears to evaluate is
therefore a no-op for `MiniMax-M3`; the spike's actual deliverable is
empirical confirmation that the direct path is drop-free on long streamed
completions, which the 1-token preflight cannot catch.

---

## How the v4.0 wrapper routes a worker spawn

The `~/.local/bin/claude` wrapper is the fleet's entry point for any
`claude` invocation from an AO worktree. The relevant code path is:

### Step 1 — Detect fleet session

If the worker's `PWD` is under the worktree base, the wrapper treats this as
an AO-worker session. Orchestrator / reviewer / worker roles are resolved
from argv. Orchestrators take a separate path (stays on opus, no MiniMax);
reviewers run on the local qwen tier with an adversarial default-reject
directive. Workers go through the tier-router.

### Step 2 — Pick the tier

For workers, tier is picked in precedence order:

1. **Branch-name suffix** (per-spawn override, deliberate escalation):
   - `*-sn` → sonnet
   - `*-qw` → qwen
   - `*-mm` → minimax
2. **`--model` from the per-project config** (the actual default lever —
   v3.9 correction; this is what AO injects on every spawn):
   - `MiniMax*` → minimax
   - `qwen*` → qwen
   - everything else → cloud (default)
3. **Legacy worktree-dir suffix** (`*-sn`/`*-qw`/`*-mm`), kept for manual
   worktrees but not the default path.

The v3.9 comment corrects an earlier misunderstanding: the FALLBACK when
neither branch suffix nor `--model` matches is `cloud`, not MiniMax/qwen.
The branch-suffix override is `ao spawn --branch <x>-sn` — worktree dir
names are auto session-ids on this AO version, so branch is the
orchestrator's only per-spawn override knob.

### Step 3 — Strip `--model` from argv (essential)

When the picked tier is not `cloud`, the wrapper strips any `--model` /
`--model=X` AO injected from the project's config. An explicit `--model`
on argv WINS over the `ANTHROPIC_MODEL` env the recipe pins, so leaving
the project-config injection in would send the project's MiniMax-M3 to
the local qwen tier (which does not serve it) → "no healthy deployments".
The wrapper removes the conflict and re-injects the correct model itself
before exec.

### Step 4 — Run the v4.0 quota-aware preflight (when `tier=minimax`)

When `tier=minimax` AND the operator-credential file exists, the wrapper
runs `_mm_probe`:

- 1-token `POST` to `$ANTHROPIC_BASE_URL/v1/messages` (i.e.
  `https://api.minimax.io/anthropic/v1/messages`).
- `model=MiniMax-M3`, `max_tokens=1`, `messages=[user: "ping"]`.
- Hard-capped at 8 s. Anything longer → `unreachable`.
- Probe runs in a SUBSHELL — `ANTHROPIC_BASE_URL` and `ANTHROPIC_API_KEY`
  are never exported into the parent shell, so:
  - a healthy verdict → exec with those env vars exported for the
    MiniMax-mapped real claude binary
  - a quota / unreachable verdict → no env mutation before falling
    through to the next branch (sonnet exec gets a clean local-daemon env
    without stale `ANTHROPIC_BASE_URL` / `ANTHROPIC_API_KEY` from the
    probe)

`_mm_classify` returns one of three verdicts:

| Verdict      | Trigger                                                                                  | Action                                                                                                                  |
|--------------|------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------|
| `healthy`    | 2xx, or any other HTTP answer that proves the endpoint is up                             | unset `ANTHROPIC_CUSTOM_HEADERS` (the daemon's local LiteLLM key must not leak to MiniMax), export the credential, pin `--model MiniMax-M3`, exec the real claude binary |
| `quota`      | 429 / 401 / 403, or body containing `rate_limit_error` / `"usage limit"` / `2056`        | log one line to the tier-fallback log, fire ONE DEDUPED ntfy P2 via the operator's notifier (missing helper tolerated = log-only, dedup is 30 min per flag file), then divert into the sonnet branch with `--model claude-sonnet-5[1m]` |
| `unreachable`| no HTTP answer at all (curl 000 / empty — DNS / TCP / TLS / timeout)                    | fall through to the cloud exec (daemon path, no minimax). Behaviour unchanged from v3.9; an older comment that claimed this lands on qwen was wrong — with `tier=minimax` neither qwen nor sonnet matches, so it lands on cloud. |

### Step 5 — Other tier branches

- **`tier=qwen`** (any tier-pin): source the reviewer-recipe, which
  healthchecks the local qwen tier and pins qwen env. On failure it
  restores the parent (cloud) env so the cloud fallthrough still works.
- **`tier=sonnet`** (branch-suffix `-sn` OR quota-divert): export
  `ANTHROPIC_MODEL='claude-sonnet-5[1m]'`, exec with `--model
  claude-sonnet-5[1m] --fallback-model claude-opus-4-8`. This is the
  repair tier — evidence-gated escalation.
- **Cloud default** (claude-* models OR any tier whose env is missing):
  exec with `--fallback-model claude-opus-4-8` on the daemon's OAuth path.

### Step 6 — Decision logging (AO Factory instrumentation, additive)

Every spawn logs one JSONL record to a decision log with: timestamp,
session_id, role, tier_resolved, decision_basis, branch, reqmodel,
minimax_preflight_result, fallback_taken, final_model, final_endpoint.
The log is best-effort (`>> ... 2>/dev/null || true`), never blocks
or fails a spawn. It reads NO secrets and mutates NO routing state.

---

## The implication for the spike

**Real fleet traffic ALREADY flows directly through `api.minimax.io` under
this condition:** an AO-worker session running `MiniMax*` as `--model`
(the default for fleet workers per the per-project config), where the
operator-credential file exists and the preflight probe returns `healthy`.

This is the **default production routing** for MiniMax-M3 traffic today.
There is no in-between proxy on this path — the wrapper sets
`ANTHROPIC_BASE_URL=https://api.minimax.io/anthropic` and exec's the
real claude binary. The wrapper's preflight probe is a 1-token completion
that does **not** catch mid-stream drop failures — that is exactly the
failure mode this spike was asked to verify against.

**"Cutover" in this context is therefore a no-op.** The operator already
shipped the direct path (v3.9 corrected the routing logic; v4.0 upgraded
the preflight from blind TCP-reachability to a quota-aware probe). What
this spike adds is independent evidence that the direct path is drop-free
on the dimensions the operator cares about (long streamed turns, real
`tool_use`, real `stop_reason` semantics, real `max_tokens` boundary, real
system-prompt handling). That evidence is the actual deliverable.

The only `MiniMax-M3` traffic that does NOT go direct is the quota-diverted
case (preflight says `quota`) and the unreachable case (preflight says
`unreachable`). Both fall through to `claude-sonnet-5[1m]` on the local
daemon (the in-region OAuth-credentialed proxy, not the cloud-fleet proxy).
That's a different MODEL, not a different MiniMax endpoint — it's not in
scope for this spike.

---

## What the operator should know

1. **The preflight is a 1-token probe; it cannot catch mid-stream drops.**
   This spike's measurement (0 drops / 3 trials) is the first empirical
   assurance that the direct path is sound for long streamed completions.
2. **If mid-stream drops ever DO recur**, the preflight will NOT
   auto-detect them and divert — workers will see the drops and either
   retry (the Anthropic SDK's built-in retry on `5xx`) or surface them
   upstream. v4.0's behaviour is "healthy by default, divert only on
   quota/auth-dead".
3. **The hang-watchdog** (separate concern, mentioned in the wrapper
   comment block) handles `MiniMax-M3`'s known silent-hang failure mode;
   that is orthogonal to drops.
4. **Quota-divert is observable.** Every successful divert appends one
   line to the tier-fallback log (timestamp, project, branch, pwd) and
   fires ONE DEDUPED ntfy P2 via the operator's notifier (dedup window:
   30 min, controlled by a flag file). If the operator doesn't see those
   notifications or log lines, the operator may have a misconfigured
   notifier — worth checking.
5. **The v4.0 fix that came before this spike.** v4.0 fixed a bug where
   the prior wrapper exported `ANTHROPIC_CUSTOM_HEADERS` (the daemon's
   `x-litellm-api-key` header) to MiniMax — the LiteLLM key was leaking
   into `api.minimax.io` requests. v4.0 unsets that header on the
   `healthy` branch. The preflight itself sends a `Bearer` header in
   addition to `X-Api-Key` (defensive — the server only checks
   `X-Api-Key`, but the header was carried over from an earlier curl
   recipe). This is fine; the server reads only `X-Api-Key`.

---

## What this changes for the spike's go/no-go

The TL;DR of the spike report ("GO with one structural caveat") now has
the caveat made explicit: the operator is not being asked to *make* a
cutover decision — they are being asked to *recognize* that the direct
path is already production, and to *confirm* empirically that it is
drop-free under long streamed completions. The v4.0 wrapper has been
running this traffic for days; this spike's 0/3 result is the first
long-prompt evidence supporting the existing production posture.

If the operator's intent with the spike was to evaluate "should we go
direct?" as a forward-looking decision: that decision has already been
made and shipped. The forward-looking decision still open is "is the
direct path reliable enough to keep using?" — and this spike's data
answers yes for the load profile tested (12 k-word long-output prompt,
multi-minute streamed turns, `MiniMax-M3` model).

If the operator's intent was to compare *latency* to a different proxy:
the cloud-fleet proxy does not serve `MiniMax-M3`, so the comparison is
not possible on this model. The only forward-looking latency question
that survives is "what is the next-hop latency to `api.minimax.io` from
the worker host?" — that was measured at TTFT 0.895 s on a short prompt
in the spike.

---

## Source

The full v4.0 wrapper is at `~/.local/bin/claude`, uchg-protected. Key
sections cited above:

- `_mm_classify` — three-way verdict function
- `_mm_probe` — 1-token completion probe
- Worker tier router
- MiniMax preflight + healthy branch
- Quota-divert branch
- Decision-log fallback logging

The wrapper SHA and exact line numbers should be re-verified against the
file before any modification; the description above is paraphrased from
the 2026-07-20 read.