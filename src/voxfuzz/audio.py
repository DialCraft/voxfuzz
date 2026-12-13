"""Short mono PCM fixtures and offline waveform conditions. No transport simulation."""

import hashlib
import io
import struct
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from .contracts import Conditions

PROCESSING_VERSION = 1
MAX_SECONDS = 60
MAX_BYTES = 2 * 16000 * MAX_SECONDS + 4096
PCM = NDArray[np.int16]
Signal = NDArray[np.float64]
Law = Literal["mulaw", "alaw"]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Clip:
    samples: PCM
    rate: int

    def __post_init__(self) -> None:
        if self.rate not in (8000, 16000) or self.samples.dtype != np.int16:
            raise ValueError("expected signed PCM16 at 8 or 16 kHz")
        if self.samples.ndim != 1 or not 0 < len(self.samples) <= self.rate * MAX_SECONDS:
            raise ValueError("expected nonempty mono audio up to 60 seconds")
        # A read-only view of mutable PCM can still change through its owner.
        # Share only immutable backing bytes across targets and adapter sessions.
        object.__setattr__(self, "samples", np.frombuffer(self.samples.tobytes(), dtype=np.int16))

    def wav(self) -> bytes:
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as stream:
            stream.setparams((1, 2, self.rate, 0, "NONE", "not compressed"))
            stream.writeframes(self.samples.astype("<i2", copy=False).tobytes())
        return buffer.getvalue()

    def stats(self) -> dict[str, int | float | str]:
        x = self.samples.astype(float) / 32768
        return {
            "sha256": digest(self.wav()),
            "sample_rate": self.rate,
            "samples": len(x),
            "duration_s": len(x) / self.rate,
            "peak": float(np.max(np.abs(x))),
            "rms": float(np.sqrt(np.mean(x**2))),
            "rail_samples": int(
                np.count_nonzero((self.samples == -32768) | (self.samples == 32767))
            ),
        }


def read_wav(path: Path) -> tuple[Clip, str]:
    if not path.is_file() or path.is_symlink() or path.resolve().parent != path.parent.resolve():
        raise ValueError("expected a regular WAV file inside the fixture directory")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("WAV exceeds the fixture size limit")
    return decode_wav(data), digest(data)


def _check_pcm_header(data: bytes) -> None:
    """wave rounds non-byte sample widths up and discards partial frames."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("invalid WAV header")
    limit = 8 + struct.unpack_from("<I", data, 4)[0]
    if limit > len(data):
        raise ValueError("truncated WAV file")
    offset = 12
    found_format = False
    while offset + 8 <= limit:
        kind, size = struct.unpack_from("<4sI", data, offset)
        offset += 8
        if offset + size > limit:
            raise ValueError("truncated WAV chunk")
        if kind == b"fmt ":
            if size < 16 or found_format:
                raise ValueError("invalid WAV format")
            encoding, channels, rate, byte_rate, alignment, bits = struct.unpack_from(
                "<HHIIHH", data, offset
            )
            if (channels, alignment, bits, byte_rate) != (1, 2, 16, rate * 2):
                raise ValueError("expected uncompressed mono PCM16 WAV")
            if encoding == 0xFFFE and (
                size < 40 or struct.unpack_from("<H", data, offset + 18)[0] != 16
            ):
                raise ValueError("expected 16 valid bits in extensible PCM")
            found_format = True
        if kind == b"data":
            if not found_format or size % 2:
                raise ValueError("invalid PCM16 frames")
            return
        offset += size + (size % 2)
    raise ValueError("missing WAV data")


def decode_wav(data: bytes) -> Clip:
    if len(data) > MAX_BYTES:
        raise ValueError("WAV exceeds the fixture size limit")
    _check_pcm_header(data)
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getcomptype() != "NONE":
                raise ValueError("expected uncompressed mono PCM16 WAV")
            n, rate = wav.getnframes(), wav.getframerate()
            if rate not in (8000, 16000) or not 0 < n <= MAX_SECONDS * rate:
                raise ValueError("expected 8 or 16 kHz WAV up to 60 seconds")
            frames = wav.readframes(n)
            if len(frames) != 2 * n:
                raise ValueError("truncated WAV samples")
    except (EOFError, wave.Error, RuntimeError, OverflowError) as exc:
        raise ValueError("invalid WAV header") from exc
    return Clip(np.frombuffer(frames, dtype="<i2").astype(np.int16), rate)


def encode_g711(pcm: PCM, law: Law) -> NDArray[np.uint8]:
    """Encode signed PCM16 using G.711 segment and quantization bits."""
    x = pcm.astype(np.int32)
    if law == "mulaw":
        # Quantize to signed 14-bit precision before biasing.
        magnitude = np.minimum(np.abs(x >> 2), 8158) + 33
        exponent = np.floor(np.log2(magnitude)).astype(np.int32) - 5
        levels = (magnitude >> (exponent + 1)) & 15
        mask = np.where(x < 0, 0x7F, 0xFF)
    else:
        magnitude = np.where(x < 0, -x - 1, x)
        exponent = np.floor(np.log2(np.maximum(128, magnitude))).astype(np.int32) - 7
        levels = (magnitude >> np.maximum(4, exponent + 3)) & 15
        mask = np.where(x < 0, 0x55, 0xD5)
    return (((exponent << 4) | levels) ^ mask).astype(np.uint8)


def decode_g711(data: NDArray[np.uint8], law: Law) -> PCM:
    word = data.astype(np.int32) ^ (0xFF if law == "mulaw" else 0x55)
    level, exponent = word & 15, (word >> 4) & 7
    if law == "mulaw":
        magnitude = (((level << 3) + 132) << exponent) - 132
        return np.where(word & 128, -magnitude, magnitude).astype(np.int16)
    base = (level << 4) + 8
    magnitude = np.where(exponent == 0, base, (base + 256) << np.maximum(0, exponent - 1))
    return np.where(word & 128, magnitude, -magnitude).astype(np.int16)


def _bandpass(x: Signal, rate: int) -> Signal:
    t = np.arange(-128, 129)

    def lowpass(hz: int) -> Signal:
        taps = np.sinc(t * (2 * hz / rate)) * np.hamming(len(t))
        return taps / taps.sum()

    # Centering compensates the FIR group delay. Zero padding fixes the edge convention.
    return np.convolve(np.pad(x, 128), lowpass(3400) - lowpass(300), mode="valid")


def transform(clip: Clip, config: Conditions, seed: int, background: Clip | None = None) -> Clip:
    rate, x = clip.rate, clip.samples.astype(float) / 32768
    if config.overlap_ms is not None:
        if background is None:
            raise ValueError("overlap requires a background clip")
        start = config.overlap_ms * rate // 1000
        if start >= len(x):
            raise ValueError("overlap begins outside the source audio")
        other = background.samples.astype(float) / 32768
        if background.rate != rate:
            if background.rate > rate:
                other = _bandpass(other, background.rate)[::2]
            else:
                other = np.interp(np.arange(len(other) * 2) / 2, np.arange(len(other)), other)
        n = min(len(other), len(x) - start)
        x[start : start + n] += 0.35 * other[:n]
    if config.telephone:
        x = _bandpass(x, rate)[:: rate // 8000]
        rate = 8000
    x = x * (10 ** (config.gain_db / 20))
    if config.noise_snr_db is not None:
        rng = np.random.Generator(np.random.PCG64(seed))
        noise = rng.normal(size=len(x))
        noise *= np.linalg.norm(x) / max(float(np.linalg.norm(noise)), 1e-12)
        x += noise * (10 ** (-config.noise_snr_db / 20))
    x = np.clip(x, -config.clip, config.clip)
    pcm = np.rint(x * 32768).clip(-32768, 32767).astype(np.int16)
    if config.codec != "pcm":
        pcm = decode_g711(encode_g711(pcm, config.codec), config.codec)
    # Edits occur in output time. Dropouts preserve length and insertions extend it.
    if window := config.insert_silence:
        start, count = window.start_ms * rate // 1000, window.duration_ms * rate // 1000
        if start > len(pcm) or len(pcm) + count > MAX_SECONDS * rate:
            raise ValueError("silence insertion outside audio limits")
        pcm = np.concatenate((pcm[:start], np.zeros(count, dtype=np.int16), pcm[start:]))
    if window := config.dropout:
        start, count = window.start_ms * rate // 1000, window.duration_ms * rate // 1000
        if start >= len(pcm):
            raise ValueError("dropout begins outside the audio")
        pcm[start : start + count] = 0
    return Clip(pcm, rate)


def active_ms(clip: Clip) -> int:
    """Count 20 ms frames above -40 dBFS RMS. This is a signal test, not ASR."""
    width = clip.rate // 50
    x = clip.samples[: len(clip.samples) // width * width].astype(float) / 32768
    return 20 * int(np.count_nonzero(np.mean(x.reshape(-1, width) ** 2, axis=1) > 1e-4))
