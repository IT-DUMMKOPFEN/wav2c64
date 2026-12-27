## WAV2C64 0.3b – the best possible speech

Version 0.3b adds **four playback methods** – all of them can be used for speech –
and a **Speech preset**.

### New: playback methods
| Method | Bits | Bytes per sample | |
|---|---|---|---|
| **4-bit volume register** (`$D418`) | 4 | ½ | every C64 and emulator |
| **8-bit Mahoney table** – experimental | ≈6–7 | 1 | clearly less hiss on both SIDs |
| **8-bit oscillator DAC** – experimental | 8 | 1 | the cleanest sound, fixed ≈11.7 kHz |
| **Mozer speech compression** | 4 (output) | ≈⅙ | 2.5–3× longer speech |

* **Mahoney** (after Pex Tufvesson, *Musik Run/Stop*): every write to `$D418` selects
  one of 256 analogue levels; a table per SID chip (6581/8580) maps the 8-bit sample.
* **Oscillator DAC** (SounDemoN method): voice 3 ramps for exactly 64 cycles, the
  waveform DAC holds the value; cycle exact loop, correction table for the 6581 DAC.
* **Mozer** (as in *Impossible Mission* and *Ghostbusters*): zero-phase pitch periods,
  mirrored and repeated, 2-bit DPCM; the C64 decodes while playing.
* Measured in the reSIDfp SID emulation with speech: 4-bit ≈ 21 dB, Mahoney ≈ 29 dB,
  oscillator DAC ≈ 31 dB signal to noise.

### New: Speech preset and sound tools
* Preset **Speech (clear voice)**: high-pass 150 Hz, low-pass, **presence** boost for the
  consonants, **de-esser**, fast syllable compressor, clean pauses.
* New controls: low-pass, presence, de-esser.

### Better playback for all methods
* The screen is off while playing: no bad lines, exact sample clock.
* Keys are checked inside the sample interrupt, so the timing jitter is at most 2 cycles.
* Soft start (and end) – no "plop" when playback starts.
* The 4-bit player writes both nibbles at the same cycle (less distortion).

### Other
* `▶ C64 sound` simulates the real output levels of the chosen method and SID.
* Memory bar and "How it works" for every method; sources in *About*.
* Automatic tests run all four players cycle exact (py65) and measure the sound
  with reSIDfp.

### Downloads
| System | File |
|---|---|
| Windows 11 (x64) | `WAV2C64-0.3b-windows-x64.exe` |
| macOS (Apple Silicon) | `WAV2C64-0.3b-macos-apple-silicon.dmg` |
| macOS (Intel) | `WAV2C64-0.3b-macos-intel.dmg` |
| Linux AppImage | `WAV2C64-0.3b-linux-x86_64.AppImage` |
| Linux (normal) | `WAV2C64-0.3b-linux-x86_64.tar.gz` |

The programs are not code-signed. **macOS:** right-click → *Open* on first start.
**Windows:** SmartScreen → *More info → Run anyway*.
The 8-bit methods are experimental: the level tables come from the reSIDfp emulation,
real chips differ a little; simple SID emulations play them badly.
