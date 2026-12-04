"""Download the Kokoro ONNX model files (about 360 MB) into ./models.

The voice model is the "timestamped" export of Kokoro v1.0 from Hugging Face:
the same weights and voice as kokoro-v1.0.onnx, plus the length of each
phoneme, which lip sync uses for mouth shapes (docs/lip-sync.md).
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

FILES = {
    "kokoro-v1.0-timed.onnx": "https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX-timestamped/resolve/main/onnx/model.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}
TARGET = Path(__file__).resolve().parents[1] / "models"


def main() -> None:
    TARGET.mkdir(exist_ok=True)
    for name, url in FILES.items():
        dest = TARGET / name
        if dest.is_file():
            print(f"{name}: already downloaded")
            continue
        print(f"Downloading {name} ...")
        tmp = dest.with_suffix(".part")
        urllib.request.urlretrieve(url, tmp)
        tmp.replace(dest)
        print(f"  saved {dest} ({dest.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
