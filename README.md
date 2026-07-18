# YouTube Learning System

Internal file-based MVP for importing post-publication analytics, calculating deterministic metrics, proposing evidence-backed diagnoses, approving learnings, and exporting the next Research Brief.

```powershell
python -m youtube_learning_system status
python -m youtube_learning_system review create --identity examples/mist_of_ages/production_handoff.json --analytics examples/mist_of_ages/analytics_snapshot.json --mock-ai examples/mist_of_ages/mock_ai_response.json --output-dir outputs/mist_of_ages_review
```

The MVP requires no OAuth, database, scheduler, dashboard, Research System write access, or YouTube Auto integration. JSON is canonical; Markdown is for operator review. License status is internal-only until resolved.
