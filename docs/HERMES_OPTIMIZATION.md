# NPR: Context & Transport Optimization (2026-12-17)

Reference: NousResearch/hermes-agent, commit c2f4dd97f0cc6fa264f2b5ba0effd1f0e1e3f717, memory frozen-prefix pattern, deterministic pruning, SQLite FTS5. This is a local adaptation, not a new runtime or model. No canonical state migrations.

- Writer wire: stable reference first; every request reconstructs current information from source. Only identical actor/key/value duplicates are removed. Live body, corrections, relationships, knowledge, history, and player agency remain. No LLM summarization.
- CAS: one optimistic lease on the exact checkout; if a fold moves the ref without changing the exact predecessor TURN, re-admit the same accepted text against the new snapshot and attempt once. Any changed TURN remains a conflict. An ambiguous acknowledgement is checked, never treated as success without verification.
- Result publication: the existing guarded optimistic path also works in Actions. The original request bytes and lease still must match; a newer request is never overwritten.
- Optional writer FTS5: cache only normalized search terms and IDs, retain the previous lexical score and recency tie-break, invalidate changed journals/retractions by SHA-256. Full primary scene still read by existing memory layer. Scan fallback for index errors. No cold index build on the default ordinary path; opt in with repository variable NPR_WRITER_INDEX_CACHE=1 after checking the matching workflow in npr/chat. Cache restore/save costs must be benchmarked, not assumed free.
- The existing intersession keeper is still responsible for learning from accepted player corrections. Do not autonomously mutate the literary skills.

## Acceptance
Compare paired, isolated requests (same source state, prose settings, same provider, cold/warm runs) before production claims. Measure request-to-result wall time, queue/checkout, writer cache hit/miss and actual token counts, provider time, CAS mode, publication, search latency and retrieved source IDs. Verify exact source and current-state retention, conflict and lost-ack behavior, no added model calls. No live turn or history is used for testing. Workflow changes in main alone do not update a workflow triggered by npr/chat; synchronize that workflow only after regression tests pass. No guaranteed speedup stated.

Transport tests include a real local bare Git remote, a moved derived fold, concurrent TURN conflict, and no-prefetch/re-admission checks. Logs `writer_wire` and `writer_lookup_local` expose only byte counts and timings, never text or source content.
