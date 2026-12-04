"""Local app configuration (paths, ports, model names).

The real config lives in `config.yaml`, which is git-ignored because it holds
personal paths such as the Google Drive folder. `config.example.yaml` is the
committed template.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import AliasChoices, BaseModel, Field, model_validator


class OllamaConfig(BaseModel):
    url: str = "http://127.0.0.1:11434"
    model: str = "gemma4:12b"
    # How long Ollama keeps the model in VRAM after a request: a duration such as
    # "30m", or -1 to keep it loaded for as long as the app runs. After it times
    # out, the next question waits for a reload (about 20 s for gemma4:12b); the
    # tradeoff is ~8 GB of VRAM held while idle. The app unloads it on quit.
    keep_alive: str | int = "30m"
    unload_on_exit: bool = True
    # Thinking models (Gemma 4, Qwen3, Qwen3.5) reason silently before answering,
    # which adds many seconds before the first word. Off by default for a voice
    # assistant. None leaves the flag out and uses the model's own default.
    think: bool | None = False
    timeout_seconds: float = 120.0


class TtsConfig(BaseModel):
    engine: str = "kokoro"  # "kokoro" or "none" (text only)
    model_path: Path = Path("models/kokoro-v1.0-timed.onnx")
    voices_path: Path = Path("models/voices-v1.0.bin")


class SttConfig(BaseModel):
    engine: str = "whisper"  # "whisper" or "none" (typed questions only)
    model: str = "small.en"
    device: str = "cpu"  # "cpu" or "cuda"
    compute_type: str = "int8"  # int8 on CPU; int8_float16 on CUDA
    language: str = "en"
    download_dir: Path = Path("models/whisper")


class FramingConfig(BaseModel):
    """Her own lines around a brief readout (see secretary/framing.py)."""

    enabled: bool = True
    # Most reactions between paragraphs (0 = opener and closer only).
    asides: int = Field(default=2, ge=0, le=5)
    # Longest she waits for the model, counted from the start of the readout.
    # A loaded gemma4:12b writes the opener in well under a second; a cold one
    # takes ~20 s to load, so she skips the framing that time.
    wait_seconds: float = Field(default=3.0, ge=0.0, le=30.0)
    max_words: int = Field(default=18, ge=4, le=40)


class CalendarConfig(BaseModel):
    """Adding events to a calendar by voice or chat (see secretary/google_calendar.py)."""

    engine: str = "none"  # "google" or "none"
    calendar_id: str = "primary"
    # The OAuth client you download from Google Cloud, and the saved sign-in.
    # Both are personal: keep them under data/, which is git-ignored.
    client_file: Path = Path("data/google-oauth-client.json")
    token_file: Path = Path("data/google-token.json")
    # Length of an event when you only say when it starts.
    default_minutes: int = Field(default=60, ge=5, le=24 * 60)
    # How long her "Should I add it?" waits for a yes.
    confirm_seconds: float = Field(default=300.0, ge=10.0)


class WikiConfig(BaseModel):
    """Offline Wikipedia lookup (see secretary/wiki.py and docs/wikipedia.md)."""

    engine: str = "none"  # "local" once you've built the index
    # What the index is built from (only needed to build it): a Kiwix .zim file,
    # or a folder of Hugging Face parquet files. `source_dir` still works.
    source: Path = Field(
        default=Path("data/wikipedia.zim"),
        validation_alias=AliasChoices("source", "source_dir"),
    )
    # CPU processes used to convert a ZIM's HTML while building.
    workers: int = Field(default=4, ge=1, le=64)
    # The search index built from them. Keep both outside the repo if you like.
    index_file: Path = Path("data/wikipedia.sqlite")
    # How much of each article goes into the index: the opening plus the first
    # sections. Raise it for deeper answers (bigger, slower to build).
    max_chars_per_article: int = Field(default=24_000, ge=500)
    # A lookup that takes longer than this is skipped, and she answers without it.
    timeout_seconds: float = Field(default=15.0, ge=0.5, le=60.0)
    # A lookup still running after this long gets a short "one moment" line first.
    notice_after_seconds: float = Field(default=1.5, ge=0.0, le=60.0)
    # Whether she says "Wikipedia says..." with a looked-up fact. Handy while
    # checking her lookups; turn off to have her say it as if she knew it.
    mention_source: bool = True
    # Folder with a cross-encoder (model.onnx + tokenizer.json) that re-orders the
    # search's passages by how well they answer the question. Needs the rerank
    # extra; leave unset for keyword ranking only (docs/wikipedia.md).
    rerank_model: Path | None = None
    # How its scores are used: "keep" (the keyword search's top two, then its
    # order; best in the eval), "fuse" (blend with the keyword order) or "rerank"
    # (its scores alone).
    rerank_mode: Literal["fuse", "rerank", "keep"] = "keep"
    # Read the index into the OS cache at startup (in the background) so the first
    # question isn't slow.
    warm_up: bool = True


class NotesConfig(BaseModel):
    """Notes she writes down for you (see secretary/notes.py and docs/notes.md)."""

    enabled: bool = True
    # One Markdown file per page. Keep it out of the repo (data/ is git-ignored);
    # a synced folder works too if you want the notes on your phone.
    dir: Path = Path("data/notes")
    # The page used until you start another one.
    # Her own page when you take a note without opening one first. {date} is
    # today, {index} counts up for each new session that day.
    default_page: str = "JuniperNotes_{date}_{index}"
    timestamps: bool = True  # "- [17:21] the safe code is 4471"
    # What shows a page when she starts one, or when you say "open my notes":
    # an editor's path (Notepad++ reloads changed files live), "default" for the
    # system's app for .md files, or "" to never open anything.
    open_with: str = ""
    # Extra arguments for that program, before the file. Unset: Notepad++ gets
    # ["-monitor"] (Monitoring on, so the page updates live), others get none.
    open_args: list[str] | None = None


class LiveNotesConfig(BaseModel):
    """Live notes: a word-for-word transcript of a call or interview, written to
    a notes page as it happens (see secretary/live_notes.py, docs/live-notes.md).
    Needs: uv sync --extra live"""

    enabled: bool = True
    # What she listens to. Your microphone is labeled "You", what the computer
    # plays (the other side of a call) is labeled "Computer".
    microphone: bool = True
    computer_audio: bool = True
    # Device names (or part of one) when the Windows default isn't the one to
    # use. scripts/live_notes_check.py --devices lists them.
    microphone_device: str | None = None
    speaker_device: str | None = None
    you_label: str = "You"
    computer_label: str = "Computer"
    # The page a session writes to. {date} is today, {time} when it started.
    page: str = "Live notes {date} {time}"
    # A chunk ends after this much quiet (or at a quiet moment near
    # max_chunk_seconds): shorter shows text sooner, longer keeps sentences whole.
    pause_seconds: float = Field(default=0.7, ge=0.2, le=3.0)
    max_chunk_seconds: float = Field(default=12.0, ge=3.0, le=30.0)
    # Quietest level that can count as speech (0 to 1). The real threshold
    # follows each source's own background noise above this.
    min_level: float = Field(default=0.006, ge=0.0, le=0.5)
    # With speakers instead of headphones, the microphone also hears the call.
    # This leaves out a "You" line that repeats a "Computer" line.
    echo_check: bool = True
    # Lines wait this long before they're written, so both sources' lines go
    # in time order and a speaker's back-to-back chunks join into one line.
    hold_seconds: float = Field(default=2.5, ge=0.0, le=15.0)
    # Seconds of each source kept in memory (never on disk) while listening.
    recent_seconds: float = Field(default=15.0, ge=0.0, le=120.0)
    # Her running summary on a second page ("<page> summary"), in her own words,
    # rewritten this often while listening and once more at the end. Uses the
    # chat model that's already loaded.
    summary: bool = True
    summary_every_seconds: float = Field(default=120.0, ge=20.0, le=1800.0)
    summary_words: int = Field(default=250, ge=50, le=1000)


class BriefsConfig(BaseModel):
    """Daily briefs: files a scheduled Claude task writes into a synced folder,
    which she reads out (see docs/formats.md). Optional: everything else works
    without them."""

    # Unset: on when config.yaml names a `secretary_dir`, off otherwise.
    enabled: bool | None = None


DEFAULT_SECRETARY_DIR = Path("data/inbox")


class AppConfig(BaseModel):
    # Synced folder holding briefs/ and escalations/. Unset: the local data/inbox
    # (where scripts/drop_sample.py puts the sample brief).
    secretary_dir: Path | None = None
    briefs: BriefsConfig = BriefsConfig()
    state_file: Path = Path("data/state.json")
    persona_file: Path = Path("personas/juniper.yaml")
    # Faces tuned for your avatar model in the face tuner; they override the
    # persona's expressions: section. Git-ignored, like the model.
    faces_file: Path = Path("data/avatar-faces.yaml")
    poll_seconds: float = 5.0
    history_turns: int = 12
    host: str = "127.0.0.1"
    port: int = 8765
    ollama: OllamaConfig = OllamaConfig()
    tts: TtsConfig = TtsConfig()
    stt: SttConfig = SttConfig()
    brief_framing: FramingConfig = FramingConfig()
    calendar: CalendarConfig = CalendarConfig()
    wiki: WikiConfig = WikiConfig()
    notes: NotesConfig = NotesConfig()
    live_notes: LiveNotesConfig = LiveNotesConfig()

    @model_validator(mode="after")
    def _briefs_default(self) -> AppConfig:
        if self.briefs.enabled is None:
            self.briefs.enabled = self.secretary_dir is not None
        if self.secretary_dir is None:
            self.secretary_dir = DEFAULT_SECRETARY_DIR
        return self

    @property
    def briefs_on(self) -> bool:
        return bool(self.briefs.enabled)

    @property
    def briefs_dir(self) -> Path:
        return (self.secretary_dir or DEFAULT_SECRETARY_DIR) / "briefs"

    @property
    def escalations_dir(self) -> Path:
        return (self.secretary_dir or DEFAULT_SECRETARY_DIR) / "escalations"


def load_config(path: Path) -> AppConfig:
    """Load config.yaml. Relative paths resolve against the config file's folder."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    config = AppConfig.model_validate(raw)
    base = path.resolve().parent

    def resolve(p: Path) -> Path:
        return p if p.is_absolute() else (base / p)

    config.secretary_dir = resolve(config.secretary_dir)
    config.state_file = resolve(config.state_file)
    config.persona_file = resolve(config.persona_file)
    config.faces_file = resolve(config.faces_file)
    config.tts.model_path = resolve(config.tts.model_path)
    config.tts.voices_path = resolve(config.tts.voices_path)
    config.stt.download_dir = resolve(config.stt.download_dir)
    config.calendar.client_file = resolve(config.calendar.client_file)
    config.calendar.token_file = resolve(config.calendar.token_file)
    config.wiki.source = resolve(config.wiki.source)
    config.wiki.index_file = resolve(config.wiki.index_file)
    config.notes.dir = resolve(config.notes.dir)
    return config
