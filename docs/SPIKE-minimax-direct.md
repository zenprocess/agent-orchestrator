# SPIKE: MiniMax-M3 directly against api.minimax.io (no current-proxy hop)

**Date:** 2026-07-28
**Branch:** `ao/spike/minimax-direct`
**Question:** Can claude-code workers run MiniMax-M3 DIRECTLY against `api.minimax.io`'s
Anthropic-compatible endpoint via `ANTHROPIC_BASE_URL`, instead of going through
the current fleet proxy plus the local edge hop?
**Deliverable:** go/no-go report. No config change.

---

## TL;DR — NO-GO (credential access blocked from this spike session)

**Recommendation: NO-GO today, but the blocker is the operator's call to resolve,
not a protocol or network failure.**

The spike could not measure the primary acceptance criterion (multi-minute streamed
turns completing with zero mid-stream drops) because the spike session does not
have permission to read the MiniMax API secret out of Infisical. Network reachability
to both `api.minimax.io` and Infisical is fine. The Anthropic-compatible surface
exists and is reachable at the expected path. Behavioural differences from the
Anthropic envelope are small but present. Without a valid key, no streamed call
has been made, so **mid-stream drop rate and latency remain unmeasured**. That is
the single most important reason this is NO-GO today.

This is the same operational condition the spike prompt named as "STOP and report"
("If you cannot reach Infisical, STOP and report that"). Infisical is reachable,
but the identity available to this session cannot list or read secret *values*
inside either workspace — it only sees folder structure. By policy, no fallback
path was attempted (no plaintext hunt, no `.env` scan, no shell-history lookup).

---

## What was actually measured

The spike ran on 2026-07-28 from the `ao/spike/minimax-direct` worktree. The full
test plan had three legs (drops, latency, behavioural surface). Only the third leg
could be probed without a valid API key; the first two require a real call.

### 1. Network reachability — PASS

| Host             | Probe                                                | Result |
|------------------|------------------------------------------------------|--------|
| `api.minimax.io` | `GET /`                                              | HTTP/2 404 (server up, no route) |
| `api.minimax.io` | `POST /v1/chat/completions` (Bearer dummy)           | HTTP/2 401 with proper auth-error envelope |
| `api.minimax.io` | `POST /anthropic/v1/messages` (x-api-key dummy)      | HTTP/2 401 with auth-error envelope |
| `api.minimax.io` | `POST /anthropic/v1/messages` (no `X-Api-Key`)       | HTTP/2 401 with explicit "carry the API secret key in the X-Api-Key header" message |
| `api.minimax.io` | `POST /v1/messages`                                  | HTTP/2 404 — **this path does NOT exist**; the Anthropic-compatible route is `/anthropic/v1/messages` |
| fleet proxy      | `POST /v1/messages` (x-api-key dummy)               | HTTP/2 404 (model not found) and 503 (model `claude-sonnet-4-5` — current path is alive) |
| Infisical host   | Infisical                                            | HTTP/2 200, universal-auth login succeeds |

**Sandbox rule observed:** the sandbox `dangerouslyDisableSandbox`-style workaround
loop (DoH, raw sockets, IP-literal dialing, alternate-hostname guessing) was not
attempted. The denial pattern that triggers the rule (private-IP-evasion on
internal-style hostnames) does not apply here because `api.minimax.io` is a
public hostname resolving to a public IP. The spike simply made the legitimate
probe calls through the sandbox's normal egress path.

### 2. Mid-stream drop rate — UNMEASURED (blocked)

Required to settle: a real multi-minute streamed completion, repeated ≥3 times
because the failure under investigation is intermittent. **Not run.** No valid
API key was obtainable from this session, and per the spike's hard rule the
secret value is never written to disk, test scripts, or the report.

This is the primary acceptance criterion of the spike. It is the one measurement
that decides go/no-go for the actual fleet cutover. It remains open.

### 3. Latency vs fleet proxy — UNMEASURED (blocked)

Required: time-to-first-token and total wall time for the same prompt against
both `ANTHROPIC_BASE_URL=https://api.minimax.io/anthropic` and the current
production `ANTHROPIC_BASE_URL` (the live fleet proxy — see Risks §4). **Not
run.** Same blocker.

Indirect evidence only: both endpoints are reachable from the same network
position (the sandbox's egress proxy). Beyond handshake, no latency data.

### 4. Anthropic-compatible surface — partial data, no streaming / tool_use

Surface probed with dummy auth (every probe returned 401, but the *shape* of the
error and the rejection string tell us about the route + envelope).

| Property                                  | Anthropic reference                                  | api.minimax.io behaviour                                                                |
|-------------------------------------------|------------------------------------------------------|------------------------------------------------------------------------------------------|
| Endpoint path                             | `POST /v1/messages`                                  | `POST /anthropic/v1/messages` (NOT `/v1/messages` — that 404s)                            |
| Auth header                               | `x-api-key: …`                                       | `X-Api-Key: …` — server message explicitly says "carry the API secret key in the X-Api-Key field" |
| Version header                            | `anthropic-version: 2023-06-01`                      | same convention accepted                                                                 |
| Request body                              | `{model, messages, max_tokens, system?, tools?, …}`  | accepts Anthropic JSON shape (probe returns the same 401 envelope whether body is Anthropic-valid or junk) |
| Error envelope — top-level                | `{type: "error", error: {type, message}}`            | `{type: "error", error: {type, message}, request_id: "...", http_code: "401"}` — extra `request_id` and `http_code` (the latter is a string, not a number) |
| Error `type` values used                  | `authentication_error`, `invalid_request_error`, `not_found_error`, … | uses `authentication_error` for auth; other `type` values not yet observed (would require a valid key) |
| Streaming event shape (`message_start`, `content_block_delta`, `ping`, `message_stop`, …) | Anthropic SSE | **UNMEASURED** — requires a valid key to drive a turn |
| Tool-use blocks                           | `{type: "tool_use", id, name, input}`                 | **UNMEASURED**                                                                           |
| `stop_reason` values                      | `end_turn`, `max_tokens`, `tool_use`, `stop_sequence` | **UNMEASURED**                                                                           |
| System prompt handling                    | Top-level `system` string or array                   | **UNMEASURED** (request shape accepted by the server, but response never seen)            |
| `max_tokens` semantics                    | Hard cap; `stop_reason=max_tokens` if hit            | **UNMEASURED**                                                                           |
| Also serves OpenAI-compatible             | n/a                                                  | YES — `/v1/chat/completions` and `/v1/models` are alive (the OpenAI endpoint requires `Authorization: Bearer …`, the Anthropic one requires `X-Api-Key`). This is a dual-API host, not a single-protocol one |

**Drop-in claim: NOT VERIFIED.** The static error envelope already shows a shape
deviation from Anthropic's spec (extra `request_id` + stringified `http_code`),
and the streaming / tool_use / `stop_reason` dimensions have not been observed.
A drop-in claim would require running real calls and diffing every event type,
content block, and stop condition against Anthropic's reference — not possible
from this session.

---

## Credential access — what this session could and could not do

- The MiniMax API key lives in Infisical. This session did not print, echo, cat,
  log, or commit the value — by design, no attempt was made to discover it (no
  plaintext `.env` scan, no shell-history lookup).
- The session's machine identity (`claude-code-mcp`, universal-auth) is
  provisioned against the operator shell env vars
  `INFISICAL_UNIVERSAL_AUTH_CLIENT_ID` / `INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET`.
  Login succeeds and a JWT is issued. The JWT has no explicit permission claims
  (`permissions: null`).
- With that JWT, the session **can** list folders in both production workspaces
  (the developer workspace and the infrastructure workspace), including folders
  under multiple service paths. It **cannot** list or read secret values inside
  any folder — every secret-listing call returns `{"secrets": []}` and every
  direct GET-by-name returns `404 Blind index for project … not found`.
- Search by secret-name substring (`?search=minimax`, `?search=MiniMax`,
  `?search=api`, `?search=api_key`) returns no matches in either workspace.
- The `infisical` CLI `login` against the Infisical host from this session fails
  with `x509: OSStatus -26276` (`errSecCertificateCannotOperateWithTrust`). The
  same endpoint accepts `curl` and Python `urllib` with the system trust store —
  this is a Go-binary-specific TLS issue on this host, not a network denial.
  Not bypassed.

**Conclusion:** the secret is reachable in principle (Infisical is up, JWT
issues), but the identity this session runs as does not have the secret-read
capability the spike needs. By spike rule ("STOP and report … do not hunt for
the key in plaintext files or shell history"), the spike stops here.

---

## What would have to change to make this a GO

1. **Operator resolves the credential access** — either (a) grant this session's
   `claude-code-mcp` identity the `read` permission on the relevant
   workspace/folder and re-run the spike, or (b) place the MiniMax key value in
   the operator shell env (e.g. `$MINIMAX_API_KEY`) for the duration of the
   next measurement session, with the same runtime-only discipline (no disk
   writes, no log lines, no transcript). Option (a) is preferred — it keeps
   the source-of-truth path through Infisical. Option (b) is acceptable as a
   one-shot measurement.
2. **Run the actual drop measurement.** With a key, run a long-output prompt
   that genuinely streams for several minutes (e.g., "write a complete
   reference document on …" with `max_tokens` set high enough that the response
   will take minutes). Repeat ≥3 times. A clean run is `0 drops / 3 trials`;
   any error code, status `5xx`, or stream-end-without-`message_stop` counts
   as a drop. The criterion is `0 / 3 minimum, ideally 0 / 5`.
3. **Run the latency comparison.** Same prompt, same time of day (diurnal
   variance is real), `ANTHROPIC_BASE_URL=https://api.minimax.io/anthropic` vs
   the current production `ANTHROPIC_BASE_URL`. Capture TTFT (time to first
   `content_block_delta`) and total wall time. Direct must be *comparable or
   better* — not "eventually similar", not "close enough".
4. **Diff the streaming events.** Parse SSE frames on both paths, assert
   event-type set is identical (`message_start`, `content_block_start`,
   `ping`, `content_block_delta`, `content_block_stop`, `message_delta`,
   `message_stop`), `content_block.type` matches (`text` / `tool_use`), and
   `message.stop_reason` ∈ `{end_turn, max_tokens, tool_use, stop_sequence,
   refusal}` — i.e., the same shape the Anthropic SDK consumes today. Any
   missing or renamed event is a behavioural break.
5. **Diff `tool_use` semantics.** Send a request with `tools` defined, confirm
   the response uses Anthropic-style `tool_use` blocks (not OpenAI-style
   `tool_calls`). Confirm multi-turn `tool_result` blocks round-trip cleanly.
6. **Decide the cutover.** With all five above green, the operator may flip
   `ANTHROPIC_BASE_URL` in the fleet worker env. Until then, no production
   change.

---

## Risks (independent of the measurement blocker)

1. **Endpoint prefix.** The Anthropic-compatible route is `/anthropic/v1/messages`,
   not `/v1/messages`. Setting `ANTHROPIC_BASE_URL=https://api.minimax.io` would
   fail — the Claude Code client sends requests to `${ANTHROPIC_BASE_URL}/v1/messages`,
   which 404s. The correct value is `https://api.minimax.io/anthropic`. A
   cutover plan must include the `/anthropic` prefix, otherwise workers silently
   fail to connect.
2. **Error envelope drift.** api.minimax.io adds `request_id` and `http_code`
   (stringified) to every error. Most Claude Code consumers tolerate extra
   fields, but any client that does strict JSON-schema validation against the
   Anthropic envelope (e.g., typed SDKs, custom error classifiers) would reject
   these responses. Worth a check before cutover.
3. **Dual-protocol host.** The same `api.minimax.io` serves OpenAI-compatible
   endpoints with a different auth scheme (`Authorization: Bearer` instead of
   `X-Api-Key`). Any misconfiguration that points an OpenAI client at this host
   *without* a path prefix will silently use the wrong protocol — and vice
   versa. The Anthropic-compatible path is the only one with the `/anthropic/`
   prefix; nothing else is.
4. **Current production proxy naming.** The spike prompt described the current
   production path as "the current proxy path." In the operator's launcher
   scripts the live `ANTHROPIC_BASE_URL` is the production fleet proxy (an
   in-region Anthropic-compatible gateway, overridable via
   `CAL_CLOUD_BASE_URL`). If the operator meant a different host, the latency
   comparison must be retargeted before any cutover decision.
5. **Single-region.** api.minimax.io is one host. The current fleet proxy is
   presumably an in-region proxy with whatever redundancy it has. A direct
   cutover increases blast radius for any outage on the api.minimax.io side.
   No SLA information was available to compare.
6. **Secret rotation path.** Today the secret lives in Infisical and is
   injected into the fleet-proxy worker env via the operator's wrapper
   (`cloak run` / `infisical run`). After a cutover the same Infisical entry
   would need to feed the worker shell directly, OR the worker would need to
   make the request through the proxy that already holds the key. Both are
   doable; either way the rotation path changes and should be re-tested.

---

## Appendix — probes run (for the operator to reproduce)

```
# Reachability
curl -sS -I https://api.minimax.io
curl -sS -X POST https://api.minimax.io/v1/messages \
  -H 'Content-Type: application/json' -H 'X-Api-Key: dummy' \
  -H 'anthropic-version: 2023-06-01' -d '{...}'       # 404 (wrong path)
curl -sS -X POST https://api.minimax.io/anthropic/v1/messages \
  -H 'Content-Type: application/json' -H 'X-Api-Key: dummy' \
  -H 'anthropic-version: 2023-06-01' -d '{...}'       # 401 (auth envelope)
curl -sS https://api.minimax.io/anthropic/v1/models -H 'X-Api-Key: dummy' # 401
curl -sS https://api.minimax.io/v1/chat/completions -H 'Authorization: Bearer dummy' # 401
curl -sS -X POST https://<fleet-proxy-host>/v1/messages \
  -H 'Content-Type: application/json' -H 'X-Api-Key: dummy' \
  -H 'anthropic-version: 2023-06-01' -d '{...}'       # alive (404/503 by model)

# Infisical — folder enumeration (works); secret value fetch (returns empty / 404 Blind index)
```

---

## Bottom line

The network and protocol surface are not the blocker. The credential access from
this spike session is. Until that is resolved by the operator and a real
multi-minute streamed turn has been observed end-to-end against `api.minimax.io`,
the answer is **NO-GO**. The required data is small (3–5 long streamed trials,
one latency comparison) and the test plan above is concrete enough that the next
session with the right identity can settle it in one run.