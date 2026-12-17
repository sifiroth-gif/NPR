# NPR Intelligence & Evaluation Engine

Inspired by AutoGPT's bounded planning, Dream provenance and retrieval/cost-latency evaluation (source snapshot e4d7dee23e84a49a16044a880ffdcbb00fbe9a22). Independent NPR implementation, no AutoGPT dependency, service, or new mandatory model call.

## Causal NPC plans

Existing plans and canonical events keep established mechanics. A new or explicitly revised intent may include "causal": {"step":"exact next text","options":[{"requires":[{"scope":"own_fact","key":"resource","equals":"available"}],"status":"fulfilled","outcome":"explicit actual consequence"}]}. The arbiter or intersession keeper authors the options, not a generic LLM per NPC. The first true option wins; a false prerequisite skips it, an unknown higher-priority premise leaves the plan open. Scope own_fact reads an actor's own current cast.facts with its since source; own_knowledge checks an exact source-attributed claim held by the actor (equals:true only, no assumption of ignorance); environment_thread checks the existing thread state and its last-turn reference as objective feasibility, not NPC knowledge. Empty requires means an explicitly unconditional branch. Outcomes are authored; no invented effects or numerical psychology. Canonical and present actors retain prior rules. A changed step invalidates its old causal branch. Explicit causal:null removes the optional policy. No retroactive migration. An explicitly causal outcome is dated at evaluation, not backdated to a deadline before its premises were confirmed. Existing successor handling and keeper planning remain in charge of the next step.

## Dream and provenance

At session close an optional derived archive/session-NNN-intelligence.GM_ONLY.json report groups exact identical readings by kind/status/text/actors/holder without merging temporal evidence or changing sources. It lists missing or changed hashes and human-approved correction pointers for author review. This is a deterministic consolidation and review, not a semantic oracle. No promotion by popularity, no deleting rare memories, no self-editing literary rules. The keeper may interpret the report during the existing intersession review. Complex recall validates primary hashes before the candidate quota and removes only identical readings with identical evidence. Ordinary play adds no additional remote calls.

## Benchmark

Labelled retrieval cases grounded in session 46/47 and a read-only Actions workflow on a fixed state commit compare scan/FTS exact returned source IDs and hashes, Hit@1/3 and cold/warm timings. A missing expected source fails the fixture; a retrieval miss is reported, not equated with factual error. This measures search, not prose. Use separate blind human comparison of paired rehearsal outputs for psychology, literary voice, player agency, combat space/reaction, NPC initiative and continuity. No literary validator or review gate on the live path.

python -m rpg_engine.benchmark retrieval STATE_DIR tests/fixtures/npr_retrieval_cases.json --output report.json
python -m rpg_engine.benchmark execution worker.log
python -m rpg_engine.dream_keeper STATE_DIR SESSION

The execution report uses one provider_call event per actual network attempt; unknown usage is not zero. Optional NPR_MAX_WRITER_CALLS and NPR_MAX_KEEPER_CALLS count every attempted request per Models instance, including repair and consultation. Unset means existing behavior. Do not cap necessary memory/prose just to hit a latency target. No monetary guarantee; keeper's existing closed zero-price route stays unchanged.

No runtime claim about ChatGPT delivery or paid model speed follows from these local tests.
