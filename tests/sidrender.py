"""Cycle exact C64 run of a player PRG with real SID emulation (reSIDfp).

Development / test helper only (py65 + pyresidfp are not part of the app;
reSIDfp is GPL). It runs the 6502 code cycle by cycle (CIA 2 timer A NMIs
at the exact cycle, raster counter from the cycle count), records every SID
register write with its cycle and renders the SID output with reSIDfp.

    r = SidRun(prg, sid8580=False)
    r.run_until_done(max_seconds=3)      # or r.run_cycles(n)
    audio = r.render(44100)              # float -1..1
"""

from py65.devices.mpu6502 import MPU
from py65.memory import ObservableMemory

PAL_CLOCK, NTSC_CLOCK = 985248, 1022727


class SidRun:
    def __init__(self, prg, ntsc=False, sid8580=False, blank_vic=True):
        self.mem = ObservableMemory()
        base = prg[0] | (prg[1] << 8)
        for i, b in enumerate(prg[2:]):
            self.mem[base + i] = b
        self.mem[0xffd2] = 0x60                   # CHROUT -> RTS
        self.mem[0x01] = 0x37
        self.ntsc, self.sid8580 = ntsc, sid8580
        self.clock = NTSC_CLOCK if ntsc else PAL_CLOCK
        self.lines = 263 if ntsc else 312
        self.line_cycles = 65 if ntsc else 63
        self.keys = {}                            # key -> (from_cycle, to_cycle)
        self.writes = []                          # (cycle, reg, value)
        self._pending = []
        # CIA 2 timer A
        self.ta_latch = 0xffff
        self.ta_next = None
        self.icr_mask = 0
        self.icr_flags = 0
        self.nmi_line = False
        self.nmi_due = False
        self.nmis = 0
        self.nmi_cycles = []
        m = self.mem
        m.subscribe_to_read([0xd012], self._read_raster)
        m.subscribe_to_read([0xd011], self._read_d011)
        m.subscribe_to_read([0xd41b], lambda a: 2 if self.sid8580 else 3)
        m.subscribe_to_read([0xdc01], self._read_keys)
        m.subscribe_to_read([0xdd0d], self._read_icr)
        m.subscribe_to_write(list(range(0xd400, 0xd419)), self._write_sid)
        m.subscribe_to_write([0xdd04, 0xdd05], self._write_ta)
        m.subscribe_to_write([0xdd0d], self._write_icr)
        m.subscribe_to_write([0xdd0e], self._write_cra)
        self.cpu = MPU(memory=m)
        self.cpu.sp = 0xff
        self.trap = 0x0300
        self.mem[self.trap] = 0x00
        ret = self.trap - 1
        self.cpu.stPush(ret >> 8)
        self.cpu.stPush(ret & 0xff)
        self.cpu.pc = 0x080d
        self.returned = False

    # ---------------------------------------------------------------- io
    @property
    def cycle(self):
        return self.cpu.processorCycles

    def _raster(self):
        return (self.cycle // self.line_cycles) % self.lines

    def _read_raster(self, a):
        return self._raster() & 0xff

    def _read_d011(self, a):
        return 0x1b | (0x80 if self._raster() & 0x100 else 0)

    def press(self, key, at_s, dur_s=0.05):
        c0 = int(at_s * self.clock)
        self.keys[key] = (c0, c0 + int(dur_s * self.clock))

    def _read_keys(self, a):
        val = 0xff
        if self.mem[0xdc00] == 0x7f:
            for key, bit in (("space", 0x10), ("q", 0x40)):
                if key in self.keys:
                    c0, c1 = self.keys[key]
                    if c0 <= self.cycle < c1:
                        val &= ~bit
        return val & 0xff

    def _write_sid(self, a, v):
        self._pending.append((a - 0xd400, v))

    def _write_ta(self, a, v):
        if a == 0xdd04:
            self.ta_latch = (self.ta_latch & 0xff00) | v
        else:
            self.ta_latch = (self.ta_latch & 0x00ff) | (v << 8)

    def _write_icr(self, a, v):
        if v & 0x80:
            self.icr_mask |= v & 0x1f
        else:
            self.icr_mask &= ~v & 0x1f

    def _write_cra(self, a, v):
        if v & 1:
            self.ta_next = self.cycle + 4 + self.ta_latch + 1
        else:
            self.ta_next = None

    def _read_icr(self, a):
        r = self.icr_flags | (0x80 if self.icr_flags & self.icr_mask else 0)
        self.icr_flags = 0
        self.nmi_line = False
        return r

    # ---------------------------------------------------------------- run
    def step(self):
        cpu = self.cpu
        start = cpu.processorCycles
        cpu.step()
        end = cpu.processorCycles
        if self._pending:
            for reg, v in self._pending:
                self.writes.append((end - 1, reg, v))
            self._pending = []
        # timer A underflows during this instruction?
        while self.ta_next is not None and self.ta_next <= end:
            self.icr_flags |= 1
            if self.icr_mask & 1 and not self.nmi_line:
                self.nmi_line = True
                self.nmi_due = True
            self.ta_next += self.ta_latch + 1
        if self.nmi_due and self.mem[0x01] & 0x07 == 0x05:
            self.nmi_due = False
            self.nmis += 1
            if len(self.nmi_cycles) < 4:
                self.nmi_cycles.append(cpu.processorCycles)
            cpu.stPush(cpu.pc >> 8)
            cpu.stPush(cpu.pc & 0xff)
            cpu.stPush(cpu.p & ~0x10)
            cpu.p |= 0x04
            cpu.pc = self.mem[0xfffa] | (self.mem[0xfffb] << 8)
            cpu.processorCycles += 7
        return start

    def run_cycles(self, n):
        stop = self.cycle + n
        while self.cycle < stop:
            if self.cpu.pc == self.trap:
                self.returned = True
                return
            self.step()

    def run_until(self, cond, max_seconds=5.0):
        stop = self.cycle + int(max_seconds * self.clock)
        while self.cycle < stop:
            if self.cpu.pc == self.trap:
                self.returned = True
                return True
            if cond():
                return True
            self.step()
        return False

    # ------------------------------------------------------------- render
    def render(self, rate=44100, t0_cycle=None, t1_cycle=None):
        """Render the SID output for all recorded writes with reSIDfp."""
        from pyresidfp._pyresidfp import SID, ChipModel, SamplingMethod
        import numpy as np
        model = ChipModel.MOS8580 if self.sid8580 else ChipModel.MOS6581
        sid = SID(model, SamplingMethod.RESAMPLE, float(self.clock), float(rate))
        out = []
        now = 0
        end = t1_cycle if t1_cycle is not None else self.cycle
        for cyc, reg, v in self.writes:
            if cyc > end:
                break
            if cyc > now:
                out.extend(sid.clock(cyc - now))
                now = cyc
            sid.write(reg, v)
        if end > now:
            out.extend(sid.clock(end - now))
        a = np.asarray(out, dtype=np.float64) / 32768.0
        if t0_cycle:
            a = a[int(t0_cycle * rate / self.clock):]
        return a


# ---------------------------------------------------------------------
# helpers for the tests
# ---------------------------------------------------------------------
def _screen_row(self, row):
    out = ""
    for i in range(40):
        c = self.mem[0x0400 + row * 40 + i]
        if 1 <= c <= 26:
            out += chr(c + 0x60)
        elif 32 <= c < 64:
            out += chr(c)
        else:
            out += "?"
    return out.rstrip()


SidRun.screen_row = _screen_row

RESID_RATE_FACTOR = 1.0002039      # reSIDfp RESAMPLE at 44100 Hz (measured)


def coherence_snr(emu, signal, period, clock=PAL_CLOCK, rate=44100, fc=3800.0,
                  nper=2048):
    """SNR (dB) of the emulated output against the wanted signal in the
    100..fc band. Coherence based: delay and linear frequency response do
    not count, only noise and distortion."""
    import numpy as np
    fs_eff = rate * RESID_RATE_FACTOR
    n = int(len(signal) * period * fs_eff / clock)
    idx = np.minimum((np.arange(n) * clock / (period * fs_eff)).astype(int), len(signal) - 1)
    z = np.asarray(signal, float)[idx]
    m = min(len(z), len(emu))
    z = z[:m] - z[:m].mean()
    e = np.asarray(emu[:m], float) - np.mean(emu[:m])
    c = np.fft.irfft(np.fft.rfft(e) * np.conj(np.fft.rfft(z)), m)
    d = int(np.argmax(np.abs(c[:3000])))
    e = np.roll(e, -d)
    w = np.hanning(nper)
    sxy = np.zeros(nper // 2 + 1, complex)
    sxx = np.zeros(nper // 2 + 1)
    syy = np.zeros(nper // 2 + 1)
    for i in range(0, m - nper, nper // 2):
        X = np.fft.rfft(z[i:i + nper] * w)
        Y = np.fft.rfft(e[i:i + nper] * w)
        sxy += X * np.conj(Y)
        sxx += np.abs(X) ** 2
        syy += np.abs(Y) ** 2
    f = np.fft.rfftfreq(nper, 1.0 / rate)
    b = (f > 100) & (f < fc)
    coh = np.abs(sxy[b]) ** 2 / (sxx[b] * syy[b] + 1e-30)
    return float(10 * np.log10(np.sum(syy[b] * coh) / (np.sum(syy[b] * (1 - coh)) + 1e-30)))
