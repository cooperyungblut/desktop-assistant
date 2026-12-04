# Lip sync

Her mouth does two things while she talks:

- **How open it is** follows the loudness of her voice, measured in the page
  while the audio plays.
- **Which shape it makes** follows the sound she's making. VRM avatars have
  five mouth shapes, one per vowel: `aa` (a), `ih` (i), `ou` (u), `ee` (e)
  and `oh` (o). For m, b and p her lips close.

The shapes come from Kokoro. The "timestamped" export of Kokoro v1.0 reports
how long each phoneme lasts. The server turns those phonemes into spans of
mouth shapes (`src/secretary/visemes.py`) and sends them with each sentence's
audio. The page then blends from one shape to the next as the audio plays.

Consonants that don't have a lip shape of their own (t, k, s, n...) take
the shape of the vowel that comes next. That's what real lips do: they get
ready for the vowel while the tongue makes the consonant.

## Setup

`scripts/download_models.py` downloads the timestamped model as
`models/kokoro-v1.0-timed.onnx`. It has the same weights and the same voice
as `kokoro-v1.0.onnx`: the audio is identical, and synthesis takes the same
time. If you installed before lip sync had shapes:

```
uv run python scripts/download_models.py
```

then in `config.yaml`:

```yaml
tts:
  model_path: models/kokoro-v1.0-timed.onnx
```

The old `kokoro-v1.0.onnx` still works. With it she opens and closes the
`aa` shape only, and the log says the model has no phoneme timings.

## Tuning

The face tuner (tray > **Tune her faces**, or `/tune.html`) has a **Mouth
while talking** card:

- **opening** scales how wide her mouth opens (1 = the default, up to 2).
- **vowel shapes** blends between the old look (0, the `aa` shape for
  everything) and the full shapes (1).

Moving a slider switches the preview to Talking, which steps through all
five shapes. Save writes both settings to `data/avatar-faces.yaml`, next to
the tuned moods.

Mood expressions still damp the mouth while she talks, so a smile and lip
sync don't stack. See `talk_scale` in the persona file.
