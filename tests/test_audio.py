import hashlib
import io
import wave
from pathlib import Path
from typing import Literal

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from voxfuzz.audio import Clip, active_ms, decode_g711, encode_g711, read_wav, transform
from voxfuzz.contracts import Conditions, Window


def tone(hz: int = 1000) -> Clip:
    return Clip(
        np.rint(6000 * np.sin(2 * np.pi * hz * np.arange(16000) / 16000)).astype("int16"), 16000
    )


@pytest.mark.parametrize(
    "law,pcm_digest,code_digest",
    [
        (
            "alaw",
            "38488f6fd710f4686360edc4d38639f96c491595ef93f8eb8d62d5e07ca6ce7b",
            "e04788d110e58ff8c70c93b8480190d973e3b67876b6119abbaec766cc75c174",
        ),
        (
            "mulaw",
            "81d633c9e6972a18c74a58720b96cb8ca0bdd096d4060b646dd708c3b846019a",
            "3dab54339e520bb2c924826e3b72a917a2b612e9fd12fc867500f1d983a75827",
        ),
    ],
)
def test_full_codec_ranges(
    law: Literal["mulaw", "alaw"], pcm_digest: str, code_digest: str
) -> None:
    # Reference SHA-256 digests from CPython 3.11.9 audioop, signed little-endian PCM16.
    pcm = np.arange(-32768, 32768, dtype=np.int16)
    codes = np.arange(256, dtype=np.uint8)
    assert hashlib.sha256(encode_g711(pcm, law).tobytes()).hexdigest() == pcm_digest
    assert (
        hashlib.sha256(decode_g711(codes, law).astype("<i2").tobytes()).hexdigest() == code_digest
    )


def test_telephone_antialias_and_duration() -> None:
    config = Conditions(telephone=True)
    band = transform(tone(), config, 8)
    assert band.rate == 8000 and len(band.samples) == 8000
    assert abs(float(np.max(np.abs(band.samples[100:-100]))) - 6000) < 50
    for frequency in (50, 5000):
        outside = transform(tone(frequency), config, 8)
        assert np.max(np.abs(outside.samples[100:-100])) < 25


@pytest.mark.parametrize(
    "law,encoded,decoded",
    [
        ("mulaw", [0, 127, 255, 255, 128], [-32124, 0, 0, 0, 32124]),
        ("alaw", [42, 85, 213, 213, 170], [-32256, -8, 8, 8, 32256]),
    ],
)
def test_g711_reference_points(
    law: Literal["mulaw", "alaw"], encoded: list[int], decoded: list[int]
) -> None:
    # mu-law has two zero codes. A-law represents the two smallest levels by +/-8.
    x = np.array([-32768, 0, 0, 1, 32767], dtype=np.int16)
    code = np.array(encoded, dtype=np.uint8)
    assert decode_g711(code, law).tolist() == decoded
    assert encode_g711(x, law)[[0, 2, 3, 4]].tolist() == code[[0, 2, 3, 4]].tolist()
    table = np.arange(256, dtype=np.uint8)
    result = encode_g711(decode_g711(table, law), law)
    if law == "mulaw":
        table[127] = 255
    np.testing.assert_array_equal(result, table)


@given(st.integers(-32768, 32767), st.integers(1, 256))
def test_identity_does_not_change_pcm(value: int, size: int) -> None:
    src = Clip(np.full(size, value, dtype=np.int16), 8000)
    result = transform(src, Conditions(), 23)
    np.testing.assert_array_equal(result.samples, src.samples)


def test_seed_and_snr() -> None:
    clip = tone()
    cfg = Conditions(noise_snr_db=20)
    a = transform(clip, cfg, 11)
    assert a.wav() == transform(clip, cfg, 11).wav()
    assert a.wav() != transform(clip, cfg, 12).wav()
    snr = 20 * np.log10(
        np.linalg.norm(clip.samples.astype(float))
        / np.linalg.norm(a.samples.astype(float) - clip.samples)
    )
    assert snr == pytest.approx(20, abs=0.02)


def test_gain_clip_overlap_and_silence() -> None:
    clip = tone()
    louder = transform(clip, Conditions(gain_db=6.0206), 0)
    assert np.max(louder.samples) == 12000
    clipped = transform(clip, Conditions(gain_db=24, clip=0.5), 0)
    assert (clipped.samples.min(), clipped.samples.max()) == (-16384, 16384)
    result = transform(
        clip,
        Conditions(
            insert_silence=Window(start_ms=200, duration_ms=30),
            dropout=Window(start_ms=230, duration_ms=70),
        ),
        0,
    )
    assert len(result.samples) == 16480
    assert not result.samples[3200:4800].any()
    np.testing.assert_array_equal(result.samples[4800:], clip.samples[4320:])
    mixed = transform(clip, Conditions(overlap_ms=500), 0, clip)
    np.testing.assert_array_equal(mixed.samples[:8000], clip.samples[:8000])
    assert mixed.samples[8000:].max() == 8100
    silent = transform(clip, Conditions(dropout=Window(start_ms=0, duration_ms=1000)), 0)
    assert active_ms(silent) == 0 and active_ms(clip) == 1000
    with pytest.raises(ValueError, match="outside"):
        transform(clip, Conditions(dropout=Window(start_ms=1000, duration_ms=100)), 0)


def test_wav_limits(tmp_path: Path) -> None:
    f = tmp_path / "clip.wav"
    f.write_bytes(tone().wav())
    assert read_wav(f)[0].wav() == f.read_bytes()
    for bad in (b"not wave", tone().wav()[:-2]):
        f.write_bytes(bad)
        with pytest.raises(ValueError):
            read_wav(f)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setparams((2, 2, 16000, 0, "NONE", "none"))
        stream.writeframes(bytes(20))
    f.write_bytes(buf.getvalue())
    with pytest.raises(ValueError, match="mono"):
        read_wav(f)


def test_clip_owns_immutable_samples() -> None:
    data = np.arange(100, dtype=np.int16)
    clip = Clip(data, 16000)
    data[:] = 0
    assert clip.samples[4] == 4
    with pytest.raises(ValueError):
        clip.samples.setflags(write=True)


@pytest.mark.parametrize("offset,value", [(34, 12), (32, 4), (28, 100), (40, 31999)])
def test_wav_header_must_describe_complete_pcm16_frames(
    tmp_path: Path, offset: int, value: int
) -> None:
    data = bytearray(tone().wav())
    data[offset : offset + 2] = value.to_bytes(2, "little")
    path = tmp_path / "bad.wav"
    path.write_bytes(data)
    with pytest.raises(ValueError):
        read_wav(path)
