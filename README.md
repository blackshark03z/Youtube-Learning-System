# YouTube Learning System

Internal file-based MVP for importing post-publication analytics, calculating deterministic metrics, proposing evidence-backed diagnoses, approving learnings, and exporting the next Research Brief.

```powershell
python -m youtube_learning_system status
python -m youtube_learning_system review create --identity examples/mist_of_ages/production_handoff.json --analytics examples/mist_of_ages/analytics_snapshot.json --output-dir outputs/mist_of_ages_review
```

The default flow is deterministic and AI-disabled. The MVP requires no OAuth,
database, scheduler, dashboard, Research System write access, or YouTube Auto
integration. JSON is canonical; Markdown is for operator review. License status
is internal-only until resolved.

## Approved Future Data Roadmap

Learning 0.1.0 remains the current implemented and frozen file-based MVP. Its
deterministic CLI remains available as an optional compatibility capability.

The documentation-only
[Research and Learning Data Roadmap](../studio-control/docs/RESEARCH_LEARNING_DATA_ROADMAP.md)
assigns future owner-controlled channel connections, read-only authorization,
owned-channel analytics, datasets, coverage, freshness, revocation, deletion,
and export to Learning.

That roadmap does not implement OAuth, collectors, APIs, UI, datasets, schemas,
exports, migrations, or automatic Research write-back. Future milestones
require separate execution authorization.
