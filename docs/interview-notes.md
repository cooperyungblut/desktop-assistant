# Interview notes

Short explanations of how each milestone works and why, in plain language.

## Milestone 1: the MVP

**What it does.** A Python service watches a synced folder for brief files
that Claude writes on a schedule. When one appears, a browser UI shows "brief
ready". On click, a 3D avatar reads the brief aloud with lip sync, then answers
typed follow-ups using a local LLM, in a configurable persona.

**The flow of one question.**
1. The browser sends `{"type": "ask"}` over a WebSocket.
2. `Assistant` builds the prompt: fixed rules, the persona, the brief wrapped in
   `<brief>` tags, recent history, then a short persona reminder right before
   the question.
3. `OllamaClient` streams tokens from `/api/chat`. Each token goes to the UI,
   and a `SentenceSplitter` collects whole sentences.
4. Each finished sentence goes into a queue. A second task turns it into speech
   with Kokoro and sends the WAV over the WebSocket, so speech starts after the
   first sentence instead of after the whole reply.
5. The browser plays the clips in order through an `AnalyserNode`. Loudness
   (RMS) drives the VRM's `aa` mouth shape, smoothed so the jaw doesn't jitter.

**Key decisions, and the trade-offs.**

- *A file contract between two systems.* The brain (Claude in the cloud) and the
  face (this app) only share a folder. The format is versioned (`schema:
  secretary-brief/1`) and validated with Pydantic, like an API contract. Each
  file has exactly one writer, so Google Drive never creates conflict copies.
  The app keeps its own "handled" state locally instead of editing Claude's files.
- *Polling, not file events.* Drive for Desktop's virtual drive doesn't reliably
  fire change events, and partial syncs are common. A 5-second poll is simple
  and testable, and briefs arrive only three times a day. A file that fails
  validation is retried next poll, which handles half-synced files for free.
- *Accuracy by construction.* The readout is the brief's spoken script, read
  verbatim. It never goes through the local model, so a 12B model can't garble
  the most important part. For follow-ups, the rules live in code (the persona
  file can't remove them), and a reminder is re-injected each turn because small
  models drift from instructions that sit far back in the context.
- *Prompt injection.* Brief text includes emails written by strangers. It's
  wrapped and labelled as data, rendered through DOMPurify in the UI, and (for
  the actions milestone) can never trigger an action by itself.
- *Escalation is deterministic.* A regex (`/claude …`, "check with Claude")
  decides, not the model. Small models over-trigger tool use, and writing a file
  that a paid system acts on should be explicit.
- *Testability.* `Assistant` doesn't know about WebSockets. It calls an `emit`
  callback, and the LLM and TTS are `Protocol`s. Tests swap in a fake model and a
  silent speaker and assert on the list of events, with no GPU or network.
- *Small dependency footprint.* httpx instead of an SDK for one endpoint.
  kokoro-onnx instead of the PyTorch package (no 2 GB torch install, runs on
  CPU, leaves VRAM for the LLM). No JS build step: an import map with pinned
  CDN versions.

**What I'd improve next.** Voice input (faster-whisper), emotion tags mapped to
VRM expressions, and an eval script that checks which local model keeps facts
straight.

## Milestone 2: push-to-talk voice input

**What it does.** Hold V (or a mic button) to talk. Releasing it sends the
clip to the backend, Whisper transcribes it, the text appears as your chat
bubble, and from there it is exactly a typed question.

**The flow.**
1. `PushToTalk` (web/js/mic.js) opens the mic once and keeps it open, so later
   presses start instantly. It records with `MediaRecorder` while the key is
   held, plus 200 ms after release so the last word isn't clipped. Taps under
   300 ms are ignored.
2. The clip goes over the existing WebSocket as base64 (a few seconds of
   Opus is ~30 KB, so a separate upload endpoint isn't worth it).
3. `decode_audio` uses PyAV to turn WebM/Opus into 16 kHz mono float32, and
   faster-whisper transcribes it in a worker thread with a VAD filter.
4. `Assistant._voice` emits the transcript, then calls the same `_answer`
   used for typed questions, inside the same cancellable task.

**Key decisions.**
- *Reuse one path.* Voice is just another way to produce text. Escalation,
  persona, history and streaming speech all work unchanged, and they're
  already tested.
- *CPU, not GPU, for Whisper.* A resource-budget call: the LLM needs the VRAM,
  CUDA on Windows adds ~1 GB of DLLs, and the CPU is fast enough for short
  clips. The GPU is a config option with an automatic fallback, and the
  fallback is tested.
- *Barge-in.* Pressing to talk stops her speech and cancels the in-flight
  answer, because that's how a conversation works.
- *Whisper hallucinations.* Whisper was trained on subtitles, so silence can
  come out as "Thanks for watching!". The VAD filter removes most of it, and a
  tiny deny-list catches the rest without throwing away real phrases like
  "thank you".

- *Context biasing instead of a bigger model.* `base.en` heard "Northwind
  Traders" as "Northwind Traitors". Rather than move Whisper to the GPU, the app
  pulls proper nouns out of the current brief (`vocabulary.py`) and passes them
  as Whisper's `initial_prompt`, which biases it toward those spellings. It
  costs nothing at runtime and uses context the app already has.

**A bug the end-to-end test caught.** Unit tests with a fake Whisper model
passed, but running the real page in headless Chromium with a fake
microphone showed faster-whisper's own audio decoder crashing against the
current PyAV release (it passes an option PyAV removed). The fix was to decode
with PyAV directly, which also removed a dependency on library internals. The
test suite now encodes real Opus audio with PyAV, so this can't regress
silently. Mocks prove your logic; only a real run proves your integration.

**A latency bug that wasn't the GPU.** After voice input worked, the first
word of each reply took 7 to 35 seconds. The obvious suspects were VRAM
pressure and Whisper competing with the LLM. Logging Ollama's own timing
breakdown (load, prompt, generation) showed all three were fast: Gemma 4 was
"thinking" silently before every answer, because reasoning is on by default
when the request doesn't say otherwise. Sending `think: false` brought the
first token down to about 0.6 s. Measure before you optimize: the timing log
stays in, and it warns if a model spends time thinking.

## Milestone 3: facial expressions

**What it does.** The model starts each reply with a mood tag such as
`[happy]` or `[sad]`. The app pulls the tag out of the token stream before
anything is shown or spoken, and the avatar's face eases into the matching
VRM expression, holds it while she talks, and relaxes after she stops.

**How it works.**
1. A fixed rule in the system prompt (in code, like the accuracy rules) asks
   for one tag from a fixed set, and the per-turn reminder repeats it.
2. `TagFilter` sits between the LLM stream and everything else. Tokens arrive
   in pieces (`[`, `sur`, `prised`, `]`), so it holds back a possible tag
   until it can decide, then releases the text and reports the mood.
3. The server maps mood → VRM preset + weight from the persona file and sends
   an `expression` event. The browser eases each preset's weight toward its
   target every frame (faster in than out).

**Key decisions.**
- *The model chooses the mood; code owns the vocabulary.* The set of moods is
  fixed in code and validated, so the persona file can change how "sad" looks
  but can't invent a mood the UI doesn't know. Unknown or missing tags fall
  back to neutral rather than failing.
- *Forgiving parser.* Small models don't follow formats perfectly. An unknown
  tag at the start still counts as a tag, a known tag mid-reply changes the
  face, and ordinary brackets in text are left alone. Tags never reach the
  speech engine, which would read them aloud.
- *Tags stay in the history.* The model sees its own earlier replies with
  their tags, which makes it more likely to keep using the format.
- *Tuned on the real avatar.* On Cooper's avatar the built-in "happy" preset
  squints the eyes and opens the mouth. At any strength it looked either
  odd or not happy at all, and with lip sync opening the mouth again on top it
  looked alarming. Three fixes: mood presets scale the lip-sync mouth down by
  their own weight (VRM's "blend" mouth override); each face drops to half
  strength while she talks; and a mood can be a mix of presets, so "happy" is
  now mostly "relaxed" with a touch of "happy". The face also holds through
  the gaps between sentences: the server sends `speech_done` when a reply's
  speech is finished, and only then does the face relax.
- *Readouts don't editorialize.* The brief readout is read verbatim and never
  goes through the model, so the brief text itself has no mood. Since the
  framing lines (below) her face follows her own reaction to the news, but
  the facts are still the brief's words.

**Speech pauses.** Speech is made sentence by sentence so she can start
talking before the reply is finished. Measuring the clips showed Kokoro trims
each one, leaving about 0.1 s of silence between sentences, which sounded
rushed. Each clip now ends with a set pause (counting the silence it already
has), configurable per persona. Listening showed the bigger problem was at
commas: Kokoro's comma pauses ranged from 0.05 s to 0.4 s within a single
reply. The fix synthesizes each clause separately and joins them with a fixed
short pause, keeping very short pieces together so they don't sound clipped.

**Evaluating models instead of guessing.** `scripts/eval_models.py` asks each
candidate model the same questions about the sample briefs, through the exact
prompt the app uses, and scores the answers: required facts present (each fact
allows a few phrasings, like "ten" or "10"), no changed or invented facts, an
honest "I don't know" when the brief doesn't say, a valid mood tag that fits
the news, and time to first word. Each question runs several times because
answers vary at temperature 0.7. The scoring lives in the package
(`secretary/evaluation.py`) with unit tests, so the eval itself is tested.
The checks are deliberately simple string matching: transparent, free, and
easy to tune when a check turns out too strict. The trade-off is that it
can't judge tone, which is still checked by ear.

## Milestone 4: desktop presence

**What it does.** Juniper sits on the desktop instead of in a browser tab: a
transparent, frameless, always-on-top window with just her in it. Clicks go
through to whatever is behind her except on her buttons. Global hotkeys and a
tray icon talk to her, replay the brief, open a chat panel beside her, move
her, or hide her. One `npm start` also starts the Python app and stops it on
Quit.

**How it works.**
1. `desktop/` is a small Electron shell. It loads the same page the browser
   uses, with `?desktop=1`, which switches the page to an avatar-only layout
   on a transparent background. The Python app didn't change for it.
2. Click-through: the window ignores mouse clicks but still receives mouse
   moves, so the page reports whether the pointer is over something
   clickable and the shell turns clicks back on only then.
3. A preload script exposes a few narrow calls (`setChat`, `setMoving`, ...)
   to the page. The page has no Node access, and only the app's own origin
   may use the microphone or load in the window.
4. Hotkeys come with fallback lists. On Cooper's PC another app already held
   Ctrl+Alt+Space, B and M, so the shell takes the first free key from each
   list, prints what it got, and lets settings.json override the order.
5. Voice commands that must be exact are matched in code, not left to the
   model: "read me this morning's brief" finds that brief and reads it word
   for word, like the `/claude` escalation.

**Key decisions.**
- *Spike before committing.* An hour proving transparency, GPU rendering and
  click-through on the real avatar came first. Electron won over Tauri
  (Rust toolchain, click-through edge cases) and pywebview (weak transparency
  on Windows).
- *GPU on, frame rate capped.* Cooper keeps hardware acceleration off in his
  browser, where the avatar cost about 70% CPU. In Electron it renders on the
  NVIDIA GPU and draws at 30 fps while idle (full rate while talking): about
  1.4% CPU at idle.
- *One window, not two.* The server sends her speech to every connected page,
  so a separate chat window would play it twice. The chat panel lives inside
  her window instead.
- *Never resize the window.* Opening the chat first grew the window, and on
  Windows a move plus resize shows the old frame at the new spot for a
  moment, so she jittered. The fix was to keep empty, click-through room for
  the chat on both sides of her all the time. Opening the chat, or flipping it
  to her other side at a screen edge, is now a page change only: the window
  never moves, so she can't.
- *Spike results in numbers.* The setup guide's checks asked for the GPU
  report line and Task Manager CPU, so "it works" came with evidence.

## Personality around the brief

**The problem.** Changing her persona made no audible difference, because
most of what she says is the brief, read word for word. Two very different
personas read the same script identically.

**What it does.** Around the verbatim brief she now adds a first reaction, at
most a couple of quick asides between paragraphs, and a closing line. One
streamed call to the local model writes them, in the loaded persona's voice,
as labeled lines (`OPENER:`, `AFTER 3:`, `CLOSER:`), each with a mood tag that
drives her face.

**Key decisions.**
- *Frame the facts, don't rewrite them.* The brief text still never passes
  through the model. Her lines only go between paragraphs, so the worst a bad
  line can do is sound off, not change what the brief says.
- *Check in code, not just in the prompt.* A line is dropped if it has a
  number (spelled out or not) or a capitalised name that isn't in the brief.
  Small models obey "add no facts" most of the time; the check covers the rest.
- *Latency budget.* The opener is the first line of the stream, so she says it
  as soon as it arrives while the rest is written. Everything waits at most
  3 s from the start; when the model is cold (it unloads after 30 minutes
  idle) she just reads the brief instead of making Cooper wait 20 s.


## Letting her talk like a person

**The problem.** She kept ending conversations with "I don't know" or "want me
to check with Claude?", even about things any language model knows. It felt
like a decade-old chatbot, not an assistant.

**The cause was the prompt, not the model.** The accuracy rule said facts come
*only* from the brief and Wikipedia, so everything else was off limits. The one
persona example of not knowing something ended in "check with Claude", and
small models copy examples nearly word for word. The eval even counted
"/claude" as an honest answer, so nothing pushed back.

**What changed.**
- *Two kinds of facts.* Cooper's own data (brief, email, calendar) stays
  strict: if it isn't there, she says so and never guesses. For everything
  else she uses what she knows, gives a best guess when unsure, and says how
  sure she is.
- *Honest under "are you sure?".* A guess stays a guess ("Not 100%, but it's
  my best guess"); a fact from the brief she can confirm. She shouldn't invent
  certainty or drop a good answer just because she was asked.
- *Never suggest /claude.* It's a command Cooper types when he wants it. The
  eval now fails any reply that suggests it, and multi-turn cases check the
  "are you sure?" follow-up.

## The design principle: an AI playing an assistant, not a bot

**The problem.** The notes feature started as a list of exact phrases in code
("open notes called X", "go back a page"). Every new way of saying something
was a new bug, and Whisper made it worse ("right down" for "write down"). It
behaved like a phone menu, not an assistant.

**What changed.**
- *Context over hard-coded commands.* The model now sees the page list, which
  page is open and what she wrote last, and acts through tags it emits:
  `[note: ...]`, `[cross off: ...]`, `[open page: ...]`, `[rename page: ...]`,
  `[live notes: start]`. Code parses and validates the tags; the model decides
  when to use them.
- *Fast lanes only where they earn it.* Exact commands stay for simple, common,
  repeated failures and for safety: the verbatim brief readout, the `/claude`
  escalation, a rename the model kept getting wrong.
- *Follow-through.* Small models sometimes say "got it, written down" without
  the tag. Code notices a claimed action with no tag and repairs it, so what
  she says and what happens match.
- *Verbatim where it matters.* The live transcript and the brief readout are
  never rewritten by the model; her summaries and general notes can be in her
  own words.

## Offline Wikipedia, and measuring retrieval

**What it does.** General-knowledge questions get a lookup in a local copy of
English Wikipedia (a Kiwix ZIM dump turned into a SQLite FTS5 index), and the
best few passages go to the model for that one question.

**Key decisions.**
- *Rules in code decide what gets looked up,* so a question about your day
  never reaches Wikipedia, and the lookup is predictable and logged.
- *CPU and disk only.* BM25 keyword search plus an optional ONNX
  cross-encoder reranker: no VRAM taken from the chat model.
- *A retrieval eval before any tuning.* `scripts/eval_wiki.py` runs 32
  questions through the app's real lookup steps without the chat model and
  reports recall@4, whether the answer text is in what she reads, and MRR. A
  miss there is a search problem; a hit she still answers wrong is a prompt or
  model problem. That split says where to look.

**Results.** Keyword search alone: 26 of 32. With `bge-reranker-base` and
24,000 characters kept per article: 31 of 32 (97%), at 3-5 s per lookup on
the CPU. The eval also chose the ranking mode: reranking alone dropped obvious
keyword hits, so the default keeps the keyword search's top two passages and
lets the model order the rest. Correctness won over speed, and she says "one
moment" when a lookup runs past 1.5 s.

## Budgeting a 16 GB GPU

Everything runs on one 16 GB card that also runs the rest of the PC (about
5.5 GB in use at idle). Only latency-critical models get the GPU.

| Component | Where | Why |
|---|---|---|
| `gemma4:12b`, 8K context | GPU, fully offloaded (~13.6 of 16.4 GB in use once loaded) | Partial CPU offload makes generation crawl |
| Whisper `small.en`, int8_float16 | GPU | 0.3-0.6 s per question |
| Kokoro TTS | CPU | Faster than real time already; no VRAM |
| Wikipedia search + reranker | CPU, disk | No VRAM |
| Live notes, summaries, pictures | The models already loaded | No extra VRAM |

- Ollama unloads the model after 30 idle minutes (`keep_alive`), and the app
  sends `keep_alive: 0` on Quit. The next question after an unload takes
  about 20 s; VRAM back for other work was worth more than that.
- When the model is cold, she skips her optional lines around the brief
  (3 s budget) and just reads it.
- *A decision reversed by data.* Whisper started on the CPU to protect VRAM
  (Milestone 2). `base.en` took 1.4-1.8 s and misheard names; `small.en` on
  the CPU took 4.1 s. Once the LLM's real footprint was measured and showed
  room, `small.en` on the GPU came in at 0.3-0.6 s.

## Two Windows-only bugs

**CUDA DLLs and a pin.** faster-whisper on the GPU needs cuBLAS and cuDNN.
Installed from pip, their DLLs sit in `site-packages/nvidia/*/bin`, which
Windows doesn't search (Python 3.8+ ignores PATH for DLL dependencies), so
`stt.py` registers those folders with `os.add_dll_directory` at startup. Then
cuBLAS 12.9.3 shipped Linux wheels only and broke a fresh Windows install, so
the `stt-gpu` extra pins `nvidia-cublas-cu12<12.9.3`, with a comment saying
why. The GPU path also falls back to the CPU on failure, and that is tested.

**The mic slider that moved by itself.** While the app had the mic open, the
Windows input volume kept changing, which affected other apps too.
Chromium's `getUserMedia` turns on automatic gain control by default, and on
Windows it adjusts the system mic level. The fix was one constraint,
`autoGainControl: false`, keeping echo cancellation and noise suppression.
Platform defaults can reach outside your process.

## Live notes: two sides of a call, verbatim

**What it does.** A word-for-word transcript of a call or video, written to a
notes page as it happens: the microphone is "You", the computer's audio
(WASAPI loopback) is "Computer". Next to it she keeps a running summary in her
own words.

**How it works.** One thread per source reads 16 kHz audio and cuts it at
pauses, with a speech threshold that follows the room's noise floor. Whisper
(the same model as push-to-talk) transcribes each chunk with the last few
sentences from that side as context. Lines wait 2.5 s so both sides go in
time order. The summary is updated every 2 minutes from only the summary so
far plus the new transcript, so a long call never outgrows the context.

**Keeping her own voice out.** The loopback also hears her speech, mixed in
with the call. The page tells the app when she starts and stops each sentence
and what she said. A computer chunk that's mostly inside her speech is
dropped; a chunk that mixes her with the call has runs of three or more words
matching her sentence cut out (`difflib.SequenceMatcher`), and the rest is
kept. With speakers instead of headphones the mic hears the call too, so an
echo check drops a "You" line that repeats a "Computer" line from the same
moment.

**Privacy and safety.** Audio is never written to disk; only the last 15 s
stays in memory for a bare "write that down". Starting live notes reminds you
to tell everyone. The transcript reaches the model as quoted data, so
something said on the call that sounds like an instruction to her is ignored.
