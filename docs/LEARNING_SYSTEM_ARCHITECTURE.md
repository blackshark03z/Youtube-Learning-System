# Learning System Architecture

The MVP is a separate file-based Python repository. Its loop is analytics import -> normalization -> deterministic metrics -> sufficiency -> diagnosis proposal -> operator decision -> approved stores -> next Research Brief.

JSON is canonical. Markdown is review material. Modules own analytics, identity, metrics, sufficiency, diagnosis, AI adapters, experiments, learnings, briefs, schemas, and atomic storage. There is no web server, database, scheduler, OAuth collector, Research System writer, or YouTube Auto caller.

## Current and Future Boundary

The current architecture above remains implemented and frozen at Learning
0.1.0. The deterministic CLI is an optional compatibility capability and is not
replaced by future data-manager work. Existing AI adapter code is compatibility
surface only; the future data-manager product has no embedded AI analysis.

The documentation-only
[Research and Learning Data Roadmap](../../studio-control/docs/RESEARCH_LEARNING_DATA_ROADMAP.md)
defines the approved sequence for a future Owned Channel Data Manager. Learning
will own authorized owner-channel analytics and manual import fallback; Studio
Control will own shared identity and export orchestration; Research will own
public-market data. No collector, OAuth flow, dataset registry, export package,
schema, migration, or embedded AI is implemented by that roadmap.
