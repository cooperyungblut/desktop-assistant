"""Tuned avatar faces, saved apart from the persona.

How a mood looks depends on the avatar model, not on who she is: a VRoid
"happy" and another model's "happy" can be very different faces. So faces
tuned in the face tuner (web/tune.html) go to a local file (default
data/avatar-faces.yaml, git-ignored like the model itself) that sits on top
of the persona file's expressions: section. Only the moods you saved are in
it; "Back to default" removes a mood again.

The file uses the persona's expression format, plus the lip sync settings:

    expressions:
      happy: { mix: { relaxed: 0.5, happy: 0.15 }, talk_scale: 0.5 }
    lip_sync: { strength: 1, shapes: 1, closed: 0.8, closed_talking: 0.6, closed_moods: 0.5 }
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError

from .expressions import EMOTIONS
from .fileutil import atomic_write_text
from .persona import Expression

log = logging.getLogger(__name__)


class LipSync(BaseModel):
    """How her mouth moves while she talks; tuned per model like the faces."""

    strength: float = Field(default=1.0, ge=0.0, le=2.0)  # how wide it opens
    shapes: float = Field(default=1.0, ge=0.0, le=1.0)  # 0: "aa" only, 1: full vowel shapes
    # Many models rest with their lips parted, so teeth show between words and
    # while she's quiet. These hold the model's own "neutral" expression (which
    # closes the lips on VRoid models) at this weight: while quiet, while
    # talking (it lets go as the mouth opens), and how much of it stays while a
    # mood is showing (0: none, 1: all of it). 0 = off, the old look.
    closed: float = Field(default=0.0, ge=0.0, le=1.0)
    closed_talking: float = Field(default=0.0, ge=0.0, le=1.0)
    closed_moods: float = Field(default=0.5, ge=0.0, le=1.0)


def load_lip_sync(path: Path) -> LipSync:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return LipSync.model_validate(raw.get("lip_sync") or {})
    except FileNotFoundError:
        return LipSync()
    except (OSError, yaml.YAMLError, AttributeError, ValidationError) as exc:
        log.warning("Ignoring lip sync settings in %s: %s", path, exc)
        return LipSync()


def load_faces(path: Path) -> dict[str, Expression]:
    """The saved faces, or nothing if the file is missing or unreadable."""
    if not path.exists():
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entries = raw.get("expressions") or {}
        faces = {}
        for mood, look in entries.items():
            if mood not in EMOTIONS:
                log.warning("%s: unknown mood %r skipped", path.name, mood)
                continue
            faces[mood] = Expression.model_validate(look)
        return faces
    except (OSError, yaml.YAMLError, AttributeError, ValidationError) as exc:
        log.warning("Ignoring tuned faces in %s: %s", path, exc)
        return {}


def to_yaml(faces: dict[str, Expression], lip_sync: LipSync | None = None) -> str:
    """The faces as an expressions: section, ready to save or paste into a persona."""
    lines = ["expressions:" if faces else "expressions: {}"]
    for mood in EMOTIONS:
        if mood in faces:
            lines.append(f"  {mood}: {flow(faces[mood])}")
    if lip_sync is not None and lip_sync != LipSync():
        fields = ", ".join(f"{k}: {_num(v)}" for k, v in lip_sync.model_dump().items())
        lines.append(f"lip_sync: {{ {fields} }}")
    return "\n".join(lines) + "\n"


def flow(look: Expression) -> str:
    """One expression as a one-line YAML mapping, like the persona file uses."""
    parts = []
    if look.mix is not None:
        mix = ", ".join(f"{k}: {_num(v)}" for k, v in look.mix.items() if v > 0)
        parts.append(f"mix: {{ {mix} }}")
    else:
        parts.append(f"preset: {look.preset}, weight: {_num(look.weight)}")
    if look.talk_scale != 0.5:
        parts.append(f"talk_scale: {_num(look.talk_scale)}")
    if look.talk_weight is not None:
        parts.append(f"talk_weight: {_num(look.talk_weight)}")
    return "{ " + ", ".join(parts) + " }"


def save_faces(path: Path, faces: dict[str, Expression], lip_sync: LipSync | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        "# Faces tuned for this avatar model in the face tuner (tray > Tune her faces).\n"
        "# These override the persona file's expressions: section. Safe to edit or delete.\n"
    )
    atomic_write_text(path, header + to_yaml(faces, lip_sync))


def _num(v: float) -> str:
    return f"{round(v, 3):g}"
