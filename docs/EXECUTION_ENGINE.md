# NPR execution engine — 2026-12-17

Adapted principles from n8n's execution-result wait and recovery, not n8n code/runtime. GitHub remains the execution authority; the literary agent, arbiter, memory, state rules and CAS are unchanged.

- The fast path publishes one admitted TURN and one result as before: no extra network checkpoint on every successful scene. Per-command log metrics include nonce, operation, total worker time and publication time (not prompt or scene text). GitHub Actions itself reports queue/checkout duration.
- On publication failure after admission, a digest-only draft response and a sealed recovery record are committed together to the transport branch. The record contains the exact accepted delta and its source capsule under the existing server secret. Resume is a new transport command referring to the prior result; the accepted scene is never rewritten. The branch lease and predecessor still rule. If a changed predecessor or source fingerprint prevents admission, the scene stays a draft. Explicit discard does not undo a confirmed scene.
- Normal crash/lost-result recovery after CAS still uses the existing submission digest; the synchronous client refuses to overwrite a pending command and can reconnect by nonce. A hard crash before the recovery result is durable can still lose the uncommitted scene. Avoiding that would require a durable pre-CAS checkpoint write on every turn, which is deliberately not introduced into the latency-critical path.
- The programmatic client uses one pinned Git tree and concurrent independent reads of request/result, optimistic contents SHA on submit, ETag and bounded polling on result. The application receives only the terminal result. API rate limits, job timeout, client timeout and lost acknowledgements are not treated as consent to regenerate.
- Core context assembly has dependencies on a coherent state and overlay. No thread pool for tiny local context construction without timing evidence. Existing fold and index jobs remain outside the critical path. No new model calls.
- Authentication: use NPR_GITHUB_TOKEN via environment on a trusted host, not in the repository or chat. PAT or suitably configured GitHub App credentials must permit the request write and actually trigger Actions; the default workflow GITHUB_TOKEN will not trigger another workflow on push. This module is not a hosted endpoint, not a ChatGPT connector. A future host/MCP adapter can call Client.execute directly.

## Commands
```sh
python -m rpg_engine.execution_client --timeout 180 execute < request.json
python -m rpg_engine.execution_client --timeout 180 wait UNIQUE_NONCE
```

For recovery use the usual npr-chat/2 envelope, op=resume, new nonce, payload={"reply_to":"previous draft response nonce"}. To explicitly decline that uncommitted draft use discard_draft with the same payload. Never discard an already confirmed scene through transport.

## Acceptance
Regression-test exact prose, unchanged basis and changed-basis rejection, lost acknowledgements, sealed checkpoint and resume, blocking conflicting requests, matching result nonce and timeout. Real end-to-end speed and integration with ChatGPT need separate authenticated testing; no promise of synchronous ChatGPT until a compatible hosted tool is connected.
