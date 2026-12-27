import pytest
import os
import struct
import tempfile

import numpy as np

from wav2c64.core import (Settings, apply_preset, convert, load_wav, write_wav16,
                          resample, preview_audio, sample_text, output_length)
from wav2c64.export import valid_name, build_project


def _write_raw_wav(path, frames, rate, ch, bits, tag=1):
    data = frames.tobytes()
    block = ch * bits // 8
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE")
        f.write(b"fmt " + struct.pack("<IHHIIHH", 16, tag, ch, rate, rate * block, block, bits))
        f.write(b"data" + struct.pack("<I", len(data)) + data)


def test_load_formats():
    t = np.arange(1000) / 22050.0
    sig = 0.5 * np.sin(2 * np.pi * 300 * t)
    with tempfile.TemporaryDirectory() as d:
        cases = {
            "u8": ((sig * 127 + 128).astype(np.uint8), 8, 1),
            "s16": ((sig * 32767).astype("<i2"), 16, 1),
            "s32": ((sig * 2147483647).astype("<i4"), 32, 1),
            "f32": (sig.astype("<f4"), 32, 3),
        }
        for name, (arr, bits, tag) in cases.items():
            p = os.path.join(d, name + ".wav")
            _write_raw_wav(p, arr, 22050, 1, bits, tag)
            w = load_wav(p)
            assert w.rate == 22050 and w.channels == 1 and w.frames == 1000
            assert np.max(np.abs(w.mono() - sig)) < 0.02, name
        # 24 bit stereo
        v = (np.stack([sig, -sig], 1) * 8388607).astype(np.int32)
        b = np.zeros((1000, 2, 3), np.uint8)
        for i in range(3):
            b[:, :, i] = (v >> (8 * i)) & 0xff
        p = os.path.join(d, "s24.wav")
        _write_raw_wav(p, b, 22050, 2, 24)
        w = load_wav(p)
        assert w.channels == 2
        assert np.max(np.abs(w.data[:, 0] - sig)) < 0.001
        # writer round trip
        p = os.path.join(d, "rt.wav")
        write_wav16(p, sig, 22050)
        assert np.max(np.abs(load_wav(p).mono() - sig)) < 0.001


def test_resample_length_and_tone():
    rate_in, rate_out = 48000, 8000
    t = np.arange(48000) / rate_in
    x = np.sin(2 * np.pi * 440 * t)
    y = resample(x, rate_in, rate_out)
    assert len(y) == 8000
    ty = np.arange(8000) / rate_out
    assert np.max(np.abs(y[100:-100] - np.sin(2 * np.pi * 440 * ty[100:-100]))) < 0.02
    # frequencies above Nyquist are removed
    z = resample(np.sin(2 * np.pi * 6000 * t), rate_in, rate_out)
    assert np.max(np.abs(z[200:-200])) < 0.05


def test_silence_is_level_8_and_range():
    x = np.concatenate([np.zeros(2000), 0.9 * np.sin(np.arange(4000) * 0.05), np.zeros(2000)])
    for preset in ("quality", "clean"):
        s = Settings()
        apply_preset(s, preset)
        r = convert(x, 8000, 0, len(x), s)
        assert r.samples == len(x)
        assert set(r.nibbles[:1500].tolist()) == {8}
        assert r.nibbles.max() <= 15
        assert len(r.nibbles) % 2 == 0
        assert r.snr_db is not None


def test_trim_and_truncate():
    x = np.random.default_rng(1).uniform(-0.5, 0.5, 48000)
    s = Settings()
    r = convert(x, 48000, 12000, 36000, s)
    assert r.wanted_samples == output_length(24000, 48000, 8000) == 4000
    r2 = convert(x, 48000, 0, 48000, s, max_bytes=500)
    assert r2.truncated and r2.samples == 1000 and r2.data_bytes == 500


@pytest.mark.parametrize("method", ["d418", "mahoney", "oscdac", "mozer"])
def test_methods_convert_and_fit(method):
    rate = 22050
    t = np.arange(rate) / rate
    x = 0.6 * np.sin(2 * np.pi * 220 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))
    s = Settings(method=method)
    apply_preset(s, "speech")
    assert s.method == method                  # presets keep the method
    r = convert(x, rate, 0, len(x), s)
    assert r.method == method and r.samples > 0
    assert len(r.preview) == r.samples
    assert np.max(np.abs(r.preview)) <= 1.0001
    if method in ("mahoney", "oscdac"):
        assert r.data_bytes % 256 == 0 and r.data_bytes >= r.samples
        assert r.payload[r.samples:] == bytes([128]) * (r.data_bytes - r.samples)
    if method == "oscdac":
        assert 11700 < r.rate < 11760
    if method == "mozer":
        assert r.payload[-1] == 0 and r.data_bytes < r.samples // 2
    # memory limit
    lim = max(256, r.data_bytes // 2)
    r2 = convert(x, rate, 0, len(x), s, max_bytes=lim)
    assert r2.truncated and r2.data_bytes <= lim and r2.samples < r.samples
    txt = sample_text(r, "x.wav")
    assert "Method: %s" % method in txt and "SAMPLE_BYTES = %d" % r.data_bytes in txt


def test_mozer_roundtrip_and_format():
    from wav2c64 import mozer
    rate = 8000
    t = np.arange(rate) / rate
    f0 = 120 + 10 * t
    x = sum(np.sin(2 * np.pi * k * np.cumsum(f0) / rate) / k for k in range(1, 8)) * 0.4
    x[3000:3600] = np.random.default_rng(3).normal(0, 0.2, 600)   # unvoiced
    x[5000:6000] = 0.0                                             # pause
    for quarter in (False, True):
        st = mozer.encode(x, rate, max_repeat=2, full_half=not quarter)
        out = mozer.decode(st)
        assert abs(len(out) - len(x)) < 300
        kinds = {st[a] & 0xc0 for a, b in mozer.records(st)}
        assert 0xc0 in kinds and 0x80 in kinds and (0x00 in kinds or 0x40 in kinds)
        assert sum(b - a for a, b in mozer.records(st)) + 1 == len(st)
        cut = mozer.truncate(st, len(st) // 2)
        assert len(cut) <= len(st) // 2 and cut[-1] == 0
        assert mozer.decode(cut) == out[:len(mozer.decode(cut))]
    lv = mozer.levels(st)
    assert lv.min() >= 0 and lv.max() <= 15


def test_preview_and_text():
    x = 0.5 * np.sin(np.arange(800) * 0.1)
    s = Settings()
    r = convert(x, 8000, 0, 800, s)
    p = preview_audio(r, 44100)
    assert abs(len(p) - 800 * 44100 / 8000) < 2
    assert np.max(np.abs(p)) <= 0.86
    txt = sample_text(r, "x.wav")
    assert "SAMPLE_RATE  = 8000" in txt
    data = [int(v, 16) for line in txt.splitlines() if line.startswith("!byte")
            for v in line[6:].replace("$", "").split(",")]
    assert bytes(data) == r.packed()


def test_names():
    assert valid_name("over") and valid_name("my_sample-2")
    assert not valid_name("") and not valid_name("a b") and not valid_name("x" * 17)
    x = 0.5 * np.sin(np.arange(400) * 0.1)
    r = convert(x, 8000, 0, 400, Settings())
    files = build_project("demo", r, Settings())
    assert set(files) == {"demo.asm", "demo.txt", "demo.prg"}
    assert '!source "demo.txt"' in files["demo.asm"]
    assert files["demo.prg"][:2] == b"\x01\x08"


def _tone(rate=8000, secs=3.0):
    t = np.arange(int(rate * secs)) / float(rate)
    return 0.8 * np.sin(2 * np.pi * 440 * t)


def test_fade_in_and_out_independent():
    from wav2c64.core import fade_lengths, apply_fades
    x = np.ones(8000)
    s = Settings()
    assert fade_lengths(8000, 8000, s) == (0, 0)
    assert np.array_equal(apply_fades(x, 8000, s), x)
    # only fade in
    s.fade_in, s.fade_in_s = True, 0.5
    y = apply_fades(x, 8000, s)
    assert y[0] == 0.0 and abs(y[2000] - 0.5) < 1e-3 and np.all(y[4000:] == 1.0)
    assert np.all(np.diff(y[:4000]) > 0)
    # only fade out
    s = Settings(fade_out=True, fade_out_s=0.25)
    y = apply_fades(x, 8000, s)
    assert np.all(y[:6000] == 1.0) and y[-1] == 0.0 and np.all(np.diff(y[6000:]) < 0)
    # both, longer than the signal -> shortened, they meet
    s = Settings(fade_in=True, fade_in_s=3.0, fade_out=True, fade_out_s=1.0)
    fi, fo = fade_lengths(8000, 8000, s)
    assert fi + fo == 8000 and fi == 6000
    y = apply_fades(x, 8000, s)
    assert y[0] == 0.0 and y[-1] == 0.0 and np.max(y) <= 1.0


def test_convert_with_fades():
    mono = _tone()
    s = Settings(sample_rate=8000)
    apply_preset(s, "clean")
    plain = convert(mono, 8000, 0, len(mono), s)
    s.fade_in, s.fade_in_s = True, 1.0
    s.fade_out, s.fade_out_s = True, 0.5
    r = convert(mono, 8000, 0, len(mono), s)
    lv = r.nibbles[:r.samples].astype(int) - 8
    # starts and ends in silence (level 8), middle untouched
    assert np.all(lv[:50] == 0) and np.all(lv[-50:] == 0)
    assert np.array_equal(r.nibbles[9000:19000], plain.nibbles[9000:19000])
    # loudness rises during fade in, falls during fade out
    def peak(a, b):
        return np.max(np.abs(lv[a:b]))
    assert peak(0, 800) < peak(3200, 4000) < peak(7000, 8000)
    assert peak(23200, 24000) < peak(20000, 20800)
    # settings survive the save/load round trip
    s2 = Settings.from_dict(s.to_dict())
    assert s2.fade_in and s2.fade_out and s2.fade_in_s == 1.0 and s2.fade_out_s == 0.5
