"""Maintainer-only synthetic fixture generator. No synthesis library ships in voxfuzz."""

import ctypes as ct
import hashlib
import json
import wave
from importlib.metadata import version
from pathlib import Path

import espeakng_loader
import numpy as np

ROOT = Path(__file__).resolve().parents[1] / "src" / "voxfuzz" / "fixtures"
SCRIPT = {
    "request": ("en-us", "Please book a visit for Tuesday at ten."),
    "repeat": ("en-us", "Sorry, I missed that. Could you book Tuesday at ten?"),
    "confirmation": ("en", "Your visit is booked for Tuesday at ten."),
    "denied": ("en", "Please complete verification before booking a visit."),
    "background": ("en-us", "The front desk is on the left."),
}


def main() -> None:
    lib = ct.CDLL(str(espeakng_loader.get_library_path()))
    data = Path(espeakng_loader.get_data_path())
    rate = lib.espeak_Initialize(2, 0, str(data.parent).encode(), 0)
    if rate <= 0:
        raise RuntimeError("speech engine failed to initialize")
    blocks = bytearray()

    @ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.c_int, ct.c_void_p)
    def collect(wav, count, events):
        if wav and count:
            blocks.extend(ct.string_at(wav, count * 2))
        return 0

    lib.espeak_SetSynthCallback(collect)
    lib.espeak_Info.restype = ct.c_char_p
    ROOT.mkdir(parents=True, exist_ok=True)
    manifest = {
        "origin": "Synthetic formant speech, original fictional English dialogue. No human recordings.",
        "generator": "eSpeak NG " + lib.espeak_Info(None).decode(),
        "loader_version": version("espeakng-loader"),
        "language": "en",
        "license": "Apache-2.0 for the original scripts and generated fixtures. Engine not bundled.",
        "clips": {},
    }
    for name, (voice, line) in SCRIPT.items():
        blocks.clear()
        if lib.espeak_SetVoiceByName(voice.encode()) or lib.espeak_SetParameter(1, 155, 0):
            raise RuntimeError("could not configure voice")
        if lib.espeak_Synth(line.encode(), ct.c_size_t(len(line) + 1), 0, 1, 0, 1, None, None):
            raise RuntimeError("synthesis failed")
        audio = np.frombuffer(blocks, dtype="<i2").astype(float)
        # Windowed sinc filter before offline conversion to the package's 16 kHz PCM profile.
        t = np.arange(-64, 65)
        taps = np.sinc(t * 14500 / rate) * np.hamming(len(t))
        x = np.convolve(audio, taps / taps.sum(), mode="same")
        out = np.interp(np.arange(0, len(x), rate / 16000), np.arange(len(x)), x)
        out = np.rint(out * (26000 / np.abs(out).max())).astype("<i2")
        path = ROOT / f"{name}.wav"
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(out.tobytes())
        manifest["clips"][name] = {
            "text": line,
            "voice": voice,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        print(name, len(out), "samples")
    (ROOT / "provenance.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
