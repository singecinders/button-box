"use strict";

const mainRoutes = new Set(["home", "setup", "settings", "activity", "advanced"]);
const viewNames = [
  "home", "setup", "settings", "activity", "advanced", "wifi", "checking",
  "failed", "peer", "offer", "join", "voice-test", "voice-success", "complete",
];
let currentState = null;
let currentSettings = null;
let currentOfferPhrase = null;
let currentOfferId = null;
let pollTimer = null;
let loadingState = false;
let refreshBackground = null;
let firstState = true;
let networkScanAttempted = false;
let lastView = null;

function acceptanceControl(tag, ...caseIds) {
  const element = document.createElement(tag);
  element.dataset.acceptanceCases = caseIds.join(" ");
  return element;
}

function showView(name) {
  for (const view of viewNames) {
    document.getElementById(`${view}-view`).hidden = view !== name;
  }
  if (lastView === name || !window.scrollTo) return;
  lastView = name;
  window.scrollTo({ top: 0, behavior: "instant" });
}

function showMainRoute(name) {
  showView(name);
  if (name === "setup" && currentState) renderSetup(currentState);
  if (name === "home" && currentState) renderHome(currentState);
  if (name === "advanced" && currentState) renderAdvanced(currentState);
}

function showError(message) {
  const element = document.getElementById("page-error");
  element.textContent = message || "";
  element.hidden = !message;
}

async function request(url, options = {}) {
  const response = await fetch(url, { cache: "no-store", ...options });
  const contentType = response.headers.get("content-type") || "";
  let payload = {};
  if (contentType.includes("application/json")) {
    payload = await response.json();
  }
  if (!response.ok) {
    const error = new Error(payload.error || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

function formRequest(url, fields = {}) {
  const body = new URLSearchParams();
  for (const [key, value] of Object.entries(fields)) body.set(key, value);
  return request(url, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body,
  });
}

async function withBusy(button, operation) {
  const label = button.textContent;
  button.disabled = true;
  button.setAttribute("aria-busy", "true");
  button.textContent = "Working…";
  try {
    return await operation();
  } finally {
    button.disabled = false;
    button.removeAttribute("aria-busy");
    button.textContent = label;
  }
}

function setupProgress(state) {
  if (state.mode === "RUNTIME") return state.setup;
  const peer = state.peer || { status: "unpaired" };
  const voice = state.voice_test || { status: "unpaired" };
  return {
    wifi: ["PEER_PENDING", "PEER_READY"].includes(state.phase) ? "complete" : "attention",
    peer: peer.status === "paired" ? "complete" : "attention",
    voice_test: voice.status === "complete" ? "complete" : "attention",
  };
}

function taskStatus(label, status, route) {
  const item = document.createElement("li");
  item.className = "task-row";
  const link = acceptanceControl("a", "BB-SETUP-01");
  link.href = route;
  link.textContent = label;
  const badge = document.createElement("span");
  badge.className = `task-status ${status}`;
  badge.textContent = status === "complete" ? "Complete" : status === "optional" ? "Optional" : "To do";
  item.append(link, badge);
  return item;
}

function renderSetup(state) {
  const progress = setupProgress(state);
  document.getElementById("required-tasks").replaceChildren(
    taskStatus("Connect Wi-Fi", progress.wifi, "#continue"),
    taskStatus("Pair exactly two boxes", progress.peer, "#peer"),
    taskStatus("Receive, play, and reply to a test message", progress.voice_test, "#voice-test"),
  );
  document.getElementById("optional-tasks").replaceChildren(
    taskStatus("Personalize button, sounds, and quiet hours", "optional", "#settings"),
  );
}

function renderHome(state) {
  const progress = setupProgress(state);
  const runtimeRunning = state.mode === "RUNTIME" && state.health?.runtime === "running";
  const ready = runtimeRunning && Object.values(progress).every((value) => value === "complete");
  document.getElementById("home-attention").hidden = ready;
  document.getElementById("home-summary").textContent = ready
    ? "Connected and set up for private voice messages between your two boxes."
    : "A few small steps to bring your people closer. Pick up where you left off.";
  document.getElementById("home-wifi").textContent = progress.wifi === "complete"
    ? `Connected${state.health?.network_name ? ` · ${state.health.network_name}` : ""}`
    : "Needs attention";
  const peerHealth = state.health?.peer;
  document.getElementById("home-peer").textContent = peerHealth === "reachable"
    ? "Reachable"
    : progress.peer === "complete" ? "Paired · degraded" : "Needs attention";
  document.getElementById("home-runtime").textContent = state.mode === "RUNTIME"
    ? (ready ? "Ready" : "Needs attention") : "Setup in progress";
  for (const [id, complete] of [
    ["home-wifi", progress.wifi === "complete"],
    ["home-peer", progress.peer === "complete" && peerHealth !== "degraded"],
    ["home-runtime", ready],
  ]) {
    const tile = document.getElementById(id).parentElement;
    tile.classList.toggle("good", complete);
    tile.classList.toggle("attention", !complete);
  }
}

function renderIdentity(state) {
  const id = typeof state?.box_id === "string" && /^BOX-[1-9][0-9]{0,8}$/.test(state.box_id)
    ? state.box_id : null;
  const label = document.getElementById("box-id");
  const button = document.getElementById("copy-box-id");
  if (label.textContent !== (id || "Not assigned")) {
    button.textContent = "Copy";
    document.getElementById("box-id-status").textContent = "";
  }
  label.textContent = id || "Not assigned";
  button.disabled = !id;
}

function renderAdvanced(state) {
  const health = document.getElementById("advanced-health");
  health.replaceChildren();
  for (const [label, value] of [
    ["Runtime", state.mode === "RUNTIME" ? (state.health?.runtime === "running" ? "Running" : "Needs attention") : "Setup mode"],
    ["Peer", state.health?.peer || "Needs attention"],
    ["Software", state.health?.software_version || "Installed"],
  ]) {
    const card = document.createElement("div");
    card.className = "status-card";
    const name = document.createElement("span");
    name.textContent = label;
    const status = document.createElement("strong");
    status.textContent = value;
    card.append(name, status);
    health.append(card);
  }
}

function applyPhase(state) {
  document.getElementById("change-network").hidden = state.mode !== "HOME";
  document.getElementById("failure-recheck").hidden = state.mode !== "HOME";
  document.getElementById("try-again").hidden = state.mode !== "HOTSPOT";
  switch (state.phase) {
    case "WIFI_SELECT":
      showView("wifi");
      if (!networkScanAttempted) scanNetworks();
      break;
    case "WIFI_CONNECTING":
    case "WIFI_ASSOCIATED":
      if (state.safe_error) {
        document.getElementById("failure-copy").textContent = "Wi-Fi connected, but internet is unavailable. Check again or choose another network.";
        showView("failed");
      } else {
        showView("checking");
      }
      break;
    case "WIFI_FAILED":
      document.getElementById("failure-copy").textContent = state.safe_error === "ASSOCIATION_FAILED"
        ? "Button Box could not join that Wi-Fi network. Check its name and password."
        : "Wi-Fi connected, but internet is unavailable. Check again or choose another network.";
      showView("failed");
      break;
    default:
      continueSetup();
  }
}

function peerLabel() {
  return currentState?.peer?.peer_label || currentState?.voice_test?.peer_label || "your peer box";
}

function syncOfferState() {
  const peer = currentState?.peer;
  const matching = peer?.status === "offer"
    && currentOfferPhrase
    && currentOfferId
    && peer.offer_id === currentOfferId;
  if (!matching) {
    currentOfferPhrase = null;
    currentOfferId = null;
    document.getElementById("pairing-phrase").textContent = "";
  }
}

function continueSetup() {
  syncOfferState();
  const progress = setupProgress(currentState);
  if (progress.wifi !== "complete") {
    location.hash = "continue";
    applyPhase(currentState);
    return;
  }
  if (currentState.peer?.status === "offer" && currentOfferPhrase) {
    location.hash = "offer";
    renderOffer();
    return;
  }
  if (progress.peer !== "complete") {
    location.hash = "peer";
    renderPeerManager();
    return;
  }
  if (progress.voice_test === "complete") {
    document.getElementById("success-recipient").textContent = peerLabel();
    document.getElementById("finish-setup").textContent = currentState.mode === "RUNTIME" ? "Back home" : "Finish setup";
    location.hash = "voice-success";
    showView("voice-success");
    return;
  }
  location.hash = "voice-test";
  renderVoiceTest();
}

function renderPeerManager() {
  const peer = currentState.peer || { status: "unpaired", peer_label: null };
  const status = document.getElementById("peer-status");
  if (peer.status === "paired") {
    status.textContent = `Paired with ${peerLabel()}. Messages use only this fixed peer.`;
  } else if (peer.status === "offer") {
    status.textContent = currentOfferPhrase
      ? "Your one-time offer is ready for the other box."
      : "An offer is active. Create a new offer only after it expires or is cancelled.";
  } else if (peer.status === "failed") {
    status.textContent = "Peer setup is temporarily unavailable. Try again shortly.";
  } else {
    status.textContent = "No peer box is paired.";
  }
  document.getElementById("create-offer").hidden = peer.status !== "unpaired";
  document.getElementById("show-join").hidden = peer.status !== "unpaired";
  document.getElementById("unpair-peer").hidden = peer.status !== "paired";
  showView("peer");
}

function renderOffer() {
  syncOfferState();
  if (!currentOfferPhrase) {
    location.hash = "peer";
    renderPeerManager();
    return;
  }
  location.hash = "offer";
  document.getElementById("pairing-phrase").textContent = currentOfferPhrase;
  document.getElementById("offer-status").textContent = "Waiting for the other box to join and confirm…";
  showView("offer");
}

function setProof(id, complete) {
  const row = document.getElementById(id);
  row.classList.toggle("good", complete);
  row.classList.toggle("attention", !complete);
  row.querySelector("span").textContent = complete ? "●" : "○";
}

function renderVoiceTest() {
  const voice = currentState.voice_test || {
    status: "testing", proof: { received: false, played: false, replied: false },
  };
  const proof = voice.proof || {};
  document.getElementById("voice-recipient").textContent = peerLabel();
  setProof("proof-received", proof.received === true);
  setProof("proof-played", proof.played === true);
  setProof("proof-replied", proof.replied === true);
  document.getElementById("complete-setup").hidden = voice.status !== "complete" || currentState.mode === "RUNTIME";
  document.getElementById("voice-status").textContent = voice.status === "complete"
    ? "Both directions are proven. Finish setup when you are ready."
    : "Keep this page open while you use Button Box.";
  showView("voice-test");
}

async function startOffer() {
  const button = document.getElementById("create-offer");
  showError("");
  try {
    const result = await withBusy(button, () => formRequest("/peer/offer/start"));
    currentOfferPhrase = result.pairing_phrase;
    currentOfferId = result.offer_id;
    currentState = currentState || {};
    currentState.peer = result;
    location.hash = "offer";
    renderOffer();
    await loadState();
  } catch (error) {
    showError(error.message);
  }
}

async function cancelOffer() {
  const button = document.getElementById("cancel-offer");
  showError("");
  try {
    await withBusy(button, () => formRequest("/peer/offer/cancel"));
    currentOfferPhrase = null;
    currentOfferId = null;
    document.getElementById("pairing-phrase").textContent = "";
    await loadState();
    location.hash = "peer";
    renderPeerManager();
  } catch (error) {
    showError(error.message);
  }
}

async function joinPeer(event) {
  event.preventDefault();
  const button = document.getElementById("join-peer");
  const status = document.getElementById("join-status");
  status.textContent = "";
  const phrase = document.getElementById("pairing-phrase-input").value.trim();
  try {
    await withBusy(button, () => formRequest("/peer/join", { phrase }));
    currentOfferPhrase = null;
    currentOfferId = null;
    document.getElementById("pairing-phrase-input").value = "";
    location.hash = "voice-test";
    await loadState();
    continueSetup();
  } catch (error) {
    status.textContent = error.message;
  }
}

async function unpairPeer() {
  if (!window.confirm("Unpair this box? Pending work from the old pair will not be sent to a new peer.")) return;
  const button = document.getElementById("unpair-peer");
  showError("");
  try {
    const fields = currentState.unpair_token ? { token: currentState.unpair_token } : {};
    await withBusy(button, () => formRequest("/peer/unpair", fields));
    currentOfferPhrase = null;
    currentOfferId = null;
    await loadState();
    location.hash = "peer";
    renderPeerManager();
  } catch (error) {
    showError(error.message);
  }
}

async function startVoiceTest() {
  const button = document.getElementById("start-voice-test");
  showError("");
  try {
    currentState.voice_test = await withBusy(button, () => formRequest("/peer/voice-test"));
    location.hash = "voice-test";
    renderVoiceTest();
  } catch (error) {
    showError(error.message);
  }
}

async function completeSetup() {
  const button = document.getElementById("complete-setup");
  showError("");
  try {
    await withBusy(button, () => formRequest("/peer/complete"));
    location.hash = "complete";
    showView("complete");
    window.setTimeout(loadState, 3500);
  } catch (error) {
    showError(error.message);
  }
}

function populateSettings(payload) {
  currentSettings = payload.settings;
  const value = currentSettings;
  document.querySelector(`[name="recording_mode"][value="${value.recording_mode}"]`).checked = true;
  document.querySelector(`[name="after_listening"][value="${value.after_listening}"]`).checked = true;
  document.getElementById("max-recording").value = String(value.max_recording_seconds);
  document.getElementById("ringtone").value = value.ringtone_id;
  document.getElementById("master-volume").value = String(value.master_volume_percent);
  document.getElementById("volume-output").value = `${value.master_volume_percent}%`;
  document.getElementById("arrival-signal").value = value.arrival_signal;
  document.getElementById("quiet-enabled").checked = value.quiet_hours.enabled;
  document.getElementById("quiet-start").value = value.quiet_hours.start;
  document.getElementById("quiet-end").value = value.quiet_hours.end;
  document.getElementById("timezone").value = value.timezone;
  document.getElementById("settings-attention").hidden = !payload.attention;
  const suggested = Intl.DateTimeFormat().resolvedOptions().timeZone;
  document.getElementById("timezone-help").textContent = suggested && suggested !== value.timezone
    ? `This phone suggests ${suggested}. Confirm the time zone before saving.`
    : "Confirm this time zone so quiet hours follow local time.";
}

async function loadSettings() {
  const status = document.getElementById("settings-status");
  status.textContent = "Loading settings…";
  try {
    populateSettings(await request("/api/settings"));
    status.textContent = "";
  } catch (error) {
    status.textContent = error.message;
  }
}

function settingsCandidate() {
  return {
    timezone: document.getElementById("timezone").value.trim(),
    recording_mode: document.querySelector('[name="recording_mode"]:checked').value,
    after_listening: document.querySelector('[name="after_listening"]:checked').value,
    max_recording_seconds: Number(document.getElementById("max-recording").value),
    ringtone_id: document.getElementById("ringtone").value,
    master_volume_percent: Number(document.getElementById("master-volume").value),
    arrival_signal: document.getElementById("arrival-signal").value,
    quiet_hours: {
      enabled: document.getElementById("quiet-enabled").checked,
      start: document.getElementById("quiet-start").value,
      end: document.getElementById("quiet-end").value,
    },
    // Retained only because deployed settings documents already contain it.
    nfc_confirmation_beep: currentSettings.nfc_confirmation_beep,
  };
}

async function saveSettings(event) {
  event.preventDefault();
  const status = document.getElementById("settings-status");
  const candidate = settingsCandidate();
  if (candidate.recording_mode === "hold_release" && currentSettings?.recording_mode !== "hold_release") {
    const accepted = window.confirm("Press and hold sends immediately when the button is released. There is no playback review. Save this mode?");
    if (!accepted) return;
  }
  status.textContent = "Saving…";
  try {
    const payload = await request("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision: currentSettings.revision, settings: candidate }),
    });
    populateSettings(payload);
    status.textContent = "Settings saved. Changes apply at the next idle interaction.";
  } catch (error) {
    status.textContent = error.status === 409
      ? `${error.message} Your unsaved choices were not overwritten.` : error.message;
  }
}

function formatDuration(seconds) {
  if (seconds == null) return "—";
  return seconds < 60 ? `${Math.round(seconds)}s` : `${(seconds / 60).toFixed(1)}m`;
}

function activityMessageList(items, kind) {
  const container = document.createElement("div");
  container.className = "activity-list";
  if (!items.length) {
    container.textContent = kind === "queue" ? "Nothing waiting." : kind === "played" ? "Nothing played recently." : "Empty.";
    return container;
  }
  for (const item of items) {
    const row = document.createElement("article");
    row.className = "activity-row";
    const copy = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = `${kind === "played" ? "Voice message · " : ""}${item.sender} · ${item.chat}`;
    const meta = document.createElement("span");
    meta.textContent = `${kind === "played" ? "Played " : ""}${new Date(item.ts * 1000).toLocaleString()} · ${formatDuration(item.dur)}`;
    copy.append(title, meta);
    const audio = document.createElement("audio");
    audio.controls = true;
    audio.preload = "none";
    const query = kind === "played" ? "?played=1" : kind === "hold" ? "?hold=1" : kind === "trash" ? "?trash=1" : "";
    if (kind !== "played" || item.available) audio.src = `/audio/${encodeURIComponent(item.token)}${query}`;
    const actions = document.createElement("div");
    actions.className = "button-row";
    const operations = kind === "queue" ? [["hold", "Hold"], ["delete", "Trash"]]
      : kind === "hold" ? [["resume", "Reinstate"]]
        : kind === "played" ? [["requeue", item.queued ? "In queue" : item.available ? "Add to queue" : "Unavailable"]]
          : [["reinstate", "Reinstate"]];
    for (const [operation, label] of operations) {
      const button = acceptanceControl("button", kind === "played" ? "BB-RQ-001" : "BB-ACT-02");
      button.type = "button";
      button.className = "secondary compact";
      button.textContent = label;
      button.disabled = kind === "played" && (item.queued || !item.available);
      button.addEventListener("click", async () => {
        button.disabled = true;
        await moveMessage(operation, item.token);
      });
      actions.append(button);
    }
    row.append(copy, audio, actions);
    container.append(row);
  }
  return container;
}

async function moveMessage(operation, token) {
  try {
    await request(`/api/${operation}?f=${encodeURIComponent(token)}`, { method: "POST" });
    await loadActivity();
  } catch (error) {
    showError(error.message);
  }
}

async function loadActivity() {
  try {
    const data = await request("/api/data");
    const cards = [["Sent", data.cards.sent_total], ["Received", data.cards.recv_total], ["Played", data.cards.plays], ["Rings", data.cards.rings]];
    document.getElementById("activity-summary").replaceChildren(...cards.map(([label, value]) => {
      const card = document.createElement("div");
      card.className = "status-card";
      const name = document.createElement("span");
      name.textContent = label;
      const count = document.createElement("strong");
      count.textContent = String(value);
      card.append(name, count);
      return card;
    }));
    const timeline = document.getElementById("activity-timeline");
    timeline.replaceChildren(...data.interactions.map((item) => {
      const row = document.createElement("article");
      row.className = "activity-row";
      const title = document.createElement("strong");
      title.textContent = item.outcome_label;
      const meta = document.createElement("span");
      meta.textContent = `${item.flow === "standalone" ? "New message · " : item.flow === "reply" ? "Reply · " : ""}${new Date(item.ts * 1000).toLocaleString()}`;
      row.append(title, meta);
      return row;
    }));
    if (!data.interactions.length) timeline.textContent = "No activity yet. Events will appear here as you use Button Box.";
    document.getElementById("activity-queue").replaceChildren(activityMessageList(data.queue, "queue"));
    document.getElementById("activity-played").replaceChildren(activityMessageList(data.recently_played, "played"));
    document.getElementById("activity-hold").replaceChildren(activityMessageList(data.hold, "hold"));
    document.getElementById("activity-trash").replaceChildren(activityMessageList(data.trash, "trash"));
  } catch (error) {
    document.getElementById("activity-timeline").textContent = error.message;
  }
}

async function copyText(text, button, status, successMessage) {
  try {
    await window.ButtonBoxClipboard.copyText(text, {
      secure: window.isSecureContext,
      clipboard: navigator.clipboard,
      document,
    });
    button.textContent = "Copied";
    status.textContent = successMessage;
  } catch (error) {
    status.textContent = "Press and hold the text to copy it manually.";
  }
}

function selectNetwork(network) {
  document.getElementById("ssid").value = network.ssid;
  document.getElementById("ssid").focus();
}

async function scanNetworks() {
  const button = document.getElementById("scan-again");
  const status = document.getElementById("scan-status");
  const indicator = document.getElementById("work-indicator");
  networkScanAttempted = true;
  button.disabled = true;
  indicator.hidden = false;
  document.getElementById("work-indicator-text").textContent = "Searching for nearby Wi-Fi…";
  status.textContent = "Scanning for networks...";
  try {
    const data = await request("/api/networks");
    const networks = data.networks || [];
    const choices = networks.map((network) => {
      const button = acceptanceControl("button", "BB-WIFI-01");
      button.type = "button";
      button.setAttribute("role", "listitem");
      button.textContent = network.ssid;
      button.addEventListener("click", () => selectNetwork(network));
      return button;
    });
    document.getElementById("networks").replaceChildren(...choices);
    status.textContent = networks.length ? "Choose a network or enter its name below." : "No networks found. Enter the Wi-Fi name below or scan again.";
  } catch (error) {
    status.textContent = `Wi-Fi scan is unavailable: ${error.message}`;
  } finally {
    button.disabled = false;
    indicator.hidden = true;
    document.getElementById("work-indicator-text").textContent = "";
  }
}

async function changeWifi(event) {
  event.preventDefault();
  const status = document.getElementById("wifi-change-status");
  const security = document.querySelector('[name="new_wifi_security"]:checked').value;
  status.textContent = "Starting the network checks…";
  try {
    const result = await request("/api/wifi-change", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ssid: document.getElementById("new-wifi-name").value,
        password: security === "open" ? "" : document.getElementById("new-wifi-password").value,
        security,
      }),
    });
    status.textContent = result.message;
  } catch (error) {
    status.textContent = error.message;
  }
}

async function ringNow() {
  const status = document.getElementById("ring-now-status");
  if (currentState?.mode !== "RUNTIME") {
    status.textContent = "Ring is available after setup is complete.";
    return;
  }
  try {
    await request("/api/ring", { method: "POST" });
    status.textContent = "Ringtone requested. Listen for it when the box is idle.";
  } catch (error) {
    status.textContent = error.message;
  }
}

async function route({ background = false } = {}) {
  renderIdentity(currentState);
  const requested = location.hash.slice(1) || "home";
  document.querySelectorAll("[data-route]").forEach((link) => {
    const navRoute = ["continue", "peer", "voice-test"].includes(requested)
      ? (currentState.mode === "RUNTIME" ? "advanced" : "setup") : requested;
    link.setAttribute("aria-current", link.dataset.route === navRoute ? "page" : "false");
  });
  if (requested === "continue") {
    continueSetup();
    return;
  }
  if (requested === "peer") {
    if (currentState.peer?.status === "offer" && currentOfferPhrase) renderOffer();
    else renderPeerManager();
    return;
  }
  if (requested === "voice-test") {
    continueSetup();
    return;
  }
  if (requested === "join") {
    showView("join");
    return;
  }
  if (requested === "complete") {
    if (currentState.mode === "RUNTIME") showMainRoute("home");
    else showView("complete");
    return;
  }
  if (mainRoutes.has(requested)) {
    showMainRoute(requested);
    if (!background && requested === "settings") await loadSettings();
    if (!background && requested === "activity") await loadActivity();
    return;
  }
  applyPhase(currentState);
}

async function loadState({ background = true } = {}) {
  if (loadingState) {
    refreshBackground = refreshBackground === null ? background : refreshBackground && background;
    return;
  }
  loadingState = true;
  try {
    currentState = await request("/api/state");
    if (currentState.mode === "RUNTIME") {
      const detail = await request("/api/peer");
      currentState.peer = detail.peer;
      currentState.voice_test = detail.voice_test;
      currentState.health.peer = detail.health.peer;
      currentState.setup.peer = detail.peer.status === "paired" ? "complete" : "attention";
      currentState.setup.voice_test = detail.voice_test.status === "complete" ? "complete" : "attention";
      currentState.unpair_token = detail.unpair_token;
    }
    syncOfferState();
    showError("");
    await route({ background: background && !firstState });
    if (firstState) {
      firstState = false;
      if (currentState.mode !== "RUNTIME") continueSetup();
    }
  } catch (error) {
    showError(error.message);
  } finally {
    loadingState = false;
    window.clearTimeout(pollTimer);
    pollTimer = window.setTimeout(loadState, 2000);
    if (refreshBackground !== null) {
      const nextBackground = refreshBackground;
      refreshBackground = null;
      loadState({ background: nextBackground });
    }
  }
}

document.getElementById("scan-again").addEventListener("click", scanNetworks);
document.getElementById("wifi-form").addEventListener("submit", () => {
  const button = document.getElementById("connect-wifi");
  button.disabled = true;
  button.textContent = "Connecting...";
  document.getElementById("scan-status").textContent = "Saving Wi-Fi details and preparing to switch networks...";
});
document.getElementById("try-again").addEventListener("click", () => {
  showView("wifi");
  scanNetworks();
});
for (const button of document.querySelectorAll("[data-recheck]")) button.addEventListener("click", loadState);
for (const radio of document.querySelectorAll('input[name="security"]')) {
  radio.addEventListener("change", () => {
    const open = document.querySelector('input[name="security"]:checked').value === "open";
    const input = document.getElementById("wifi-password");
    document.getElementById("password-field").hidden = open;
    input.required = !open;
    if (open) input.value = "";
  });
}
document.getElementById("create-offer").addEventListener("click", startOffer);
document.getElementById("show-join").addEventListener("click", () => {
  location.hash = "join";
});
document.getElementById("cancel-join").addEventListener("click", () => {
  location.hash = "peer";
  renderPeerManager();
});
document.getElementById("cancel-offer").addEventListener("click", cancelOffer);
document.getElementById("join-form").addEventListener("submit", joinPeer);
document.getElementById("unpair-peer").addEventListener("click", unpairPeer);
document.getElementById("start-voice-test").addEventListener("click", startVoiceTest);
document.getElementById("complete-setup").addEventListener("click", completeSetup);
document.getElementById("finish-setup").addEventListener("click", () => {
  if (currentState.mode === "RUNTIME") {
    location.hash = "home";
    showMainRoute("home");
  } else completeSetup();
});
document.getElementById("copy-pairing-phrase").addEventListener("click", () => {
  if (!currentOfferPhrase) return;
  return copyText(
    currentOfferPhrase,
    document.getElementById("copy-pairing-phrase"),
    document.getElementById("copy-status"),
    "Pairing phrase copied. Paste it on the other box.",
  );
});
document.getElementById("copy-setup-url").addEventListener("click", () => copyText(
  document.getElementById("setup-url").textContent.trim(),
  document.getElementById("copy-setup-url"),
  document.getElementById("setup-url-copy-status"),
  "Setup URL copied.",
));
document.getElementById("settings-form").addEventListener("submit", saveSettings);
document.getElementById("master-volume").addEventListener("input", (event) => {
  document.getElementById("volume-output").value = `${event.currentTarget.value}%`;
});
document.getElementById("preview-ringtone").addEventListener("click", async () => {
  const status = document.getElementById("settings-status");
  status.textContent = "Playing preview…";
  try {
    await request("/api/ringtone-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ringtone_id: document.getElementById("ringtone").value }),
    });
    status.textContent = "Preview playing.";
  } catch (error) {
    status.textContent = error.status === 404 ? "Ringtone preview is available after setup." : error.message;
  }
});
document.getElementById("ring-now").addEventListener("click", ringNow);
document.getElementById("copy-box-id").addEventListener("click", () => {
  const button = document.getElementById("copy-box-id");
  if (button.disabled) return;
  return copyText(
    document.getElementById("box-id").textContent,
    button,
    document.getElementById("box-id-status"),
    "Box ID copied.",
  );
});
document.getElementById("skip-link").addEventListener("click", (event) => {
  event.preventDefault();
  document.getElementById("main").focus();
});
document.getElementById("manage-peer").addEventListener("click", () => {
  location.hash = "peer";
});
document.getElementById("wifi-change-form").addEventListener("submit", changeWifi);
document.querySelectorAll('[name="new_wifi_security"]').forEach((radio) => {
  radio.addEventListener("change", () => {
    const protectedNetwork = document.querySelector('[name="new_wifi_security"]:checked').value === "protected";
    const password = document.getElementById("new-wifi-password");
    password.required = protectedNetwork;
    password.disabled = !protectedNetwork;
    if (!protectedNetwork) password.value = "";
  });
});
document.querySelectorAll(".primary-nav a").forEach((link) => {
  link.addEventListener("click", () => {
    showMainRoute(link.dataset.route);
    document.querySelectorAll("[data-route]").forEach((item) => {
      item.setAttribute("aria-current", item === link ? "page" : "false");
    });
    if (location.hash === `#${link.dataset.route}`) loadState({ background: false });
  });
});
window.addEventListener("hashchange", () => {
  const requested = location.hash.slice(1);
  if (mainRoutes.has(requested)) showMainRoute(requested);
  loadState({ background: false });
});
loadState();
