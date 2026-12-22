# MacBook Pro (Mid-2014, CS4208) Linux Audio Glitch Fix & Bass Calibration

Empirical root-cause analysis, XRUN elimination, and acoustic speaker EQ calibration for **Apple MacBook Pro 15" Mid-2014 (`MacBookPro11,3`)** running **Ubuntu 24.04** (`PipeWire 1.0.5`, `WirePlumber 0.4.17`, `snd_hda_intel` + `snd_hda_codec_cs420x`).

---

## 1. Root Cause of Audio Clicks & Pops (XRUNs)

1. **Forced `QUANT = 64` by `fluidsynth.service`:** Ubuntu's user-scope `fluidsynth.service` (`44100 Hz`, `node.latency = 64/44100`, `node.want-driver = true`) forced the entire PipeWire graph—including the Cirrus Logic CS4208 (`48000 Hz`)—down to **64 samples (1.33 ms)** with continuous resampling.
2. **Digital-domain glitches:** Capturing PipeWire's digital monitor (`parec`) on a pure 440 Hz sine wave and MP3 playback revealed **51–56 impulse/discontinuity events** and **1,608+ XRUN errors** in `pw-top` before audio even reached the DAC.
3. **ALSA/PCI power management:** Unscoped WirePlumber rules allowed 5-second idle suspension, and `0000:00:1b.0` PCI runtime PM defaulted to `auto` on boot without a `KERNEL=="0000:00:1b.0"` match.

### Before vs. After (Measured with `diag/run_diag.py`)

| Metric | Before (`fluidsynth` active, `QUANT=64`) | After (`fluidsynth` masked, `min-quantum=256`) |
|---|---|---|
| **440 Hz Sine (Digital Monitor)** | `51` clicks (`Max \|dx\| = 0.035370`, 33.2×) | **`0` clicks** (`Max \|dx\| = 0.001068`, `-77.84 dB` noise floor) |
| **MP3 Playback (Digital Monitor)** | `56` `d2` discontinuities, `63` HF bursts (>12 kHz) | **`0` discontinuities, `0` HF bursts** |
| **`pw-top` `ERR` (XRUNs)** | `1,608` (CS4208) / `633,518` (`fluidsynth`) | **`0` across all nodes** |

---

## 2. Internal Speaker Bass Calibration (`mbp_eq_sink`)

On Linux, ALSA exposes `Speaker` and `Bass Speaker` at 100%, but lacks macOS's factory CoreAudio DSP curve. Acoustic measurements using *Nine Inch Nails — Init* and *Building Better Worlds* showed a **-34.7 dB roll-off** in `80–160 Hz` relative to midrange.

A real-time stereo `libpipewire-module-filter-chain` DSP (`configs/pipewire/20-mbp-speaker-eq.conf`, profile **`C_Deep_Punch`**) restores low-end warmth without clipping (`MonPeak = 0.2338`, `ERR = 0`):

- **Preamp:** `-6.0 dB` headroom
- **Sub-woofer Protection:** `bq_highpass` @ `55 Hz` (`Q = 0.707`)
- **Bass Shelf:** `bq_lowshelf` @ `115 Hz` (`+11.0 dB`, `Q = 0.707`)
- **Low-Mid Warmth:** `bq_peaking` @ `230 Hz` (`+5.5 dB`, `Q = 0.9`)
- **Treble Tame:** `bq_highshelf` @ `4000 Hz` (`-3.5 dB`, `Q = 0.707`)

**Measured Improvement (Spotify *Building Better Worlds* live):**
- Acoustic `160–400 Hz` vs `400–2k Hz`: **`+0.65 dB`** (flat response down to 160 Hz)
- Acoustic `80–160 Hz` vs `400–2k Hz`: **`-6.04 dB`** (**+10.7 dB improvement** over uncalibrated Ubuntu stock)

---

## 3. Repository Layout

```text
├── configs/
│   ├── modprobe/audio_disable_powersave.conf   # snd_hda_intel power_save=0
│   ├── pipewire/10-min-quantum.conf            # default.clock.min-quantum = 256
│   ├── pipewire/20-mbp-speaker-eq.conf         # Stereo filter-chain EQ (mbp_eq_sink)
│   ├── udev/90-hda-intel-pm.rules              # PCI 0000:00:1b.0 power/control=on
│   └── wireplumber/51-alsa-headroom.lua        # Scoped to CS4208 (headroom=1024, suspend=0)
├── diag/
│   ├── run_diag.py                             # Multi-transport diagnostic (--preset cs4208|bluetooth|aoip)
│   └── test_run_diag.py                        # 21 pytest unit & config tests
└── scripts/
    └── install.sh                              # Automated installer with backup
```

---

## 4. Quick Start & Verification

```bash
chmod +x scripts/install.sh
./scripts/install.sh

# Run unit & configuration tests (requires pytest + numpy + luac):
/usr/bin/python3 -m pytest -v diag/test_run_diag.py

# Run live digital + acoustic diagnostic:
/usr/bin/python3 diag/run_diag.py --preset cs4208
```
