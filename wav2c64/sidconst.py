"""Constants of the playback methods shared by the app, the player source
and the table generator (tools/make_sid_tables.py)."""

PAL_CLOCK = 985248
NTSC_CLOCK = 1022727

METHODS = ("d418", "mahoney", "oscdac", "mozer")
METHOD_NAMES = {
    "d418": "4-bit volume register ($D418)",
    "mahoney": "8-bit Mahoney table ($D418) - experimental",
    "oscdac": "8-bit oscillator DAC - experimental",
    "mozer": "Mozer speech compression (4-bit, long speech)",
}

# allowed sample rates per method (Hz)
RATE_LIMITS = {
    "d418": (2000, 12000),
    "mahoney": (4000, 20000),
    "oscdac": None,              # fixed, see OSC_PERIOD_*
    "mozer": (4000, 8000),
}

# ---------------------------------------------------------------- Mahoney
# Voices 1-3: attack 0 / decay 15, sustain 15 / release 15, pulse + test
# bit (a constant DC level), filter cut-off maximum, voices 1+2 through the
# filter. Every write of $D418 (volume, filter mode, voice 3 off) then
# selects one of 256 analogue output levels.
MAHONEY_SETUP = (
    (0x05, 0x0f), (0x06, 0xff), (0x04, 0x49),
    (0x0c, 0x0f), (0x0d, 0xff), (0x0b, 0x49),
    (0x13, 0x0f), (0x14, 0xff), (0x12, 0x49),
    (0x15, 0xff), (0x16, 0xff), (0x17, 0x03),
)

# ---------------------------------------------------------- oscillator DAC
# Voice 3 per sample (cycle exact loop in the player):
#   +0  $d412 = $11   triangle on  -> DAC shows the ramped value
#   +4  $d412 = $01   waveform off -> DAC holds the value
#   +8  $d412 = $09   test bit     -> oscillator reset to 0
#   +16 $d40f = v     frequency v*256 for the next sample
#   +20 $d412 = $01   test bit off -> oscillator ramps up again
# The ramp runs OSC_RAMP cycles until the next "+0", so the held value is
# v * (OSC_RAMP + 4) / 8 (8-bit resolution at about half amplitude).
OSC_RAMP = 64
OSC_SPAN = 20                          # first to last write of one sample
OSC_PERIOD_PAL = OSC_SPAN + OSC_RAMP   # 84 cycles -> 11729 Hz
OSC_PERIOD_NTSC = 87                   # 1022727 / 87 = 11755 Hz


def osc_events(v):
    """(cycle offset, register, value) of the writes for one sample."""
    return ((0, 0x12, 0x11), (4, 0x12, 0x01), (8, 0x12, 0x09),
            (16, 0x0f, int(v) & 0xff), (20, 0x12, 0x01))


def osc_rate(ntsc=False):
    return (NTSC_CLOCK / OSC_PERIOD_NTSC) if ntsc else (PAL_CLOCK / OSC_PERIOD_PAL)
