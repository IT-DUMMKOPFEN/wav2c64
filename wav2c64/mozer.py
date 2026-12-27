"""Mozer style speech compression for the C64 player.

After Forrest S. Mozer's method (TeleSensory S14001A, National Semiconductor
DigiTalker, Electronic Speech Systems on the C64):

1. find the pitch periods of voiced speech,
2. make every period zero-phase (FFT, keep the magnitude, inverse FFT):
   the period becomes symmetric with its energy in the centre, so only one
   half has to be stored, and the quieter outer half is set to silence,
3. replace similar neighbouring periods by one period with a repeat count,
4. code the samples as 2-bit DPCM with the S14001A delta sets
   [-3,-1,0,1]*s or [-1,0,1,3]*s (chosen by the previous code).

Unvoiced parts (s, f, t, ...) are stored as plain 2-bit DPCM, pauses only
as a length.

Stream format (bytes), terminated by $00:

    $C0+n           silence: n*32 samples (n = 1..63)
    $80+n s a0 ... unvoiced: n*16 samples of DPCM, step s, start value a0
                    (not played), then n*4 bytes = n*16 codes (first code in
                    bits 7-6), every code plays one sample
    $40+n L s a0 .. voiced period of L samples (8..255), played n times;
                    Q = L/4 values: a0 then Q-1 codes (ceil((Q-1)/4) bytes)
    $00+n L s a0 .. the same with Q = L/2 values (better quality)

DPCM: acc starts at a0 and is output; then per code c:
    idx = ((prev & 2) << 1) | c ;  acc = (acc + D[idx]) & 255 ;  prev = c
    D = [-3s, -s, 0, s,  -s, 0, s, 3s],  prev starts at 0.
Output level for $D418 = min(15, (acc + 8) >> 4)  (128 = silence = level 8).

A voiced period with values q[0..Q-1] is played as
    lead * 128, q[Q-1] .. q[1], q[0], q[1] .. q[Q-1], tail * 128
with centre c = L/2, lead = c - (Q-1), tail = L - lead - (2Q-1).
"""

import math

import numpy as np

SILENCE_CHUNK = 32
RAW_CHUNK = 16
MAX_N = 63
MIN_PERIOD = 8


# ---------------------------------------------------------------------
# DPCM
# ---------------------------------------------------------------------
def _deltas(s):
    return (-3 * s, -s, 0, s, -s, 0, s, 3 * s)


def dpcm_encode(target, s, a0, first=1):
    """Codes for target[first:] (acc units 0..255), greedy with one step
    look ahead. Returns (codes, decoded values incl. a0)."""
    d = _deltas(s)
    t = list(target)
    acc, prev = a0, 0
    codes = []
    out = [a0]
    n = len(t)
    for i in range(first, n):
        base = (prev & 2) << 1
        best, bc = None, 0
        nxt = t[i + 1] if i + 1 < n else None
        for c in range(4):
            a1 = acc + d[base | c]
            if a1 < 0 or a1 > 255:
                continue
            e = (t[i] - a1) ** 2
            if nxt is not None:
                b2 = (c & 2) << 1
                e2 = min(((nxt - (a1 + d[b2 | c2])) ** 2
                          for c2 in range(4) if 0 <= a1 + d[b2 | c2] <= 255),
                         default=1e9)
                e += 0.5 * e2
            if best is None or e < best:
                best, bc = e, c
        acc = acc + d[base | bc]
        prev = bc
        codes.append(bc)
        out.append(acc)
    return codes, out


def _best_dpcm(target, a0, first=1):
    """Try a few step sizes, return (s, codes, values, error); values are
    the played samples (a0 included only if first == 1)."""
    t = np.asarray(target, dtype=np.float64)
    if len(t) < 2:
        return 1, [], [a0], 0.0
    sd = float(np.std(np.diff(t))) if len(t) > 2 else 1.0
    s0 = max(1.0, sd / 1.3)
    cands = sorted({max(1, min(42, int(round(s0 * k)))) for k in (0.5, 0.7, 1.0, 1.4, 2.0)})
    best = None
    for s in cands:
        codes, vals = dpcm_encode(t, s, a0, first)
        if first == 0:
            vals = vals[1:]
        err = float(np.sum((np.asarray(vals) - t) ** 2))
        if best is None or err < best[3]:
            best = (s, codes, vals, err)
    return best


def _pack_codes(codes, nbytes):
    out = bytearray(nbytes)
    for i, c in enumerate(codes):
        out[i >> 2] |= (c & 3) << (6 - 2 * (i & 3))
    return bytes(out)


# ---------------------------------------------------------------------
# decoder (reference, identical to the 6502 decoder)
# ---------------------------------------------------------------------
def _read_codes(data, pos, count):
    codes = []
    for i in range(count):
        b = data[pos + (i >> 2)]
        codes.append((b >> (6 - 2 * (i & 3))) & 3)
    return codes


def _run_dpcm(s, a0, codes):
    d = _deltas(s)
    acc, prev = a0, 0
    out = [acc]
    for c in codes:
        acc = (acc + d[((prev & 2) << 1) | c]) & 0xff
        prev = c
        out.append(acc)
    return out


def decode(data):
    """Stream -> list of acc values (0..255), one per output sample."""
    out = []
    pos = 0
    n_data = len(data)
    while pos < n_data:
        t = data[pos]
        pos += 1
        if t == 0:
            break
        kind, n = t & 0xc0, t & 0x3f
        if kind == 0xc0:
            out.extend([128] * (n * SILENCE_CHUNK))
        elif kind == 0x80:
            s, a0 = data[pos], data[pos + 1]
            pos += 2
            cnt = n * RAW_CHUNK
            codes = _read_codes(data, pos, cnt)
            pos += n * 4
            out.extend(_run_dpcm(s, a0, codes)[1:])
        elif kind in (0x40, 0x00):
            L, s, a0 = data[pos], data[pos + 1], data[pos + 2]
            pos += 3
            q_n = (L >> 2) if kind == 0x40 else (L >> 1)
            cnt = q_n - 1
            codes = _read_codes(data, pos, cnt)
            pos += (cnt + 3) >> 2
            q = _run_dpcm(s, a0, codes)
            c = L >> 1
            lead = c - (q_n - 1)
            tail = L - lead - (2 * q_n - 1)
            period = [128] * lead + q[:0:-1] + q + [128] * tail
            for _ in range(n):
                out.extend(period)
    return out


def records(data):
    """Yield (start, end) byte offsets of the records (without the end byte)."""
    pos = 0
    while pos < len(data) and data[pos] != 0:
        t = data[pos]
        kind, n = t & 0xc0, t & 0x3f
        if kind == 0xc0:
            size = 1
        elif kind == 0x80:
            size = 3 + n * 4
        else:
            q_n = data[pos + 1] >> (2 if kind == 0x40 else 1)
            size = 4 + ((q_n - 1 + 3) >> 2)
        yield pos, pos + size
        pos += size


def truncate(data, max_bytes):
    """Cut the stream at a record boundary so it fits (incl. end byte)."""
    end = 0
    for a, b in records(data):
        if b + 1 > max_bytes:
            break
        end = b
    return bytes(data[:end]) + b"\x00"


# ---------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------
def _frames(y, rate):
    """Per 10 ms frame: rms, voiced flag and pitch period (YIN method)."""
    hop = max(1, int(rate * 0.010))
    min_lag = max(MIN_PERIOD, int(rate / 450.0))
    max_lag = min(255, int(rate / 60.0))
    win = max_lag + int(rate * 0.015)
    n = len(y)
    nf = n // hop + 1
    rms = np.zeros(nf)
    voiced = np.zeros(nf, bool)
    lag = np.zeros(nf)
    pad = np.concatenate([np.zeros(win // 2), y, np.zeros(2 * win + max_lag)])
    taus = np.arange(1, max_lag + 1)
    for f in range(nf):
        seg = pad[f * hop:f * hop + win + max_lag]
        x0 = seg[:win]
        rms[f] = math.sqrt(float(np.mean(x0 ** 2)))
        if rms[f] < 1e-4:
            continue
        # difference function d(tau) and its cumulative mean normalised form
        d = np.array([float(np.sum((x0 - seg[t:t + win]) ** 2)) for t in taus])
        cum = np.cumsum(d) / taus
        cmnd = np.where(cum > 0, d / np.where(cum > 0, cum, 1), 1.0)
        lo = min_lag - 1
        sel = None
        for i in range(lo, len(cmnd)):
            if cmnd[i] < 0.2:
                while i + 1 < len(cmnd) and cmnd[i + 1] < cmnd[i]:
                    i += 1
                sel = i
                break
        if sel is None:
            sel = lo + int(np.argmin(cmnd[lo:]))
        lag[f] = sel + 1
        voiced[f] = cmnd[sel] < 0.35
    return hop, rms, voiced, lag


def _zero_phase(seg, q_n):
    seg = seg - seg.mean()
    mag = np.abs(np.fft.rfft(seg))
    y0 = np.fft.irfft(mag, len(seg))
    q = y0[:q_n].copy()
    e_full = float(np.sum(seg ** 2))
    e_rec = float(q[0] ** 2 + 2 * np.sum(q[1:] ** 2))
    if e_rec > 1e-12:
        q *= min(2.0, math.sqrt(e_full / e_rec))
    return q


def encode(y, rate, max_repeat=2, silence_db=-42.0, full_half=False):
    """Float signal (-1..1) -> Mozer stream (bytes, ends with $00)."""
    y = np.asarray(y, dtype=np.float64)
    n = len(y)
    if n == 0:
        return b"\x00"
    peak = float(np.max(np.abs(y))) or 1.0
    hop, rms, voiced, lag = _frames(y, rate)
    sil_thr = peak * 10 ** (silence_db / 20.0)
    # median-smooth the lag of voiced frames
    lag_s = lag.copy()
    for f in range(len(lag)):
        if voiced[f]:
            w = [lag[g] for g in range(max(0, f - 1), min(len(lag), f + 2)) if voiced[g]]
            lag_s[f] = float(np.median(w))

    def frame_of(p):
        return min(len(rms) - 1, p // hop)

    def kind_at(p):
        f = frame_of(p)
        if rms[f] < sil_thr and np.max(np.abs(y[p:p + hop])) < sil_thr * 2:
            return "s"
        return "v" if voiced[f] and lag_s[f] >= MIN_PERIOD else "u"

    # ---- segment the timeline
    segs = []                          # (kind, start, length)
    p = 0
    while p < n:
        k = kind_at(p)
        if k == "v":
            L = int(round(lag_s[frame_of(p)]))
            if p + L <= n:
                segs.append(("v", p, L))
                p += L
                continue
            k = "u"
        chunk = SILENCE_CHUNK if k == "s" else RAW_CHUNK
        q = p
        while q < n and q - p < MAX_N * chunk and kind_at(q) == k:
            q += chunk
        q = max(q, p + chunk)
        segs.append((k, p, q - p))
        p = q

    # ---- build records
    out = bytearray()
    scale = 127.0 / peak if peak > 1.0 else 127.0

    def acc_target(x):
        return np.clip(np.round(128 + x * scale), 1, 255)

    i = 0
    while i < len(segs):
        k, p, L = segs[i]
        if k == "s":
            cnt = L // SILENCE_CHUNK
            while cnt > 0:
                m = min(MAX_N, cnt)
                out.append(0xc0 | m)
                cnt -= m
            i += 1
        elif k == "u":
            m = L // RAW_CHUNK
            seg = y[p:p + m * RAW_CHUNK]
            if len(seg) < m * RAW_CHUNK:
                seg = np.concatenate([seg, np.zeros(m * RAW_CHUNK - len(seg))])
            t = acc_target(seg)
            a0 = int(t[0])
            s, codes, vals, err = _best_dpcm(t, a0, first=0)
            out += bytes([0x80 | m, s, a0])
            out += _pack_codes(codes, m * 4)
            i += 1
        else:
            q_n = (L >> 1) if full_half else (L >> 2)
            q = _zero_phase(y[p:p + L], q_n)
            group = [q]
            j = i + 1
            while (j < len(segs) and len(group) < max_repeat and segs[j][0] == "v"
                   and abs(segs[j][2] - L) <= 2):
                q2 = _zero_phase(y[segs[j][1]:segs[j][1] + segs[j][2]], q_n)
                e1, e2 = float(np.sum(q ** 2)), float(np.sum(q2 ** 2))
                if e1 <= 0 or e2 <= 0:
                    break
                corr = float(np.dot(q, q2)) / math.sqrt(e1 * e2)
                if corr < 0.85 or not 0.6 < e2 / e1 < 1.6:
                    break
                group.append(q2)
                j += 1
            qm = np.mean(group, axis=0)
            t = acc_target(qm)
            a0 = int(t[0])
            s, codes, vals, err = _best_dpcm(t, a0)
            out += bytes([(0x00 if full_half else 0x40) | len(group), L, s, a0])
            out += _pack_codes(codes, (len(codes) + 3) >> 2)
            i = j
    out.append(0)
    return bytes(out)


LEVEL_TABLE = [min(15, (a + 8) >> 4) for a in range(256)]   # acc -> $D418 level


def levels(data):
    """Decoded 4-bit levels (0..15) as numpy array."""
    return np.asarray([LEVEL_TABLE[a] for a in decode(data)], dtype=np.uint8)
