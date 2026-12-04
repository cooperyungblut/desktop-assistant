"""Mouth shapes for lip sync, from the phonemes Kokoro speaks and when.

VRM avatars have five mouth shapes, one per vowel: aa (a), ih (i), ou (u),
ee (e) and oh (o). Loudness alone can only open and close one of them, which
looks like she says "a" all the time. A Kokoro model that reports phoneme
durations (the "timestamped" export) tells us which sound is playing when, so
each stretch of audio gets the shape that matches it. The page still opens
the mouth by loudness; these spans only pick its shape.

A span is [start_seconds, end_seconds, shape]. shape is one of the five
vowels, or "closed" for m/b/p, where the lips meet.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

SHAPES = ("aa", "ih", "ou", "ee", "oh")
CLOSED = "closed"

# espeak IPA (what kokoro-onnx phonemizes English to) -> mouth shape.
_SHAPE = {
    **dict.fromkeys("ɑæʌaɐə", "aa"),
    **dict.fromkeys("iɪɨᵻj", "ih"),
    **dict.fromkeys("eɛ", "ee"),
    **dict.fromkeys("oɔɒ", "oh"),
    **dict.fromkeys("uʊwɹɚɜɝʃʒ", "ou"),  # rounded vowels, r, and "sh" round the lips
    **dict.fromkeys("fv", "ih"),  # lower lip to the teeth: a narrow, spread mouth
    **dict.fromkeys("mbp", CLOSED),
}
_LENGTH = "ːˑˈˌ"  # long marks and stress: part of the sound before (or after) them


def spans_from_timings(timings: Iterable[Any], offset: float = 0.0) -> list[list]:
    """Turn kokoro-onnx Timing objects (phoneme, start, end) into shape spans.

    Consonants without a shape of their own (t, k, s, n...) take the shape of
    the vowel after them, the way lips get ready for the next vowel while the
    tongue does the consonant. Neighbouring spans with the same shape merge.
    """
    raw: list[list] = []  # [start, end, shape or None]
    for t in timings:
        ph = t.phoneme
        if ph in _LENGTH and raw:
            raw[-1][1] = t.end + offset
            continue
        raw.append([t.start + offset, t.end + offset, _SHAPE.get(ph)])

    # Shapeless sounds look ahead to the next shaped one (within the word or
    # phrase); a gap with nothing ahead keeps the shape before it.
    upcoming = None
    for span in reversed(raw):
        if span[2] is None:
            span[2] = upcoming
        elif span[2] != CLOSED:
            upcoming = span[2]
    previous = None
    for span in raw:
        if span[2] is None:
            span[2] = previous
        elif span[2] != CLOSED:
            previous = span[2]

    merged: list[list] = []
    for start, end, shape in raw:
        if shape is None or end <= start:
            continue
        if merged and merged[-1][2] == shape and start - merged[-1][1] < 0.02:
            merged[-1][1] = end
        else:
            merged.append([start, end, shape])
    return [[round(s, 3), round(e, 3), shape] for s, e, shape in merged]
