# Learning System Architecture

The MVP is a separate file-based Python repository. Its loop is analytics import -> normalization -> deterministic metrics -> sufficiency -> diagnosis proposal -> operator decision -> approved stores -> next Research Brief.

JSON is canonical. Markdown is review material. Modules own analytics,
identity, metrics, sufficiency, diagnosis, AI adapters, experiments, learnings,
briefs, schemas, atomic storage, and the bounded offline data manager. There is
no database, scheduler, OAuth collector, Research System writer, or YouTube
Auto caller.

## Current and Future Boundary

The current architecture above remains implemented and frozen at Learning
0.1.0. The deterministic CLI is an optional compatibility capability and is not
replaced by future data-manager work. Existing AI adapter code is compatibility
surface only; the future data-manager product has no embedded AI analysis.

The approved
[Research and Learning Data Roadmap](../../studio-control/docs/RESEARCH_LEARNING_DATA_ROADMAP.md)
defines the sequence for an Owned Channel Data Manager. The implemented offline
slice adds a loopback-only HTTP UI over a Learning-owned service: owned channel
registry -> local import preview -> immutable dataset -> coverage/history ->
Owned Channel Data Pack. Runtime lives outside Git. Exact portable copies of
the Studio Milestone 1 contracts are validated locally, so Learning does not
import Studio runtime code.

No OAuth flow, provider collector, automatic schedule, competitor dataset,
embedded data-manager diagnosis, combined export, or Research writeback is
implemented.
