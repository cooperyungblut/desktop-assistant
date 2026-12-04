from dataclasses import dataclass

import numpy as np
import pytest

from secretary.persona import Voice
from secretary.tts import speak_timed
from secretary.visemes import spans_from_timings


@dataclass
class T:
    phoneme: str
    start: float
    end: float


def timings(phonemes, step=0.1):
    return [T(p, i * step, (i + 1) * step) for i, p in enumerate(phonemes)]


def test_vowels_get_their_shapes_and_mbp_close_the_lips():
    # "map": m æ p
    assert spans_from_timings(timings("mæp")) == [
        [0.0, 0.1, "closed"],
        [0.1, 0.2, "aa"],
        [0.2, 0.3, "closed"],
    ]
    shapes = [s[2] for s in spans_from_timings(timings("i u e o", step=0.1))]
    assert [s for s in shapes] == ["ih", "ou", "ee", "oh"]


def test_shapeless_consonants_take_the_next_vowel_and_spans_merge():
    # "tea": t iː -> the t already has the i shape, the length mark extends it
    assert spans_from_timings(timings("tiː")) == [[0.0, 0.3, "ih"]]
    # a trailing consonant with no vowel after it keeps the one before
    assert spans_from_timings(timings("ɔt")) == [[0.0, 0.2, "oh"]]


def test_offset_shifts_every_span():
    assert spans_from_timings(timings("ɑ"), offset=1.5) == [[1.5, 1.6, "aa"]]


def test_no_timings_no_spans():
    assert spans_from_timings([]) == []
    assert spans_from_timings(timings("  ")) == []


def test_speak_timed_offsets_each_clause_by_the_audio_before_it():
    class TimedKokoro:
        has_timings = True

        def create_timed(self, text, voice, speed, lang):
            return np.ones(2400, dtype=np.float32), 24000, timings("ɑ")

    v = Voice(kokoro_voice="af_heart", clause_pause=0.2, sentence_pause=0.4)
    audio, rate, spans = speak_timed(TimedKokoro(), "First the phone screen, then the chat.", v)
    assert spans[0] == [0.0, 0.1, "aa"]
    # The second clause starts after the first clip (0.1 s) and its pause (0.2 s).
    assert spans[1][0] == pytest.approx(0.3, abs=0.002)
    assert len(audio) == pytest.approx((0.1 + 0.2 + 0.1 + 0.4) * rate, abs=2)


def test_speak_timed_without_timings_gives_no_spans():
    class PlainKokoro:
        def create(self, text, voice, speed, lang):
            return np.ones(240, dtype=np.float32), 24000

    _, _, spans = speak_timed(PlainKokoro(), "Hello there.", Voice(kokoro_voice="af_heart"))
    assert spans == []
