# Learning System Architecture

The MVP is a separate file-based Python repository. Its deterministic CLI loop
is analytics import -> normalization -> deterministic metrics -> sufficiency ->
diagnosis proposal -> operator decision -> approved stores -> next Research
Brief. The owned data manager adds a separate manual-import fallback and a
bounded live owner-channel acquisition path.

JSON is canonical. Markdown is review material. Modules own analytics,
identity, metrics, sufficiency, diagnosis, AI adapters, experiments, learnings,
briefs, schemas, atomic storage, and the bounded owned-channel data manager.
There is no database, scheduler, Research System writer, or YouTube Auto caller.

## Current and Future Boundary

The current architecture above remains implemented and frozen at Learning
0.1.0. The deterministic CLI is an optional compatibility capability and is not
replaced by data-manager work. Existing AI adapter code is compatibility
surface only; the data-manager product has no embedded AI analysis.

The approved
[Research and Learning Data Roadmap](../../studio-control/docs/RESEARCH_LEARNING_DATA_ROADMAP.md)
defines the sequence for an Owned Channel Data Manager. The implemented offline
slice adds a loopback-only HTTP UI over a Learning-owned service. The offline
branch is owned channel registry -> local import preview -> immutable dataset ->
coverage/history -> Owned Channel Data Pack. The live branch is protected OAuth
client/token reference -> owner consent -> authorized channel discovery ->
uploads/video catalog -> bounded targeted Analytics reports -> checkpointed
immutable owned dataset -> coverage/export. Runtime lives outside Git. Exact
portable copies of the Studio Milestone 1 contracts are validated locally, so
Learning does not import Studio runtime code.

OAuth and provider collection are implemented only for this bounded read-only
slice. YouTube Reporting API bulk jobs, automatic schedules, competitor
datasets, embedded data-manager diagnosis, combined export, and Research
writeback are not implemented.
