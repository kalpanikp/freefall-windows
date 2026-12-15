// Freefall for Windows: the window. All state comes from Python (ff.update);
// every action goes through window.pywebview.api.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const api = () => window.pywebview.api;

const STATUS = {
  starting: "Starting", connecting: "Connecting to the brain", ready: "Ready",
  listening: "Listening", working: "Working", stopped: "Stopped", error: "Needs attention",
};
const LANGS = [["auto", "Detect"], ["en", "English"], ["hi", "Hindi"], ["es", "Spanish"], ["fr", "French"], ["de", "German"],
  ["pt-BR", "Portuguese"], ["ar", "Arabic"], ["zh", "Chinese"], ["ja", "Japanese"], ["ko", "Korean"], ["ru", "Russian"]];
const KEY_NAMES = { openrouter: "OpenRouter", anthropic: "Anthropic", openai: "OpenAI", gemini: "Gemini", deepseek: "DeepSeek" };

let S = null;          // last state from Python
let O = null;          // options (models, hotkeys ...)
let feedCount = -1;
let confirmTimer = null;
let obStep = 0;
let obModel = null;

const ff = (window.ff = {
  update(state) { S = state; render(); },
  shown() { if (O) loadApps(); setTimeout(() => $("#text").focus(), 50); },
});

// ---------------------------------------------------------------- render
function render() {
  if (!S) return;
  const s = S.settings;
  $("#app").dataset.mode = s.mode;

  const chip = $("#status");
  chip.dataset.s = S.status;
  let label = STATUS[S.status] || S.status;
  if (S.status === "working" && S.label) label = S.label;
  $("span", chip).textContent = label;

  $$(".modes button").forEach(b => b.setAttribute("aria-checked", String(b.dataset.mode === s.mode)));

  const sc = $("#scope");
  if (document.activeElement !== sc) {
    if (s.private_app && ![...sc.options].some(o => o.value === s.private_app)) {
      sc.add(new Option(`${s.private_app} only`, s.private_app));
    }
    sc.value = s.private_app || "";
  }

  // notice
  const n = $("#notice");
  if (S.notice) {
    n.hidden = false; n.dataset.k = S.notice.kind; $("span", n).textContent = S.notice.text;
  } else n.hidden = true;

  // feed
  if (S.feed.length + (S.feed.length ? S.feed[S.feed.length - 1].text.length * 1000 : 0) !== feedCount) {
    feedCount = S.feed.length + (S.feed.length ? S.feed[S.feed.length - 1].text.length * 1000 : 0);
    const f = $("#feed");
    f.replaceChildren(...S.feed.map(m => {
      const d = document.createElement("div");
      d.className = "msg " + m.who + (m.partial ? " partial" : ""); d.textContent = m.text; return d;
    }));
    f.scrollTop = f.scrollHeight;
    if (!$("#onboard").hidden) {
      const mini = $("#obDryFeed");
      mini.replaceChildren(...S.feed.slice(-8).map(m => {
        const d = document.createElement("div"); d.className = "msg " + m.who; d.textContent = m.text; return d;
      }));
      mini.scrollTop = mini.scrollHeight;
    }
  }

  // confirm
  const c = $("#confirm");
  if (S.confirm) {
    if (c.hidden || c.dataset.id !== S.confirm.id) {
      c.hidden = false; c.dataset.id = S.confirm.id;
      $("#confirmText").textContent = S.confirm.summary;
      startCountdown(S.confirm.deadline);
      $("#approve").focus();
    }
  } else { c.hidden = true; clearInterval(confirmTimer); }

  // talk / live / stop
  const talk = $("#talk"), live = s.voice_mode === "live";
  talk.classList.toggle("on", S.talking);
  talk.classList.toggle("live", S.live);
  talk.classList.toggle("typing", S.live && S.typing);
  talk.classList.toggle("pending", S.live_pending);
  $(".t", talk).textContent = live
    ? (S.live ? (S.typing ? "Typing — Ctrl+D to talk" : "Live — just talk") : (S.live_pending ? "Starting Live…" : "Start Live"))
    : (S.talking ? "Listening… release to send" : "Hold to talk");
  $("#stop").classList.toggle("live", ["working", "listening"].includes(S.status) || !!S.confirm || S.live);
  $("#hint").innerHTML = live
    ? `${keys(s.hotkey)} Live on/off · <kbd>Ctrl</kbd>+<kbd>D</kbd> type · <kbd>Esc</kbd><kbd>Esc</kbd> stop`
    : `Hold ${keys(s.hotkey)} anywhere to talk · <kbd>Esc</kbd> twice stops`;
  const tm = $("#timing");
  tm.hidden = S.timing_ms == null;
  if (S.timing_ms != null) tm.innerHTML = `Last request: first action <b>${S.timing_ms.toLocaleString()} ms</b> after you finished`;
  if (S.typing && document.activeElement !== $("#text")) $("#text").focus();

  renderSettings();

  if (!s.onboarded && $("#onboard").hidden && O) showOnboarding();
}

function keys(spec) {
  return spec.split("+").map(k => `<kbd>${k.length > 2 ? k[0].toUpperCase() + k.slice(1) : k.toUpperCase()}</kbd>`).join("+");
}

function startCountdown(deadline) {
  clearInterval(confirmTimer);
  const total = Math.max(1, deadline - Date.now() / 1000);
  const tick = () => {
    const left = Math.max(0, deadline - Date.now() / 1000);
    $("#confirmBar").style.transform = `scaleX(${left / total})`;
  };
  tick(); confirmTimer = setInterval(tick, 200);
}

function fillSelect(sel, items, value) {
  if (sel.dataset.filled !== "1") {
    sel.replaceChildren(...items.map(([v, t]) => new Option(t, v)));
    sel.dataset.filled = "1";
  }
  if (document.activeElement !== sel && value !== undefined) sel.value = value;
}

function renderSettings() {
  if (!O || !S) return;
  const s = S.settings;
  const models = O.models.map(m => [m.id, m.label]).concat([["custom", "Custom model…"]]);
  const known = O.models.some(m => m.id === s.provider);
  fillSelect($("#provider"), models, known ? s.provider : "custom");
  const pc = $("#providerCustom");
  pc.hidden = known;
  if (!known && document.activeElement !== pc) pc.value = s.provider;
  const m = O.models.find(x => x.id === s.provider);
  $("#providerNote").textContent = m ? m.note : "Any vendor:model the brain knows: ollama:, lmstudio:, vllm:, vercel:, gemini:, openai:, deepseek:.";

  fillSelect($("#decider"), O.deciders.map(d => [d.id, d.label]), s.decider);
  fillSelect($("#stt"), O.speech.map(d => [d.id, d.label]), s.stt);
  fillSelect($("#lang"), LANGS, s.stt_language || "auto");
  fillSelect($("#hotkey"), O.hotkeys.map(h => [h, h.split("+").map(cap).join(" + ")]), s.hotkey);
  fillSelect($("#obHotkey"), O.hotkeys.map(h => [h, h.split("+").map(cap).join(" + ")]), s.hotkey);
  $("#speak").checked = s.speak_replies;
  $$("#voiceMode button").forEach(b => b.classList.toggle("on", b.dataset.v === s.voice_mode));
  $$("#actionSpeed button").forEach(b => b.classList.toggle("on", b.dataset.v === s.action_speed));
  $("#liveModelField").hidden = s.voice_mode !== "live";
  $("#sttField").hidden = s.voice_mode === "live";
  fillSelect($("#liveModel"), O.live_models.map(m => [m.id, m.label]), s.live_model);
  const lm = O.live_models.find(m => m.id === s.live_model);
  $("#liveNote").textContent = lm ? lm.note : "";
  const ins = $("#instructions");
  if (document.activeElement !== ins) ins.value = s.instructions || "";
  $("#companion").checked = s.show_companion;
  $("#autostart").checked = s.start_with_windows;
  const local = O.speech.find(x => x.id === s.stt);
  $("#speechModelRow").hidden = !(local && local.local);
  $("#keyStore").textContent = S.keys_persistent ? "saved in Windows Credential Manager" : "kept until Freefall quits";

  const box = $("#keys");
  if (box.dataset.built !== "1") {
    box.replaceChildren(...Object.keys(KEY_NAMES).map(v => {
      const row = document.createElement("div"); row.className = "key"; row.dataset.v = v;
      row.innerHTML = `<span><i></i>${KEY_NAMES[v]}</span><input type="password" spellcheck="false" placeholder="Not set" title="Paste a key and Save. Save with the box empty to remove it."><button class="secondary small">Save</button>`;
      $("button", row).onclick = async () => {
        const inp = $("input", row);
        await api().set_key(v, inp.value); inp.value = "";
      };
      return row;
    }));
    box.dataset.built = "1";
  }
  $$(".key", box).forEach(row => {
    const v = row.dataset.v;
    row.classList.toggle("set", !!S.keys[v]);
    row.classList.toggle("need", S.keys_missing.includes(v));
    const inp = $("input", row);
    inp.placeholder = S.keys[v] ? "Saved ••••••••" : (S.keys_missing.includes(v) ? "Needed for your model" : "Not set");
  });
}
const cap = k => (k.length > 2 ? k[0].toUpperCase() + k.slice(1) : k.toUpperCase());

// ---------------------------------------------------------------- events
function wire() {
  $$(".tabs button").forEach(b => b.onclick = () => {
    $$(".tabs button").forEach(x => x.classList.toggle("on", x === b));
    $$(".view").forEach(v => (v.hidden = v.id !== b.dataset.tab));
  });

  $$(".modes button").forEach(b => b.onclick = () => {
    const mode = b.dataset.mode;
    if (mode === S.settings.mode) return;
    if (mode === "drive") return openDrive();
    if (mode === "background" && !S.settings.private_app) {
      flash("Background mode works inside one app. Pick it under Sharing first.");
    }
    api().set_mode(mode, false, null);
  });

  $("#scope").onchange = e => api().apply({ private_app: e.target.value });
  $("#refreshApps").onclick = loadApps;

  $("#composer").onsubmit = async e => {
    e.preventDefault();
    const t = $("#text");
    const text = t.value.trim(); if (!text) return;
    if (await api().send_text(text)) { t.value = ""; grow(t); }
  };
  const t = $("#text");
  t.oninput = () => grow(t);
  t.onkeydown = e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#composer").requestSubmit(); } };

  const talk = $("#talk");
  let holding = false;
  const isLive = () => S && S.settings.voice_mode === "live";
  const down = e => {
    e.preventDefault();
    if (isLive()) { api().toggle_live(); return; }
    holding = true; api().talk_start();
  };
  const up = () => { if (holding) { holding = false; api().talk_end(); } };
  talk.addEventListener("pointerdown", down);
  window.addEventListener("pointerup", up);
  talk.addEventListener("pointercancel", up);

  $("#stop").onclick = () => api().stop();
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !$("#driveModal").hidden) closeDrive();
    if (e.ctrlKey && (e.key === "d" || e.key === "D") && S && S.live) { e.preventDefault(); api().toggle_typing(); }
  });
  $$("#voiceMode button").forEach(b => b.onclick = () => api().apply({ voice_mode: b.dataset.v }));
  $$("#actionSpeed button").forEach(b => b.onclick = () => api().apply({ action_speed: b.dataset.v }));
  $("#liveModel").onchange = e => api().apply({ live_model: e.target.value });
  $("#instructions").onchange = e => api().apply({ instructions: e.target.value });

  $("#approve").onclick = () => api().confirm($("#confirm").dataset.id, true);
  $("#deny").onclick = () => api().confirm($("#confirm").dataset.id, false);
  $("button", $("#notice")).onclick = () => api().dismiss_notice();

  // settings
  $("#provider").onchange = e => {
    if (e.target.value === "custom") { $("#providerCustom").hidden = false; $("#providerCustom").focus(); return; }
    api().apply({ provider: e.target.value });
  };
  $("#providerCustom").onchange = e => { if (e.target.value.includes(":")) api().apply({ provider: e.target.value.trim() }); };
  $("#decider").onchange = e => api().apply({ decider: e.target.value });
  $("#stt").onchange = e => api().apply({ stt: e.target.value });
  $("#lang").onchange = e => api().apply({ stt_language: e.target.value });
  $("#hotkey").onchange = e => api().apply({ hotkey: e.target.value });
  $("#speak").onchange = e => api().apply({ speak_replies: e.target.checked });
  $("#companion").onchange = e => api().apply({ show_companion: e.target.checked });
  $("#autostart").onchange = e => api().apply({ start_with_windows: e.target.checked });
  $("#openLogs").onclick = () => api().open_logs();
  $("#rerunOnboarding").onclick = () => { obStep = 0; showOnboarding(); };
  $("#installSpeech").onclick = async () => {
    $("#speechModelState").textContent = "Downloading… this can take a few minutes.";
    const r = await api().install_speech(S.settings.stt);
    $("#speechModelState").textContent = r.ok ? "Installed." : ("Failed: " + r.error);
  };
  $$("a[data-href]").forEach(a => a.onclick = e => { e.preventDefault(); api().open_url(a.dataset.href); });

  // drive consent
  $$("#driveModal input").forEach(i => i.onchange = () => {
    $("#driveOk").disabled = !$$("#driveModal input").every(x => x.checked);
  });
  $("#driveCancel").onclick = closeDrive;
  $("#driveOk").onclick = () => { closeDrive(); api().set_mode("drive", true, null); };

  wireOnboarding();
}

function grow(t) { t.style.height = "auto"; t.style.height = Math.min(120, t.scrollHeight) + "px"; }
function flash(text) { if (S) { S.notice = { kind: "warn", text }; render(); } }

function openDrive() {
  $$("#driveModal input").forEach(i => (i.checked = false));
  $("#driveOk").disabled = true;
  $("#driveModal").hidden = false;
}
function closeDrive() { $("#driveModal").hidden = true; }

async function loadApps() {
  const apps = await api().apps();
  const sc = $("#scope");
  const cur = S ? S.settings.private_app : "";
  sc.replaceChildren(new Option("Full screen", ""), ...apps.map(a => new Option(`${a.name} only — ${a.title}`, a.name)));
  if (cur && !apps.some(a => a.name.toLowerCase() === cur.toLowerCase())) sc.add(new Option(`${cur} only (not running)`, cur));
  sc.value = cur || "";
}

// ---------------------------------------------------------------- onboarding
function showOnboarding() {
  $("#onboard").hidden = false;
  goStep(obStep);
}
function goStep(i) {
  obStep = Math.max(0, Math.min(4, i));
  $$(".step").forEach(s => s.classList.toggle("on", +s.dataset.step === obStep));
  $$(".steps i").forEach((d, k) => d.classList.toggle("on", k <= obStep));
  if (obStep === 2) buildModelChoices();
}
function buildModelChoices() {
  const box = $("#obModels");
  obModel = obModel || O.models.find(m => m.id === S.settings.provider) || O.models[0];
  box.replaceChildren(...O.models.map(m => {
    const b = document.createElement("button");
    b.className = "choice" + (m.id === obModel.id ? " on" : "");
    b.innerHTML = `<b></b><small></small>`;
    $("b", b).textContent = m.label; $("small", b).textContent = m.note;
    b.onclick = () => { obModel = m; buildModelChoices(); };
    return b;
  }));
  const needs = obModel.key && !S.keys[obModel.key];
  $("#obKeyField").hidden = !needs;
  if (needs) $("#obKeyLabel").textContent = `${KEY_NAMES[obModel.key]} API key`;
  // Live runs on Gemini: ask for the Google key unless the planner's key is it.
  const liveNeeds = S.settings.voice_mode === "live" && obModel.id !== "fake:demo"
    && !S.keys.gemini && obModel.key !== "gemini";
  $("#obLiveKeyField").hidden = !liveNeeds;
}
function wireOnboarding() {
  $$("[data-next]").forEach(b => b.onclick = () => goStep(obStep + 1));
  $$("[data-back]").forEach(b => b.onclick = () => goStep(obStep - 1));
  $("#obModelNext").onclick = async () => {
    const key = $("#obKey").value.trim();
    if (obModel.key && !S.keys[obModel.key] && !key) { $("#obKey").focus(); return; }
    if (key) { await api().set_key(obModel.key, key); $("#obKey").value = ""; }
    const lk = $("#obLiveKey").value.trim();
    if (lk) { await api().set_key("gemini", lk); $("#obLiveKey").value = ""; }
    // The demo has no live model: it uses push to talk.
    const extra = obModel.id === "fake:demo" ? { voice_mode: "push" } : {};
    await api().apply({ provider: obModel.id, ...extra });
    goStep(3);
  };
  $("#obUsePush").onclick = async e => { e.preventDefault(); await api().apply({ voice_mode: "push" }); buildModelChoices(); };
  $("#obHotkey").onchange = e => api().apply({ hotkey: e.target.value });
  $("#obMicTest").onclick = async () => {
    $("#obMicResult").textContent = "Listening for 2 seconds…";
    $("#obMicLevel").style.width = "0";
    const r = await api().mic_test();
    if (!r.ok) { $("#obMicResult").textContent = "Microphone not available: " + (r.error || "no audio"); return; }
    $("#obMicLevel").style.width = Math.round(Math.min(1, r.peak * 2) * 100) + "%";
    $("#obMicResult").textContent = r.heard ? "Heard you clearly." : "Very quiet. Check the microphone in Windows Sound settings.";
  };
  $("#obDry").onclick = async () => {
    if (S.settings.mode !== "dry-run") await api().set_mode("dry-run", false, null);
    await waitReady();
    api().send_text("Show me a dry run: find where you would click to open Settings on this screen.");
  };
  $("#obDone").onclick = async () => { await api().apply({ onboarded: true }); $("#onboard").hidden = true; };
}
function waitReady() {
  return new Promise(res => {
    const t0 = Date.now();
    const iv = setInterval(() => {
      if ((S && S.status === "ready") || Date.now() - t0 > 15000) { clearInterval(iv); res(); }
    }, 150);
  });
}

// ---------------------------------------------------------------- start
async function boot() {
  wire();
  O = await api().options();
  ff.update(await api().state());
  loadApps();
}
if (window.pywebview && window.pywebview.api) boot();
else window.addEventListener("pywebviewready", boot);
