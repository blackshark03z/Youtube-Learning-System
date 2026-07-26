# Owned Channel Data Manager

Status: `OFFLINE_MANUAL_IMPORT_SLICE_IMPLEMENTED`

The Learning-owned data manager provides one bounded owner flow:

1. Register a channel controlled by the owner.
2. Select that channel and preview a local `analytics_snapshot/1.0.0` JSON,
   one-row snapshot CSV, or bounded daily-metrics CSV.
3. Confirm creation of one immutable dataset, collection-job record, coverage
   report, and sanitized import execution record.
4. Review dataset history and missing-data boundaries.
5. Select one or more owned datasets and download an Owned Channel Data Pack.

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

## Explicitly Not Implemented

- OAuth or YouTube APIs
- credentials or secret storage
- provider/network collection
- retries, queues, workers, or schedulers
- competitor data
- diagnosis, win classification, or AI analysis in the data manager
- Research writeback or combined exports
- database or cloud storage
