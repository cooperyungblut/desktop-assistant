"""Note actions the model takes itself, written as tags in its reply.

She can write "[note: vault code 5526]", "[cross off: vault]", "[uncross: jelly]",
"[open page: Escape room]", "[rename page: Haunted House]",
"[rename summary: Acme call notes]" or "[live notes: start]" anywhere in a
reply. `ActionFilter` pulls these out of the token stream before anything is
shown or spoken (like mood tags), and the app carries them out once the reply
is done. Fixed phrases such as
"write that down: ..." still work without the model; these tags are for
everything said in other words.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

_KINDS = {
    "note": "write",
    "write": "write",
    "cross off": "cross_off",
    "crossoff": "cross_off",
    "open page": "open_page",
    "page": "open_page",
    "rename page": "rename_page",
    "rename": "rename_page",
    "rename summary": "rename_summary",
    "uncross": "uncross",
    "unmark": "uncross",
    "uncross off": "uncross",
    "uncrossoff": "uncross",
    "live notes": "live_notes",
    "livenotes": "live_notes",
}
_ACTION = re.compile(
    r"\[\s*(note|write|cross\s*off|uncross(?:\s*off)?|unmark|open\s*page|page|rename(?:\s*(?:page|summary))?|live\s*notes)\s*:\s*([^\]\n]{1,200}?)\s*\]\s*",
    re.IGNORECASE,
)
_PREFIX = re.compile(r"\[\s*[a-z ]{0,14}(?::[^\]\n]*)?$", re.IGNORECASE)
_MAX = 230  # longer than any action tag; past this a "[" is just text


@dataclass(frozen=True)
class Action:
    kind: Literal[
        "write", "cross_off", "uncross", "open_page", "rename_page", "rename_summary", "live_notes"
    ]
    text: str


def _action(m: re.Match[str]) -> Action:
    kind = _KINDS[re.sub(r"\s+", " ", m.group(1).lower())]
    return Action(kind, m.group(2).strip().strip("\"'“”"))  # type: ignore[arg-type]


class ActionFilter:
    def __init__(self) -> None:
        self._buf = ""
        self.actions: list[Action] = []

    def feed(self, text: str) -> str:
        """Text with action tags removed; holds back a possible partial tag."""
        self._buf += text
        out: list[str] = []
        while self._buf:
            i = self._buf.find("[")
            if i < 0:
                out.append(self._buf)
                self._buf = ""
                break
            out.append(self._buf[:i])
            self._buf = self._buf[i:]
            if m := _ACTION.match(self._buf):
                self.actions.append(_action(m))
                self._buf = self._buf[m.end() :]
                continue
            if _PREFIX.match(self._buf) and len(self._buf) < _MAX:
                break  # might be the start of an action: wait for more tokens
            out.append("[")
            self._buf = self._buf[1:]
        return "".join(out)

    def flush(self) -> str:
        out, self._buf = self._buf, ""
        return out


def strip_actions(text: str) -> str:
    return _ACTION.sub("", text).strip()


def as_tags(actions: list[Action]) -> str:
    """The actions written back as tags, so her history shows she used them."""
    names = {
        "uncross": "uncross",
        "write": "note",
        "cross_off": "cross off",
        "open_page": "open page",
        "rename_page": "rename page",
        "rename_summary": "rename summary",
        "live_notes": "live notes",
    }
    return " ".join(f"[{names[a.kind]}: {a.text}]" for a in actions)


# "I've crossed off the gate code", "I wrote that down": a reply that says it
# changed the notes. Without a tag nothing happened, so the app asks her again.
_CLAIM = re.compile(
    r"\bI(?:'ve|’ve|\s+have)?\s+(?:just\s+|now\s+|also\s+|already\s+)?"
    r"(?:crossed|marked|struck|written|wrote|noted|jotted|renamed|updated|archived|added|"
    r"uncrossed|unmarked|restored|unstruck|"
    r"switched|opened|changed|saved|put|stopped|started|ended|turned|paused)\b"
    r"|\b(?:crossed|marked|struck)\s+(?:it|that|them|those)?\s*(?:off|out)\b"
    r"|\b(?:wrote|written|jotted)\s+(?:it|that|this)\s+down\b"
    r"|\bgot\s+(?:it|that|this|them)\s+(?:written|jotted|noted)\b",
    re.IGNORECASE,
)


def claims_an_action(reply: str) -> bool:
    return bool(_CLAIM.search(reply))


def parse_actions(text: str) -> list[Action]:
    f = ActionFilter()
    f.feed(text)
    f.flush()
    return f.actions
