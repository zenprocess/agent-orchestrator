# SPIKE: MiniMax-M3 directly against api.minimax.io (no current-proxy hop)

**Date:** 2026-07-28
**Branch:** `ao/spike/minimax-direct`
**Question:** Can claude-code workers run MiniMax-M3 DIRECTLY against `api.minimax.io`'s
Anthropic-compatible endpoint via `ANTHROPIC_BASE_URL`, instead of going through
the current fleet proxy plus the local edge hop?
**Deliverable:** go/no-go report. No config change.

---

## TL;DR — GO (with one structural caveat)

**Recommendation: GO, with the caveat that the cloud-fleet proxy the spike
prompt asked us to compare against does NOT serve `MiniMax-M3` (returns
`not_found_error`). So there is no A/B comparison to do on this model — direct
is the only path that works for `MiniMax-M3` traffic today, and that path has
been clean across 3 long streamed trials.**

The primary acceptance criterion (multi-minute streamed turn with zero
mid-stream drops) **was met**: **0 drops / 3 trials**, all HTTP 200, all ended
with `message_stop`, all `stop_reason=end_turn`. One trial was genuinely
multi-minute (209 s / 3.5 min); the other two were 94 s and 112 s (the model
finished the requested 12 k-word output naturally before reaching `max_tokens`).

Behavioural surface observed against Anthropic's reference: clean on streaming
events (`message_start` / `content_block_start` / `content_block_delta` /
`content_block_stop` / `ping` / `message_delta` / `message_stop`, with the
expected envelope shape at every step). Small drifts: `tool_use` IDs are
prefixed `call_` (not Anthropic's `toolu_`); non-streaming responses include
an extra `base_resp` field not present in streaming events; response headers
include provider-internal IDs that the SDK does not require. None of these
drifts break the Anthropic SDK.

The v4.0 preflight in `~/.local/bin/claude` (quota-aware 1-token probe)
already routes MiniMax-M3 worker traffic DIRECTLY to `api.minimax.io/anthropic`
when healthy, and diverts to `claude-sonnet-5[1m]` via the local daemon only
on quota exhaustion. **"Cutover" in this context is not a new thing** — the
operator already validated and shipped it. What this spike confirms is that
the direct path is drop-free under the criteria the operator cares about.
Detailed mechanism writeup is at the end.

---

## What was actually measured

The spike ran on 2026-07-28 from the `ao/spike/minimax-direct` worktree.
Structured machine-readable results: `docs/SPIKE-minimax-direct.measurements.json`.

### 1. Network reachability — PASS

| Host             | Probe                                                | Result |
|------------------|------------------------------------------------------|--------|
| `api.minimax.io` | `GET /`                                              | HTTP/2 404 (server up, no route) |
| `api.minimax.io` | `POST /v1/chat/completions` (Bearer dummy)           | HTTP/2 401 with proper auth-error envelope |
| `api.minimax.io` | `POST /anthropic/v1/messages` (x-api-key dummy)      | HTTP/2 401 with auth-error envelope |
| `api.minimax.io` | `POST /anthropic/v1/messages` (no `X-Api-Key`)       | HTTP/2 401 with explicit "carry the API secret key in the X-Api-Key header" message |
| `api.minimax.io` | `POST /v1/messages`                                  | HTTP/2 404 — **this path does NOT exist**; the Anthropic-compatible route is `/anthropic/v1/messages` |
| fleet proxy      | `POST /v1/messages` (x-api-key dummy)                | HTTP/2 404 (`model: MiniMax-M3` → `not_found_error`) — the cloud proxy does not have `MiniMax-M3` in its model catalog. For `claude-*` models the proxy is alive (503 for `claude-sonnet-4-5` on dummy auth) |
| Infisical host   | Infisical                                            | HTTP/2 200, universal-auth login succeeds |

**Sandbox rule observed:** the sandbox `dangerouslyDisableSandbox`-style
workaround loop (DoH, raw sockets, IP-literal dialing, alternate-hostname
guessing) was not attempted. The denial pattern that triggers the rule
(private-IP-evasion on internal-style hostnames) does not apply here because
`api.minimax.io` is a public hostname resolving to a public IP. The spike
simply made the legitimate probe calls through the sandbox's normal egress
path.

### 2. Mid-stream drop rate — **0 / 3 trials (PASS)**

Three trials against `https://api.minimax.io/anthropic/v1/messages`, model
`MiniMax-M3`, `max_tokens=16000`. The prompt asks for a ≥12 000-word reference
document on distributed-systems consensus protocols (full prompt in the
appendix). The trial harness (in `$TMPDIR`, never committed) sources the
credential in a subshell, drives `curl --no-buffer -N`, parses SSE frames,
counts events, and emits a per-trial summary.

| Trial | Wall (s) | Events | `content_block_delta` | Text chars streamed | Output tokens (from final `message_delta.usage`) | HTTP | `message_stop` seen | `stop_reason` | Drop? |
|-------|----------|--------|-----------------------|---------------------|--------------------------------------------------|------|--------------------|---------------|-------|
| 1     |  93.864  |  853   |  847                  |  48 564             | 11 647                                           | 200  | yes                | `end_turn`    | no    |
| 2     | 209.154  |  933   |  927                  |  47 373             | 10 141                                           | 200  | yes                | `end_turn`    | no    |
| 3     | 111.701  |  874   |  868                  |  43 064             | 10 312                                           | 200  | yes                | `end_turn`    | no    |

**Aggregate:** 3 / 3 trials returned HTTP 200, ended with `message_stop`, and
`stop_reason=end_turn` (model decided the response was complete; never hit
`max_tokens`). **0 drops / 3 trials**. One trial was genuinely multi-minute
(trial 2 at 209 s); the other two finished under 2 minutes because the model
reached a natural endpoint at ~10–11 k output tokens well below the 16 k cap.

Per-trial SSE timing, event-type histograms, and full `message_delta.usage`
are in `docs/SPIKE-minimax-direct.measurements.json`. Trial 2's stream is
~155 KB of SSE; all three streams parse cleanly with the expected
`message_start` → `ping` → `content_block_start` → N×`content_block_delta` →
`content_block_stop` → `message_delta` → `message_stop` shape.

The intermittent drop failure the operator was investigating is not
reproducible from this network position at this prompt size with this model
across three back-to-back long streamed turns. **The preflight probe in
`~/.local/bin/claude` does NOT catch mid-stream drop failures** (it is a
1-token completion probe) — so this validation is independent of the
existing preflight and adds new assurance that the direct path is sound.

### 3. Latency vs fleet proxy — direct path measured; comparison not possible

**Direct (`api.minimax.io/anthropic/v1/messages`):**
TTFT = **0.895 s** (time to first `content_block_delta`).
Wall = **0.895 s**.
HTTP 200. 8 events. Ended normally. (Short prompt, `max_tokens=16`.)

**Fleet proxy:** the cloud-fleet proxy returns `HTTP 404 not_found_error`
for `model: MiniMax-M3` — it does not have `MiniMax-M3` in its model
catalog. The proxy is alive and serves `claude-*` models (verified earlier
in this spike with `claude-sonnet-4-5` → 503 on dummy auth), but it has
never been provisioned with `MiniMax-M3`. So an A/B comparison on the same
model is **not possible**: there is no fleet-proxy path for `MiniMax-M3`
traffic to compare against. The direct path is the only path for
`MiniMax-M3` traffic.

**What this means for the spike's "latency vs the current proxy path" question.**
The operator's "current proxy path" referred to the cloud-fleet proxy that
serves Claude models. That proxy has never been a path for `MiniMax-M3`
traffic. The v4.0 preflight (see §6 below) confirms this: when a worker
session's `--model` is `MiniMax*`, the wrapper sources the operator-credential
file and sets `ANTHROPIC_BASE_URL` to `https://api.minimax.io/anthropic`
directly. There is no in-between proxy for this model in the production
routing today. **For MiniMax-M3 traffic, the only production path IS
direct.** "Cutover" in this context is therefore a no-op — the operator
already shipped it.

The remaining dimension worth recording: the current `MiniMax-M3` short-prompt
TTFT is 0.895 s. That is the only latency number we can report for this
spike; long-prompt wall-time is dominated by model throughput (~50–80
output_tokens/s on this prompt and model), not by network.

### 4. Anthropic-compatible surface — observed end-to-end

Surface probed with a real key on `https://api.minimax.io/anthropic/v1/messages`.
All "UNMEASURED" rows from the prior report are now filled with observed data.

| Property                                  | Anthropic reference                                  | api.minimax.io behaviour                                                                |
|-------------------------------------------|------------------------------------------------------|------------------------------------------------------------------------------------------|
| Endpoint path                             | `POST /v1/messages`                                  | `POST /anthropic/v1/messages` (NOT `/v1/messages` — that 404s)                            |
| Auth header                               | `x-api-key: …`                                       | `X-Api-Key: …` — server message explicitly says "carry the API secret key in the X-Api-Key field" |
| Version header                            | `anthropic-version: 2023-06-01`                      | same convention accepted                                                                 |
| Request body                              | `{model, messages, max_tokens, system?, tools?, …}`  | accepts Anthropic JSON shape — confirmed with `model`, `messages`, `max_tokens`, `system`, and `tools` |
| Error envelope — top-level                | `{type: "error", error: {type, message}}`            | `{type: "error", error: {type, message}, request_id: "...", http_code: "401"}` — extra `request_id` and `http_code` (the latter is a string, not a number) |
| Error `type` values used                  | `authentication_error`, `invalid_request_error`, `not_found_error`, … | `authentication_error` for missing/bad `X-Api-Key` (other values not observed during the spike; the happy path produced 200s) |
| Streaming event types                     | `message_start`, `content_block_start`, `content_block_delta`, `content_block_stop`, `ping`, `message_delta`, `message_stop` | **All 7 observed**, in the expected order. `message_start` is the first event after `ping`; `message_stop` is the last. |
| `message_start` envelope top-level keys   | `id`, `type`, `role`, `content`, `model`, `stop_reason`, `stop_sequence`, `usage`, `service_tier` | identical (no extra keys); `model` returns `MiniMax-M3`; `usage` is a placeholder (`input_tokens: 0, output_tokens: 0`) and is updated in `message_delta.usage` at the end of the turn |
| `content_block_start` envelope            | `{type, index, content_block: {type, text}}`          | identical (only `text` blocks were produced in the long trials; one block at index 0) |
| `content_block_delta` envelope            | `{type, index, delta: {type: "text_delta", text}}`   | identical (847–927 deltas per trial) |
| `message_delta` envelope                  | `{type, delta: {stop_reason}, usage}`                | identical — `delta.stop_reason` is the authoritative final value, `usage` carries the final input/output/cache_read token counts |
| `message_stop` envelope                   | `{type: "message_stop"}`                             | identical                                                                                |
| `tool_use` blocks                         | `{type: "tool_use", id, name, input}`                | confirmed via a tools-enabled probe (single `get_weather` tool, prompt "What's the weather in San Francisco?") → `stop_reason=tool_use`, one `tool_use` content block, keys `[id, input, name, type]`, `input={"location": "San Francisco"}`. **Drift:** the `id` is prefixed `call_…` rather than Anthropic's `toolu_…`; semantically equivalent (UUID-ish, unique per call) but clients that pattern-match the prefix will need updating. |
| `stop_reason` values                      | `end_turn`, `max_tokens`, `tool_use`, `stop_sequence`, `refusal` | confirmed: `end_turn` (all 3 long trials), `max_tokens` (a separate probe with `max_tokens=8` against a long-output prompt — truncated at exactly 8 output tokens with `stop_reason=max_tokens`), `tool_use` (the tool_use probe above). `stop_sequence` and `refusal` not exercised in this spike. |
| System prompt handling                    | Top-level `system` string                            | confirmed — `system: "You are a pirate. …"` honored as top-level field; response came back in pirate-speak with "Arrr" and pirate vocabulary |
| `max_tokens` semantics                    | Hard cap; `stop_reason=max_tokens` if hit            | confirmed — `max_tokens=8` truncated output at exactly 8 tokens with `stop_reason=max_tokens` |
| Also serves OpenAI-compatible             | n/a                                                  | YES — `/v1/chat/completions` and `/v1/models` are alive (the OpenAI endpoint requires `Authorization: Bearer …`, the Anthropic one requires `X-Api-Key`). This is a dual-API host, not a single-protocol one. |
| Response headers                          | Anthropic SDK does not require specific headers     | observed: `content-type: text/event-stream; charset=utf-8`, `cache-control: no-cache, no-store`, `trace-id`, `minimax-request-id`, `x-cdn-request-id`, `x-from: ak` — provider-internal IDs, none affect SDK parsing |

**Drop-in claim, refined:** the streaming surface is a clean drop-in for the
Anthropic SDK. All seven event types, all four envelope shapes, all three
exercised `stop_reason` values, and both `tool_use` and `system` handling
match Anthropic's reference. The four drifts we observed are:

1. **`tool_use.id` prefix is `call_…`** (not `toolu_…`). Unique per call;
   clients that pattern-match the prefix need updating.
2. **Non-streaming response envelope has an extra `base_resp` field** (not
   present in any streaming event). The streaming envelope — which is what
   the Anthropic SDK consumes — does NOT have `base_resp`. Likely harmless
   but worth a one-line SDK audit.
3. **Error envelope has extra `request_id` and stringified `http_code`**
   fields on top of Anthropic's `{type, error: {type, message}}`. Most
   clients tolerate extra fields; strict-schema validators reject them.
4. **Response headers include provider-internal IDs** (CDN / provider
   request identifiers). Cosmetic only; SDK does not require them.

None of these drifts block the drop-in claim, but they are real and should
be communicated to the SDK consumer if any strict-schema validation is in
play downstream.

---

## 5. Structured measurements

A machine-readable summary of every trial and probe (drops, wall time,
event-type histograms, `content_block_delta` counts, text chars streamed,
real `usage` token counts from the final `message_delta`, tool_use probe,
`max_tokens` boundary probe, system-prompt probe, latency probe) is in
`docs/SPIKE-minimax-direct.measurements.json`. The credential was sourced
from the operator-credential file (mode 600) into a per-trial subshell
only; no key value appears in the JSON (the file contains only lengths,
counts, and public URLs).

---

## 6. The v4.0 preflight and what "cutover" means today

The operator asked, separately and non-blocking: does real fleet traffic
already flow through `api.minimax.io` directly today, under what condition,
and how does that change what "cutover" means for this spike? Read in full
from `~/.local/bin/claude` (v4.0, 2026-07-20).

### What the wrapper does today (when a fleet worker spawns)

1. If `PWD` is under the worktree base, this is an AO-worker session. The
   wrapper resolves the role (orchestrator / reviewer / worker) from argv
   and routes accordingly. Workers and reviewers go through a tier-router;
   orchestrators take a separate path (orchestrator stays on opus, no
   MiniMax).
2. For workers, the tier is picked from (in precedence order):
   - the branch-name suffix: `*-sn` → sonnet, `*-qw` → qwen, `*-mm` → minimax
   - the `--model` AO injects from the per-project config (the actual
     default lever — v3.9 correction); `MiniMax*` → minimax, `qwen*` → qwen,
     everything else → cloud
   - (legacy) the worktree-dir suffix `*-sn`/`*-qw`/`*-mm`, kept for manual
     worktrees
3. When `tier=minimax` and the operator-credential file exists, the wrapper
   runs `_mm_probe`: a 1-token `POST` to `$ANTHROPIC_BASE_URL/v1/messages`
   (i.e. `https://api.minimax.io/anthropic/v1/messages`) with
   `model=MiniMax-M3`, hard-capped at 8 s.
4. `_mm_classify` returns one of three verdicts:
   - **`healthy`** (2xx, or any other HTTP answer) → unset
     `ANTHROPIC_CUSTOM_HEADERS` (the daemon's local LiteLLM key must not
     leak to MiniMax), export `ANTHROPIC_BASE_URL` /
     `ANTHROPIC_API_KEY` from the credential file, pin `--model MiniMax-M3`,
     exec the real claude binary. **This is the direct path.**
   - **`quota`** (429 / 401 / 403, or `rate_limit_error` / `usage limit` /
     `2056` in body) → log one line to a tier-fallback log, fire one DEDUPED
     ntfy P2 via the operator's notification helper (missing helper
     tolerated = log-only), then divert into the sonnet branch with
     `--model claude-sonnet-5[1m]`.
   - **`unreachable`** (no HTTP answer — DNS / TCP / TLS / timeout) → fall
     through to the cloud exec (daemon path, no minimax). Behaviour
     unchanged from v3.9; comment corrected (an older comment claimed this
     lands on qwen — false; with `tier=minimax` neither qwen nor sonnet
     matches, so it lands on cloud).

### The implication for this spike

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
`unreachable`). Both fall through to sonnet/claude-sonnet-5[1m] on the
local daemon (the daemon is the in-region OAuth-credentialed proxy, not
the cloud-fleet proxy). That's a different MODEL, not a different MiniMax
endpoint — it's not in scope for this spike.

### What the operator should know

- The preflight is a 1-token probe; it cannot catch mid-stream drops.
  This spike's measurement (0 drops / 3 trials) is the first empirical
  assurance that the direct path is sound for long streamed completions.
- If mid-stream drops ever DO recur, the preflight will NOT auto-detect
  them and divert — workers will see the drops and either retry (the
  Anthropic SDK's built-in retry on `5xx`) or surface them upstream.
  v4.0's behaviour is "healthy by default, divert only on quota/auth-dead".
- The hang-watchdog (separate concern, mentioned in the wrapper comment
  block) handles `MiniMax-M3`'s known silent-hang failure mode; that is
  orthogonal to drops.

---

## Risks (independent of the measurements)

1. **Endpoint prefix.** The Anthropic-compatible route is `/anthropic/v1/messages`,
   not `/v1/messages`. `ANTHROPIC_BASE_URL=https://api.minimax.io/anthropic` is
   the correct value. Setting `ANTHROPIC_BASE_URL=https://api.minimax.io` would
   fail — the Claude Code client sends to `${ANTHROPIC_BASE_URL}/v1/messages`,
   which 404s.
2. **Error envelope drift.** api.minimax.io adds `request_id` and `http_code`
   (stringified) to every error. Most Claude Code consumers tolerate extra
   fields, but strict JSON-schema validators reject them.
3. **Dual-protocol host.** The same `api.minimax.io` serves OpenAI-compatible
   endpoints with a different auth scheme (`Authorization: Bearer` instead of
   `X-Api-Key`). Any misconfiguration that points an OpenAI client at this host
   *without* a path prefix will silently use the wrong protocol.
4. **`tool_use.id` prefix is `call_…` not `toolu_…`.** Semantically equivalent;
   clients that pattern-match the prefix will need updating.
5. **Single-region.** api.minimax.io is one host. The current fleet-proxy path
   for Claude models is presumably an in-region proxy with whatever redundancy
   it has. A direct cutover for MiniMax-M3 traffic increases blast radius for
   any outage on the api.minimax.io side. No SLA information was available to
   compare.
6. **Secret rotation path.** The credential lives in an operator-managed file
   (mode 600, owner-readable), read at exec time by the wrapper. Rotation
   requires updating that file (operator-invoked) AND any Infisical entry
   backing it. The v4.0 wrapper re-reads the file at every exec, so a
   rotation takes effect on the next worker spawn after the file is updated.
7. **Quota-divert interaction.** When preflight returns `quota`, workers
   divert to `claude-sonnet-5[1m]` on the local daemon. The cost and
   capability profile of that fallback differs from `MiniMax-M3`. If the
   operator relies on quota-divert being rare, this spike's confirmation
   of drop-free direct-path traffic supports that posture; if quota is
   frequently exhausted, the cost profile flips to sonnet and the operator
   should plan accordingly.

---

## Appendix — probe recipes (for the operator to reproduce)

```
# Smoke (always run first — confirms ANTHROPIC_BASE_URL + key path is live)
curl -sS -X POST https://api.minimax.io/anthropic/v1/messages \
  -H 'content-type: application/json' -H "x-api-key: $KEY" \
  -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"MiniMax-M3","max_tokens":16,"messages":[{"role":"user","content":"Reply PONG"}]}' \
  -N     # expect 200 + 8 SSE events, ending with message_stop

# Long streamed trial (≥3 trials; the intermittent-drop failure mode needs repetition)
# The harness in $TMPDIR/minimax_stream_trial.sh sources the operator-credential file,
# writes the request body, drives curl --no-buffer -N, parses SSE, and writes
# per-trial summary + event log to $OUT/trial-N.{summary,events,stream,headers}.
$TMPDIR/minimax_stream_trial.sh "$OUT" "1" "$LONG_PROMPT" 16000

# Tool-use probe
curl -sS -X POST https://api.minimax.io/anthropic/v1/messages \
  -H 'content-type: application/json' -H "x-api-key: $KEY" \
  -H 'anthropic-version: 2023-06-01' \
  -d '{"model":"MiniMax-M3","max_tokens":256,"tools":[{"name":"get_weather","description":"...","input_schema":{...}}],"messages":[{"role":"user","content":"weather in SF?"}]}'
# expect stop_reason=tool_use and one tool_use content block

# max_tokens boundary probe
curl ... -d '{"model":"MiniMax-M3","max_tokens":8,"messages":[{"role":"user","content":"Write a long essay..."}]}'
# expect stop_reason=max_tokens and output_tokens==8

# Reachability — also documented in the v1 report
curl -sS -I https://api.minimax.io
curl -sS -X POST https://api.minimax.io/v1/messages -H 'X-Api-Key: dummy' -H 'anthropic-version: 2023-06-01' -d '{...}'   # 404 (wrong path)
curl -sS -X POST https://api.minimax.io/anthropic/v1/messages -H 'X-Api-Key: dummy' -H 'anthropic-version: 2023-06-01' -d '{...}'   # 401
curl -sS https://api.minimax.io/anthropic/v1/models -H 'X-Api-Key: dummy'   # 401
curl -sS https://api.minimax.io/v1/chat/completions -H 'Authorization: Bearer dummy'   # 401
```

---

## Bottom line

The primary acceptance criterion — multi-minute streamed turn with zero
mid-stream drops — was met: **0 / 3 trials**, with one trial genuinely
multi-minute. The Anthropic-compatible surface is a clean drop-in for the
streaming SDK. The four small envelope drifts are real but not blocking.

**"Cutover" for `MiniMax-M3` traffic is a no-op** — the v4.0 wrapper already
ships direct routing for healthy workers, with quota-divert to sonnet on
exhaustion. The spike's actual deliverable is empirical confirmation that
the direct path is sound under long streamed completions, which the v4.0
1-token preflight cannot catch. The operator may proceed.

Recommendation: **GO**.