const { expect, test } = require("bun:test");
const fs = require("node:fs");
const vm = require("node:vm");

function jsonResponse(payload, ok = true, status = 200) {
  return {
    ok, status,
    headers: { get: () => "application/json" },
    json: async () => payload,
  };
}

function harness() {
  const nodes = new Map();
  const calls = [];
  const handlers = {};
  const element = () => ({
    hidden: false, disabled: false, textContent: "", value: "", checked: false,
    children: [], dataset: {}, attributes: {}, handlers: {}, className: "",
    classList: { toggle() {} },
    parentElement: { classList: { toggle() {} } },
    addEventListener(name, fn) { this.handlers[name] = fn; },
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = items; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) { return this.attributes[name] ?? null; },
    removeAttribute(name) { delete this.attributes[name]; },
    focus() { this.focused = true; },
    querySelector(selector) {
      if (selector === "span" && this.children.length) return this.children[0];
      for (const child of this.children) {
        const match = child.querySelector?.(selector);
        if (match) return match;
      }
      return null;
    },
  });
  const node = (id) => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  const routes = ["home", "setup", "settings", "activity", "advanced"];
  for (const route of routes) node(`nav-${route}`).dataset.route = route;
  for (const proof of ["proof-received", "proof-played", "proof-replied"]) {
    node(proof).children = [node(`${proof}-icon`)];
  }
  const h = { node, calls, handlers, copied: null, scrolls: 0 };
  const location = {};
  let hashValue = "#home";
  Object.defineProperty(location, "hash", {
    get: () => hashValue,
    set: value => { hashValue = value.startsWith("#") ? value : `#${value}`; },
  });
  const context = vm.createContext({
    document: {
      getElementById: node,
      querySelector: selector => node(selector),
      querySelectorAll: selector => {
        if (selector === ".primary-nav a") return routes.map(route => node(`nav-${route}`));
        if (selector === "[data-route]") return routes.map(route => node(`nav-${route}`));
        if (selector === "[data-recheck]") return [node("checking-recheck"), node("failure-recheck")];
        if (selector === 'input[name="security"]') return [node("wifi-security-protected"), node("wifi-security-open")];
        if (selector === '[name="new_wifi_security"]') return [node("new-wifi-security-protected"), node("new-wifi-security-open")];
        return [];
      },
      createElement: element,
    },
    window: {
      addEventListener(name, fn) { handlers[name] = fn; },
      clearTimeout() {}, setTimeout() { return 1; },
      scrollTo() { h.scrolls++; },
      confirm: () => true,
      isSecureContext: true,
      ButtonBoxClipboard: { async copyText(text) { h.copied = text; } },
    },
    navigator: {},
    location,
    URLSearchParams,
    Intl,
    fetch: async (url, options) => {
      if (url === "/api/state") return new Promise(() => {});
      calls.push({ url, options });
      return jsonResponse({});
    },
  });
  vm.runInContext(fs.readFileSync(`${__dirname}/../messagebox/onboarding/static/app.js`, "utf8"), context);
  h.context = context;
  h.run = code => vm.runInContext(code, context);
  h.run("loadingState = false; firstState = false;");
  h.calls = calls;
  return h;
}

const OFFER_ID = "ab".repeat(32);

function homeState(peerStatus = "unpaired", voiceStatus = "unpaired") {
  return {
    mode: "HOME", phase: peerStatus === "paired" ? "PEER_READY" : "PEER_PENDING",
    box_id: "BOX-42",
    setup: {
      wifi: { status: "PEER_PENDING", safe_error: null },
      peer: { status: peerStatus, offer_id: peerStatus === "offer" ? OFFER_ID : null, peer_label: peerStatus === "paired" ? "Family box" : null },
      voice_test: {
        status: voiceStatus, peer_label: peerStatus === "paired" ? "Family box" : null,
        proof: { received: voiceStatus === "complete", played: voiceStatus === "complete", replied: voiceStatus === "complete" },
      },
    },
    peer: { status: peerStatus, offer_id: peerStatus === "offer" ? OFFER_ID : null, peer_label: peerStatus === "paired" ? "Family box" : null },
    voice_test: {
      status: voiceStatus, peer_label: peerStatus === "paired" ? "Family box" : null,
      proof: { received: voiceStatus === "complete", played: voiceStatus === "complete", replied: voiceStatus === "complete" },
    },
  };
}

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function settingsPayload() {
  return {
    attention: false,
    settings: {
      version: 1, revision: 4, timezone: "UTC", recording_mode: "tap_review",
      after_listening: "play_only", max_recording_seconds: 60, ringtone_id: "ding_dong",
      master_volume_percent: 50, arrival_signal: "ring_and_lamp",
      quiet_hours: { enabled: true, start: "22:00", end: "07:00" },
      nfc_confirmation_beep: true,
    },
  };
}

function activityPayload() {
  return {
    cards: { sent_total: 0, recv_total: 0, plays: 0, rings: 0 },
    interactions: [], queue: [], recently_played: [], hold: [], trash: [],
  };
}

function runtimeState() {
  return {
    mode: "RUNTIME", phase: "COMPLETE", box_id: "BOX-42",
    setup: { wifi: "complete", peer: "complete", voice_test: "complete" },
    health: { wifi: "connected", network_name: "Home", peer: "reachable", runtime: "running", software_version: "test" },
  };
}

test("navigation refetches server state and renders three fixed-peer tasks", async () => {
  const h = harness();
  h.context.location.hash = "#setup";
  h.run('currentState = {mode:"HOME",phase:"PEER_PENDING",peer:{status:"unpaired"},voice_test:{status:"unpaired"}}; renderSetup(currentState)');
  expect(h.node("required-tasks").children).toHaveLength(3);
  expect(h.node("setup-view").hidden).toBe(false);
  vm.runInContext('let refreshed = false; loadState = async () => { refreshed = true; };', h.context);
  await h.handlers.hashchange();
  expect(vm.runInContext("refreshed", h.context)).toBe(true);
});

test("offer creation exposes and copies only the direct one-time phrase", async () => {
  const h = harness();
  const phrase = "BBP1.private-one-time-offer";
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    if (url === "/peer/offer/start") {
      return jsonResponse({ status: "offer", offer_id: OFFER_ID, peer_label: null, pairing_phrase: phrase });
    }
    if (url === "/api/state") return jsonResponse(homeState("offer"));
    return jsonResponse({});
  };
  await h.node("create-offer").handlers.click();
  expect(h.context.location.hash).toBe("#offer");
  expect(h.node("offer-view").hidden).toBe(false);
  expect(h.node("pairing-phrase").textContent).toBe(phrase);
  expect(h.node("create-offer").disabled).toBe(false);
  await h.node("copy-pairing-phrase").handlers.click();
  expect(h.copied).toBe(phrase);
  expect(h.node("copy-status").textContent).toContain("other box");
});

test("join submits the phrase, restores its control, and advances to voice proof", async () => {
  const h = harness();
  h.node("pairing-phrase-input").value = "BBP1.join-me";
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    if (url === "/peer/join") return jsonResponse({ status: "paired", peer_label: "Family box" });
    if (url === "/api/state") return jsonResponse(homeState("paired", "testing"));
    return jsonResponse({});
  };
  await h.node("join-form").handlers.submit({ preventDefault() {} });
  expect(h.node("join-peer").disabled).toBe(false);
  expect(h.node("voice-test-view").hidden).toBe(false);
  expect(h.calls[0].url).toBe("/peer/join");
  expect(h.calls[0].options.body.get("phrase")).toBe("BBP1.join-me");
  expect(h.node("proof-received").children[0].textContent).toBe("○");
});

test("join validation remains inline and retryable", async () => {
  const h = harness();
  h.node("pairing-phrase-input").value = "bad phrase";
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    return jsonResponse({ error: "Pairing phrase is invalid or expired" }, false, 400);
  };
  await h.node("join-form").handlers.submit({ preventDefault() {} });
  expect(h.node("join-status").textContent).toBe("Pairing phrase is invalid or expired");
  expect(h.node("pairing-phrase-input").value).toBe("bad phrase");
  expect(h.node("join-peer").disabled).toBe(false);
  expect(h.node("join-view").hidden).toBe(false);
});

test("voice proof gates completion and direct finish calls the fixed endpoint", async () => {
  const h = harness();
  h.run(`currentState = ${JSON.stringify(homeState("paired", "testing"))}; renderVoiceTest()`);
  expect(h.node("complete-setup").hidden).toBe(true);
  h.run(`currentState = ${JSON.stringify(homeState("paired", "complete"))}; renderVoiceTest()`);
  expect(h.node("complete-setup").hidden).toBe(false);
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    return jsonResponse({ status: "complete" }, true, 202);
  };
  await h.node("complete-setup").handlers.click();
  expect(h.calls.map(call => call.url)).toEqual(["/peer/complete"]);
  expect(h.node("complete-view").hidden).toBe(false);
});

test("Wi-Fi scan exposes safe network choices and restores scan control", async () => {
  const h = harness();
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    return jsonResponse({ networks: [{ ssid: "Home Wi-Fi" }] });
  };
  await h.run("scanNetworks()");
  expect(h.node("scan-again").disabled).toBe(false);
  expect(h.node("networks").children).toHaveLength(1);
  h.node("networks").children[0].handlers.click();
  expect(h.node("ssid").value).toBe("Home Wi-Fi");
  expect(h.node("work-indicator").hidden).toBe(true);
});

test("settings candidate retains deployed private schema field without an NFC control", () => {
  const h = harness();
  h.run(`currentSettings = {
    revision: 3, timezone: "UTC", recording_mode: "tap_review", after_listening: "play_only",
    max_recording_seconds: 60, ringtone_id: "ding_dong", master_volume_percent: 50,
    arrival_signal: "ring_and_lamp", quiet_hours: {enabled:true,start:"22:00",end:"07:00"},
    nfc_confirmation_beep: true
  }`);
  h.run('document.querySelector("[name=\\"recording_mode\\"]:checked").value = "tap_review"; document.querySelector("[name=\\"after_listening\\"]:checked").value = "play_only"');
  h.node("timezone").value = "UTC";
  h.node("max-recording").value = "60";
  h.node("ringtone").value = "ding_dong";
  h.node("master-volume").value = "50";
  h.node("arrival-signal").value = "ring_and_lamp";
  h.node("quiet-enabled").checked = true;
  h.node("quiet-start").value = "22:00";
  h.node("quiet-end").value = "07:00";
  const candidate = h.run("settingsCandidate()");
  expect(candidate.nfc_confirmation_beep).toBe(true);
  expect(candidate.recording_mode).toBe("tap_review");
  expect(fs.readFileSync(`${__dirname}/../messagebox/onboarding/static/index.html`, "utf8")).not.toContain("nfc-beep");
});

test("recently played renders voice state and queues once from an explicit click", async () => {
  const h = harness();
  h.run("loadActivity = async () => {};");
  const list = h.run(`activityMessageList([{
    sender: "Family box", chat: "Family box", ts: 1000, dur: 3,
    media_kind: "voice_message", available: true, queued: false, token: "opaque-token"
  }], "played")`);
  const row = list.children[0];
  expect(row.children[0].children[0].textContent).toBe("Voice message · Family box · Family box");
  expect(row.children[1].src).toBe("/audio/opaque-token?played=1");
  const button = row.children[2].children[0];
  await button.handlers.click();
  expect(button.disabled).toBe(true);
  expect(h.calls.at(-1).url).toBe("/api/requeue?f=opaque-token");
  expect(h.calls.at(-1).options.method).toBe("POST");
});

test("foreground Settings and Activity loads win coalescing during an active poll", async () => {
  for (const route of ["settings", "activity"]) {
    const h = harness();
    h.context.location.hash = `#${route}`;
    const first = deferred();
    const second = deferred();
    h.context.fetch = (url, options) => {
      h.calls.push({ url, options });
      if (url === "/api/state") {
        if (h.calls.filter(call => call.url === url).length === 1) return first.promise;
        return second.promise;
      }
      if (url === "/api/peer") return jsonResponse({ peer: { status: "paired", peer_label: "Family" }, voice_test: { status: "complete", peer_label: "Family", proof: { received: true, played: true, replied: true } }, health: { peer: "reachable" } });
      if (url === "/api/settings") return jsonResponse(settingsPayload());
      if (url === "/api/data") return jsonResponse(activityPayload());
      return jsonResponse({});
    };
    h.context.location.hash = `#${route}`;
    const poll = h.run("loadState({background: true})");
    const foreground = h.node(`nav-${route}`).handlers.click();
    first.resolve(jsonResponse(runtimeState()));
    second.resolve(jsonResponse(runtimeState()));
    await Promise.all([poll, foreground]);
    await new Promise(resolve => setTimeout(resolve, 0));
    await new Promise(resolve => setTimeout(resolve, 0));
    const expected = route === "settings" ? "/api/settings" : "/api/data";
    expect(h.calls.map(call => call.url)).toContain(expected);
  }
});

test("passive polls preserve unsaved settings and activity audio DOM", async () => {
  const h = harness();
  h.context.location.hash = "#settings";
  h.run(`currentState = ${JSON.stringify(runtimeState())}; currentSettings = {revision: 7}`);
  h.node("timezone").value = "Unsaved/Time_Zone";
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    if (url === "/api/state") return jsonResponse(runtimeState());
    if (url === "/api/peer") return jsonResponse({ peer: { status: "paired", peer_label: "Family" }, voice_test: { status: "complete", peer_label: "Family", proof: { received: true, played: true, replied: true } }, health: { peer: "reachable" } });
    throw new Error(`unexpected route-entry load: ${url}`);
  };
  await h.run("loadState({background: true})");
  expect(h.node("timezone").value).toBe("Unsaved/Time_Zone");
  expect(h.calls.map(call => call.url)).not.toContain("/api/settings");

  h.context.location.hash = "#activity";
  const existingAudio = h.node("activity-queue").children;
  await h.run("loadState({background: true})");
  expect(h.node("activity-queue").children).toBe(existingAudio);
  expect(h.calls.map(call => call.url)).not.toContain("/api/data");
});

test("join text and hash survive a passive state poll", async () => {
  const h = harness();
  h.context.location.hash = "#join";
  h.node("pairing-phrase-input").value = "BBP1.keep-typing";
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    if (url === "/api/state") return jsonResponse(homeState());
    return jsonResponse({});
  };
  await h.run("loadState({background: true})");
  expect(h.context.location.hash).toBe("#join");
  expect(h.node("join-view").hidden).toBe(false);
  expect(h.node("pairing-phrase-input").value).toBe("BBP1.keep-typing");
});

test("replacement or expired offer clears retained phrase and DOM", () => {
  const h = harness();
  h.run('currentOfferPhrase = "BBP1.old"; currentOfferId = "old-id";');
  h.node("pairing-phrase").textContent = "BBP1.old";
  h.run(`currentState = ${JSON.stringify(homeState("offer"))}; currentState.peer.offer_id = "new-id"; syncOfferState()`);
  expect(h.run("currentOfferPhrase")).toBe(null);
  expect(h.run("currentOfferId")).toBe(null);
  expect(h.node("pairing-phrase").textContent).toBe("");

  h.run('currentOfferPhrase = "BBP1.old"; currentOfferId = "old-id";');
  h.node("pairing-phrase").textContent = "BBP1.old";
  h.run(`currentState = ${JSON.stringify(homeState())}; syncOfferState()`);
  expect(h.run("currentOfferPhrase")).toBe(null);
  expect(h.node("pairing-phrase").textContent).toBe("");
});

test("Home recomputes setup from the authoritative peer detail snapshot", async () => {
  const h = harness();
  h.context.location.hash = "#home";
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    if (url === "/api/state") return jsonResponse(runtimeState());
    if (url === "/api/peer") return jsonResponse({
      peer: { status: "unpaired", peer_label: null },
      voice_test: { status: "unpaired", peer_label: null, proof: { received: false, played: false, replied: false } },
      health: { peer: "unpaired" },
    });
    return jsonResponse({});
  };
  await h.run("loadState({background: true})");
  expect(h.run("currentState.setup.peer")).toBe("attention");
  expect(h.run("currentState.setup.voice_test")).toBe("attention");
  expect(h.node("home-attention").hidden).toBe(false);
  expect(h.node("home-summary").textContent).not.toContain("Connected and set up");
});

test("Back home remains home after subsequent peer polling", async () => {
  const h = harness();
  h.run(`currentState = ${JSON.stringify(runtimeState())}; currentState.peer = {status:"paired",peer_label:"Family"};`);
  h.context.location.hash = "#voice-test";
  h.node("finish-setup").handlers.click();
  expect(h.context.location.hash).toBe("#home");
  expect(h.node("home-view").hidden).toBe(false);
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    if (url === "/api/state") return jsonResponse(runtimeState());
    if (url === "/api/peer") return jsonResponse({ peer: { status: "paired", peer_label: "Family" }, voice_test: { status: "complete", peer_label: "Family", proof: { received: true, played: true, replied: true } }, health: { peer: "reachable" } });
    return jsonResponse({});
  };
  await h.run("loadState({background: true})");
  expect(h.node("home-view").hidden).toBe(false);
  expect(h.node("voice-success-view").hidden).toBe(true);
});

test("unpair uses the fixed mutation and returns to unpaired state", async () => {
  const h = harness();
  h.run(`currentState = ${JSON.stringify(homeState("paired", "complete"))}; renderPeerManager()`);
  h.context.fetch = async (url, options) => {
    h.calls.push({ url, options });
    if (url === "/peer/unpair") return jsonResponse({ status: "unpaired", peer_label: null });
    if (url === "/api/state") return jsonResponse(homeState());
    return jsonResponse({});
  };
  await h.node("unpair-peer").handlers.click();
  expect(h.calls.map(call => call.url)).toEqual(["/peer/unpair", "/api/state"]);
  expect(h.node("peer-view").hidden).toBe(false);
  expect(h.node("peer-status").textContent).toBe("No peer box is paired.");
});
