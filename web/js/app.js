// Wires the page together: WebSocket events in, user actions out.
import { marked } from "marked";
import DOMPurify from "dompurify";
import { Avatar } from "./avatar.js";
import { SpeechPlayer } from "./audio.js";
import { PushToTalk, blobToBase64 } from "./mic.js";
import { PictureTray, imageFiles, thumbnails } from "./pictures.js";

const $ = (id) => document.getElementById(id);
const els = {
  ready: $("ready"), readyLabel: $("ready-label"), caption: $("caption"),
  briefTitle: $("brief-title"), briefBody: $("brief-body"), history: $("history"),
  messages: $("messages"), form: $("ask-form"), input: $("ask-input"),
  askClaude: $("ask-claude"), stop: $("stop"), persona: $("persona-name"), mic: $("mic"),
  note: $("avatar-note"), readyKey: $("ready-key"), briefKeyHint: $("brief-key-hint"),
  sttDot: $("dot-stt"),
};

// ---- avatar + speech ---------------------------------------------------------

// The desktop window (desktop/, loads ?desktop) shows only the avatar and
// caps idle drawing to save GPU; ?fps=N overrides the cap (0 = no cap).
const params = new URLSearchParams(location.search);
const DESKTOP = params.has("desktop");
const idleFps = params.has("fps") ? Number(params.get("fps")) || 0 : DESKTOP ? 30 : 0;

const avatar = new Avatar($("avatar"), { idleFps });
avatar.load("models/avatar.vrm").then(sendAvatarInfo, (err) => {
  console.warn(err);
  els.note.hidden = false;
  els.note.textContent =
    "No avatar yet: save a .vrm file as web/models/avatar.vrm and reload (see web/models/README.md).";
});

// The face holds its mood for the whole reply, including the gaps while the
// next sentence is still being made, and settles back to neutral a moment
// after the last sentence (or right after an interruption).
const RELAX_AFTER_MS = 1500;
let relaxTimer = null;
let morePending = false; // the server hasn't said "speech_done" for this reply yet
function holdMood() { clearTimeout(relaxTimer); relaxTimer = null; }
function relaxSoon(ms = RELAX_AFTER_MS) {
  holdMood();
  relaxTimer = setTimeout(() => avatar.setExpression("neutral"), ms);
}

// Face tuner previews. "Talking" moves the mouth in a speech-like rhythm so
// the talking strength can be judged against lip sync without real audio.
const PREVIEW_IDLE_MS = 120000;
let previewTimer = null;
let previewWobble = null;
function previewTalking(on) {
  if (on && !previewWobble) {
    const t0 = performance.now();
    // Syllable-like opening, stepping through the vowel shapes so the
    // talking face can be judged against each of them.
    const order = ["aa", "ih", "ou", "ee", "oh"];
    previewWobble = setInterval(() => {
      const t = (performance.now() - t0) / 1000;
      avatar.mouth = Math.max(0, Math.sin(t * 17)) * (0.55 + 0.45 * Math.sin(t * 4.1));
      const now = order[Math.floor((t * 17) / (2 * Math.PI)) % order.length];
      avatar.mouthShape = Object.fromEntries(order.map((s) => [s, s === now ? 1 : 0]));
    }, 33);
  } else if (!on) {
    stopWobble();
  }
  avatar.talking = !!on;
}
function stopWobble() {
  if (!previewWobble) return;
  clearInterval(previewWobble);
  previewWobble = null;
  avatar.mouth = 0;
}
function endPreview() {
  clearTimeout(previewTimer);
  previewTimer = null;
  if (player.busy) return; // real speech took over; its own face stays
  previewTalking(false);
  avatar.setExpression("neutral");
}

const player = new SpeechPlayer({
  onLevel: (v, shape) => { avatar.mouth = v; avatar.mouthShape = shape; },
  onSentence: (text) => {
    stopWobble(); // a face preview was running: real lip sync takes over
    clearTimeout(previewTimer);
    holdMood();
    avatar.talking = true;
    els.caption.textContent = text;
    // While live notes run, her own voice must stay out of the transcript.
    if (liveOn) send({ type: "speaking", on: true, text });
  },
  onIdle: () => {
    if (liveOn) send({ type: "speaking", on: false });
    els.caption.textContent = "";
    avatar.mouth = 0;
    if (morePending) return; // just a gap between sentences: keep the talking face
    avatar.talking = false;
    relaxSoon();
  },
});

// ---- key hints -----------------------------------------------------------------

// The browser page uses its own keys (hold V, Space). The desktop window uses
// global hotkeys instead, which differ per PC (settings.json "hotkeys", or a
// fallback when another app holds one), so desktop/main.js sends the ones that
// registered and the hints follow them.
let hints = {};
let defaultPlaceholder = els.input.placeholder; // while no picture is waiting
function showHints(keys) {
  const talk = keys.talk ? `${keys.talk} to talk` : null;
  hints = {
    retry: keys.hold ? `Hold ${keys.talk} a little longer and try again?` : "Try again?",
  };
  els.readyKey.textContent = keys.brief ?? "";
  els.readyKey.hidden = !keys.brief;
  els.briefKeyHint.textContent = keys.brief ? `or press ${keys.brief}` : "or use the tray menu";
  els.sttDot.title = `Speech input (Whisper)${talk ? `: ${keys.hold ? "hold " : ""}${talk}` : ""}`;
  els.mic.title = "Click to talk; click again or pause to send"
    + (talk ? ` (or ${keys.hold ? "hold " : ""}${talk})` : "");
  els.input.placeholder = talk ? `Type, or ${keys.hold ? "hold " : ""}${talk}…` : "Type a question…";
  defaultPlaceholder = els.input.placeholder;
}
// Until the desktop shell says which hotkeys it got, show none rather than
// keys that do nothing there.
showHints(DESKTOP ? {} : { talk: "V", hold: true, brief: "Space" });

// ---- connection ----------------------------------------------------------------

let ws;
let readyId = null;
let liveOn = false; // live notes running
let newestId = null; // newest brief, read or not
const replies = new Map(); // reply id -> chat bubble

function connect() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => { setDot("dot-link", true); sendAvatarInfo(); };
  ws.onclose = () => { setDot("dot-link", false); setTimeout(connect, 2000); };
  ws.onmessage = (e) => handle(JSON.parse(e.data));
}
const send = (msg) => ws?.readyState === WebSocket.OPEN && ws.send(JSON.stringify(msg));
// The face tuner lists which expressions this model has.
function sendAvatarInfo() {
  if (avatar.vrm) send({ type: "avatar_info", expressions: avatar.expressionNames() });
}

const handlers = {
  status(e) {
    els.persona.textContent = e.persona;
    document.title = `${e.persona} · Desk Secretary`;
    setDot("dot-model", e.model);
    setDot("dot-tts", e.tts);
    setDot("dot-stt", e.stt);
    els.mic.disabled = !e.stt;
  },
  briefs(e) {
    readyId = e.ready;
    newestId = e.briefs[0]?.id ?? null;
    els.ready.hidden = !readyId;
    if (readyId) {
      const b = e.briefs.find((x) => x.id === readyId);
      els.readyLabel.textContent = `${b.sample ? "Sample " : ""}${cap(b.type)} brief ready`;
    }
    els.history.replaceChildren(new Option("History", ""),
      ...e.briefs.map((b) => new Option(`${b.date} ${b.type}${b.sample ? " (sample)" : ""}${b.handled ? "" : " (new)"}`, b.id)));
  },
  readout(e) {
    const b = e.brief;
    els.briefTitle.textContent = `${cap(b.type)} brief · ${b.date}`;
    if (b.sample) {
      const tag = document.createElement("span");
      tag.className = "sample-tag";
      tag.textContent = "SAMPLE";
      tag.title = "Made-up data for testing";
      els.briefTitle.append(" ", tag);
    }
    // Brief content includes email text, so treat it as untrusted HTML.
    els.briefBody.innerHTML = DOMPurify.sanitize(marked.parse(b.display));
    setBriefHidden(false, false); // show it while she reads it; the saved choice stays
    addMessage("note", `Reading the ${b.type} brief`);
  },
  say(e) { player.enqueue(e.text, e.audio, e.visemes); },
  // Lip sync settings from the face tuner.
  lip_sync(e) { avatar.lipSync = { strength: e.strength, shapes: e.shapes }; },
  expression(e) {
    holdMood();
    morePending = true;
    avatar.setFaces(e.faces, e.talk_faces);
  },
  // The face tuner (tune.html) showing a face it hasn't saved yet.
  face_preview(e) {
    if (player.busy) return; // she's really speaking: don't fight her face
    holdMood();
    avatar.setFaces(e.faces, e.talk_faces);
    previewTalking(e.talking);
    clearTimeout(previewTimer);
    previewTimer = setTimeout(endPreview, PREVIEW_IDLE_MS); // tuner closed without saying so
  },
  face_preview_end() { endPreview(); },
  speech_done() {
    morePending = false;
    if (!player.busy) { avatar.talking = false; relaxSoon(); }
  },
  // Replies carry an id, so a reply that was interrupted can still be closed out
  // even if a newer one has already started.
  reply_start(e) { replies.set(e.id, addMessage("her", "…")); },
  reply_token(e) {
    const el = replies.get(e.id);
    if (!el) return;
    el.dataset.text = (el.dataset.text || "") + e.text;
    el.textContent = el.dataset.text;
    scrollChat();
  },
  reply_end(e) {
    const el = replies.get(e.id);
    if (el) el.textContent = e.text;
    replies.delete(e.id);
  },
  transcript(e) {
    const el = pendingVoice ?? (e.text ? addMessage("you", "") : null);
    pendingVoice = null;
    if (!el) return;
    if (e.text) {
      el.className = "you";
      el.textContent = e.text;
      if (el.pictures?.length) el.prepend(thumbnails(el.pictures));
      if (DESKTOP) flash(`You: ${e.text}`);
    } else {
      el.className = "note";
      el.textContent = `Didn't catch that. ${hints.retry}`;
      if (el.pictures?.length) pictures.restore(el.pictures); // keep them for the retry
      if (DESKTOP) flash("Didn't catch that. Try again?");
    }
  },
  escalated(e) { addMessage("note", `Saved for Claude (${e.id}): “${e.question}”`); },
  calendar_added(e) { addMessage("note", `Added to your calendar: “${e.title}”`); },
  calendar_removed(e) { addMessage("note", `Removed from your calendar: “${e.title}”`); },
  error(e) { addMessage("note", `⚠ ${e.message}`); },
  live_notes(e) {
    const was = liveOn;
    liveOn = e.on;
    setDot("dot-live", e.on);
    $("dot-live").title = e.on
      ? `Live notes on: ${e.page}. Click to stop`
      : "Live notes (off). Click to start";
    if (e.on && !was) addMessage("note", `Live notes on: ${e.page}`);
    else if (!e.on && was) addMessage("note", `Live notes stopped: ${e.lines} lines on ${e.page}`);
    shellApi?.setLive?.({ on: e.on, hidden: e.hidden });
  },
  notice(e) {
    addMessage("note", e.text);
    shellApi?.notify?.(e.text);
  },
};
function handle(e) { handlers[e.type]?.(e); }

// ---- user actions --------------------------------------------------------------

// ---- brief panel: hide/show -----------------------------------------------------

// Hiding the brief gives the chat the whole panel. The choice is remembered;
// a brief being read shows itself again.
const side = document.querySelector(".side");
const briefToggle = $("brief-toggle");

function setBriefHidden(hidden, remember = true) {
  side.classList.toggle("brief-hidden", hidden);
  briefToggle.textContent = hidden ? "Show" : "Hide";
  briefToggle.title = hidden ? "Show the brief" : "Hide the brief (more room for the chat)";
  briefToggle.setAttribute("aria-expanded", String(!hidden));
  if (!remember) return;
  try { localStorage.setItem("briefHidden", hidden ? "1" : ""); } catch { /* private mode */ }
}

briefToggle.addEventListener("click", () => setBriefHidden(!side.classList.contains("brief-hidden")));
try { setBriefHidden(localStorage.getItem("briefHidden") === "1", false); } catch { /* ignore */ }

function startBrief(id = readyId) {
  player.unlock();
  player.stop();
  send({ type: "start_brief", id });
}

function ask(text) {
  text = text.trim();
  if (!text && !pictures.count) return;
  player.unlock();
  player.stop();
  const images = pictures.take();
  const li = addMessage("you", text);
  if (images.length) li.prepend(thumbnails(images));
  send(images.length ? { type: "ask", text, images } : { type: "ask", text });
  els.input.value = "";
}

// ---- pictures ------------------------------------------------------------------

// Paste anywhere on the page, drop onto the chat panel, or use the picture button.
// A waiting picture goes with the next question, typed or spoken.
const pictures = new PictureTray($("pictures"), {
  onChange(n) {
    els.input.placeholder = n
      ? `Ask about ${n === 1 ? "the picture" : "the pictures"}…`
      : defaultPlaceholder;
    if (n) els.input.focus();
    scrollChat();
  },
  onError(message) { addMessage("note", `⚠ ${message}`); },
});

document.addEventListener("paste", (e) => {
  const files = imageFiles(e.clipboardData);
  if (!files.length) return; // plain text pastes as usual
  e.preventDefault();
  pictures.add(files);
});
// Without these, dropping a picture would open it in place of the page.
document.addEventListener("dragover", (e) => {
  if ([...(e.dataTransfer?.types ?? [])].includes("Files")) {
    e.preventDefault();
    side.classList.add("dropping");
  }
});
document.addEventListener("dragleave", (e) => {
  if (!e.relatedTarget) side.classList.remove("dropping");
});
document.addEventListener("drop", (e) => {
  side.classList.remove("dropping");
  const files = imageFiles(e.dataTransfer);
  if (!files.length && ![...(e.dataTransfer?.types ?? [])].includes("Files")) return;
  e.preventDefault();
  if (files.length) pictures.add(files);
  else addMessage("note", "⚠ Only pictures can be dropped here.");
});
const pictureFile = $("picture-file");
$("add-picture").addEventListener("click", () => pictureFile.click());
pictureFile.addEventListener("change", () => {
  pictures.add(imageFiles(pictureFile));
  pictureFile.value = "";
});

function stopTalking() {
  morePending = false;
  player.stop(); // its onIdle relaxes the face
  send({ type: "stop" });
}

// ---- push-to-talk ------------------------------------------------------------

let pendingVoice = null; // chat bubble waiting for its transcript

const ptt = new PushToTalk({
  onWaiting() { els.caption.textContent = "Starting microphone…"; },
  onStart(mode) {
    player.unlock();
    stopTalking(); // talking over her interrupts her, like a real conversation
    els.mic.classList.add("live");
    // Talking to her isn't part of the call: live notes leave it out.
    if (liveOn) send({ type: "push_to_talk", on: true });
    els.mic.setAttribute("aria-pressed", "true");
    els.caption.textContent = mode === "toggle"
      ? "Listening… (click the mic or pause to finish)"
      : "Listening…";
  },
  onStop() {
    if (liveOn) send({ type: "push_to_talk", on: false });
    els.mic.classList.remove("live");
    els.mic.setAttribute("aria-pressed", "false");
    if (els.caption.textContent.startsWith("Listening…")
        || els.caption.textContent === "Starting microphone…") {
      els.caption.textContent = "";
    }
  },
  async onClip(blob) {
    const images = pictures.take(); // a waiting picture goes with what you say
    pendingVoice = addMessage("you pending", "🎙 …");
    pendingVoice.pictures = images;
    const audio = await blobToBase64(blob);
    send(images.length ? { type: "voice", audio, images } : { type: "voice", audio });
  },
  onError(message) { addMessage("note", `⚠ ${message}`); },
});

// The mic button is a toggle: click to talk, click again (or just stop talking
// for a few seconds) to send. Holding V still works as push-to-talk.
els.mic.addEventListener("click", () => {
  if (!els.mic.disabled) ptt.toggle();
});
// Switching windows ends a held V (its keyup would never arrive). A toggled
// recording keeps going and ends on silence.
window.addEventListener("blur", () => { if (ptt.mode === "hold") ptt.release(); });

els.ready.addEventListener("click", () => startBrief());
els.history.addEventListener("change", () => {
  if (els.history.value) startBrief(els.history.value);
  els.history.value = "";
});
els.form.addEventListener("submit", (e) => { e.preventDefault(); ask(els.input.value); });
els.askClaude.addEventListener("click", () => {
  if (els.input.value.trim()) ask(`/claude ${els.input.value}`);
  else els.input.focus();
});
els.stop.addEventListener("click", stopTalking);
$("dot-live").addEventListener("click", () => {
  player.unlock();
  send({ type: "live_notes", action: liveOn ? "stop" : "start" });
});

// Space starts the waiting brief (or stops speech); Esc stops; hold V to talk.
// All ignored while typing in the question box.
document.addEventListener("keydown", (e) => {
  if (e.code === "KeyV" && e.target !== els.input && !els.mic.disabled) {
    e.preventDefault();
    if (!e.repeat) ptt.press();
    return;
  }
  if (e.target === els.input) {
    if (e.key === "Escape") stopTalking();
    return;
  }
  if (e.code === "Space") {
    e.preventDefault();
    if (player.busy) stopTalking();
    else if (readyId) startBrief();
    else els.input.focus();
  } else if (e.key === "Escape") {
    stopTalking();
  }
});

document.addEventListener("keyup", (e) => {
  if (e.code === "KeyV" && ptt.mode === "hold") ptt.release();
});

// ---- desktop window ----------------------------------------------------------

// window.desktopShell comes from desktop/preload.js; it's missing in a browser.
const shellApi = window.desktopShell;
if (shellApi) {
  // Clicks pass through the window except over something clickable. Electron
  // forwards mouse moves even while ignoring clicks, so this keeps up.
  let interactive = false;
  const setInteractive = (on) => {
    if (on !== interactive) shellApi.setInteractive((interactive = on));
  };
  document.addEventListener("mousemove", (e) =>
    setInteractive(!!e.target.closest?.("button:not([hidden]), select, input, [data-hit]")));
  document.addEventListener("mouseleave", () => setInteractive(false));

  shellApi.onMoving((on) => document.documentElement.classList.toggle("moving", on));
  shellApi.onLayout(({ avatarWidth, room, chatSide }) => {
    document.documentElement.style.setProperty("--avatar-w", `${avatarWidth}px`);
    document.documentElement.style.setProperty("--room", `${room}px`);
    document.documentElement.classList.toggle("chat-right", chatSide === "right");
  });
  shellApi.onHotkeys?.((keys) => showHints({ talk: keys.talk, brief: keys.brief }));
  shellApi.onChat((on) => {
    document.documentElement.classList.toggle("chat", on);
    if (on) els.input.focus();
  });
  $("chat-close").addEventListener("click", () => shellApi.setChat(false));
  $("move-done").addEventListener("click", () => shellApi.setMoving(false));

  // Global hotkeys and the tray menu (desktop/main.js).
  shellApi.onCommand((name) => {
    if (name === "talk" && !els.mic.disabled) ptt.toggle();
    else if (name === "live" || name === "live_hidden") {
      player.unlock();
      send({ type: "live_notes", action: "start", hidden: name === "live_hidden" });
    } else if (name === "live_stop") send({ type: "live_notes", action: "stop" });
    else if (name === "brief") {
      // The waiting brief, or else the newest one again (the desktop window
      // has no history list).
      if (player.busy) stopTalking();
      else if (readyId || newestId) startBrief(readyId || newestId);
      else flash("No briefs yet.");
    }
  });
}

// With no chat panel on the desktop, notes and what you said flash in the caption.
let flashTimer = null;
function flash(text, ms = 4000) {
  if (player.busy) return;
  els.caption.textContent = text;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => {
    if (els.caption.textContent === text) els.caption.textContent = "";
  }, ms);
}

// ---- helpers -------------------------------------------------------------------

function addMessage(kind, text) {
  const li = document.createElement("li");
  li.className = kind;
  li.textContent = text;
  els.messages.append(li);
  if (DESKTOP && kind === "note") flash(text);
  scrollChat();
  return li;
}
function scrollChat() { els.messages.scrollTop = els.messages.scrollHeight; }
function setDot(id, on) { $(id).classList.toggle("on", !!on); $(id).classList.toggle("off", !on); }
function cap(s) { return s ? s[0].toUpperCase() + s.slice(1) : s; }

// Handy from the browser console while debugging:
//   secretary.avatar.setExpression("happy", 0.6, 0.3)   (weight, then weight while talking)
//   secretary.avatar.setFaces({ relaxed: 0.5, happy: 0.15 })   (a mix; half while talking)
//   secretary.avatar.setExpression("neutral")   back to a resting face
//   secretary.avatar.expressionNames()
window.secretary = { avatar, player, ptt };

connect();
