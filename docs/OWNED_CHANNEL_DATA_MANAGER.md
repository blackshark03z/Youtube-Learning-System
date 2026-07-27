# Owned Channel Data Manager

Status: `MILESTONE_2_COMPLETE`

The Learning-owned data manager provides three bounded owner flows:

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
8. Discover official non-monetary YouTube Reporting API report types, create
   or reuse one owner-triggered remote job, refresh availability, and download
   available reports into immutable dataset revisions.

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

Competitor collection, scheduler/queue execution, captions, comments, media
download, embedded analysis, Research writeback, combined exports, and write
operations remain outside this slice.

## Reporting API Bulk

The Reporting boundary reuses the active read-only
`yt-analytics.readonly` scope. It never requests monetary scope, service-account
access, CMS/content-owner behavior, or a broader consent flow. Report types are
discovered from the authorized account and filtered to non-monetary channel
and playlist reports; owners never enter remote type, job, or report IDs.

Remote jobs are reused by connection/channel/report type. Availability refresh
is bounded and owner-triggered, with no scheduler. A job with no report remains
`WAITING_FOR_REPORT` and creates no dataset. Downloads preserve official CSV
bytes, validate logical records plus channel/date identity, checkpoint partial
work, retain the newest backfill for one reporting period, and create immutable
parent-linked revisions. Rejected CSV is preserved in a sanitized local
rejection record and never published as a dataset.

When transport decoding, format validation, strict CSV parsing, or identity/date
validation rejects a completed download, the manager writes a bounded
quarantine record under the configured Learning runtime. It records the exact
response hash and size, safe transport metadata, failure code, retry state, and
up to the configured diagnostic byte limit. No dataset or successful source
descriptor is created. A new download requires an explicit owner-triggered
retry; quarantine files are never included in normal data-pack exports.

Reporting download authorization is counted separately from report selection.
One logical report operation may issue one protected request and, after one
HTTP 401, one token refresh plus one replay of that same report request. A
second 401 stops as resumable without another refresh or replay. Checkpoints
expose logical downloads, protected attempts, token refreshes, auth replays,
provider retries, and validation rejections without storing credentials or
authorization headers. Historical jobs keep their original aggregate counters
and mark the newer split-counter history as incomplete.

Reporting CSV calendar dates accept only the official compact `YYYYMMDD` form
or the existing ISO `YYYY-MM-DD` form, normalize to ISO for metadata, and keep
the official raw bytes unchanged. Calendar dates are validated against
`startTime` inclusively and `endTime` exclusively; timestamp parsing remains a
separate strict boundary. A complete, checksum-verified quarantine response can
be replayed through the same publication pipeline without OAuth, provider, or
network access while retaining its original rejection record.

Milestone 2 acceptance covers manual import, targeted live acquisition,
retention availability semantics, owner-triggered Reporting job/download flow,
offline replay of a preserved response, immutable dataset publication,
collection history, coverage, and selected-dataset export. The accepted live
Reporting dataset is `reporting_dataset:5c753148072a884c3d9b`; its preserved
source response SHA-256 is
`93677f5d8b4d2f7f3b2c2127635f4de22fcb8d5cc5ed01a25f02c97bc836c207`.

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
- `source_api_index.json`
- `bulk_reports/REPORT_TYPE/REPORT_ID.csv` when Reporting datasets are selected

The guide limits use to factual observed evidence and explicit data boundaries.
It forbids diagnosis, win classification, recommendations, and automatic
Research writeback.

Portable CSV descriptors count logical records with CSV parsing, so quoted
commas, escaped quotes, Unicode, and embedded newlines do not inflate row
counts. Header-only CSV files report zero data rows; malformed CSV prevents
export publication.

## Explicitly Not Implemented

- queues, workers, or schedulers
- competitor data
- diagnosis, win classification, or AI analysis in the data manager
- Research writeback or combined exports
- database or cloud storage
