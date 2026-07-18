# Analytics Input Contract

`analytics_snapshot` schema 1.0.0 accepts JSON and one-row CSV imports. Required identity and provenance fields are enforced. Supported windows are EARLY, T24H, T72H, T7D, FINAL, and MANUAL.

Unavailable metrics remain in `missing_fields`; approximate values are named in `approximate_fields`. Unknown source data moves to `source_extra_fields` and is never silently dropped. OAuth is not required.
