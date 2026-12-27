"""Audio processing: WAV loading, resampling, sound shaping and 4-bit
quantisation for the C64 player. Pure Python + NumPy, no GUI code."""

import math
import struct
from dataclasses import dataclass, asdict, field

import numpy as np

from . import APP_NAME, VERSION
from . import mozer, sidtables
from .sidconst import METHODS, RATE_LIMITS, osc_rate

C64_MEMORY_END = 0xD000     # sample data must end below the I/O area


# ---------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------
@dataclass
class Settings:
    sample_rate: int = 8000       # target rate in Hz
    normalize: bool = True
    gain_db: float = 0.0
    highpass_hz: float = 80.0     # 0 = off
    comp_ratio: float = 3.0       # <= 1 = off
    comp_threshold_db: float = -20.0
    limiter_db: float = 6.0       # 0 = off
    gate_db: float = -30.0        # 0 = off
    noise_shaping: float = 0.0    # 0..1
    dither: bool = False
    machine: int = 0              # 0 auto, 1 PAL, 2 NTSC
    sid: int = 0                  # 0 auto, 1 6581, 2 8580
    loop: bool = False
    preset: str = "quality"       # "quality", "clean" or "custom"
    fade_in: bool = False         # fade in from 0 % to 100 %
    fade_in_s: float = 1.0        # length in seconds
    fade_out: bool = False        # fade out from 100 % to 0 %
    fade_out_s: float = 1.0
    method: str = "d418"          # "d418", "mahoney", "oscdac", "mozer"
    lowpass_hz: float = 0.0       # 0 = off (else limited to 0.45 * rate)
    presence_db: float = 0.0      # speech presence boost around 2.8 kHz
    deess: bool = False           # tame sharp "s" sounds
    comp_attack_ms: float = 2.0
    comp_release_ms: float = 120.0
    mozer_repeat: int = 2         # Mozer: max. repeats of one pitch period
    mozer_quarter: bool = False   # Mozer: store only a quarter period (smaller)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        s = cls()
        for k, v in (d or {}).items():
            if hasattr(s, k):
                try:
                    setattr(s, k, type(getattr(s, k))(v))
                except (TypeError, ValueError):
                    pass
        return s


_NEUTRAL = dict(lowpass_hz=0.0, presence_db=0.0, deess=False,
                comp_attack_ms=2.0, comp_release_ms=120.0)
PRESETS = {
    "quality": dict(normalize=True, gain_db=0.0, highpass_hz=80.0, comp_ratio=3.0,
                    comp_threshold_db=-20.0, limiter_db=6.0, gate_db=-30.0,
                    noise_shaping=0.0, dither=False, **_NEUTRAL),
    # speech: band limit to the voice range, lift the consonants
    # (presence), tame "s" sounds, fast syllable compressor, clean pauses
    "speech": dict(normalize=True, gain_db=0.0, highpass_hz=150.0, comp_ratio=4.0,
                   comp_threshold_db=-24.0, limiter_db=6.0, gate_db=-36.0,
                   noise_shaping=0.0, dither=False, lowpass_hz=7000.0,
                   presence_db=4.0, deess=True, comp_attack_ms=1.0,
                   comp_release_ms=60.0),
    "clean": dict(normalize=True, gain_db=0.0, highpass_hz=0.0, comp_ratio=1.0,
                  comp_threshold_db=-20.0, limiter_db=0.0, gate_db=0.0,
                  noise_shaping=0.0, dither=False, **_NEUTRAL),
}
PRESET_NAMES = {"quality": "Quality (recommended)", "speech": "Speech (clear voice)",
                "clean": "Clean (no processing)", "custom": "Custom"}


def apply_preset(settings, name):
    for k, v in PRESETS[name].items():
        setattr(settings, k, v)
    settings.preset = name


# ---------------------------------------------------------------------
# WAV loading
# ---------------------------------------------------------------------
class WavError(Exception):
    pass


@dataclass
class Wav:
    data: np.ndarray          # float32, shape (frames, channels), -1..1
    rate: int
    bits: int
    is_float: bool
    path: str = ""

    @property
    def frames(self):
        return self.data.shape[0]

    @property
    def channels(self):
        return self.data.shape[1]

    @property
    def duration(self):
        return self.frames / float(self.rate)

    def mono(self):
        return self.data.mean(axis=1).astype(np.float64)


def load_wav(path):
    """Load PCM 8/16/24/32 bit or float 32/64 WAV (also EXTENSIBLE)."""
    with open(path, "rb") as f:
        buf = f.read()
    if len(buf) < 44 or buf[0:4] != b"RIFF" or buf[8:12] != b"WAVE":
        raise WavError("Not a RIFF/WAVE file.")
    pos, fmt, data = 12, None, None
    while pos + 8 <= len(buf):
        cid = buf[pos:pos + 4]
        clen = struct.unpack_from("<I", buf, pos + 4)[0]
        if cid == b"fmt ":
            fmt = buf[pos + 8:pos + 8 + clen]
        elif cid == b"data":
            end = min(len(buf), pos + 8 + clen)
            data = buf[pos + 8:end]
            break
        pos += 8 + clen + (clen & 1)
    if fmt is None or data is None:
        raise WavError("fmt or data chunk missing.")
    tag, ch, rate, _, block, bits = struct.unpack_from("<HHIIHH", fmt, 0)
    if tag == 0xFFFE and len(fmt) >= 26:
        tag = struct.unpack_from("<H", fmt, 24)[0]
    if ch == 0 or block == 0 or rate == 0:
        raise WavError("Invalid WAV header.")
    if tag == 1 and bits in (8, 16, 24, 32):
        is_float = False
    elif tag == 3 and bits in (32, 64):
        is_float = True
    else:
        raise WavError("Unsupported WAV format (tag %d, %d bit). "
                       "Please save as uncompressed PCM." % (tag, bits))
    frames = len(data) // block
    raw = np.frombuffer(data[:frames * block], dtype=np.uint8).reshape(frames, block)
    width = bits // 8
    raw = raw[:, :ch * width].reshape(frames, ch, width)
    if is_float:
        dt = np.float32 if bits == 32 else np.float64
        x = raw.copy().view(dt).reshape(frames, ch).astype(np.float32)
        x = np.nan_to_num(x)
    elif bits == 8:
        x = (raw[:, :, 0].astype(np.float32) - 128.0) / 128.0
    elif bits == 16:
        x = raw.copy().view("<i2").reshape(frames, ch).astype(np.float32) / 32768.0
    elif bits == 24:
        b = raw.astype(np.int32)
        v = b[:, :, 0] | (b[:, :, 1] << 8) | (b[:, :, 2] << 16)
        v = np.where(v & 0x800000, v - 0x1000000, v)
        x = v.astype(np.float32) / 8388608.0
    else:
        x = raw.copy().view("<i4").reshape(frames, ch).astype(np.float32) / 2147483648.0
    return Wav(np.ascontiguousarray(x), int(rate), int(bits), is_float, path)


def write_wav16(path, samples, rate):
    """Write mono or multi-channel float (-1..1) as 16 bit PCM WAV."""
    x = np.asarray(samples, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    pcm = np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2")
    ch = pcm.shape[1]
    data = pcm.tobytes()
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE")
        f.write(b"fmt " + struct.pack("<IHHIIHH", 16, 1, ch, rate, rate * ch * 2, ch * 2, 16))
        f.write(b"data" + struct.pack("<I", len(data)))
        f.write(data)


# ---------------------------------------------------------------------
# DSP
# ---------------------------------------------------------------------
def resample(x, rate_in, rate_out, n_out=None):
    """Band limited resampling (windowed sinc, Blackman window)."""
    x = np.asarray(x, dtype=np.float64)
    if rate_in == rate_out:
        return x.copy() if n_out is None else x[:n_out].copy()
    ratio = rate_in / float(rate_out)
    fc = min(1.0, rate_out / float(rate_in))
    half = int(math.ceil(16.0 / fc))
    fc *= 0.95
    if n_out is None:
        n_out = int(math.floor(len(x) / ratio))
    out = np.empty(n_out)
    offs = np.arange(-half + 1, half + 1)
    chunk = max(256, int(2_000_000 // (2 * half)))
    n_in = len(x)
    for c0 in range(0, n_out, chunk):
        idx_out = np.arange(c0, min(n_out, c0 + chunk))
        t = idx_out * ratio
        base = np.floor(t).astype(np.int64)
        k = base[:, None] + offs[None, :]
        d = t[:, None] - k
        s = np.sinc(fc * d)
        w = 0.42 + 0.5 * np.cos(np.pi * d / half) + 0.08 * np.cos(2 * np.pi * d / half)
        w[np.abs(d) >= half] = 0.0
        valid = (k >= 0) & (k < n_in)
        sw = s * w * valid
        vals = x[np.clip(k, 0, n_in - 1)]
        num = (vals * sw).sum(axis=1)
        den = sw.sum(axis=1)
        out[idx_out - 0] = np.where(den != 0, num / np.where(den == 0, 1, den), 0.0)
    return out


def highpass(x, fc, rate):
    """2nd order Butterworth high pass."""
    w = 2 * math.pi * fc / rate
    cw, al = math.cos(w), math.sin(w) / (2 * 0.7071)
    a0 = 1 + al
    b0 = (1 + cw) / 2 / a0
    b1 = -(1 + cw) / a0
    b2 = b0
    a1 = -2 * cw / a0
    a2 = (1 - al) / a0
    y = np.empty_like(x)
    x1 = x2 = y1 = y2 = 0.0
    for i, xi in enumerate(x.tolist()):
        yi = b0 * xi + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, xi, y1, yi
        y[i] = yi
    return y


def biquad(x, b0, b1, b2, a1, a2):
    y = np.empty_like(x)
    x1 = x2 = y1 = y2 = 0.0
    for i, xi in enumerate(x.tolist()):
        yi = b0 * xi + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, xi, y1, yi
        y[i] = yi
    return y


def lowpass(x, fc, rate):
    """2nd order Butterworth low pass."""
    w = 2 * math.pi * fc / rate
    cw, al = math.cos(w), math.sin(w) / (2 * 0.7071)
    a0 = 1 + al
    return biquad(x, (1 - cw) / 2 / a0, (1 - cw) / a0, (1 - cw) / 2 / a0,
                  -2 * cw / a0, (1 - al) / a0)


def peaking(x, fc, gain_db, q, rate):
    """Peaking EQ (RBJ cookbook)."""
    A = 10 ** (gain_db / 40.0)
    w = 2 * math.pi * fc / rate
    cw, al = math.cos(w), math.sin(w) / (2 * q)
    a0 = 1 + al / A
    return biquad(x, (1 + al * A) / a0, -2 * cw / a0, (1 - al * A) / a0,
                  -2 * cw / a0, (1 - al / A) / a0)


def deesser(x, rate, ratio=0.35):
    """Reduce the sharp band (around 's') when it dominates the signal."""
    fc = min(4500.0, 0.33 * rate)
    hf = highpass(x, fc, rate)
    e_hf = _envelope(hf, rate, 1.0, 40.0)
    e_all = _envelope(x, rate, 1.0, 40.0)
    lim = ratio * e_all
    g = np.ones_like(x)
    m = e_hf > lim
    g[m] = lim[m] / e_hf[m]
    return x - hf * (1.0 - g)


def _envelope(x, rate, att_ms, rel_ms):
    """Peak envelope forward and backward (acts like look-ahead)."""
    ga = math.exp(-1.0 / (rate * att_ms / 1000.0))
    gr = math.exp(-1.0 / (rate * rel_ms / 1000.0))
    a = np.abs(x).tolist()
    n = len(a)
    e = [0.0] * n
    v = 0.0
    for i in range(n):
        ai = a[i]
        v = ga * v + (1 - ga) * ai if ai > v else gr * v + (1 - gr) * ai
        e[i] = v
    v = 0.0
    for i in range(n - 1, -1, -1):
        ai = a[i]
        v = ga * v + (1 - ga) * ai if ai > v else gr * v + (1 - gr) * ai
        if v > e[i]:
            e[i] = v
    return np.array(e)


def _scale_to_peak(x):
    p = np.max(np.abs(x)) if len(x) else 0.0
    return x / p if p > 1e-9 else x


def compress(x, rate, ratio, thr_db, att_ms=2.0, rel_ms=120.0):
    thr = 10 ** (thr_db / 20.0)
    e = _envelope(x, rate, att_ms, rel_ms)
    g = np.ones_like(x)
    m = e > thr
    g[m] = (e[m] / thr) ** (1.0 / ratio - 1.0)
    return _scale_to_peak(x * g)


def limiter(x, drive_db):
    k = 10 ** (drive_db / 20.0)
    knee = 0.7
    v = x * k
    a = np.abs(v)
    over = a > knee
    a[over] = knee + (1 - knee) * np.tanh((a[over] - knee) / (1 - knee))
    return _scale_to_peak(np.sign(v) * a)


def noise_gate(x, rate, thr_db):
    thr = 10 ** (thr_db / 20.0)
    e = _envelope(x, rate, 1.0, 40.0).tolist()
    hold = int(rate * 0.040)
    step = 1.0 / (rate * 0.005)
    g, cnt = 0.0, 0
    gains = [0.0] * len(e)
    for i, ei in enumerate(e):
        if ei >= thr:
            cnt = hold
        elif cnt > 0:
            cnt -= 1
        if cnt > 0:
            g = min(1.0, g + step)
        else:
            g = max(0.0, g - step)
        gains[i] = g
    return x * np.array(gains)


FADE_MAX_S = 10.0


def fade_lengths(n, rate, s):
    """Lengths (in samples) of fade in and fade out for a signal of *n*
    samples. If both together are longer than the signal they are
    shortened in proportion, so they meet but never overlap."""
    fi = int(round(max(0.0, s.fade_in_s) * rate)) if s.fade_in else 0
    fo = int(round(max(0.0, s.fade_out_s) * rate)) if s.fade_out else 0
    if fi + fo > n > 0:
        k = n / float(fi + fo)
        fi = int(fi * k)
        fo = n - fi if fo else 0
    return min(fi, n), min(fo, n)


def apply_fades(x, rate, s):
    """Linear fade in (0 -> 100 %) and fade out (100 -> 0 %)."""
    n = len(x)
    fi, fo = fade_lengths(n, rate, s)
    if not (fi or fo):
        return x
    g = np.ones(n)
    if fi:
        g[:fi] = np.arange(fi) / float(fi)                 # starts at exactly 0
    if fo:
        g[n - fo:] *= (np.arange(fo, 0, -1) - 1) / float(fo)  # ends at exactly 0
    return x * g


def quantize(x, shaping=0.0, dither=False, seed=1234, bits=4):
    """-1..1 -> 4 bit levels 0..15 (silence exactly on level 8) or, with
    bits=8, 8 bit values 1..255 (silence 128).
    Returns (levels uint8, snr_db or None)."""
    half, lo, hi, offs = (7.5, -8, 7, 8) if bits == 4 else (127.0, -127, 127, 128)
    v = x * half
    n = len(v)
    if n == 0:
        return np.zeros(0, np.uint8), None
    rng = np.random.default_rng(seed)
    if shaping <= 0 and not dither:
        q = np.clip(np.floor(v + 0.5), lo, hi)
        q[v == 0.0] = 0
        err_seq = q - v
    else:
        d = (rng.random(n) - rng.random(n)) if dither else np.zeros(n)
        vl, dl = v.tolist(), d.tolist()
        ql = [0.0] * n
        err = 0.0
        for i in range(n):
            vi = vl[i]
            if vi == 0.0:
                ql[i] = 0.0
                err = 0.0
                continue
            t = vi - shaping * err
            qi = math.floor(t + dl[i] + 0.5)
            qi = lo if qi < lo else (hi if qi > hi else qi)
            err = qi - (vi - shaping * err)
            err = max(-1.5, min(1.5, err))
            ql[i] = qi
        q = np.array(ql)
        err_seq = q - v
    # weighted noise estimate (light low pass like the ear / C64 output)
    silent = v == 0.0
    e = err_seq.copy()
    e[silent] = 0.0
    lp = np.empty_like(e)
    acc = 0.0
    el = e.tolist()
    lpl = [0.0] * n
    for i in range(n):
        acc = 0.5 * acc + 0.5 * el[i]
        lpl[i] = acc
    lp = np.array(lpl)
    sig = float(np.sum(v[~silent] ** 2))
    noise = float(np.sum(lp[~silent] ** 2))
    snr = 10 * math.log10(sig / noise) if sig > 0 and noise > 0 else None
    return (q + offs).astype(np.uint8), snr


def method_rate(s):
    """The sample rate actually used by the method (Hz, may be fractional)."""
    if s.method == "oscdac":
        return osc_rate(ntsc=(s.machine == 2))
    lim = RATE_LIMITS.get(s.method) or RATE_LIMITS["d418"]
    return int(max(lim[0], min(lim[1], int(s.sample_rate))))


def preview_chip(s):
    return 8580 if s.sid == 2 else 6581


@dataclass
class Result:
    method: str
    rate: float
    samples: int              # real sample count (before padding)
    payload: bytes            # data for the player (the !byte lines)
    preview: np.ndarray       # simulated C64 output at *rate*, -1..1
    snr_db: object            # float or None
    wanted_samples: int       # samples of the full selection
    truncated: bool
    signal: object = None     # processed float signal before quantisation
    nibbles: object = None    # 4-bit levels (method d418 only)
    chip: int = 6581          # SID model the preview was made for
    needed_bytes: int = 0     # bytes the whole selection would need

    @property
    def data_bytes(self):
        return len(self.payload)

    @property
    def duration(self):
        return self.samples / float(self.rate)

    def packed(self):
        return self.payload


def output_length(sel_frames, src_rate, rate):
    return int(math.floor(sel_frames * rate / float(src_rate)))


def bytes_to_samples(method, n_bytes):
    """How many samples fit into *n_bytes* (None = depends on the sound)."""
    if method == "d418":
        return 2 * n_bytes
    if method in ("mahoney", "oscdac"):
        return (n_bytes // 256) * 256
    return None


def samples_to_bytes(method, n):
    if method == "d418":
        return (n + 1) // 2
    if method in ("mahoney", "oscdac"):
        return ((n + 255) // 256) * 256
    return None


def process(mono, src_rate, start, end, s, rate, max_samples=None):
    """Resample mono[start:end] to *rate* and apply the sound shaping.
    Returns (signal -1..1, wanted_samples, truncated)."""
    start = max(0, int(start))
    end = min(len(mono), int(end))
    if end <= start:
        return np.zeros(0), 0, False
    wanted = output_length(end - start, src_rate, rate)
    n_out = wanted
    truncated = False
    if max_samples is not None and n_out > max_samples:
        n_out = max_samples
        truncated = True
    # take a bit of context so the filter has no edge clicks
    need_in = int(math.ceil(n_out * src_rate / float(rate)))
    margin = int(math.ceil(40 * src_rate / float(rate))) + 1
    seg_start = max(0, start - margin)
    seg_end = min(len(mono), start + need_in + margin)
    seg = mono[seg_start:seg_end]
    lead = start - seg_start
    if src_rate == rate:
        y = seg[lead:lead + n_out].astype(np.float64)
    else:
        y_all = resample(seg, src_rate, rate)
        lead_out = int(round(lead * rate / float(src_rate)))
        y = y_all[lead_out:lead_out + n_out]
        if len(y) < n_out:
            y = np.concatenate([y, np.zeros(n_out - len(y))])
    y = y - (y.mean() if len(y) else 0.0)
    if s.highpass_hz > 0:
        y = highpass(y, s.highpass_hz, rate)
    if s.lowpass_hz > 0:
        fc = min(float(s.lowpass_hz), 0.45 * rate)
        if fc < 0.44 * rate:          # above that the resampler already did it
            y = lowpass(y, fc, rate)
    if s.presence_db:
        y = peaking(y, min(2800.0, 0.35 * rate), s.presence_db, 0.9, rate)
    if s.normalize:
        y = _scale_to_peak(y)
    if s.deess:
        y = deesser(y, rate)
    if s.comp_ratio > 1:
        y = compress(y, rate, s.comp_ratio, -abs(s.comp_threshold_db),
                     max(0.1, s.comp_attack_ms), max(1.0, s.comp_release_ms))
    if s.limiter_db > 0:
        y = limiter(y, s.limiter_db)
    if s.gate_db < 0:
        y = noise_gate(y, rate, s.gate_db)
    peak = np.max(np.abs(y)) if len(y) else 0.0
    scale = 1.0 / peak if (s.normalize and peak > 1e-9) else 1.0
    scale *= 10 ** (s.gain_db / 20.0)
    y = np.clip(apply_fades(y * scale, rate, s), -1.0, 1.0)
    return y, wanted, truncated


def _snr(signal, preview):
    """Weighted noise estimate of preview against the signal (dB)."""
    n = min(len(signal), len(preview))
    if n == 0:
        return None
    x, p = signal[:n], preview[:n]
    silent = x == 0.0
    e = p - x
    e[silent] = 0.0
    lp = np.convolve(e, [0.25, 0.5, 0.25], mode="same")
    sig = float(np.sum(x[~silent] ** 2))
    noise = float(np.sum(lp[~silent] ** 2))
    return 10 * math.log10(sig / noise) if sig > 0 and noise > 0 else None


def convert(mono, src_rate, start, end, s, max_bytes=None):
    """Convert mono[start:end] (source frames) with settings *s*.
    *max_bytes*: free player memory, the result is cut to fit."""
    method = s.method if s.method in METHODS else "d418"
    rate = method_rate(s)
    chip = preview_chip(s)
    max_samples = bytes_to_samples(method, max_bytes) if max_bytes is not None else None
    y, wanted, truncated = process(mono, src_rate, start, end, s, rate, max_samples)
    shaping = max(0.0, min(1.0, s.noise_shaping))
    if method == "d418":
        nib, snr = quantize(y, shaping, s.dither)
        samples = len(nib)
        if len(nib) & 1:
            nib = np.concatenate([nib, nib[-1:]])
        payload = bytes(((nib[0::2] << 4) | nib[1::2]).astype(np.uint8).tolist())
        preview = (nib[:samples].astype(np.float64) - 7.5) / 7.5
        return Result(method, rate, samples, payload, preview, snr, wanted,
                      truncated, y, nib, chip, samples_to_bytes(method, wanted))
    if method in ("mahoney", "oscdac"):
        k, _ = quantize(y, shaping, s.dither, bits=8)
        samples = len(k)
        pad = (-samples) % 256
        payload = bytes(k.tolist()) + bytes([128]) * pad
        name = "MAHONEY" if method == "mahoney" else "OSC"
        table = np.asarray(getattr(sidtables, "%s_LEVEL_%d" % (name, chip)))
        preview = table[k]
        return Result(method, rate, samples, payload, preview, _snr(y, preview),
                      wanted, truncated, y, None, chip, samples_to_bytes(method, wanted))
    # mozer
    stream = mozer.encode(y, rate, max_repeat=max(1, int(s.mozer_repeat)),
                          full_half=not s.mozer_quarter)
    needed = len(stream)
    if max_bytes is not None and len(stream) > max_bytes:
        stream = mozer.truncate(stream, max_bytes)
        truncated = True
    lv = mozer.levels(stream)
    preview = (lv.astype(np.float64) - 7.5) / 7.5
    return Result(method, rate, len(lv), stream, preview, None, wanted,
                  truncated, y, None, chip, needed)


def preview_audio(result, out_rate=44100):
    """Simulate the C64 output: sample and hold of the output levels."""
    n = len(result.preview)
    if n == 0:
        return np.zeros(0)
    m = int(n * out_rate / float(result.rate))
    idx = np.minimum((np.arange(m) * result.rate / out_rate).astype(np.int64), n - 1)
    return result.preview[idx] * 0.85


_TEXT_INFO = {
    "d418": "2 samples per byte, high nibble first, levels 0..15 for $D418",
    "mahoney": "1 sample per byte, 128 = silence; the player maps it to $D418 "
               "values for the detected SID (Mahoney 8-bit table)",
    "oscdac": "1 sample per byte, 128 = silence; the player maps it to "
              "oscillator values for the detected SID (8-bit oscillator DAC)",
    "mozer": "Mozer compressed speech stream (see the player source), ends with 0",
}


def sample_text(result, source_name="", sel=None):
    """The data file in ACME !byte format."""
    data = result.payload
    lines = [
        "; %s %s - sample data for the C64 player" % (APP_NAME, VERSION),
        "; Source: %s" % (source_name or "-"),
    ]
    if sel:
        lines.append("; Selection: %.3f s - %.3f s" % sel)
    lines += [
        "; Method: %s" % result.method,
        "; %d samples, %d bytes, %.0f Hz, %.2f seconds" % (
            result.samples, len(data), result.rate, result.duration),
        "; " + _TEXT_INFO[result.method],
        "",
        "SAMPLE_RATE  = %d" % int(round(result.rate)),
        "SAMPLE_BYTES = %d" % len(data),
        "",
    ]
    for i in range(0, len(data), 16):
        lines.append("!byte " + ",".join("$%02x" % b for b in data[i:i + 16]))
    return "\n".join(lines) + "\n"
