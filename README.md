<p align="center"><img src="wav2c64/assets/banner.png" alt="WAV2C64" width="720"></p>

# WAV2C64 0.3b

**WAV2C64** converts WAV files into samples for the **Commodore 64** – with
four playback methods, from the classic 4-bit volume register trick to real
8-bit sound and the Mozer speech compression of *Impossible Mission*.
It writes a ready-to-run **PRG**, the matching player source for the
**ACME** cross assembler and the sample data as a text file with `!byte`
lines.

Author: **IT-Dummkopfen** · License: **MIT**

## Download

Ready-made programs are built automatically for every release
(see *Releases*; test builds of pull requests in the pre-release *preview-0.3b*):

| System | File | Start |
|---|---|---|
| Windows 11 (x64) | `WAV2C64-0.3b-windows-x64.exe` | double click |
| macOS (Apple Silicon) | `WAV2C64-0.3b-macos-apple-silicon.dmg` | open, drag WAV2C64 to *Applications* |
| macOS (Intel) | `WAV2C64-0.3b-macos-intel.dmg` | open, drag WAV2C64 to *Applications* |
| Linux (x86_64) AppImage | `WAV2C64-0.3b-linux-x86_64.AppImage` | `chmod +x` and double click |
| Linux (x86_64) normal | `WAV2C64-0.3b-linux-x86_64.tar.gz` | unpack, run `./WAV2C64` |

The programs are not signed. On first start:
**macOS** – right click the app → *Open* (or *System Settings → Privacy & Security → Open anyway*).
**Windows** – SmartScreen: *More info → Run anyway*.

## How to use

1. **Open** a WAV file (or drop it on the window). 8/16/24/32 bit, float, any rate, mono or stereo.
2. **Trim** – drag in the waveform to select the part you want, drag the edges to fine-tune.
   Mouse wheel zooms, Shift + wheel scrolls.
3. **Listen** – `▶ Original` and `▶ C64 4-bit` play the selection before and after conversion.
4. **Fade** – *Fade in* (0 % → 100 %) and *Fade out* (100 % → 0 %) can be switched on
   separately, each with its own length slider (0.1–10 s). The fades are drawn in the waveform.
5. **Settings** – playback method, sample rate, sound processing (presets *Quality*,
   *Speech*, *Clean*), PAL/NTSC, SID chip, loop.
   The **memory bar** shows whether the sample fits into the C64.
6. **Export** – choose a folder and a project name. WAV2C64 writes
   `name.prg`, `name.asm` and `name.txt`.

On the C64 (or in VICE): `LOAD"NAME",8` and `RUN`.
**SPACE** plays again, **Q** quits to BASIC.

All settings, the theme (day / night in C64 blue) and the last folders are remembered.

## Playback methods

| Method | Bits | Bytes per sample | Best for |
|---|---|---|---|
| **4-bit volume register** (`$D418`) | 4 | ½ | every C64 and emulator, longest sounds |
| **8-bit Mahoney table** (`$D418`) – experimental | ≈6–7 | 1 | clearly less hiss, both SIDs |
| **8-bit oscillator DAC** – experimental | 8 | 1 | the cleanest sound, fixed ≈11.7 kHz |
| **Mozer speech compression** | 4 (output) | ≈⅙ | long speech, a bit synthetic |

Measured in the reSIDfp SID emulation with a speech sample (signal to noise and
distortion, 100–3800 Hz): 4-bit ≈ 21 dB, Mahoney ≈ 29 dB, oscillator DAC ≈ 31 dB.
Mozer stores about 2.5–3× more speech than 4-bit.

For speech choose the preset **Speech (clear voice)**: voice band only, presence
boost for the consonants, de-esser, fast compressor and clean pauses.

* **Mahoney** (Pex Tufvesson, *Musik Run/Stop*, 2014): three voices give a constant
  DC level, voices 1+2 run through the filter, and every write to `$D418` (volume,
  filter mode, voice 3 off) selects one of 256 analogue levels. They are not linear,
  so the player uses a table for the detected SID.
* **Oscillator DAC** ("SounDemoN" method): per sample voice 3 is reset with the test
  bit, ramps up for exactly 64 cycles, and its 12-bit waveform DAC then holds the
  value. A cycle exact loop (84 cycles PAL, 87 NTSC) with the screen off; the 6581
  DAC is not linear, a correction table fixes that.
* **Mozer** (Forrest Mozer, used by Electronic Speech Systems): pitch periods are
  made zero-phase so they are symmetric, only half (or a quarter) is stored, similar
  periods are repeated, everything is 2-bit DPCM. The C64 decodes while playing.

The 8-bit level tables were measured with the reSIDfp emulation
(`tools/make_sid_tables.py`). Real chips differ a little, and simple SID emulations
play the 8-bit methods badly – use reSID / reSIDfp in VICE or a real C64.

## How it works

* The SID volume register `$D418` has 16 levels. Writing samples to it thousands of
  times per second makes it a 4-bit D/A converter.
* WAV2C64 mixes to mono, resamples with a band limited filter and shapes the sound
  (high-pass, compressor, limiter, noise gate) so all 16 levels are used and the
  4-bit noise stays low. Silence is exactly level 8, so pauses are quiet.
* Two samples are packed into one byte (high nibble first).
* The player detects **PAL/NTSC** and the **SID chip** (6581/8580). On the 8580 it
  switches on the *digi boost* for `$D418` samples, otherwise the new SID is nearly
  silent. CIA 2 timer A triggers an NMI for every sample, so the rate is exact; the
  screen is switched off while playing (no bad lines, no jitter).
  BASIC and KERNAL ROM are switched off, so samples can use RAM up to `$CFFF`
  (about 50 KB ≈ 12 seconds at 8000 Hz).

The PRG is created by a small built-in 6502 assembler. It produces exactly the
same bytes as ACME (checked automatically by the tests), so you can edit the
`.asm` and build it yourself with `acme name.asm`.

## Run from source

```
pip install -r requirements.txt
python run_wav2c64.py
```

Tests: `pip install -r requirements-dev.txt` and `python -m pytest`
(an `acme` binary in the PATH enables the ACME comparison test). The player tests
run every method cycle exact in a 6502 emulator (py65) and measure the sound with
the reSIDfp SID emulation.

Build the executable for the current system: `pip install -r requirements-build.txt`
and `python packaging/build.py` (output in `release/`).

## Sources and licenses

See *About → Sources & licenses* in the app. In short: Python (PSF), Qt 6 /
PySide6 (LGPL v3), FFmpeg via Qt Multimedia (LGPL v2.1+), NumPy (BSD), font
*Press Start 2P* by CodeMan38 (SIL OFL 1.1), PyInstaller bootloader (GPL v2 with
bootloader exception), AppImage runtime (MIT). The generated `.asm` is for ACME
(GPL v2, not included). C64 colours after the palette by Philip “Pepto” Timmermann.
Techniques: Pex “Mahoney” Tufvesson (8-bit `$D418`), SounDemoN / Linus Åkesson
(oscillator DAC), Forrest S. Mozer (speech compression, patents expired), YIN pitch
detection (de Cheveigné & Kawahara). reSIDfp (GPL v2) is only used at development
time to measure the tables and in the tests.
