# Desk Secretary

[![CI](https://github.com/cooperyungblut/desktop-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/cooperyungblut/desktop-assistant/actions/workflows/ci.yml)

A local AI assistant with a 3D avatar and a voice, living on the Windows
desktop. Talk to her or type, and she answers with a local LLM, speaks with
lip sync, takes notes ("write that down"), transcribes calls word for word,
looks at pictures you paste, answers general-knowledge questions from an
offline copy of Wikipedia, and adds events to Google Calendar. Optionally, a
scheduled Claude task writes her a short email and calendar brief a few times
a day, and she reads it to you.

The idea behind it: she's an AI playing the part of an assistant, not a
command bot. Most requests go to the model with good context and a few action
tags, and fixed phrases in code are only a fast lane and a safety net for the
common cases.

Everything on the PC runs locally: no cloud calls and no running costs.

<!-- New demo video goes here (montage: notes, live notes, a picture, quick
Wikipedia questions). Until then, the first demo: -->
https://github.com/user-attachments/assets/f6dc1b93-f154-4ee3-8c28-ec2f78aa97e9


## Features

- **Conversation**: a local model through Ollama (`gemma4:12b` by default),
  with the session's history, streamed token by token. Speech is Kokoro
  text-to-speech, streamed sentence by sentence, with lip sync on a VRM
  avatar (three.js + three-vrm): loudness opens the mouth, and Kokoro's
  phoneme timings pick its shape (a, i, u, e, o, closed).
- **Persona as config**: name, traits, speaking style, answer length,
  sampling settings and voice all live in a YAML file.
- **Expressions**: the model opens each reply with a mood tag (`[happy]`,
  `[sad]`, …) that the app strips from the text and speech and turns into an
  eased VRM facial expression. The moods are fixed in code; how each one looks
  is set per persona, and a face tuner (tray > Tune her faces, or
  `/tune.html`) dials each mood in on a new model with live sliders, no
  restart.
- **Voice input**: hold V to ask out loud, or click the mic button, talk, and
  pause (it sends after 2 s of silence). faster-whisper transcribes on the
  GPU (CPU works too), with names from the current brief as hints, and
  talking over the avatar interrupts her.
- **Model eval**: `scripts/eval_models.py` scores local models on keeping the
  brief's facts right, admitting what it doesn't know, mood tags and speed.
- **Desktop window**: an Electron shell shows just the avatar in a
  frameless, transparent, always-on-top window on the desktop. Clicks pass
  through her except on her buttons, global hotkeys talk or read a brief
  from any app, and a chat panel opens on either side of her (it flips sides
  at a screen edge, and she never moves for it). It renders on the GPU and
  drops to 30 fps while she's idle. "Read me this morning's brief" works
  typed or spoken.
- **Calendar**: "add lunch with Sam to my calendar tomorrow at noon" is
  parsed in code (never by the model), read back, and added to Google
  Calendar only after a yes. She can remove events she added the same way,
  and never touches ones you made. "What's on my calendar tomorrow?" reads
  the day from Google, built in code rather than summarized by the model. Setup in [`docs/calendar.md`](docs/calendar.md).
- **Offline Wikipedia**: "Who played the lead in The Matrix?" or "When was
  the Scofield Mine disaster?" is looked up in a local copy of English
  Wikipedia (6.3 million articles), and she answers in a sentence or two from
  the passages found. Search is SQLite FTS5 (BM25) with title and infobox
  matching, then an optional cross-encoder reranker (ONNX, CPU). Follow-ups
  like "Is he married?" carry the topic over. When nothing is found she says
  she isn't sure instead of guessing. Questions about your own day, math and
  live news are never looked up. Setup in [`docs/wikipedia.md`](docs/wikipedia.md).
- **Natural numbers in speech**: the chat shows "1909" and "10:30", and she
  says "nineteen oh nine" and "ten thirty".
- **Notes**: "write that down: the safe code is 4471" appends the line,
  exactly as heard, to a Markdown page in a local folder. Notepad++ on a side
  monitor shows it live. "Start a new page called ..." and "read me my notes"
  work too. Setup in [`docs/notes.md`](docs/notes.md).
- **Live notes**: "start live notes" (or Ctrl+Alt+L) writes a word-for-word
  transcript of a call or interview to a notes page as it happens, your mic
  labeled "You" and the computer's audio (WASAPI loopback) labeled
  "Computer", using the same Whisper model. Phrases are cut at pauses, lines
  go in time order, and with speakers she drops the mic's echo of the call
  and her own voice. Every couple of minutes she rewrites a short summary
  page in her own words with the local model. She reminds you to tell
  everyone they're being transcribed, and a hidden mode keeps her off a
  shared screen. Setup in [`docs/live-notes.md`](docs/live-notes.md).
- **Pictures**: paste a picture into the chat panel (Ctrl+V), drop one on
  it, or use the picture button, then ask about it, typed or spoken. It goes
  to Gemma 4's vision along with the question, so there's no second model
  in VRAM. The browser shrinks it to about 1,600 px first, she can answer
  follow-ups about the latest picture, and pictures are never saved to disk.
  `scripts/try_vision.py` checks vision on its own.

### Daily briefs (optional, off by default)

A scheduled Claude task in claude.ai reads email and calendar a few times a
day and writes a short brief into a synced Google Drive folder. Turn it on
with `briefs: enabled: true` in `config.yaml`. One made-up sample brief comes
with the repo so you can try it without any setup (see Quick start).

- **Brief pickup**: polls the synced folder, validates each file against a
  versioned format ([`docs/formats.md`](docs/formats.md)), shows a **brief
  ready** indicator, and never starts talking on its own.
- **Accuracy over personality**: the brief is read word for word (it never
  passes through the local model), and fixed rules in code stop any persona
  from changing facts. Follow-up questions get the brief as context.
- **In-character framing**: around the readout she adds a first reaction, a
  couple of quick asides between paragraphs and a closing line, written by
  the local model. Lines with numbers or names that aren't in the brief are
  dropped, and if the model isn't ready within 3 s she just reads the brief.
- **Escalation**: `/claude <question>` (or "check with Claude…") saves the
  question to a file that the next scheduled brief answers.

## Results

Measured on my PC (RTX 4070 Ti Super, 16 GB), with `gemma4:12b` in Ollama:

| | |
|---|---|
| First word of a reply | about 0.4 s (was 7–35 s until hidden "thinking" was turned off) |
| Speech to text | 0.3–0.6 s per question (Whisper `small.en` on the GPU) |
| Model eval | 100% on facts kept, "I don't know" and mood tags (15 cases × 3 runs) |
| Wikipedia retrieval eval | answer in what she reads: 26/32 (81%) with keyword search alone, 31/32 (97%) with the bge reranker (`scripts/eval_wiki.py`) |
| Wikipedia lookup | about 3–5 s with the reranker on CPU (keyword search alone is about 0.25 s) |
| Desktop window, idle | about 1.4% CPU, WebGL on the GPU, 30 fps cap |
| Tests | 753 Python (pytest) + desktop shell helpers (node), on Windows and Linux CI |

The stories behind these numbers are in
[`docs/interview-notes.md`](docs/interview-notes.md).

## Architecture

```mermaid
flowchart LR
  subgraph Cloud["claude.ai (optional: daily briefs)"]
    T["Scheduled Claude tasks<br/>9:00 · 1:30 · 6:00"]
  end
  subgraph Drive["Google Drive folder (synced)"]
    B[("briefs/*.md")]
    E[("escalations/*.md")]
  end
  subgraph PC["Windows PC (this repo)"]
    W["BriefScanner<br/>(polls every 5 s)"]
    A["Assistant<br/>conversation + persona"]
    P["prompt.py<br/>rules + persona + brief"]
    O["Ollama<br/>local LLM (GPU)"]
    K["Kokoro TTS<br/>(ONNX, CPU)"]
    WH["faster-whisper STT<br/>(GPU, int8_float16)"]
    S["FastAPI<br/>WebSocket /ws"]
    UI["Browser UI<br/>three.js + VRM avatar<br/>lip sync · chat"]
  end
  T -- writes --> B
  T -- reads open questions --> E
  B --> W --> A
  A --> P --> O --> A
  A --> K --> A
  UI -- push-to-talk audio --> S --> WH --> A
  A -- writes --> E
  A <--> S <--> UI
```

| Piece | Where | Why it's built this way |
|-------|-------|-------------------------|
| File contract | [`docs/formats.md`](docs/formats.md) | Markdown + YAML front matter is easy for an LLM to write and for a person to read. One writer per file avoids Drive sync conflicts. |
| Folder watcher | `watcher.py` | Polling, not file-system events: Drive for Desktop doesn't reliably raise them, and briefs arrive three times a day. Half-synced files fail validation and are retried. |
| Prompt assembly | `prompt.py` | Rules live in code, not the persona file. A short persona reminder is re-injected before every question, because small models drift. Brief content is wrapped as untrusted data. |
| Assistant | `assistant.py` | Transport-agnostic. It emits events through a callback, so tests collect them in a list and the server forwards them over a WebSocket. |
| LLM client | `llm.py` | Raw `httpx` streaming against `/api/chat`. The token stream is cut into sentences so speech starts before the reply finishes. |
| STT | `stt.py` | faster-whisper `small.en` on the GPU (`cuda`, `int8_float16`): about 1 GB of VRAM next to the LLM, for 0.3–0.6 s transcripts. CPU (`int8`) works too and is the config default, but takes about 4 s with `small.en` (1.5 s with `base.en`). Audio is decoded with PyAV directly. A VAD filter plus a tiny deny-list handles Whisper's "silence hallucinations". |
| TTS | `tts.py` | `kokoro-onnx` on CPU: no PyTorch install, faster than real time, and it leaves VRAM for the LLM. |
| Front end | `web/` | Plain ES modules with an import map: no Node, no bundler. Markdown from briefs is sanitized with DOMPurify, since it contains email text. |
| Wikipedia lookup | `lookup.py`, `wiki.py`, `rerank.py` | Rules in code decide what gets looked up, so a question about your day never reaches Wikipedia. FTS5 keyword search on CPU leaves VRAM for the LLM; a small cross-encoder reranks the top candidates, and keyword hits that name the article stay first. A 32-question retrieval eval tracks every change. |
| Desktop shell | `desktop/` | Electron, because transparent, frameless, click-through windows are reliable on Windows there. It only loads the app's page with `?desktop` (avatar-only layout), so the Python app stays the single source of truth. The page gets a few narrow calls through a preload bridge, never Node. |

## Quick start (Windows, PowerShell)

Prerequisites: Python 3.11 or 3.12, [uv](https://docs.astral.sh/uv/),
[Ollama](https://ollama.com).

```powershell
git clone https://github.com/cooperyungblut/desktop-assistant.git
cd desktop-assistant
uv sync --extra tts --extra stt --extra live   # Kokoro, Whisper, live notes
uv run python scripts/download_models.py   # Kokoro model files (~360 MB)
ollama pull gemma4:12b              # or any chat model; set it in config.yaml
Copy-Item config.example.yaml config.yaml
# Save a VRM avatar as web/models/avatar.vrm (see web/models/README.md)
uv run desk-secretary               # opens http://127.0.0.1:8765
```

Type a question or hold **V** and ask it out loud. Try "write that down: the
gate code is 4471", "start live notes" while a video plays, or paste a
picture into the chat and ask about it.

`uv sync` replaces the installed extras each time, so list every one you use
in one command. Add `--extra stt-gpu` for Whisper on an NVIDIA GPU
(`stt.device: cuda`), and `--extra wiki --extra rerank` for the offline
Wikipedia ([`docs/wikipedia.md`](docs/wikipedia.md)).

To try a daily brief with the made-up sample, set `enabled: true` under
`briefs:` in `config.yaml`, then:

```powershell
uv run python scripts/drop_sample.py       # sample brief into data/inbox
```

Click **Morning brief ready** (or press Space). Start a question with
`/claude` (or say "check with Claude…") to save it for the next brief.

To put her on the desktop instead of a browser tab (needs [Node.js](https://nodejs.org) LTS):

```powershell
cd desktop
npm install    # once
npm start      # starts the app too, and stops it when you quit her
```

For real briefs, set `secretary_dir` in `config.yaml` (which is git-ignored)
to the synced Drive folder that contains `briefs/`, and set up the scheduled
tasks with [`docs/scheduled-task-prompts.md`](docs/scheduled-task-prompts.md).

## Customizing the persona

Edit [`personas/juniper.yaml`](personas/juniper.yaml), or copy it and point
`persona_file` at the copy. Voices are listed in [`docs/voices.md`](docs/voices.md).

## Development

```powershell
uv run pytest           # tests (no models or GPU needed)
uv run ruff check .     # lint
uv run ruff format .    # format
cd desktop; npm test    # desktop shell helpers
```

CI runs lint and tests on Windows and Linux, plus a privacy check that fails
if anything that looks like a real brief, escalation, config file or avatar is
committed.

## Privacy

Real briefs contain email and calendar data. They stay in the synced folder,
which lives outside the repo. `config.yaml`, `data/` (which also holds notes,
transcripts and the Google Calendar sign-in), `models/` and avatar files are
git-ignored. Pictures you paste are never saved to disk, and live-notes audio
is only held in memory. Everything under `samples/` is invented.

## Roadmap

v1.0 covers everything above. Next, roughly in order (details in
[`docs/plan.md`](docs/plan.md)):

- **"Expand on that"**: ask her to go deeper on something she just said, or
  on a line in your notes.
- **Global hold-to-talk**: hold a key to talk to her from any app, without
  the window focused.
- **Wake word**: say her name instead of pressing a key, plus a short
  rolling buffer so a bare "write that down" saves what was just said.
- **Translation**: Spanish and Italian, using multilingual Whisper.
- **Screen look**: "what's on my screen?" using the same vision model as
  pasted pictures.
- **Web search**: free, self-hosted search for current facts, so "who's the
  prime minister now?" doesn't depend on Wikipedia's snapshot.
- **Hosted version**: a separate project that swaps the local model for a
  hosted one, to free up VRAM, with live vision.

## Credits

- Avatar: not included in this repo; bring your own VRM (see
  [`web/models/README.md`](web/models/README.md)).
- Voice: [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) via
  [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx). Speech to text:
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Avatar
  rendering: [three.js](https://threejs.org) and
  [three-vrm](https://github.com/pixiv/three-vrm).

## AI assistance

This project was built with [Claude](https://claude.ai) (Anthropic) as a
coding partner. Claude wrote most of the code, including the core logic, from
my requirements and architecture decisions. I reviewed, ran and tested it.
The briefs themselves are produced by Claude scheduled tasks in claude.ai.

## License

MIT
