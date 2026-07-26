# Owned Channel Data Manager

Status: `LIVE_ACQUISITION_CORE_IMPLEMENTED`

The Learning-owned data manager provides two bounded owner flows:

1. Register a channel controlled by the owner.
2. Select that channel and preview a local `analytics_snapshot/1.0.0` JSON,
   one-row snapshot CSV, or bounded daily-metrics CSV.
3. Confirm creation of one immutable dataset, collection-job record, coverage
   report, and sanitized import execution record.
4. Review canonical manual/live collection-job history, resulting datasets,
   resumable state, and missing-data boundaries.
5. Select one or more owned datasets and download an Owned Channel Data Pack.
6. Configure a Google OAuth desktop client, complete owner consent in the
   system browser, discover authorized channels, and register selected
   channels without exposing tokens to the UI.
7. Estimate and run one bounded read-only collection using YouTube Data API v3
   and targeted YouTube Analytics reports. Checkpoints support a bounded
   resume after quota exhaustion or an unavailable report.

Run the Learning UI through Studio Control:

```powershell
cd "D:\Youtube\Youtube Studio\studio-control"
powershell -ExecutionPolicy Bypass -File scripts\start_learning.ps1
```

Open `http://127.0.0.1:8767`.

## Runtime

The default runtime is:

```text
D:\Youtube\_runtime\learning-system\data_manager
```

Runtime data is outside every repository. Dataset identities are deterministic
for channel, source bytes, import contract, and collection mode. An identical
retry returns the existing dataset without changing bytes or timestamps.
Archive requests are separate audit records; they do not rewrite or delete a
dataset.

The data manager validates exact copies of the Studio-owned Milestone 1 draft
contracts under `contracts/milestone1/0.1.0-draft`. The copy manifest records
the source commit and SHA-256 for each schema.

## Live Acquisition

Live access is Learning-owned and read-only. The owner supplies an OAuth client
JSON through the local UI; the client reference and refresh tokens are kept in
Windows Credential Manager and are never returned by the API or written to an
export. The flow uses loopback redirect, PKCE S256, state validation, and
revocation. Automated tests use an in-memory secret store and fake provider, so
they make no external calls and use no owner credential.

The supported live collection boundary is intentionally narrow:

- authorized channel discovery through `channels.list`;
- uploads playlist catalog through `playlistItems.list`;
- batched video metadata through `videos.list`;
- daily metrics, traffic sources, geography, devices, and subscriber-status
  reports through targeted Analytics queries;
- retention for a bounded number of videos, one video per request;
- immutable `OWNED_AUTHORIZED` datasets, coverage, checkpoint, lineage, and
  secret-free Owned Channel Data Pack export.

Reporting API bulk jobs, competitor collection, scheduler/queue execution,
captions, comments, media download, embedded analysis, Research writeback,
combined exports, and write operations remain outside this slice.

## Accepted Input

Daily-metrics CSV requires:

```text
youtube_channel_id,video_id,observed_date
```

Optional metric columns are `views`, `impressions`, `ctr`,
`watch_time_minutes`, `average_view_duration_seconds`,
`average_percentage_viewed`, `video_duration_seconds`, `subscriber_views`, and
`non_subscriber_views`. Unknown or secret-like columns, negative numbers,
channel mismatches, and conflicting duplicate video/date rows are rejected.
Numeric zero remains an observed value. Empty values remain unavailable.

The preview performs no write. Confirmation reparses the exact file and checks
its SHA-256 before atomic directory publication.

## Export Boundary

The ZIP contains:

- `manifest.json`
- `README.md`
- `AI_ANALYSIS_GUIDE.md`
- `data_dictionary.csv`
- `coverage_report.json`
- `checksums.sha256`
- `channels.csv`
- `videos.csv`
- `missing_data.csv`
- `daily_metrics.csv`

The guide requires external analysis to separate observations, hypotheses, and
recommendations. External analysis is unverified and cannot approve a win or
write automatically to Research.

Portable CSV descriptors count logical records with CSV parsing, so quoted
commas, escaped quotes, Unicode, and embedded newlines do not inflate row
counts. Header-only CSV files report zero data rows; malformed CSV prevents
export publication.

## Explicitly Not Implemented

- YouTube Reporting API bulk jobs
- queues, workers, or schedulers
- competitor data
- diagnosis, win classification, or AI analysis in the data manager
- Research writeback or combined exports
- database or cloud storage
