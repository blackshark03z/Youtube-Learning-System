# YouTube Learning System

Internal file-based MVP plus bounded manual-import and live owner-data manager
flows.

```powershell
python -m youtube_learning_system status
python -m youtube_learning_system review create --identity examples/mist_of_ages/production_handoff.json --analytics examples/mist_of_ages/analytics_snapshot.json --output-dir outputs/mist_of_ages_review
```

The deterministic CLI remains AI-disabled and requires no OAuth, scheduler,
Research System write access, or YouTube Auto integration. The data manager can
use either the manual import fallback or an explicitly owner-authorized,
read-only Google OAuth connection. JSON is canonical; Markdown is for operator
review. License status is internal-only until resolved.

## Offline Owned Data Manager

The [Owned Channel Data Manager](docs/OWNED_CHANNEL_DATA_MANAGER.md) registers
owner-controlled channels, previews local JSON/CSV imports, and can also
discover and collect selected authorized channels through bounded official
YouTube Data API v3 and targeted YouTube Analytics reports. It creates
immutable datasets with coverage and exports a portable Owned Channel Data
Pack. It runs locally at `http://127.0.0.1:8767` through the Studio Control
launcher. Automated tests make no provider or network collection calls.

## Approved Future Data Roadmap

Learning 0.1.0's deterministic CLI remains an available compatibility
capability. The offline manual-import data-manager slice is additive and does
not call its diagnosis or learning-approval path.

The documentation-only
[Research and Learning Data Roadmap](../studio-control/docs/RESEARCH_LEARNING_DATA_ROADMAP.md)
assigns future owner-controlled channel connections, read-only authorization,
owned-channel analytics, datasets, coverage, freshness, revocation, deletion,
and export to Learning.

The bounded live slice does not complete the full milestone. YouTube Reporting
API bulk jobs, schedules, competitor collection, combined exports, and
automatic Research write-back remain unimplemented and require separate
authorization.
