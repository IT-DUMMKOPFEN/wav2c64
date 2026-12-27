"""Tests: built-in assembler vs. ACME, and all four players run cycle
exact in a 6502 emulator (py65); the audio tests use the reSIDfp SID
emulation."""

import os
import shutil
import subprocess
import tempfile

import numpy as np
import pytest

from wav2c64 import mozer, sidtables
from wav2c64.core import Settings, convert
from wav2c64.export import build_project, write_project, player_info
from wav2c64.sidconst import OSC_PERIOD_PAL, OSC_PERIOD_NTSC, METHODS

pytest.importorskip("py65")
from sidrender import SidRun  # noqa: E402

RATES = {"d418": 8000, "mahoney": 8000, "oscdac": 8000, "mozer": 8000}


def _signal(n, rate):
    t = np.arange(n) / float(rate)
    # vowel-like: a few harmonics with a slow pitch glide + a noisy part
    f0 = 140 + 20 * t
    ph = 2 * np.pi * np.cumsum(f0) / rate
    x = sum(np.sin(k * ph) / k for k in range(1, 12)) * 0.5
    x[n // 2:n // 2 + n // 8] = np.random.default_rng(1).normal(0, 0.3, n // 8)
    return x * np.hanning(n) ** 0.2


def _make(method, seconds=0.3, **kw):
    s = Settings(method=method, sample_rate=RATES[method])
    for k, v in kw.items():
        setattr(s, k, v)
    rate = 44100
    x = _signal(int(seconds * rate), rate)
    r = convert(x, rate, 0, len(x), s)
    files = build_project("test", r, s, "synthetic")
    return files["test.prg"], r, s


def _finished(run):
    return run.screen_row(12).startswith("finished")


def _nmi_writes(run, reg=0x18):
    c0 = run.nmi_cycles[0]
    return [v for c, r, v in run.writes if r == reg and c >= c0]


# ---------------------------------------------------------------------
@pytest.mark.parametrize("method", METHODS)
def test_player_fits_memory(method):
    start, free = player_info(8000, method)
    assert 0x0900 < start < 0x1800
    assert free > 46000


@pytest.mark.skipif(shutil.which("acme") is None, reason="ACME not installed")
@pytest.mark.parametrize("method,machine,sid,loop", [
    ("d418", 0, 0, False), ("d418", 1, 2, True), ("mahoney", 0, 0, False),
    ("mahoney", 2, 1, True), ("oscdac", 0, 0, False), ("oscdac", 1, 1, True),
    ("mozer", 0, 0, False), ("mozer", 2, 2, True)])
def test_identical_to_acme(method, machine, sid, loop):
    prg, r, s = _make(method, 0.1, machine=machine, sid=sid, loop=loop)
    files = build_project("test", r, s, "synthetic")
    with tempfile.TemporaryDirectory() as d:
        write_project(d, {k: v for k, v in files.items() if not k.endswith(".prg")})
        subprocess.run(["acme", "test.asm"], cwd=d, check=True)
        with open(os.path.join(d, "test.prg"), "rb") as f:
            acme_prg = f.read()
    assert acme_prg == files["test.prg"]


@pytest.mark.parametrize("sid8580", [False, True])
def test_d418_plays_all_samples(sid8580):
    prg, r, s = _make("d418")
    run = SidRun(prg, sid8580=sid8580)
    assert run.run_until(lambda: _finished(run), 2.0)
    played = [v & 0x0f for v in _nmi_writes(run)]
    assert played[:r.samples] == [int(v) for v in r.nibbles[:r.samples]]


@pytest.mark.parametrize("sid8580", [False, True])
def test_mahoney_plays_table_values(sid8580):
    prg, r, s = _make("mahoney")
    run = SidRun(prg, sid8580=sid8580)
    assert run.run_until(lambda: _finished(run), 2.0)
    lut = sidtables.MAHONEY_LUT_8580 if sid8580 else sidtables.MAHONEY_LUT_6581
    k = list(r.payload[:r.samples])
    assert _nmi_writes(run)[:r.samples] == [lut[v] for v in k]
    # one write per NMI, exact sample clock (screen off, no jitter > 3)
    cs = [c for c, reg, v in run.writes if reg == 0x18 and c >= run.nmi_cycles[0]]
    d = np.diff(cs[:r.samples])
    assert abs(np.median(d) - 985248 // 8000) <= 1
    assert np.percentile(np.abs(d - np.median(d)), 99) <= 3


@pytest.mark.parametrize("ntsc,sid8580", [(False, False), (True, True)])
def test_oscdac_cycle_exact(ntsc, sid8580):
    prg, r, s = _make("oscdac", machine=2 if ntsc else 1)
    run = SidRun(prg, ntsc=ntsc, sid8580=sid8580)
    assert run.run_until(lambda: _finished(run), 2.0)
    w1 = [c for c, reg, v in run.writes if reg == 0x12 and v == 0x11]
    period = OSC_PERIOD_NTSC if ntsc else OSC_PERIOD_PAL
    assert set(np.diff(w1).tolist()) == {period}        # incl. page changes
    lut = sidtables.OSC_LUT_8580 if sid8580 else sidtables.OSC_LUT_6581
    freq = [v for c, reg, v in run.writes if reg == 0x0f and c > w1[0]]
    k = list(r.payload[:r.samples])
    assert freq[256:256 + r.samples] == [lut[v] for v in k]   # after the soft start
    # the per sample write pattern relative to "+0"
    c0 = w1[10]
    pat = [(c - c0, reg, v) for c, reg, v in run.writes if c0 <= c < c0 + period]
    assert [(t, reg) for t, reg, v in pat] == [(0, 0x12), (4, 0x12), (8, 0x12),
                                               (16, 0x0f), (20, 0x12)]


@pytest.mark.parametrize("sid8580", [False, True])
def test_mozer_decodes_exactly(sid8580):
    prg, r, s = _make("mozer", 0.4)
    run = SidRun(prg, sid8580=sid8580)
    assert run.run_until(lambda: _finished(run), 2.0)
    played = _nmi_writes(run)
    ref = [int(v) for v in mozer.levels(r.payload)]
    i = played.index(ref[0]) if ref[0] in played[:16] else 0
    assert played[i:i + len(ref)] == ref
    # the decoder keeps up: (almost) one write per NMI
    cs = [c for c, reg, v in run.writes if reg == 0x18 and c >= run.nmi_cycles[0]]
    d = np.diff(cs[16:len(ref)])
    assert np.sum(d > 1.5 * np.median(d)) <= 3


@pytest.mark.parametrize("method", METHODS)
def test_keys_space_q_and_run_again(method):
    prg, r, s = _make(method, 0.6)
    run = SidRun(prg)
    run.press("space", 0.25, 0.12)          # restart while playing
    run.run_until(lambda: run.cycle > 0.5 * run.clock, 1.0)
    assert run.screen_row(12).startswith("playing")
    assert run.run_until(lambda: _finished(run), 3.0)
    t = run.cycle / run.clock
    run.press("space", t + 0.05, 0.1)       # play again after the end
    run.run_until(lambda: not _finished(run), t + 0.5)
    run.press("q", t + 0.3, 0.12)           # quit while playing
    assert run.run_until(lambda: run.returned, 2.0) and run.returned
    assert run.screen_row(12).startswith("bye")
    assert run.mem[0x01] == 0x37            # ROMs on again


@pytest.mark.parametrize("method", ["d418", "mahoney", "oscdac", "mozer"])
def test_loop_mode(method):
    prg, r, s = _make(method, 0.15, loop=True)
    run = SidRun(prg)
    run.run_until(lambda: False, 0.15 * 2.5 + 0.2)
    assert not _finished(run)               # still playing
    assert run.screen_row(12).startswith("playing")


# ---------------------------------------------------------------------
# audio quality in the reSIDfp emulation
# ---------------------------------------------------------------------
def _quality(method, sid8580):
    prg, r, s = _make(method, 0.6, highpass_hz=0.0, comp_ratio=1.0, limiter_db=0.0,
                      gate_db=0.0)
    run = SidRun(prg, sid8580=sid8580)
    run.run_until(lambda: _finished(run), 3.0)
    if method == "oscdac":
        c0 = [c for c, reg, v in run.writes if reg == 0x12 and v == 0x11][256]
        period = OSC_PERIOD_PAL
    else:
        c0 = run.nmi_cycles[0]
        period = 985248 // r.rate
    from sidrender import coherence_snr
    return coherence_snr(run.render(44100, t0_cycle=c0), r.signal, period, run.clock)


@pytest.mark.parametrize("sid8580", [False, True])
def test_8bit_methods_sound_better(sid8580):
    pytest.importorskip("pyresidfp")
    q4 = _quality("d418", sid8580)
    qm = _quality("mahoney", sid8580)
    qo = _quality("oscdac", sid8580)
    assert q4 > 12
    assert qm > q4 + 3
    assert qo > q4 + 3
