"use strict";

const state = { channels: [], datasets: [], pendingImport: null };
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
  byId("export-datasets").innerHTML = state.datasets.length ? state.datasets.map((item) => `
    <label class="selection-row"><input type="checkbox" name="dataset_id" value="${escapeHtml(item.dataset_id)}">
      <span><strong>${escapeHtml(channelName(item.included_channels[0].studio_channel_id))}</strong><br>
      ${escapeHtml(item.data_date_range.start_date)} to ${escapeHtml(item.data_date_range.end_date)}
      <span class="machine-value">${escapeHtml(item.dataset_id)}</span></span></label>`).join("") : "<p>Import at least one dataset before exporting.</p>";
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

async function refresh() {
  const [channels, datasets] = await Promise.all([api("/api/channels"), api("/api/datasets")]);
  state.channels = channels.channels;
  state.datasets = datasets.datasets;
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
      byId("dataset-detail").innerHTML = `<h2>Dataset detail</h2><dl class="detail-grid">
        <div><dt>Channel</dt><dd>${escapeHtml(channelName(manifest.included_channels[0].studio_channel_id))}</dd></div>
        <div><dt>Rows</dt><dd>${manifest.row_count}</dd></div>
        <div><dt>Date range</dt><dd>${escapeHtml(manifest.data_date_range.start_date)} to ${escapeHtml(manifest.data_date_range.end_date)}</dd></div>
        <div><dt>Coverage</dt><dd>${escapeHtml(coverage.collected_data_categories.join(", ") || "Identity only")}</dd></div>
        <div><dt>Unavailable</dt><dd>${escapeHtml(coverage.unavailable_data_categories.join(", ") || "None")}</dd></div>
        <div><dt>Unsupported</dt><dd>${escapeHtml(coverage.unsupported_data_categories.join(", ") || "None")}</dd></div>
        <div><dt>Videos</dt><dd>${coverage.channel_coverage[0]?.video_count ?? 0}</dd></div>
        <div><dt>Freshness</dt><dd>${escapeHtml(coverage.freshness_status)}</dd></div>
        <div><dt>Integrity</dt><dd>${escapeHtml(manifest.integrity_status)}</dd></div>
        <div><dt>Collection status</dt><dd>${escapeHtml(detail.job.lifecycle_status)}</dd></div>
        <div><dt>Source import</dt><dd>${escapeHtml(detail.execution.source_name)}</dd></div>
        <div><dt>Source checksum</dt><dd class="machine-value" title="${escapeHtml(detail.execution.source_sha256)}">${escapeHtml(detail.execution.source_sha256)}</dd></div>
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

refresh().catch((error) => notice(error.message, true));
