"use strict";

const state = {
  channels: [],
  datasets: [],
  jobs: [],
  connections: [],
  reportingTypes: [],
  reportingJobs: [],
  oauthStatus: { configured: false },
  discovered: [],
  liveJobContext: null,
  pendingImport: null,
};
const byId = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json") ? await response.json() : null;
  if (!response.ok) throw new Error(body?.error || `Request failed (${response.status})`);
  return body;
}

function notice(message, error = false) {
  const element = byId("notice");
  element.textContent = message;
  element.classList.toggle("error", error);
  element.hidden = false;
  window.setTimeout(() => { element.hidden = true; }, 6000);
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

function showView(name) {
  document.querySelectorAll(".view").forEach((item) => item.classList.toggle("active", item.id === `view-${name}`));
  document.querySelectorAll(".nav-button").forEach((item) => item.classList.toggle("active", item.dataset.view === name));
  byId("main-content").focus({ preventScroll: true });
}

function channelName(id) {
  const record = state.channels.find((item) => item.channel.studio_channel_id === id);
  return record?.channel.display_name || "Unknown channel";
}

function humanizeEnum(value) {
  return String(value || "Unknown")
    .toLowerCase()
    .split("_")
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

function formatTimestamp(value) {
  return value ? String(value).replace("T", " ").replace("Z", " UTC") : "Not completed";
}

function render() {
  const channelOptions = [
    '<option value="">Select a channel</option>',
    ...state.channels.map((item) => `<option value="${escapeHtml(item.channel.studio_channel_id)}">${escapeHtml(item.channel.display_name)}</option>`),
  ].join("");
  byId("import-channel").innerHTML = channelOptions;
  byId("dataset-filter").innerHTML = `<option value="">All channels</option>${channelOptions.replace('<option value="">Select a channel</option>', "")}`;

  byId("summary-grid").innerHTML = `
    <div class="summary"><strong>${state.channels.length}</strong><span>owned channels</span></div>
    <div class="summary"><strong>${state.datasets.length}</strong><span>immutable datasets</span></div>
    <div class="summary"><strong>0</strong><span>network collection calls</span></div>`;

  byId("channel-list").innerHTML = state.channels.length ? state.channels.map((item) => {
    const channel = item.channel;
    return `<article class="card"><h3>${escapeHtml(channel.display_name)}</h3>
      <p>${escapeHtml(channel.market || "Market not set")} / ${escapeHtml(channel.language || "Language not set")}</p>
      <span class="badge">${escapeHtml(channel.lifecycle_status)}</span>
      <span class="machine-value" title="${escapeHtml(channel.external_youtube_channel_id || "No external ID")}">${escapeHtml(channel.external_youtube_channel_id || "No external YouTube ID")}</span>
      <div class="card-actions"><button data-import-channel="${escapeHtml(channel.studio_channel_id)}">Import data</button>
      <button data-edit-channel="${escapeHtml(channel.studio_channel_id)}">Edit metadata</button></div></article>`;
  }).join("") : '<p>No owned channels are registered yet.</p>';

  const cards = state.datasets.map(datasetCard).join("") || "<p>No datasets have been imported yet.</p>";
  byId("dataset-list").innerHTML = cards;
  byId("recent-datasets").innerHTML = state.datasets.slice(0, 4).map(datasetCard).join("") || "<p>No recent datasets.</p>";
  byId("job-list").innerHTML = state.jobs.length
    ? state.jobs.map(jobCard).join("")
    : "<p>No collection jobs are available yet.</p>";
  byId("export-datasets").innerHTML = state.datasets.length ? state.datasets.map((item) => `
    <label class="selection-row"><input type="checkbox" name="dataset_id" value="${escapeHtml(item.dataset_id)}">
      <span><strong>${escapeHtml(channelName(item.included_channels[0].studio_channel_id))}</strong><br>
      ${escapeHtml(item.data_date_range.start_date)} to ${escapeHtml(item.data_date_range.end_date)}
      <span class="machine-value">${escapeHtml(item.dataset_id)}</span></span></label>`).join("") : "<p>Import at least one dataset before exporting.</p>";

  byId("oauth-config-status").textContent = state.oauthStatus.configured
    ? "OAuth client configuration is ready. Read-only scopes are fixed."
    : "OAuth client configuration required";
  byId("connect-google").disabled = !state.oauthStatus.configured;
  byId("connection-list").innerHTML = state.connections.length ? state.connections.map((item) => `
    <article class="card"><h3>Connected Google account</h3>
      <span class="badge">${escapeHtml(item.status)}</span>
      <p>${escapeHtml((item.granted_scopes || []).join(", "))}</p>
      <p>${item.discovered_channels?.length || 0} discovered channel(s)</p>
      <div class="card-actions"><button data-discover-connection="${escapeHtml(item.connection_id)}">Discover channels</button>
      <button data-disconnect-connection="${escapeHtml(item.connection_id)}">Disconnect locally</button>
      <button data-revoke-connection="${escapeHtml(item.connection_id)}">Revoke Google access</button></div>
    </article>`).join("") : "<p>No Google connections are stored.</p>";
  const activeConnections = state.connections.filter((item) => item.status === "ACTIVE");
  const connectionOptions = activeConnections.length
    ? activeConnections.map((item) => `<option value="${escapeHtml(item.connection_id)}">Connected account (${escapeHtml(item.status)})</option>`).join("")
    : '<option value="">Connect an account first</option>';
  byId("live-connection").innerHTML = connectionOptions;
  byId("reporting-connection").innerHTML = connectionOptions;
  const liveChannels = state.channels.filter((item) => item.live_connection_id);
  const liveChannelOptions = liveChannels.length
    ? liveChannels.map((item) => `<option value="${escapeHtml(item.channel.studio_channel_id)}">${escapeHtml(item.channel.display_name)}</option>`).join("")
    : '<option value="">Register an authorized channel first</option>';
  byId("live-channel").innerHTML = liveChannelOptions;
  byId("reporting-channel").innerHTML = liveChannelOptions;
  byId("reporting-type").innerHTML = state.reportingTypes.length
    ? state.reportingTypes.map((item) => `<option value="${escapeHtml(item.report_type_id)}">${escapeHtml(item.name)}</option>`).join("")
    : '<option value="">Discover supported reports first</option>';
  byId("reporting-job-list").innerHTML = state.reportingJobs.length
    ? state.reportingJobs.map(reportingJobCard).join("")
    : "<p>No Reporting API jobs are registered yet.</p>";
  byId("discovered-channel-list").innerHTML = state.discovered.length ? state.discovered.map((item) => `
    <label class="selection-row"><input type="checkbox" name="discovered_channel_id" value="${escapeHtml(item.channel_id)}">
      <span><strong>${escapeHtml(item.display_name)}</strong><br>
      <span class="machine-value">${escapeHtml(item.channel_id)}</span>
      <span class="meta">${escapeHtml(item.statistics?.videoCount || 0)} public videos reported</span></span></label>`).join("")
    : "<p>Connect and discover channels first.</p>";
}

function datasetCard(item) {
  return `<article class="card" data-dataset-card>
    <h3>${escapeHtml(channelName(item.included_channels[0].studio_channel_id))}</h3>
    <p>${escapeHtml(item.data_date_range.start_date)} to ${escapeHtml(item.data_date_range.end_date)}</p>
    <p>${item.row_count} rows / ${escapeHtml(item.data_categories.join(", "))}</p>
    <span class="badge">${escapeHtml(item.completeness_status)}</span>
    <span class="badge">${escapeHtml(item.freshness_status)}</span>
    <span class="badge">${escapeHtml(item.management_status || item.data_status)}</span>
    <span class="machine-value" title="${escapeHtml(item.dataset_id)}">${escapeHtml(item.dataset_id)}</span>
    <div class="card-actions"><button data-view-dataset="${escapeHtml(item.dataset_id)}">View details</button></div>
  </article>`;
}

function jobCard(job) {
  const result = job.result_dataset || {};
  const historyRejection = job.reporting_summary?.latest_rejection;
  const resultAction = result.dataset_id && result.exists
    ? `<button data-view-dataset="${escapeHtml(result.dataset_id)}">View dataset</button>`
    : '<span class="meta">Result dataset unavailable</span>';
  const resumable = job.partial_resumable_state === "RESUMABLE"
    ? '<span class="badge">Resumable</span>'
    : job.partial_resumable_state === "PARTIAL_FINALIZED"
      ? '<span class="badge">Partial result finalized</span>'
      : "";
  const failure = job.failure_summary
    ? `<p><strong>Collection note:</strong> ${escapeHtml(job.failure_summary)}</p>`
    : "";
  const reportingCounters = job.collection_type === "REPORTING_API"
    ? `<div><dt>Logical downloads</dt><dd>${Number(job.logical_download_operations || 0)}</dd></div>
      <div><dt>Protected attempts</dt><dd>${Number(job.protected_http_attempts || 0)}</dd></div>
      <div><dt>Token refreshes</dt><dd>${Number(job.token_refresh_requests || 0)}</dd></div>
      <div><dt>Auth replays</dt><dd>${Number(job.auth_refresh_replays || 0)}</dd></div>
      <div><dt>Provider retries</dt><dd>${Number(job.provider_retries || 0)}</dd></div>
      <div><dt>Validation rejections</dt><dd>${Number(job.validation_rejections || 0)}</dd></div>`
    : `<div><dt>Requests</dt><dd>${Number(job.request_count || 0)}</dd></div>
      <div><dt>Retries</dt><dd>${Number(job.retry_count || 0)}</dd></div>`;
  const rejection = historyRejection
    ? `<dl class="job-facts rejection-facts">
        <div><dt>Download status</dt><dd>Download rejected during validation</dd></div>
        <div><dt>Failure code</dt><dd>${escapeHtml(historyRejection.failure_code)}</dd></div>
        <div><dt>Diagnostic bytes</dt><dd>${Number(historyRejection.response_byte_size)}</dd></div>
        <div><dt>Retry available</dt><dd>${historyRejection.retryable ? "Yes" : "No"}</dd></div>
      </dl>`
    : "";
  return `<article class="card job-card" data-job-card>
    <h3>${escapeHtml(job.channel.display_name)}</h3>
    <span class="badge">${escapeHtml(
      job.collection_type === "LIVE" ? "Live"
        : job.collection_type === "REPORTING_API" ? "Bulk reporting"
          : "Manual import"
    )}</span>
    <span class="badge">${escapeHtml(humanizeEnum(job.status))}</span>
    ${resumable}
    <dl class="job-facts">
      <div><dt>Date range</dt><dd>${escapeHtml(job.date_range.start_date || "Not set")} to ${escapeHtml(job.date_range.end_date || "Not set")}</dd></div>
      <div><dt>Categories</dt><dd>${escapeHtml((job.requested_categories || []).join(", ") || "Identity only")}</dd></div>
      <div><dt>Started</dt><dd>${escapeHtml(formatTimestamp(job.started_at))}</dd></div>
      <div><dt>Completed</dt><dd>${escapeHtml(formatTimestamp(job.completed_at))}</dd></div>
      ${reportingCounters}
    </dl>
    ${failure}
    ${rejection}
    <div class="card-actions">${resultAction}</div>
    <details class="audit-details"><summary>Audit details</summary>
      <span class="machine-value" title="${escapeHtml(job.technical_job_id)}">${escapeHtml(job.technical_job_id)}</span>
      ${result.dataset_id ? `<span class="machine-value" title="${escapeHtml(result.dataset_id)}">${escapeHtml(result.dataset_id)}</span>` : ""}
    </details>
  </article>`;
}

function reportingJobCard(job) {
  const rejectedReports = (job.reports || []).filter((item) => item.latest_rejection);
  const rejectedReport = rejectedReports.sort(
    (a, b) => String(b.latest_rejection.attempted_at).localeCompare(String(a.latest_rejection.attempted_at))
  )[0];
  const rejection = rejectedReport?.latest_rejection;
  const rejectionPanel = rejection
    ? `<div class="detail-panel rejection-panel" data-reporting-rejection>
        <h4>Download rejected during validation</h4>
        <p>${escapeHtml(rejection.failure_summary)}</p>
        <dl class="job-facts">
          <div><dt>Report period</dt><dd>${escapeHtml(String(rejectedReport.start_time || "").slice(0, 10) || "Not provided")} to ${escapeHtml(String(rejectedReport.end_time || "").slice(0, 10) || "Not provided")}</dd></div>
          <div><dt>Failure code</dt><dd>${escapeHtml(rejection.failure_code)}</dd></div>
          <div><dt>Diagnostic bytes</dt><dd>${Number(rejection.response_byte_size)}</dd></div>
          <div><dt>Checksum</dt><dd class="machine-value" title="${escapeHtml(rejection.response_sha256)}">${escapeHtml(rejection.response_sha256)}</dd></div>
          <div><dt>Retry available</dt><dd>${rejection.retryable ? "Yes" : "No"}</dd></div>
          <div><dt>Validated at</dt><dd>${escapeHtml(formatTimestamp(rejection.attempted_at))}</dd></div>
        </dl>
      </div>`
    : "";
  const action = job.next_action === "REFRESH_AVAILABILITY"
    ? `<button data-reporting-refresh="${escapeHtml(job.reporting_job_id)}">Refresh availability</button>`
    : job.next_action === "DOWNLOAD_REPORTS" || job.next_action === "RESUME_DOWNLOAD"
      ? `<button data-reporting-download="${escapeHtml(job.reporting_job_id)}">${job.next_action === "RESUME_DOWNLOAD" ? "Resume download" : "Download available report"}</button>`
      : job.dataset_ids.length
        ? `<button data-view-dataset="${escapeHtml(job.dataset_ids[job.dataset_ids.length - 1])}">View coverage</button>`
        : "";
  return `<article class="card job-card" data-reporting-job-card>
    <h3>${escapeHtml(job.channel.display_name)}</h3>
    <span class="badge">YouTube Reporting API</span>
    <span class="badge">${escapeHtml(humanizeEnum(job.status))}</span>
    ${job.resumable ? '<span class="badge">Resumable</span>' : ""}
    <p><strong>${escapeHtml(job.report_type.name)}</strong></p>
    <dl class="job-facts">
      <div><dt>Date range</dt><dd>${escapeHtml(job.requested_date_range.start_date)} to ${escapeHtml(job.requested_date_range.end_date)}</dd></div>
      <div><dt>Reports</dt><dd>${Number(job.reports_downloaded)} downloaded / ${Number(job.reports_available)} available</dd></div>
      <div><dt>Status</dt><dd>${escapeHtml(humanizeEnum(job.status))}</dd></div>
      <div><dt>Next action</dt><dd>${escapeHtml(humanizeEnum(job.next_action))}</dd></div>
      <div><dt>Logical downloads</dt><dd>${Number(job.logical_download_operations || 0)}</dd></div>
      <div><dt>Protected attempts</dt><dd>${Number(job.protected_http_attempts || 0)}</dd></div>
      <div><dt>Token refreshes</dt><dd>${Number(job.token_refresh_requests || 0)}</dd></div>
      <div><dt>Auth replays</dt><dd>${Number(job.auth_refresh_replays || 0)}</dd></div>
      <div><dt>Provider retries</dt><dd>${Number(job.provider_retries || 0)}</dd></div>
      <div><dt>Validation rejections</dt><dd>${Number(job.validation_rejections || 0)}</dd></div>
    </dl>
    ${rejectionPanel}
    <div class="card-actions">${action}
      <button data-reporting-stop="${escapeHtml(job.reporting_job_id)}">Stop local polling</button>
    </div>
    <details class="audit-details"><summary>Audit details</summary>
      <span class="machine-value" title="${escapeHtml(job.reporting_job_id)}">${escapeHtml(job.reporting_job_id)}</span>
      <span class="machine-value" title="${escapeHtml(job.remote_job_id)}">${escapeHtml(job.remote_job_id)}</span>
      ${rejectedReport ? `<span class="machine-value" title="${escapeHtml(rejectedReport.remote_report_id)}">${escapeHtml(rejectedReport.remote_report_id)}</span>` : ""}
      ${rejection ? `<span class="machine-value" title="${escapeHtml(rejection.rejection_id)}">${escapeHtml(rejection.rejection_id)}</span>` : ""}
    </details>
  </article>`;
}

async function refresh() {
  const [channels, datasets, jobs, oauthStatus, connections, reportingJobs] = await Promise.all([
    api("/api/channels"),
    api("/api/datasets"),
    api("/api/jobs"),
    api("/api/oauth/status"),
    api("/api/oauth/connections"),
    api("/api/reporting/jobs"),
  ]);
  state.channels = channels.channels;
  state.datasets = datasets.datasets;
  state.jobs = jobs.jobs;
  state.oauthStatus = oauthStatus;
  state.connections = connections.connections;
  state.reportingJobs = reportingJobs.jobs;
  render();
}

document.addEventListener("click", async (event) => {
  const nav = event.target.closest("[data-view]");
  if (nav) showView(nav.dataset.view);
  const go = event.target.closest("[data-go]");
  if (go) showView(go.dataset.go);
  const importButton = event.target.closest("[data-import-channel]");
  if (importButton) {
    showView("import");
    byId("import-channel").value = importButton.dataset.importChannel;
  }
  const editButton = event.target.closest("[data-edit-channel]");
  if (editButton) {
    const record = state.channels.find((item) => item.channel.studio_channel_id === editButton.dataset.editChannel);
    if (!record) return;
    const displayName = window.prompt("Owner-readable channel name", record.channel.display_name);
    if (!displayName) return;
    const market = window.prompt("Market (optional)", record.channel.market || "");
    if (market === null) return;
    const language = window.prompt("Language (optional)", record.channel.language || "");
    if (language === null) return;
    try {
      await api(`/api/channels/${encodeURIComponent(record.channel.studio_channel_id)}/metadata`, {
        method: "POST",
        body: JSON.stringify({ display_name: displayName, market, language }),
      });
      await refresh();
      notice("Channel metadata updated.");
    } catch (error) { notice(error.message, true); }
  }
  const detailButton = event.target.closest("[data-view-dataset]");
  if (detailButton) {
    try {
      const detail = await api(`/api/datasets/${encodeURIComponent(detailButton.dataset.viewDataset)}`);
      const manifest = detail.manifest;
      const coverage = detail.coverage;
      const partialNotes = coverage.partial_collections || [];
      const retentionSummaryIncluded = partialNotes.some((item) => item.category === "retention");
      const collectionNotes = [
        ...partialNotes.map((item) => `${item.category}: ${item.reason}`),
        ...(coverage.warnings || []).filter(
          (item) => item.startsWith("retention attempts:") && !retentionSummaryIncluded,
        ),
      ];
      byId("dataset-detail").innerHTML = `<h2>Dataset detail</h2><dl class="detail-grid">
        <div><dt>Channel</dt><dd>${escapeHtml(channelName(manifest.included_channels[0].studio_channel_id))}</dd></div>
        <div><dt>Rows</dt><dd>${manifest.row_count}</dd></div>
        <div><dt>Date range</dt><dd>${escapeHtml(manifest.data_date_range.start_date)} to ${escapeHtml(manifest.data_date_range.end_date)}</dd></div>
        <div><dt>Coverage</dt><dd>${escapeHtml(coverage.collected_data_categories.join(", ") || "Identity only")}</dd></div>
        <div><dt>Unavailable</dt><dd>${escapeHtml(coverage.unavailable_data_categories.join(", ") || "None")}</dd></div>
        <div><dt>Unsupported</dt><dd>${escapeHtml(coverage.unsupported_data_categories.join(", ") || "None")}</dd></div>
        <div><dt>Collection notes</dt><dd>${escapeHtml(collectionNotes.join(" | ") || "None")}</dd></div>
        <div><dt>Videos</dt><dd>${coverage.channel_coverage[0]?.video_count ?? 0}</dd></div>
        <div><dt>Freshness</dt><dd>${escapeHtml(coverage.freshness_status)}</dd></div>
        <div><dt>Integrity</dt><dd>${escapeHtml(manifest.integrity_status)}</dd></div>
        <div><dt>Collection status</dt><dd>${escapeHtml(detail.job.lifecycle_status)}</dd></div>
        <div><dt>Source</dt><dd>${escapeHtml(detail.execution.source_api || detail.execution.source_name || detail.execution.provider || detail.execution.source_classification || "Unknown")}</dd></div>
        <div><dt>Source checksum</dt><dd class="machine-value" title="${escapeHtml(detail.execution.source_sha256 || "")}">${escapeHtml(detail.execution.source_sha256 || "Not applicable")}</dd></div>
      </dl><span class="machine-value" title="${escapeHtml(manifest.dataset_id)}">${escapeHtml(manifest.dataset_id)}</span>
      <div class="card-actions"><button data-archive="${escapeHtml(manifest.dataset_id)}">Request archive</button></div>`;
      byId("dataset-detail").hidden = false;
      showView("datasets");
    } catch (error) { notice(error.message, true); }
  }
  const archiveButton = event.target.closest("[data-archive]");
  if (archiveButton) {
    const reason = window.prompt("Reason for archive request");
    if (!reason) return;
    try {
      await api(`/api/datasets/${encodeURIComponent(archiveButton.dataset.archive)}/archive-request`, {
        method: "POST", body: JSON.stringify({ reason }),
      });
      notice("Archive request recorded. The immutable dataset was not deleted.");
    } catch (error) { notice(error.message, true); }
  }
  const discoverButton = event.target.closest("[data-discover-connection]");
  if (discoverButton) {
    try {
      const result = await api("/api/oauth/discover", {
        method: "POST",
        body: JSON.stringify({ connection_id: discoverButton.dataset.discoverConnection, request_budget: 20 }),
      });
      state.discovered = result.channels;
      render();
      showView("live");
      notice(`${result.channels.length} authorized channel(s) discovered.`);
    } catch (error) { notice(error.message, true); }
  }
  const disconnectButton = event.target.closest("[data-disconnect-connection]");
  const revokeButton = event.target.closest("[data-revoke-connection]");
  if (disconnectButton || revokeButton) {
    const target = disconnectButton || revokeButton;
    try {
      await api("/api/oauth/disconnect", {
        method: "POST",
        body: JSON.stringify({
          connection_id: target.dataset[disconnectButton ? "disconnectConnection" : "revokeConnection"],
          revoke_google: Boolean(revokeButton),
        }),
      });
      await refresh();
      notice(revokeButton ? "Google access revoked and local reference removed." : "Local connection disconnected.");
    } catch (error) { notice(error.message, true); }
  }
});

byId("channel-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const body = Object.fromEntries(new FormData(form));
  try {
    await api("/api/channels", { method: "POST", body: JSON.stringify(body) });
    form.reset();
    await refresh();
    notice("Owned channel registered.");
  } catch (error) { notice(error.message, true); }
});

byId("import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const file = byId("import-file").files[0];
  if (!file) return;
  try {
    const content = await file.text();
    const payload = {
      studio_channel_id: byId("import-channel").value,
      filename: file.name,
      content,
    };
    const preview = await api("/api/import/preview", { method: "POST", body: JSON.stringify(payload) });
    state.pendingImport = { ...payload, expected_source_sha256: preview.source_sha256, collection_mode: byId("collection-mode").value };
    const panel = byId("import-preview");
    panel.innerHTML = `<h2>Import preview</h2><dl class="detail-grid">
      <div><dt>Channel</dt><dd>${escapeHtml(preview.channel_display_name)}</dd></div>
      <div><dt>Rows</dt><dd>${preview.row_count}</dd></div>
      <div><dt>Videos</dt><dd>${preview.video_count}</dd></div>
      <div><dt>Date range</dt><dd>${escapeHtml(preview.date_range.start_date)} to ${escapeHtml(preview.date_range.end_date)}</dd></div>
      <div><dt>Available metrics</dt><dd>${escapeHtml(preview.collected_categories.join(", ") || "Identity only")}</dd></div>
      <div><dt>Unavailable metrics</dt><dd>${escapeHtml(preview.unavailable_categories.join(", ") || "None")}</dd></div>
      <div><dt>Missing cells</dt><dd>${preview.missing_cell_count}</dd></div>
      <div><dt>Duplicate rows removed</dt><dd>${preview.duplicate_rows_removed}</dd></div>
    </dl><div class="form-actions"><button class="primary" id="confirm-import">Create immutable dataset</button></div>`;
    panel.hidden = false;
  } catch (error) { notice(error.message, true); }
});

document.addEventListener("click", async (event) => {
  if (event.target.id !== "confirm-import" || !state.pendingImport) return;
  event.target.disabled = true;
  try {
    const result = await api("/api/import/confirm", {
      method: "POST", body: JSON.stringify(state.pendingImport),
    });
    state.pendingImport = null;
    byId("import-form").reset();
    byId("import-preview").hidden = true;
    await refresh();
    showView("datasets");
    notice(result.deduplicated ? "This exact import already exists." : "Immutable dataset created.");
  } catch (error) {
    event.target.disabled = false;
    notice(error.message, true);
  }
});

async function applyDatasetFilters() {
  try {
    const parameters = new URLSearchParams();
    if (byId("dataset-filter").value) parameters.set("studio_channel_id", byId("dataset-filter").value);
    if (byId("status-filter").value) parameters.set("management_status", byId("status-filter").value);
    const suffix = parameters.size ? `?${parameters}` : "";
    const result = await api(`/api/datasets${suffix}`);
    byId("dataset-list").innerHTML = result.datasets.map(datasetCard).join("") || "<p>No datasets match this channel.</p>";
  } catch (error) { notice(error.message, true); }
}
byId("dataset-filter").addEventListener("change", applyDatasetFilters);
byId("status-filter").addEventListener("change", applyDatasetFilters);

byId("export-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const datasetIds = [...event.currentTarget.querySelectorAll("input[name=dataset_id]:checked")].map((item) => item.value);
  try {
    const result = await api("/api/exports", { method: "POST", body: JSON.stringify({ dataset_ids: datasetIds }) });
    const panel = byId("export-result");
    panel.innerHTML = `<h2>Owned Channel Data Pack ready</h2>
      <p>${result.manifest.source_datasets.length} source dataset(s), ${result.manifest.files.length} described files.</p>
      <a class="download" href="${escapeHtml(result.download_url)}">Download ZIP</a>`;
    panel.hidden = false;
  } catch (error) { notice(error.message, true); }
});

byId("configure-oauth").addEventListener("click", async () => {
  const file = byId("oauth-client-file").files[0];
  if (!file) { notice("Select the downloaded OAuth client JSON first.", true); return; }
  try {
    let clientConfig;
    try {
      clientConfig = JSON.parse(await file.text());
    } catch {
      notice("The selected OAuth client JSON is malformed.", true);
      return;
    }
    await api("/api/oauth/configure", { method: "POST", body: JSON.stringify({ client_config: clientConfig }) });
    await refresh();
    notice("OAuth client configuration stored securely and ready to connect.");
  } catch (error) { notice(error.message, true); }
});

byId("connect-google").addEventListener("click", async () => {
  try {
    await api("/api/oauth/connect", { method: "POST", body: "{}" });
    notice("Browser consent opened. Approve read-only Google access personally, then return here.");
  } catch (error) { notice(error.message, true); }
});

byId("discover-channels").addEventListener("click", async () => {
  const connectionId = byId("live-connection").value;
  if (!connectionId) { notice("Connect a Google account first.", true); return; }
  try {
    const result = await api("/api/oauth/discover", {
      method: "POST",
      body: JSON.stringify({ connection_id: connectionId, request_budget: Number(byId("discovery-budget").value) }),
    });
    state.discovered = result.channels;
    render();
    notice(`${result.channels.length} authorized channel(s) discovered.`);
  } catch (error) { notice(error.message, true); }
});

byId("register-discovered").addEventListener("click", async () => {
  const connectionId = byId("live-connection").value;
  const channelIds = [...document.querySelectorAll("input[name=discovered_channel_id]:checked")].map((item) => item.value);
  try {
    await api("/api/live/register", {
      method: "POST",
      body: JSON.stringify({ connection_id: connectionId, channel_ids: channelIds }),
    });
    await refresh();
    notice("Authorized channels registered for live collection.");
  } catch (error) { notice(error.message, true); }
});

function liveScope() {
  return {
    connection_id: byId("live-connection").value,
    channel_ids: [...document.querySelectorAll("#discovered-channel-list input:checked")].map((item) => item.value),
    categories: [...document.querySelectorAll("input[name=live-category]:checked")].map((item) => item.value),
    retention_video_limit: Number(byId("retention-limit").value),
  };
}

byId("estimate-live").addEventListener("click", async () => {
  try {
    const scope = liveScope();
    const result = await api("/api/live/estimate", { method: "POST", body: JSON.stringify(scope) });
    byId("live-result").textContent = `Estimated lower-bound requests: ${result.estimated_requests_lower_bound}; videos: ${result.estimated_video_count}.`;
    byId("live-result").hidden = false;
  } catch (error) { notice(error.message, true); }
});

byId("start-live").addEventListener("click", async () => {
  const channelId = byId("live-channel").value;
  if (!channelId) { notice("Register an authorized channel first.", true); return; }
  const categories = [...document.querySelectorAll("input[name=live-category]:checked")].map((item) => item.value);
  try {
    const result = await api("/api/live/collect", {
      method: "POST",
      body: JSON.stringify({
        connection_id: byId("live-connection").value,
        studio_channel_id: channelId,
        start_date: byId("live-start-date").value,
        end_date: byId("live-end-date").value,
        categories,
        request_budget: Number(byId("live-budget").value),
        mode: byId("live-mode").value,
        retention_video_limit: Number(byId("retention-limit").value),
      }),
    });
    state.liveJobContext = {
      connection_id: byId("live-connection").value,
      studio_channel_id: channelId,
      start_date: byId("live-start-date").value,
      end_date: byId("live-end-date").value,
      categories,
      request_budget: Number(byId("live-budget").value),
      mode: byId("live-mode").value,
      retention_video_limit: Number(byId("retention-limit").value),
    };
    byId("live-result").innerHTML = `<p>Job ${escapeHtml(result.job_id)}: <strong>${escapeHtml(result.status)}</strong></p>
      <p>Requests ${result.request_count}/${result.request_budget}; retries ${result.retry_count}; failures ${escapeHtml((result.failures || []).join(", ") || "none")}.</p>
      ${result.dataset ? "" : `<button data-resume-job="${escapeHtml(result.job_id)}">Resume this job</button>`}`;
    byId("live-result").hidden = false;
    await refresh();
    notice(result.dataset ? "Live dataset created." : "Collection stopped with a resumable checkpoint.");
  } catch (error) { notice(error.message, true); }
});

document.addEventListener("click", async (event) => {
  const resume = event.target.closest("[data-resume-job]");
  if (!resume || !state.liveJobContext) return;
  try {
    const result = await api("/api/live/resume", {
      method: "POST",
      body: JSON.stringify({ ...state.liveJobContext, resume_job_id: resume.dataset.resumeJob }),
    });
    byId("live-result").innerHTML = `<p>Job ${escapeHtml(result.job_id)}: <strong>${escapeHtml(result.status)}</strong></p>
      <p>Requests ${result.request_count}/${result.request_budget}; retries ${result.retry_count}; failures ${escapeHtml((result.failures || []).join(", ") || "none")}.</p>`;
    await refresh();
    notice(result.dataset ? "Live dataset created from the resumed checkpoint." : "Collection remains resumable.");
  } catch (error) { notice(error.message, true); }
});

byId("discover-report-types").addEventListener("click", async () => {
  const connectionId = byId("reporting-connection").value;
  if (!connectionId) { notice("Connect an authorized account first.", true); return; }
  try {
    const result = await api("/api/reporting/discover", {
      method: "POST",
      body: JSON.stringify({
        connection_id: connectionId,
        request_budget: Number(byId("reporting-budget").value),
      }),
    });
    state.reportingTypes = result.report_types;
    render();
    showView("reporting");
    notice(`${result.report_types.length} non-monetary report type(s) available.`);
  } catch (error) { notice(error.message, true); }
});

byId("create-reporting-job").addEventListener("click", async () => {
  const reportTypeId = byId("reporting-type").value;
  if (!reportTypeId) { notice("Discover and select a supported report first.", true); return; }
  try {
    const result = await api("/api/reporting/jobs", {
      method: "POST",
      body: JSON.stringify({
        connection_id: byId("reporting-connection").value,
        studio_channel_id: byId("reporting-channel").value,
        report_type_id: reportTypeId,
        start_date: byId("reporting-start-date").value,
        end_date: byId("reporting-end-date").value,
        request_budget: Number(byId("reporting-budget").value),
      }),
    });
    await refresh();
    showView("reporting");
    notice(result.remote_job_reused ? "Existing Reporting job reused." : "Reporting job created.");
  } catch (error) { notice(error.message, true); }
});

document.addEventListener("click", async (event) => {
  const refreshButton = event.target.closest("[data-reporting-refresh]");
  const downloadButton = event.target.closest("[data-reporting-download]");
  const stopButton = event.target.closest("[data-reporting-stop]");
  if (!refreshButton && !downloadButton && !stopButton) return;
  const target = refreshButton || downloadButton || stopButton;
  const jobId = target.dataset[
    refreshButton ? "reportingRefresh"
      : downloadButton ? "reportingDownload"
        : "reportingStop"
  ];
  const action = refreshButton ? "refresh" : downloadButton ? "download" : "stop";
  try {
    const result = await api(`/api/reporting/jobs/${encodeURIComponent(jobId)}/${action}`, {
      method: "POST",
      body: JSON.stringify({
        request_budget: Number(byId("reporting-budget").value),
        max_reports: 1,
      }),
    });
    await refresh();
    showView("reporting");
    notice(
      result.status === "WAITING_FOR_REPORT"
        ? "Job is ready; the official report is not available yet."
        : action === "download"
          ? "Available official report processed into an immutable dataset."
          : "Reporting job updated."
    );
  } catch (error) { notice(error.message, true); }
});

const reportingToday = new Date();
const reportingStart = new Date(reportingToday);
reportingStart.setUTCDate(reportingStart.getUTCDate() - 30);
byId("reporting-end-date").value = reportingToday.toISOString().slice(0, 10);
byId("reporting-start-date").value = reportingStart.toISOString().slice(0, 10);

refresh().catch((error) => notice(error.message, true));
