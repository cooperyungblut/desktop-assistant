"""FastAPI app: serves the web UI and a single WebSocket for events.

Client -> server messages:
    {"type": "start_brief", "id": optional brief id}
    {"type": "ask", "text": "...", "images": optional [base64 PNG/JPEG, ...]}
    {"type": "voice", "audio": base64 audio from MediaRecorder, "images": optional}
    {"type": "stop"}
    {"type": "live_notes", "action": "start" | "stop", "hidden": bool}
    {"type": "speaking", "on": bool, "text": "..."}   her speech started/ended playing
    {"type": "push_to_talk", "on": bool}   the mic for talking to her went on/off
    {"type": "avatar_info", "expressions": [...]}   what the loaded model can show

The face tuner (web/tune.html) uses plain HTTP instead:
    GET    /api/faces                   every mood's face, and what the model has
    POST   /api/faces/preview           show a face on the avatar now (not saved)
    POST   /api/faces/preview/end       back to her normal face
    PUT    /api/faces/{mood}            save a mood's face; used from her next reply
    DELETE /api/faces/{mood}            back to the persona file's face
    POST   /api/lip-sync/preview        try lip sync settings (not saved)
    PUT    /api/lip-sync                save them
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from .assistant import Assistant
from .config import AppConfig
from .expressions import EMOTIONS
from .faces import LipSync, flow, load_faces, load_lip_sync, save_faces
from .google_calendar import make_calendar
from .images import decode_pictures
from .live_notes import LiveNotes
from .llm import LlmUnavailable, OllamaClient
from .notes import Notebook
from .persona import VRM_PRESETS, Expression, load_persona
from .state import StateStore
from .stt import make_transcriber
from .tts import make_speaker
from .watcher import BriefScanner
from .wiki import make_wiki

log = logging.getLogger(__name__)
MAX_VOICE_BYTES = 5_000_000  # about 5 minutes of Opus; push-to-talk clips are tiny
WEB_DIR = Path(__file__).resolve().parents[2] / "web"


class LocalStaticFiles(StaticFiles):
    """Static files the browser re-checks on every load.

    Without a Cache-Control header, browsers may reuse a cached index.html for
    hours, so after a `git pull` you could get the old page with the new
    scripts. "no-cache" still allows the cache, but revalidates it (a cheap
    304 on localhost).
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class Hub:
    """Fan events out to every connected browser tab."""

    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def emit(self, event: dict[str, Any]) -> None:
        data = json.dumps(event)
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:
                self.clients.discard(ws)


def create_app(config: AppConfig) -> FastAPI:
    hub = Hub()
    persona = load_persona(config.persona_file)
    persona_faces = dict(persona.expressions)  # what "Back to default" returns to
    tuned = load_faces(config.faces_file)
    persona.expressions.update(tuned)  # the assistant reads this same dict
    if tuned:
        log.info("Using tuned faces for %s from %s", ", ".join(tuned), config.faces_file)
    avatar_info: dict[str, Any] = {"expressions": None}
    lip = {"saved": load_lip_sync(config.faces_file)}

    def lip_event(settings: LipSync) -> dict[str, Any]:
        return {"type": "lip_sync", **settings.model_dump()}

    model = OllamaClient(config.ollama)
    speaker = make_speaker(config.tts)
    transcriber = make_transcriber(config.stt)
    calendar = make_calendar(config.calendar)
    wiki = make_wiki(config.wiki)
    if config.briefs_on:
        config.escalations_dir.mkdir(parents=True, exist_ok=True)
    notebook = Notebook(config.notes)
    live = LiveNotes(
        config.live_notes,
        transcriber,
        notebook,
        hub.emit,
        model=model,
        model_options=persona.sampling.as_options(),
        user=persona.user_name,
    )
    assistant = Assistant(
        persona=persona,
        model=model,
        speaker=speaker,
        scanner=BriefScanner(config.briefs_dir),
        state=StateStore(config.state_file),
        escalations_dir=config.escalations_dir,
        emit=hub.emit,
        transcriber=transcriber,
        history_turns=config.history_turns,
        framing=config.brief_framing,
        calendar=calendar,
        calendar_config=config.calendar,
        wiki=wiki,
        notebook=notebook,
        live=live,
        wiki_timeout=config.wiki.timeout_seconds,
        wiki_notice_after=config.wiki.notice_after_seconds,
        wiki_mention_source=config.wiki.mention_source,
        briefs_enabled=config.briefs_on,
    )

    async def poll_forever() -> None:
        if not config.briefs_on:
            return
        while True:
            try:
                await assistant.poll()
            except Exception:
                log.exception("poll failed")
            await asyncio.sleep(config.poll_seconds)

    async def status() -> dict[str, Any]:
        return {
            "type": "status",
            "persona": persona.name,
            "tts": speaker.available,
            "stt": transcriber.available,
            "model": await model.is_available(),
        }

    async def warm_up() -> None:
        """Load the chat model and Whisper in the background, then refresh the UI."""
        if await model.is_available():
            log.info("Loading %s into memory...", config.ollama.model)
            start = time.perf_counter()
            try:
                await model.warm_up(persona.sampling.as_options())
                log.info("Model ready in %.1f s", time.perf_counter() - start)
            except LlmUnavailable as exc:
                log.warning("%s", exc)
        if config.stt.engine != "none":
            log.info("Loading Whisper %s on %s...", config.stt.model, config.stt.device)
        await transcriber.load()
        await hub.emit(await status())

    unloaded = False

    async def unload() -> None:
        nonlocal unloaded
        if config.ollama.unload_on_exit and not unloaded:
            unloaded = True
            await model.unload()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        if config.briefs_on:
            log.info("Watching %s", config.briefs_dir)
        else:
            log.info("Daily briefs are off (set briefs: enabled: true in config.yaml)")
        if not await model.is_available():
            log.warning(
                "Ollama model %r not available at %s. Run: ollama pull %s",
                config.ollama.model,
                config.ollama.url,
                config.ollama.model,
            )
        task = asyncio.create_task(poll_forever())
        warm = asyncio.create_task(warm_up())
        yield
        warm.cancel()
        task.cancel()
        await live.aclose()  # writes the last lines of a running transcript
        await unload()
        await model.aclose()
        await calendar.aclose()

    app = FastAPI(title="Desk Secretary", lifespan=lifespan)

    # The desktop shell calls this just before it ends the app on Quit, because
    # that kill skips the normal shutdown (and so the unload above).
    @app.post("/api/unload")
    async def unload_endpoint() -> dict[str, bool]:
        await live.aclose()  # write a running transcript's last lines first
        await unload()
        return {"ok": True}

    # ---- face tuner -----------------------------------------------------------

    def face_view(mood: str) -> dict[str, Any]:
        look = persona.expressions[mood]
        return {
            "faces": look.faces(),
            "talk_faces": look.talk_faces(),
            "talk_scale": look.talk_scale,
            "yaml": flow(look),
            "tuned": mood in tuned,
        }

    def mood_or_404(mood: str) -> str:
        if mood not in EMOTIONS:
            raise HTTPException(404, f"unknown mood {mood!r}")
        return mood

    def tuned_look(body: dict[str, Any]) -> Expression:
        mix = body.get("mix") or {}
        try:
            return Expression(
                mix={k: float(v) for k, v in mix.items() if float(v) > 0},
                talk_scale=float(body.get("talk_scale", 0.5)),
            )
        except (ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/faces")
    async def get_faces() -> dict[str, Any]:
        return {
            "moods": {m: face_view(m) for m in EMOTIONS},
            "presets": [p for p in VRM_PRESETS if p != "neutral"],
            "model_expressions": avatar_info["expressions"],  # None until the avatar loads
            "lip_sync": lip["saved"].model_dump(),
            "mouth_shapes": getattr(speaker, "timed", False),  # needs the timestamped model
            "file": str(config.faces_file),
        }

    @app.post("/api/faces/preview")
    async def preview_face(body: dict[str, Any]) -> dict[str, bool]:
        look = tuned_look(body)
        await hub.emit(
            {
                "type": "face_preview",
                "faces": look.faces(),
                "talk_faces": look.talk_faces(),
                "talking": bool(body.get("talking")),
            }
        )
        return {"ok": True}

    @app.post("/api/faces/preview/end")
    async def end_preview() -> dict[str, bool]:
        await hub.emit({"type": "face_preview_end"})
        await hub.emit(lip_event(lip["saved"]))  # undo any unsaved lip sync preview
        return {"ok": True}

    @app.put("/api/faces/{mood}")
    async def save_face(mood: str, body: dict[str, Any]) -> dict[str, Any]:
        mood_or_404(mood)
        if mood == "neutral":
            raise HTTPException(422, "neutral is her resting face; it has no expression")
        tuned[mood] = persona.expressions[mood] = tuned_look(body)
        save_faces(config.faces_file, tuned, lip["saved"])
        return face_view(mood)

    @app.delete("/api/faces/{mood}")
    async def reset_face(mood: str) -> dict[str, Any]:
        mood_or_404(mood)
        tuned.pop(mood, None)
        persona.expressions[mood] = persona_faces[mood]
        save_faces(config.faces_file, tuned, lip["saved"])
        return face_view(mood)

    def lip_settings(body: dict[str, Any]) -> LipSync:
        try:
            return LipSync.model_validate(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/lip-sync/preview")
    async def preview_lip_sync(body: dict[str, Any]) -> dict[str, bool]:
        await hub.emit(lip_event(lip_settings(body)))
        return {"ok": True}

    @app.put("/api/lip-sync")
    async def save_lip_sync(body: dict[str, Any]) -> dict[str, Any]:
        lip["saved"] = lip_settings(body)
        save_faces(config.faces_file, tuned, lip["saved"])
        await hub.emit(lip_event(lip["saved"]))
        return lip["saved"].model_dump()

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        hub.clients.add(ws)
        await ws.send_text(json.dumps(await status()))
        await ws.send_text(json.dumps(live.status()))
        await ws.send_text(json.dumps(lip_event(lip["saved"])))
        await assistant.send_briefs()
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                kind = msg.get("type")
                if kind == "start_brief":
                    assistant.start_brief(msg.get("id"))
                elif kind == "ask":
                    pictures = decode_pictures(msg.get("images"))
                    if msg.get("images") and not pictures:
                        bad = {"type": "error", "message": "That picture couldn't be read."}
                        await ws.send_text(json.dumps(bad))
                    assistant.ask(str(msg.get("text", ""))[:2000], pictures)
                elif kind == "voice":
                    audio = _decode_audio(msg.get("audio"))
                    if audio:
                        assistant.voice(audio, decode_pictures(msg.get("images")))
                elif kind == "stop":
                    assistant.stop()
                elif kind == "live_notes":
                    assistant.live_command(str(msg.get("action")), bool(msg.get("hidden")))
                elif kind == "push_to_talk":
                    assistant.talking_to_her(bool(msg.get("on")))
                elif kind == "speaking":
                    assistant.own_speech(bool(msg.get("on")), str(msg.get("text", ""))[:2000])
                elif kind == "avatar_info":
                    names = msg.get("expressions")
                    if isinstance(names, list):
                        avatar_info["expressions"] = [str(n)[:64] for n in names[:200]]
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(ws)

    app.mount("/", LocalStaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def _decode_audio(data: Any) -> bytes | None:
    if not isinstance(data, str) or len(data) > MAX_VOICE_BYTES * 4 // 3 + 4:
        return None
    try:
        return base64.b64decode(data, validate=True) or None
    except (binascii.Error, ValueError):
        return None
