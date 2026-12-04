"""The assistant's behaviour, independent of the web transport.

`Assistant` owns the current brief, the conversation history and the
pipelines that turn text into speech. It reports everything it does through
an `emit` callback, so the WebSocket server just forwards events and tests
can collect them in a list.

Event types sent to the UI:
    briefs       {briefs: [{id, type, date, handled}], ready: id | None}
    status       {model: bool, tts: bool, stt: bool, persona: name}
    transcript   {text}         what push-to-talk heard ("" if nothing)
    readout      {brief: {id, type, date, display}}
    say          {seq, text, audio: base64 WAV | None, visemes: [[start, end, shape], ...]}
    expression   {mood, faces, talk_faces}   the avatar's face for what she says
    speech_done  {}             all speech for the current action has been sent
    reply_start  {id}
    reply_token  {id, text}
    reply_end    {id, text}
    escalated    {id, question}
    calendar_added {title, link}  an event she added after a yes
    calendar_removed {title}      an event she removed after a yes
    note_added   {page, text}     a note she wrote down
    live_notes   {on, hidden, page, lines}   live notes started or stopped
    notice       {text}         a line to show as a desktop notification (she's hidden)
    live_line    {label, text}  a line live notes just wrote
    live_summary {page, final?} her summary page was rewritten
    error        {message}
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from . import commands, escalations
from .actions import Action, ActionFilter, as_tags, claims_an_action, parse_actions
from .briefs import Brief
from .calendar_requests import (
    EventDraft,
    Problem,
    answer_to_confirm,
    day_phrase,
    describe_agenda_item,
    describe_event,
    parse_agenda,
    parse_event,
    parse_removal,
)
from .config import CalendarConfig, FramingConfig
from .expressions import TagFilter, strip_tags
from .framing import BriefFramer, FrameLine, paragraphs, split_greeting, split_signoff
from .google_calendar import Calendar, CalendarError, FoundEvent, NoCalendar
from .images import Picture
from .live_notes import LiveNotes, LiveNotesUnavailable, LiveRequest, live_request, tag_request
from .live_summary import rename_summary, summary_name
from .llm import ChatModel, LlmUnavailable, SentenceSplitter, split_sentences
from .lookup import Lookup, follow_up, lookup_request, render, usable
from .notes import (
    Notebook,
    NoteRequest,
    asks_about_notes,
    asks_for_a_code,
    clean_note,
    filled_note,
    is_cancel,
    note_request,
    only_existing,
    open_page_name,
    page_file_name,
    refers_to_something,
    split_then_write,
)
from .persona import Persona
from .prompt import ACTION_REPAIR, Turn, build_messages, build_note_messages
from .state import StateStore
from .stt import NoTranscriber, SttUnavailable, Transcriber
from .tts import Speaker
from .vocabulary import speech_hints
from .watcher import BriefScanner

log = logging.getLogger(__name__)
# "what did she just say?", "what was he asking about?"
_ABOUT_SPEECH = re.compile(
    r"\b(?:said|say|saying|says|ask|asked|asking|mention(?:ed|ing)?|talk(?:ed|ing)?\s+about"
    r"|told|tell(?:ing)?\s+(?:me|us|him|her|them)|question)\b",
    re.IGNORECASE,
)
_LIVE_NOTES_WORDS = re.compile(r"\blive\s+notes?\b|\btranscript", re.IGNORECASE)
Emit = Callable[[dict[str, Any]], Awaitable[None]]
_SUMMARY_WORD = re.compile(r"\bsummar(?:y|ies)\b", re.IGNORECASE)


def _means_summary(request: str, new_name: str) -> bool:
    """ "Change the summary name to ...": the request is about the summary page
    (the new name itself may say "summary")."""
    if not request:
        return False
    rest = re.sub(re.escape(new_name), " ", request, flags=re.IGNORECASE) if new_name else request
    return bool(_SUMMARY_WORD.search(rest))


class Assistant:
    def __init__(
        self,
        *,
        persona: Persona,
        model: ChatModel,
        speaker: Speaker,
        scanner: BriefScanner,
        state: StateStore,
        escalations_dir: Path,
        emit: Emit,
        transcriber: Transcriber | None = None,
        history_turns: int = 12,
        framing: FramingConfig | None = None,
        calendar: Calendar | None = None,
        calendar_config: CalendarConfig | None = None,
        wiki: Lookup | None = None,
        notebook: Notebook | None = None,
        live: LiveNotes | None = None,
        wiki_timeout: float = 15.0,
        wiki_notice_after: float = 1.5,
        wiki_mention_source: bool = True,
        briefs_enabled: bool = True,
        now: Callable[[], dt.datetime] = dt.datetime.now,
    ):
        self.persona = persona
        self._model = model
        self._speaker = speaker
        self._scanner = scanner
        self._state = state
        self._escalations_dir = escalations_dir
        self._emit = emit
        self._transcriber = transcriber or NoTranscriber()
        self._history_turns = history_turns
        self._framing = framing or FramingConfig(enabled=False)
        self._calendar = calendar or NoCalendar()
        self._calendar_config = calendar_config or CalendarConfig()
        self._wiki = wiki
        self._notebook = notebook
        self._live = live
        self._wiki_timeout = wiki_timeout
        self._wiki_notice_after = wiki_notice_after
        self._wiki_mention_source = wiki_mention_source
        # Daily briefs (and "/claude" escalations, which the next brief answers).
        self._briefs_enabled = briefs_enabled
        self._last_looking_up: str | None = None
        self._wiki_topic: str | None = None  # the article the last lookup named
        # Her last answer from the model and when, so "write that down" can save it.
        self._last_answer: tuple[str, float] | None = None
        self._now = now
        # When she asked "what should I write down?" (the next message is the note).
        self._note_asked: float | None = None
        # The event she just read back (to add, or to remove), waiting for a yes,
        # and when she asked.
        self._pending: tuple[EventDraft | FoundEvent, float] | None = None
        # After a renamed page with a live-notes summary: (summary file, the name
        # it would get, when she asked "rename the summary too?").
        self._summary_offer: tuple[Path, str, float] | None = None
        self._turn_text = ""  # what you just said or typed

        self.briefs: dict[str, Brief] = {}
        self.current: Brief | None = None
        self.history: list[Turn] = []
        self._seq = 0
        self._reply_ids = 0
        self._task: asyncio.Task | None = None

    # ---- brief pickup -------------------------------------------------------

    def ready_brief(self) -> Brief | None:
        """The newest brief that hasn't been read out yet."""
        unhandled = [b for b in self.briefs.values() if not self._state.is_handled(b.id)]
        return max(unhandled, key=lambda b: b.generated_at, default=None)

    def context_brief(self) -> Brief | None:
        """The brief questions are about: the one read out in this session, or
        else the newest one, so she knows today's brief after a restart (or when
        it was read out earlier in another window)."""
        if self.current is not None:
            return self.current
        return max(self.briefs.values(), key=lambda b: b.generated_at, default=None)

    async def poll(self) -> None:
        new = self._scanner.scan()
        for brief in new:
            self.briefs[brief.id] = brief
            if brief.answers_escalations:
                done = escalations.mark_answered(
                    self._escalations_dir, brief.answers_escalations, brief.id
                )
                if done:
                    log.info("Brief %s answered escalations %s", brief.id, done)
        if new:
            await self.send_briefs()

    async def send_briefs(self) -> None:
        ready = self.ready_brief()
        listing = sorted(self.briefs.values(), key=lambda b: b.generated_at, reverse=True)
        await self._emit(
            {
                "type": "briefs",
                "ready": ready.id if ready else None,
                "briefs": [
                    {
                        "id": b.id,
                        "type": b.type.value,
                        "date": b.date.isoformat(),
                        "handled": self._state.is_handled(b.id),
                        "sample": b.sample,
                    }
                    for b in listing
                ],
            }
        )

    def _wants_escalation(self, text: str) -> bool:
        """ "/claude ..." goes to the next brief, so only while briefs are on."""
        return self._briefs_enabled and escalations.wants_escalation(text)

    # ---- user actions -------------------------------------------------------

    def start_brief(self, brief_id: str | None = None) -> None:
        self._run(self._read_brief(brief_id))

    def ask(self, text: str, pictures: Sequence[Picture] = ()) -> None:
        self._run(self._answer(text, pictures))

    def voice(self, audio: bytes, pictures: Sequence[Picture] = ()) -> None:
        """Push-to-talk: transcribe, show what was heard, then answer it."""
        self._run(self._voice(audio, pictures))

    def live_command(self, action: str, hidden: bool = False) -> None:
        """Start or stop live notes from the tray menu or a hotkey."""
        if action in ("start", "stop"):
            self._run(self._live_command(LiveRequest(action, "", hidden)))

    async def _live_command(self, request: LiveRequest) -> None:
        line = await self._live_action(request)
        if line:
            rid = self._next_reply_id()
            await self._emit({"type": "reply_start", "id": rid})
            await self._emit({"type": "reply_end", "id": rid, "text": line})
            await self._express("neutral")
            await self._say(line)
        await self._emit({"type": "speech_done"})

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    def _run(self, coro: Awaitable[None]) -> None:
        """One thing at a time: a new action interrupts whatever is speaking."""
        self.stop()
        self._task = asyncio.create_task(self._guarded(coro))

    async def _guarded(self, coro: Awaitable[None]) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # report, don't kill the server
            log.exception("action failed")
            await self._emit({"type": "error", "message": str(exc)})

    # ---- pipelines ----------------------------------------------------------

    async def _read_brief(self, brief_id: str | None) -> None:
        brief = self.briefs.get(brief_id) if brief_id else self.ready_brief()
        if brief is None:
            if not self._briefs_enabled:
                await self._say_line(self.persona.lines.briefs_off)
                return
            await self._emit({"type": "error", "message": "No brief to read."})
            return
        self.current = brief
        self.history = []  # a new brief starts a new conversation
        self._state.mark_handled(brief.id)
        await self._emit(
            {
                "type": "readout",
                "brief": {
                    "id": brief.id,
                    "type": brief.type.value,
                    "date": brief.date.isoformat(),
                    "display": brief.display,
                    "sample": brief.sample,
                },
            }
        )
        await self.send_briefs()
        # The spoken script is read verbatim. It never passes through the local
        # model, so the persona can't distort the facts in the readout. Her own
        # framing lines (if on) only go before, between and after paragraphs.
        framer = None
        if self._framing.enabled:
            framer = BriefFramer(self._model, self.persona, brief, self._framing)
            framer.start()
        try:
            await self._express("neutral")
            parts = paragraphs(brief.spoken)
            # Her opener comes right after the brief's own "Good morning, Cooper!"
            # (or first, if there's no greeting), so she doesn't talk before saying hi.
            greeting, parts[0] = split_greeting(parts[0])
            for sentence in split_sentences(greeting):
                await self._say(sentence)
            if framer and (opener := await framer.opener()):
                await self._say_frame(opener)
            # Likewise her closing line goes before the brief's own sign-off.
            parts[-1], signoff = split_signoff(parts[-1])
            for n, paragraph in enumerate(parts, 1):
                for sentence in split_sentences(paragraph):
                    await self._say(sentence)
                if framer and (aside := await framer.aside(n)):
                    await self._say_frame(aside)
            if framer and (closer := await framer.closer()):
                await self._say_frame(closer)
            for sentence in split_sentences(signoff):
                await self._say(sentence)
        finally:
            if framer:
                framer.cancel()
        self.history.append(Turn("assistant", brief.spoken))
        await self._emit({"type": "speech_done"})

    async def _say_frame(self, line: FrameLine) -> None:
        if line.mood:
            await self._express(line.mood)
        await self._say(line.text)

    async def _voice(self, audio: bytes, pictures: Sequence[Picture] = ()) -> None:
        start = time.perf_counter()
        try:
            hints = speech_hints(self.context_brief(), self.persona)
            text = await self._transcriber.transcribe(audio, hints)
        except SttUnavailable as exc:
            await self._emit({"type": "transcript", "text": ""})
            await self._emit({"type": "error", "message": str(exc)})
            return
        log.info("Transcribed %d bytes in %.1f s", len(audio), time.perf_counter() - start)
        await self._emit({"type": "transcript", "text": text})
        if self._live is not None:
            self._live.heard_question(text)  # for her, not for the live transcript
        if text:
            await self._answer(text, pictures)

    async def _answer(self, text: str, pictures: Sequence[Picture] = ()) -> None:
        text = text.strip()
        if pictures:
            # A question about a picture goes straight to her: the fast lanes below
            # only read the words, so they would answer without looking at it.
            log.info("Looking at %d picture(s)", len(pictures))
            await self._reply(text, tuple(pictures))
            return
        if not text:
            return
        self._turn_text = text
        if await self._summary_rename_turn(text):
            return
        if await self._live_turn(text):
            return
        if await self._notes_turn(text):
            return
        if await self._calendar_turn(text):
            return
        if self._wants_escalation(text):
            await self._escalate(text)
            return
        if (req := commands.brief_request(text)) is not None:
            await self._read_requested(req)
            return
        await self._reply(text)

    async def _reply(self, text: str, pictures: tuple[Picture, ...] = ()) -> None:
        """Her own answer from the model, streamed to the chat and spoken."""
        notes = await self._notes_for_prompt()
        # "What's the gate code?" with the gate in the notes: answer from them now.
        older = await self._older_notes_for(text, notes)
        found = [n for _, n in older] + (notes[1] if notes else [])
        from_notes = asks_for_a_code(text, found)
        messages = build_messages(
            self.persona,
            self.context_brief(),
            self.history,
            text,
            pictures=pictures,
            history_turns=self._history_turns,
            # A picture question is about the picture, not a topic to look up.
            wikipedia=None if from_notes or pictures else await self._wikipedia_for(text),
            mention_source=self._wiki_mention_source,
            notes=notes,
            older_notes=older,
            pages=await self._pages_for_prompt(),
            live=self._live_for_prompt(),
            transcript=self._transcript_labels(notes),
        )
        rid = self._next_reply_id()
        await self._emit({"type": "reply_start", "id": rid})
        splitter = SentenceSplitter()
        tags = TagFilter()  # pulls "[happy]" etc. out before display and speech
        actions = ActionFilter()  # pulls "[note: ...]" etc. out, done after the reply
        speech: asyncio.Queue[str | None] = asyncio.Queue()
        speaking = asyncio.create_task(self._speak_queue(speech))
        reply: list[str] = []
        expressed = False
        start = time.perf_counter()

        async def show(text: str, moods: list[str]) -> None:
            nonlocal expressed
            for mood in moods:
                await self._express(mood)
                expressed = True
            if not text:
                return
            if not expressed:  # the model skipped the tag: fall back to neutral
                await self._express("neutral")
                expressed = True
            reply.append(text)
            await self._emit({"type": "reply_token", "id": rid, "text": text})
            for sentence in splitter.feed(text):
                speech.put_nowait(sentence)

        try:
            first = True
            async for token in self._model.stream_chat(
                messages, self.persona.sampling.as_options()
            ):
                if first:
                    log.info("First token after %.1f s", time.perf_counter() - start)
                    first = False
                await show(*tags.feed(actions.feed(token)))
            await show(*tags.feed(actions.flush()))
            await show(tags.flush(), [])
        except asyncio.CancelledError:
            speaking.cancel()  # interrupted: stop the speech pipeline too
            partial = "".join(reply).strip()
            await self._emit(
                {"type": "reply_end", "id": rid, "text": f"{partial} (stopped)".strip()}
            )
            raise
        except LlmUnavailable as exc:
            log.warning("model unavailable: %s", exc)
            reply = []
            splitter = SentenceSplitter()  # drop any half-finished sentence
            tags = TagFilter()
            actions = ActionFilter()
            if pictures and not str(exc).startswith("can't reach"):
                # Ollama is up but refused the picture (a model without vision, or
                # an image it couldn't decode). Don't keep it for the next turns.
                await self._emit({"type": "error", "message": f"Couldn't use the picture: {exc}"})
                pictures = ()
                await show(self.persona.lines.cant_see_pictures, ["neutral"])
            else:
                await show(self.persona.lines.model_unavailable, ["neutral"])
        finally:
            for sentence in splitter.flush():
                speech.put_nowait(sentence)
            speech.put_nowait(None)

        full = "".join(reply).strip()
        await self._emit({"type": "reply_end", "id": rid, "text": full})
        if tags.mood:
            # Keep the tag in history: seeing it in her earlier replies helps a
            # small model keep using the format.
            full = f"[{tags.mood}] {full}"
        said = strip_tags(full)
        if not actions.actions and claims_an_action(said) and self._notes_on():
            # She said she did it but left out the tag: ask her for it.
            actions.actions = await self._repair_actions(messages, full)
        if actions.actions:
            # Keep the tags in history so she sees she can use them.
            full = f"{full} {as_tags(actions.actions)}"
        self.history += [Turn("user", text, pictures), Turn("assistant", full)]
        self._last_answer = (said, time.monotonic()) if said else None
        failed = await self._do_actions(actions.actions)
        await speaking
        if failed:
            await self._emit({"type": "speech_done"})
            await self._reply_line(failed, "")
            self.history = self.history[:-2] + [self.history[-1]]  # no empty user turn
            return
        await self._emit({"type": "speech_done"})

    async def _wikipedia_for(self, text: str) -> str | None:
        """Passages for a general-knowledge question; "" when it was looked up but
        nothing usable came back (timeout, failure, no match), so she answers
        from what she knows as a hedged best guess; None when the question
        isn't one to look up."""
        if self._wiki is None or (request := lookup_request(text)) is None:
            return None
        if self._about_the_call(text):
            return None  # "what did she just say?": the transcript answers that
        started = time.perf_counter()
        last_reply = next(
            (t.content for t in reversed(self.history) if t.role == "assistant"), None
        )
        query = follow_up(request.query, self._wiki_topic, last_reply and strip_tags(last_reply))
        # Loose (any-word) matches are only kept for an explicit "look up", and
        # finding them is the slow part, so skip them otherwise.
        search = asyncio.ensure_future(
            asyncio.to_thread(self._wiki.search, query, 8, loose=request.forced)
        )
        notice = min(self._wiki_notice_after, self._wiki_timeout)
        try:
            try:
                found = await asyncio.wait_for(asyncio.shield(search), notice)
            except TimeoutError:
                # Still looking: say so, then keep waiting for the rest of the time.
                await self._interject(self._looking_up_line())
                left = self._wiki_timeout - (time.perf_counter() - started)
                found = await asyncio.wait_for(search, max(left, 0.01))
        except TimeoutError:
            log.warning(
                "Wikipedia lookup took over %.0f s; answering without it", self._wiki_timeout
            )
            # The search thread is still running: stop it, or the next question
            # waits behind it.
            if interrupt := getattr(self._wiki, "interrupt", None):
                interrupt()
            # It ends with an "interrupted" error nobody waits for: keep it quiet.
            search.add_done_callback(lambda f: f.cancelled() or f.exception())
            return ""
        except Exception:
            log.exception("Wikipedia lookup failed")
            return ""
        passages = usable(found, request)
        named = next((p.title for p in passages if p.match == "title"), None)
        if named:
            self._wiki_topic = named  # for a follow-up like "what about his kids?"
        log.info(
            "Wikipedia: %d of %d passages kept in %.0f ms (%s) for %r",
            len(passages),
            len(found),
            (time.perf_counter() - started) * 1000,
            ", ".join(p.title for p in passages) or "nothing",
            query,
        )
        return render(passages) if passages else ""

    def _looking_up_line(self) -> str:
        """A "one moment" line, not the same as last time when there's a choice."""
        options = self.persona.lines.looking_up or ["One moment."]
        fresh = [line for line in options if line != self._last_looking_up] or options
        self._last_looking_up = random.choice(fresh)
        return self._last_looking_up

    async def _interject(self, line: str) -> None:
        """A short line before the real answer ("one moment"). Shown and spoken, but
        not kept in the chat history, so the model never sees it."""
        rid = self._next_reply_id()
        await self._emit({"type": "reply_start", "id": rid})
        await self._emit({"type": "reply_end", "id": rid, "text": line})
        await self._express("neutral")
        await self._say(line)

    async def _read_requested(self, req: commands.BriefRequest) -> None:
        """ "Read me this morning's brief": read it out verbatim, never via the model."""
        brief = commands.find_brief(req, self.briefs.values(), dt.date.today())
        if brief is not None:
            await self._read_brief(brief.id)
            return
        if self._briefs_enabled:
            await self._say_line(f"I don't have {commands.describe(req)}.")
        else:
            await self._say_line(self.persona.lines.briefs_off)

    async def _say_line(self, line: str) -> None:
        """A fixed line of hers, shown in the chat and spoken."""
        rid = self._next_reply_id()
        await self._emit({"type": "reply_start", "id": rid})
        await self._emit({"type": "reply_end", "id": rid, "text": line})
        await self._express("neutral")
        await self._say(line)
        await self._emit({"type": "speech_done"})

    # ---- notes ----------------------------------------------------------------

    NOTE_ANSWER_SECONDS = 120.0

    async def _notes_turn(self, text: str) -> bool:
        """ "Write that down: ..." and friends. True if handled. The note is written
        exactly as heard; the model never sees or rewrites it."""
        lines = self.persona.lines
        asked, self._note_asked = self._note_asked, None
        if asked is not None and time.monotonic() - asked <= self.NOTE_ANSWER_SECONDS:
            if is_cancel(text):
                await self._reply_line(lines.note_cancelled, text)
                return True
            if note_request(text, self.persona.name) is None:
                await self._write_note(clean_note(text), text)
                return True
        if self._wants_escalation(text):
            return False
        if (parts := split_then_write(text)) is not None:
            first = await self._note_request(parts[0])
            if first is not None and first.kind in (
                "new_page",
                "latest",
                "previous",
                "first",
                "open",
            ):
                # "Open Test 4 and write down jelly beans": switch, then write.
                await self._notes_turn(parts[0])
                await self._notes_turn(parts[1])
                return True
        request = await self._note_request(text)
        notebook = self._notebook
        if request is None:
            return False
        if (
            request.kind == "new_page"
            and request.text
            and notebook is not None
            and only_existing(text)
            and not notebook.page_exists(request.text)
        ):
            return False  # "go to the page we started with": she works out which
        if request.kind == "first" and (
            notebook is None or notebook.first is None or not notebook.first.exists()
        ):
            return False  # no page used yet this session: she answers
        if notebook is None or not notebook.enabled:
            await self._reply_line(lines.notes_off, text)
            return True
        if request.kind == "used":
            # Only a clear match on the page in use is crossed off here; "archive
            # that" or "the other gate code" goes to her, since she knows which.
            count = 0
            if request.text:
                count = await asyncio.to_thread(notebook.mark_used, request.text)
            if not count:
                return False
            n = f"{count} note" + ("s" if count != 1 else "")
            await self._reply_line(lines.note_marked_used.format(count=n, what=request.text), text)
            return True
        await self._note_action(notebook, request, text)
        return True

    # ---- live notes -----------------------------------------------------------

    async def _live_turn(self, text: str) -> bool:
        """ "Start live notes", "stop transcribing": True if handled."""
        if self._live is None or (request := live_request(text)) is None:
            return False
        if request.action == "stop" and not self._live.on and "listening" in text.lower():
            return False  # "stop listening to me": not about live notes
        line = await self._live_action(request)
        if line:
            await self._reply_line(line, text)
        else:  # started hidden: nothing said, the desktop shows a notification
            self.history += [Turn("user", text), Turn("assistant", "[live notes: start hidden]")]
            await self._emit({"type": "speech_done"})
        return True

    async def _live_action(self, request: LiveRequest) -> str | None:
        """Start or stop live notes. Returns what she says about it (the start
        line is the consent reminder), or None when she started hidden."""
        lines, live = self.persona.lines, self._live
        if live is None:
            return lines.live_failed.format(reason="live notes aren't set up")
        if request.action == "stop":
            session = await live.stop()
            if session is None:
                return lines.live_not_running
            n = len(session.lines)
            count = f"{n} line" + ("s" if n != 1 else "")
            line = lines.live_stopped.format(lines=count, page=session.page.stem)
            if live.summary is not None and n:
                line += " " + lines.live_summary_coming.format(page=live.summary.page.stem)
            return line
        if live.on:
            return lines.live_already.format(page=live.session.page.stem)
        try:
            session = await live.start(request.name, request.hidden)
        except LiveNotesUnavailable as exc:
            return lines.live_failed.format(reason=str(exc))
        except OSError as exc:
            return lines.live_failed.format(reason=exc.strerror or exc)
        if request.hidden:
            text = lines.live_started_hidden.format(page=session.page.stem)
            await self._emit({"type": "notice", "text": text})
            return None
        return lines.live_started.format(page=session.page.stem)

    SUMMARY_OFFER_SECONDS = 300.0

    def _after_rename(self, old: Path, new: Path) -> str | None:
        """A renamed page: live notes keep writing to it, and if it has a summary
        page she asks before renaming that too. Returns her question, if any."""
        if self._live is not None:
            self._live.page_renamed(old, new)
        if old == new or self._notebook is None:
            return None
        summary = self._notebook.dir / page_file_name(summary_name(old.stem))
        live_summary = self._live.summary if self._live is not None else None
        if not summary.is_file() and not (live_summary and live_summary.page == summary):
            return None
        target = summary_name(new.stem)
        self._summary_offer = (summary, target, time.monotonic())
        return self.persona.lines.live_summary_rename_ask.format(page=target)

    async def _summary_rename_turn(self, text: str) -> bool:
        """The yes or no to "rename the summary too?". True if handled."""
        offer, self._summary_offer = self._summary_offer, None
        if offer is None:
            return False
        summary, target, asked = offer
        if time.monotonic() - asked > self.SUMMARY_OFFER_SECONDS:
            return False
        answer = answer_to_confirm(text, self.persona.name)
        lines = self.persona.lines
        if answer is None:
            return False  # something else: the offer lapses
        if answer is False:
            await self._reply_line(lines.live_summary_kept.format(page=summary.stem), text)
            return True
        _, line = await asyncio.to_thread(self._do_summary_rename, summary, target)
        await self._reply_line(line, text)
        return True

    def _do_summary_rename(self, summary: Path, target: str) -> tuple[bool, str]:
        """Rename a summary page (or the one live notes are about to write).
        Returns whether it worked and what she says about it."""
        lines = self.persona.lines
        live_summary = self._live.summary if self._live is not None else None
        try:
            if summary.is_file():
                new = rename_summary(summary, Path(page_file_name(target)).stem)
            else:  # live notes haven't written it yet
                new = summary.with_name(page_file_name(target))
            if live_summary is not None and live_summary.page == summary:
                live_summary.page = new
        except FileExistsError:
            return False, lines.note_rename_taken.format(page=target)
        except OSError as exc:
            return False, lines.note_failed.format(reason=exc.strerror or exc)
        return True, lines.live_summary_renamed.format(page=new.stem)

    def _summary_page(self) -> Path | None:
        """The summary page "rename the summary" means: the one for the live
        notes page in use, else the page in use's own, else the last live one."""
        notebook, live = self._notebook, self._live
        if notebook is None:
            return None
        live_summary = live.summary if live is not None else None
        current = notebook.current_page()
        session = live.session if live is not None else None
        about_live = session is not None and (
            session.page == current or bool(_LIVE_NOTES_WORDS.search(self._turn_text))
        )
        if live_summary is not None and about_live and (live.on or live_summary.page.is_file()):
            return live_summary.page
        own = notebook.dir / page_file_name(summary_name(current.stem))
        if own.is_file() and own != current:
            return own
        if live_summary is not None and live_summary.page.is_file():
            return live_summary.page
        return None

    async def _rename_summary(self, name: str) -> str | None:
        """[rename summary: ...]: None when done (she already said so)."""
        self._summary_offer = None
        summary = self._summary_page()
        if summary is None:
            return self.persona.lines.live_summary_missing
        done, line = await asyncio.to_thread(self._do_summary_rename, summary, name)
        return None if done else line

    def talking_to_her(self, on: bool) -> None:
        """The push-to-talk mic went on or off (left out of live notes)."""
        if self._live is not None:
            self._live.talking_to_her(on)

    def own_speech(self, speaking: bool, text: str = "") -> None:
        """The page started or finished playing one of her sentences."""
        if self._live is not None:
            self._live.own_speech(speaking, text)

    def _about_the_call(self, text: str) -> bool:
        """A question about what was said, with a live transcript in use."""
        live, notebook = self._live, self._notebook
        if live is None or live.session is None or notebook is None:
            return False
        if not live.on and notebook.current_page() != live.session.page:
            return False
        return bool(_ABOUT_SPEECH.search(text))

    def _to_live_page(self, text: str) -> None:
        """ "Rename those live notes ...": the last live-notes page, whatever page
        is in use now."""
        live, notebook = self._live, self._notebook
        if live is None or live.session is None or live.session.page is None:
            return
        if _LIVE_NOTES_WORDS.search(text) and live.session.page.is_file():
            notebook._current = live.session.page

    def _transcript_labels(self, notes: tuple[str, list[str]] | None) -> tuple[str, str] | None:
        """The speaker labels when the page in use is a live transcript."""
        if self._live is None or not notes or not notes[1]:
            return None
        labels = self._live.labels
        heads = tuple(f"**{label}:**" for label in labels)
        said = [n for n in notes[1] if n.startswith(heads)]
        return labels if len(said) * 2 >= len(notes[1]) else None

    def _live_for_prompt(self) -> str | None:
        if self._live is None or not self._live.enabled:
            return None
        if not self._live.on:
            session = self._live.session
            if session is None or session.page is None:
                return "off"
            text = f'off (stopped). The last live notes were on the page "{session.page.stem}"'
            if self._live.summary is not None:
                text += f' (her summary of them: "{self._live.summary.page.stem}")'
            return (
                text
                + ". To rename the live notes, rename that page with "
                "[rename page: new name]; the app then offers to rename the summary. "
                "Rename the summary only when {user} asks for it, with "
                "[rename summary: new name]".replace("{user}", self.persona.user_name)
            )
        session = self._live.session
        since = dt.datetime.fromtimestamp(session.started).strftime("%H:%M")
        text = (
            f'ON right now, since {since}, writing to the page "{session.page.stem}". '
            "This is the app's real state: if an earlier reply of yours said they "
            "stopped, that was wrong and they are still running until a "
            "[live notes: stop] tag stops them"
        )
        summary = self._live.summary
        if summary is not None and summary.text:
            text += (
                f". Your running notes on the call so far (from the transcript, "
                f"in your words):\n{summary.text}"
            )
        return text

    ANSWER_FRESH_SECONDS = 180.0

    def _recent_answer(self) -> str | None:
        if self._last_answer is None:
            return None
        answer, at = self._last_answer
        return answer if time.monotonic() - at <= self.ANSWER_FRESH_SECONDS else None

    async def _fill_note(self, request: str, answer: str | None) -> str:
        """The note for a request that points at something instead of saying it,
        written by the model from her last answer and the notes page. "" if she
        can't tell what it means."""
        notes = await self._notes_for_prompt()
        said = next((t.content for t in reversed(self.history) if t.role == "user"), None)
        messages = build_note_messages(
            self.persona, request, answer, notes, said if answer else None
        )
        options = {**self.persona.sampling.as_options(), "temperature": 0.2}
        try:
            out = "".join([t async for t in self._model.stream_chat(messages, options)])
        except LlmUnavailable as exc:
            log.warning("model unavailable for a note: %s", exc)
            return ""
        return filled_note(strip_tags(out))

    async def _note_request(self, text: str) -> NoteRequest | None:
        request = note_request(text, self.persona.name)
        notebook = self._notebook
        if request is None and notebook is not None and notebook.enabled:
            # "Open Test Monitor on": a page name with no "notes" or "page" in it.
            page = open_page_name(text, self.persona.name)
            if page and await asyncio.to_thread(notebook.find_page, page):
                request = NoteRequest("new_page", page)
        return request

    NOTES_IN_PROMPT = 30
    NOTES_PROMPT_CHARS = 4000

    async def _notes_for_prompt(self) -> tuple[str, list[str]] | None:
        """The notes page in use, so "what was the gate code?" can be answered."""
        notebook = self._notebook
        if notebook is None or not notebook.enabled:
            return None
        try:
            page = await asyncio.to_thread(notebook.recent_page)
            if page is None:
                return None
            notes = await asyncio.to_thread(notebook.last_notes, self.NOTES_IN_PROMPT, page)
        except OSError:
            return None
        # A live transcript has long lines: keep the newest that fit, so the
        # prompt stays well inside the model's context.
        kept, size = [], 0
        for note in reversed(notes):
            size += len(note) + 3
            if size > self.NOTES_PROMPT_CHARS and kept:
                break
            kept.append(note)
        return page.stem, kept[::-1]

    def _notes_on(self) -> bool:
        return self._notebook is not None and self._notebook.enabled

    async def _repair_actions(self, messages: list[dict[str, str]], reply: str) -> list[Action]:
        repair = [
            *messages,
            {"role": "assistant", "content": reply},
            {"role": "system", "content": ACTION_REPAIR.format(user=self.persona.user_name)},
        ]
        options = {**self.persona.sampling.as_options(), "temperature": 0.1}
        try:
            out = "".join([t async for t in self._model.stream_chat(repair, options)])
        except LlmUnavailable:
            return []
        found = parse_actions(out)
        log.info("Reply claimed a notes change without a tag; repair gave %s", found or "none")
        return found

    async def _do_actions(self, actions: list[Action]) -> str | None:
        """Carry out the note actions she wrote into her reply. Returns a line to
        say if one failed, so she never claims something that didn't happen."""
        notebook = self._notebook
        if not actions:
            return None
        lines = self.persona.lines
        if notebook is None or not notebook.enabled:
            return lines.notes_off
        if self._live is None:
            actions = [a for a in actions if a.kind != "live_notes"]
        said: list[str] = []  # what the app says after her reply, in order
        for action in actions:
            if action.kind == "live_notes":
                # "End live notes and rename it ...": keep going after the stop.
                if line := await self._live_action(tag_request(action.text)):
                    said.append(line)
                continue
            if action.kind == "rename_page" and _means_summary(self._turn_text, action.text):
                action = Action("rename_summary", action.text)  # "rename the summary to ..."
            if action.kind == "rename_summary":
                if line := await self._rename_summary(action.text):
                    said.append(line)
                continue
            if line := await self._do_note_action(notebook, action):
                said.append(line)
        return " ".join(said) or None

    async def _do_note_action(self, notebook: Notebook, action: Action) -> str | None:
        """One note action; returns a line to say if it failed or needs an answer."""
        lines = self.persona.lines
        try:
            if action.kind == "write":
                page = await asyncio.to_thread(notebook.write, action.text)
                await self._emit({"type": "note_added", "page": page.stem, "text": action.text})
            elif action.kind == "cross_off":
                if not await asyncio.to_thread(notebook.mark_used, action.text, True):
                    return lines.note_cross_off_missing.format(what=action.text)
            elif action.kind == "uncross":
                if not await asyncio.to_thread(notebook.mark_used, action.text, True, True):
                    return lines.note_uncross_missing.format(what=action.text)
            elif action.kind == "rename_page":
                self._to_live_page(self._turn_text)
                old = notebook.current_page()
                try:
                    page = await asyncio.to_thread(notebook.rename, action.text)
                except FileExistsError:
                    return lines.note_rename_taken.format(page=action.text)
                if notebook.viewer:
                    await asyncio.to_thread(notebook.open, page)
                if ask := self._after_rename(old, page):
                    return ask
            else:
                page = await asyncio.to_thread(notebook.new_page, action.text)
                if notebook.viewer and not await asyncio.to_thread(notebook.open, page):
                    return lines.note_open_failed.format(viewer=notebook.viewer)
        except OSError as exc:
            return lines.note_failed.format(reason=exc.strerror or exc)
        return None

    async def _pages_for_prompt(self) -> list[str]:
        """Page names for her, newest first, marking the one in use, the one
        before it and the first one this session, so "go back to the one we had
        open" or "the page we started on" works in any words."""
        notebook = self._notebook
        if notebook is None or not notebook.enabled:
            return []
        try:
            pages = await asyncio.to_thread(notebook.recent_pages)
        except OSError:
            return []
        marks: dict[Path, list[str]] = {}
        for page, mark in (
            (notebook._current, "in use now"),
            (notebook.before, "in use before this one"),
            (notebook.first, "first one this session"),
        ):
            if page is not None:
                marks.setdefault(page, []).append(mark)
        extra = [p for p in marks if p not in pages and p.exists()]
        return [
            f"{page.stem} ({', '.join(marks[page])})" if page in marks else page.stem
            for page in [*pages, *extra]
        ]

    async def _older_notes_for(
        self, question: str, notes: tuple[str, list[str]] | None
    ) -> list[tuple[str, str]]:
        """For "what was the gate code?" when the page in use doesn't say:
        matching notes from the other recent pages."""
        notebook = self._notebook
        if notebook is None or not notebook.enabled or not asks_about_notes(question):
            return []
        if notes is not None and asks_for_a_code(question, notes[1]):
            return []  # the page in use already has it
        skip = notebook.recent_page()
        try:
            return (await asyncio.to_thread(notebook.search, question, skip))[:20]
        except OSError:
            return []

    async def _note_action(self, notebook: Notebook, request: NoteRequest, text: str) -> None:
        lines = self.persona.lines
        if request.kind == "write":
            note = request.text
            answer = self._recent_answer()
            if refers_to_something(text) or (not note and answer):
                # "Write that down" after an answer, "write down the vault code
                # from the notes": she works out the note herself.
                note = await self._fill_note(text, answer)
            if note:
                await self._write_note(note, text)
            else:
                self._note_asked = time.monotonic()
                await self._reply_line(lines.note_ask, text)
            return
        try:
            if request.kind == "new_page":
                existed = notebook.page_exists(request.text)
                page = await asyncio.to_thread(notebook.new_page, request.text)
                started = lines.note_page_switched if existed else lines.note_page_started
                line = started.format(page=page.stem)
                if notebook.viewer and not await asyncio.to_thread(notebook.open, page):
                    line += " " + lines.note_open_failed.format(viewer=notebook.viewer)
            elif request.kind == "rename":
                try:
                    self._to_live_page(text)
                    old = notebook.current_page()
                    page = await asyncio.to_thread(notebook.rename, request.text)
                    line = lines.note_renamed.format(page=page.stem)
                    if notebook.viewer and not await asyncio.to_thread(notebook.open, page):
                        line += " " + lines.note_open_failed.format(viewer=notebook.viewer)
                    if ask := self._after_rename(old, page):
                        line += " " + ask
                except FileExistsError:
                    line = lines.note_rename_taken.format(page=request.text)
            elif request.kind == "where":
                page = notebook.current_page()
                line = lines.note_where.format(page=page.stem, path=page)
            elif request.kind == "read":
                notes = await asyncio.to_thread(notebook.last_notes)
                page = notebook.current_page().stem
                line = (
                    lines.note_read.format(page=page, notes="; ".join(notes))
                    if notes
                    else lines.note_read_empty.format(page=page)
                )
            elif request.kind == "previous" and (
                (page := await asyncio.to_thread(notebook.previous_page)) is None
            ):
                line = lines.note_no_previous
            elif request.kind in ("latest", "previous", "first"):
                if request.kind == "latest":
                    page = await asyncio.to_thread(notebook.latest_page)
                    opened = lines.note_latest_opened
                elif request.kind == "first":
                    page = notebook._current = notebook.first
                    opened = lines.note_first_opened
                else:
                    opened = lines.note_previous_opened
                if await asyncio.to_thread(notebook.open, page):
                    line = opened.format(page=page.stem)
                elif notebook.viewer:
                    line = lines.note_open_failed.format(viewer=notebook.viewer)
                else:
                    line = lines.note_no_viewer.format(folder=notebook.dir)
            elif await asyncio.to_thread(notebook.open):
                line = lines.note_opened
            elif notebook.viewer:
                line = lines.note_open_failed.format(viewer=notebook.viewer)
            else:
                line = lines.note_no_viewer.format(folder=notebook.dir)
        except OSError as exc:
            line = lines.note_failed.format(reason=exc.strerror or exc)
        await self._reply_line(line, text)

    async def _write_note(self, note: str, text: str) -> None:
        notebook = self._notebook
        if notebook is None or not notebook.enabled:
            await self._reply_line(self.persona.lines.notes_off, text)
            return
        try:
            page = await asyncio.to_thread(notebook.write, note)
        except OSError as exc:
            reason = exc.strerror or str(exc)
            await self._reply_line(self.persona.lines.note_failed.format(reason=reason), text)
            return
        await self._emit({"type": "note_added", "page": page.stem, "text": note})
        await self._reply_line(self.persona.lines.note_written.format(note=note), text)

    # ---- calendar -------------------------------------------------------------

    async def _calendar_turn(self, text: str) -> bool:
        """Handle a calendar request, or the yes/no to one. True if handled.

        Like brief requests, this never goes through the model: the event is
        parsed in code, read back, and only added after an explicit yes.
        """
        lines = self.persona.lines
        pending, self._pending = self._pending, None
        if pending is not None:
            draft, asked = pending
            fresh = time.monotonic() - asked <= self._calendar_config.confirm_seconds
            answer = answer_to_confirm(text, self.persona.name) if fresh else None
            if answer is True:
                if isinstance(draft, FoundEvent):
                    await self._remove_event(draft, text)
                else:
                    await self._add_event(draft, text)
                return True
            if answer is False:
                await self._reply_line(lines.calendar_cancelled, text)
                return True
            # Anything else drops the read-back and is handled as a new message.

        if self._wants_escalation(text):
            return False
        now = self._now()
        agenda = parse_agenda(text, now, name=self.persona.name)
        if agenda is not None:
            await self._agenda_turn(agenda, text, now)
            return True
        removal = parse_removal(text, now, name=self.persona.name)
        if removal is not None:
            await self._removal_turn(removal, text, now)
            return True
        result = parse_event(
            text,
            now,
            default_minutes=self._calendar_config.default_minutes,
            name=self.persona.name,
        )
        if result is None:
            return False
        if not self._calendar.available:
            await self._reply_line(lines.calendar_off, text)
        elif isinstance(result, Problem):
            await self._reply_line(result.message, text)
        else:
            self._pending = (result, time.monotonic())
            event = describe_event(result, now.date())
            await self._reply_line(lines.calendar_confirm.format(event=event), text)
        return True

    async def _agenda_turn(self, request, text: str, now: dt.datetime) -> None:
        """ "What's on my calendar tomorrow": read the day out, built in code from the
        calendar's own data (the model never summarizes it)."""
        lines = self.persona.lines
        if not self._calendar.available:
            await self._reply_line(lines.calendar_off, text)
            return
        if isinstance(request, Problem):
            await self._reply_line(request.message, text)
            return
        try:
            events = await self._calendar.agenda(request)
        except CalendarError as exc:
            await self._reply_line(lines.calendar_read_failed.format(reason=exc), text)
            return
        day = day_phrase(request.day, now.date())
        if not events:
            await self._reply_line(lines.calendar_clear.format(day=day), text)
            return
        shown = events[:8]
        listing = "; ".join(describe_agenda_item(e) for e in shown)
        if len(events) > len(shown):
            listing += f"; and {len(events) - len(shown)} more"
        things = f"{len(events)} thing" + ("" if len(events) == 1 else "s")
        await self._reply_line(
            lines.calendar_agenda.format(things=things, day=day, events=listing), text
        )

    async def _removal_turn(self, request, text: str, now: dt.datetime) -> None:
        """Find the one event of hers the request means and read it back."""
        lines = self.persona.lines
        if not self._calendar.available:
            await self._reply_line(lines.calendar_off, text)
            return
        if isinstance(request, Problem):
            await self._reply_line(request.message, text)
            return
        try:
            matches = await self._calendar.find(request, now)
        except CalendarError as exc:
            await self._reply_line(lines.calendar_remove_failed.format(reason=exc), text)
            return
        if not matches:
            await self._reply_line(lines.calendar_remove_none, text)
        elif len(matches) > 1:
            shown = "; ".join(describe_event(m.draft, now.date()) for m in matches[:3])
            more = " and more" if len(matches) > 3 else ""
            await self._reply_line(
                f"I found {len(matches)} like that: {shown}{more}. "
                'Say the day too, like "remove the lunch on Friday".',
                text,
            )
        else:
            self._pending = (matches[0], time.monotonic())
            event = describe_event(matches[0].draft, now.date())
            await self._reply_line(lines.calendar_remove_confirm.format(event=event), text)

    async def _remove_event(self, found: FoundEvent, text: str) -> None:
        try:
            await self._calendar.remove(found)
        except CalendarError as exc:
            reason = self.persona.lines.calendar_remove_failed.format(reason=exc)
            await self._reply_line(reason, text)
            return
        await self._emit({"type": "calendar_removed", "title": found.draft.title})
        await self._reply_line(self.persona.lines.calendar_removed, text)

    async def _add_event(self, draft: EventDraft, text: str) -> None:
        try:
            link = await self._calendar.add(draft, added_by=self.persona.name)
        except CalendarError as exc:
            await self._reply_line(self.persona.lines.calendar_failed.format(reason=exc), text)
            return
        await self._emit({"type": "calendar_added", "title": draft.title, "link": link})
        await self._reply_line(self.persona.lines.calendar_added, text)

    async def _reply_line(self, line: str, user_text: str) -> None:
        """A fixed reply (not from the model): show it, say it, keep it in history."""
        self._last_answer = None
        rid = self._next_reply_id()
        await self._emit({"type": "reply_start", "id": rid})
        await self._emit({"type": "reply_end", "id": rid, "text": line})
        self.history += [Turn("user", user_text), Turn("assistant", line)]
        await self._express("neutral")
        await self._say(line)
        await self._emit({"type": "speech_done"})

    async def _escalate(self, text: str) -> None:
        question = escalations.strip_command(text) or text
        context = [
            (
                self.persona.user_name if t.role == "user" else self.persona.name,
                strip_tags(t.content),
            )
            for t in self.history[-4:]
            if not (self.current and t.content == self.current.spoken)  # skip the readout
        ]
        esc = escalations.new_escalation(
            question, about_brief=self.current.id if self.current else None, context=context
        )
        path = escalations.write(esc, self._escalations_dir)
        log.info("Wrote escalation %s", path.name)
        await self._emit({"type": "escalated", "id": esc.id, "question": question})
        line = self.persona.lines.escalated
        rid = self._next_reply_id()
        await self._emit({"type": "reply_start", "id": rid})
        await self._emit({"type": "reply_end", "id": rid, "text": line})
        self.history += [Turn("user", text), Turn("assistant", line)]
        await self._express("neutral")
        await self._say(line)
        await self._emit({"type": "speech_done"})

    def _next_reply_id(self) -> int:
        self._reply_ids += 1
        return self._reply_ids

    async def _express(self, mood: str) -> None:
        look = self.persona.expression(mood)
        await self._emit(
            {
                "type": "expression",
                "mood": mood,
                "faces": look.faces(),
                "talk_faces": look.talk_faces(),
            }
        )

    async def _speak_queue(self, queue: asyncio.Queue[str | None]) -> None:
        while (sentence := await queue.get()) is not None:
            await self._say(sentence)

    async def _say(self, sentence: str) -> None:
        audio, visemes = await self._speaker.synthesize_timed(sentence, self.persona.voice)
        self._seq += 1
        await self._emit(
            {
                "type": "say",
                "seq": self._seq,
                "text": sentence,
                "audio": base64.b64encode(audio).decode("ascii") if audio else None,
                "visemes": visemes,  # mouth shapes over time, [] if the model can't tell
            }
        )
