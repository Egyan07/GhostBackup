"""Generate an original 32 s music bed + SFX for the GhostBackup promo.

Pure numpy synthesis, no samples: 112 BPM, Am-F-C-G, pads, bass, pluck arp,
kick, hats, clap, whooshes, clicks and stamp thuds aligned to scene cuts.
Run: python scripts/make_audio.py
"""

from pathlib import Path
import wave

import numpy as np

SR = 48000
DURATION = 32.0
N = int(SR * DURATION)
BPM = 112.0
BEAT = 60.0 / BPM
BAR = BEAT * 4
SIXTEENTH = BEAT / 4

# Scene cuts in seconds (must match src/Promo.tsx).
CUTS = [2.4, 7.2, 11.6, 16.2, 20.2, 23.2, 26.6]
WORDS = [2.4, 3.6, 4.8, 6.0]
STAMPS = [
    9.6,  # dashboard: Verified
    13.4,  # ransomware: PAUSED
    15.9,  # ransomware: Resumed
    18.4,  # restore: Verified
    21.8,  # console: Online
    23.2 + 8 / 30,  # stack row 1
    23.2 + 26 / 30,  # stack row 2
    23.2 + 44 / 30,  # stack row 3
    23.2 + 62 / 30,  # stack row 4
]
CLICKS = [8.9, 15.1, 17.2, 21.2, 28.4]
TICKS = np.arange(11.7, 16.1, BEAT)

rng = np.random.default_rng(7)


def hz(midi: float) -> float:
    return 440.0 * 2.0 ** ((midi - 69.0) / 12.0)


def fft_band(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    spec = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(len(x), 1.0 / SR)
    mask = np.ones_like(freqs)
    if lo > 0:
        mask *= 1.0 / (1.0 + (lo / np.maximum(freqs, 1e-6)) ** 4)
    if hi < SR / 2:
        mask *= 1.0 / (1.0 + (freqs / hi) ** 4)
    return np.fft.irfft(spec * mask, n=len(x))


def env_ad(n: int, attack: float, decay: float, curve: float = 5.0) -> np.ndarray:
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-5), 0.0, 1.0)
    return a * np.exp(-np.maximum(t - attack, 0.0) * curve * decay)


def place(buf: np.ndarray, start: float, mono: np.ndarray, gain: float, pan: float = 0.0):
    i0 = int(round(start * SR))
    if i0 >= N:
        return
    n = min(len(mono), N - i0)
    if n <= 0:
        return
    gl = np.sqrt(0.5 * (1.0 - pan)) if pan != 0 else 0.7071
    gr = np.sqrt(0.5 * (1.0 + pan)) if pan != 0 else 0.7071
    buf[0, i0 : i0 + n] += mono[:n] * gain * gl
    buf[1, i0 : i0 + n] += mono[:n] * gain * gr


# ── voices ───────────────────────────────────────────────────────────────────


def kick(length: float = 0.32) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    phase = 2 * np.pi * (48.0 * t + (120.0 / 38.0) * (1 - np.exp(-38.0 * t)))
    body = np.sin(phase) * np.exp(-t * 11.0)
    click = rng.standard_normal(n) * np.exp(-t * 220.0) * 0.25
    return np.tanh((body + click) * 1.4)


def hat(length: float = 0.05, decay: float = 95.0) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    noise = fft_band(rng.standard_normal(n), 6500.0, 15000.0)
    return noise * np.exp(-t * decay)


def clap(length: float = 0.22) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    noise = fft_band(rng.standard_normal(n), 900.0, 4200.0)
    e = np.exp(-t * 20.0)
    for d in (0.012, 0.024):
        e += 0.6 * np.exp(-np.maximum(t - d, 0.0) * 160.0) * (t >= d)
    return np.tanh(noise * e * 0.9)


def bass_note(midi: float, length: float) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    f = hz(midi)
    s = np.sin(2 * np.pi * f * t)
    s += 0.32 * np.sin(2 * np.pi * 2 * f * t + 0.3)
    s += 0.14 * np.sin(2 * np.pi * 3 * f * t + 0.6)
    e = np.clip(t / 0.006, 0, 1) * np.exp(-t * 2.4)
    return np.tanh(s * e * 1.2) * 0.8


def pluck_note(midi: float, length: float = 0.42) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    f = hz(midi)
    s = np.sin(2 * np.pi * f * t)
    s += 0.45 * np.sin(2 * np.pi * 2 * f * t + 0.2)
    s += 0.18 * np.sin(2 * np.pi * 3 * f * t + 0.5)
    s += 0.08 * np.sin(2 * np.pi * 4 * f * t)
    e = np.clip(t / 0.004, 0, 1) * np.exp(-t * 9.0)
    return s * e


def pad_chord(notes: list[int], length: float) -> np.ndarray:
    """Wide detuned pad, stereo, slow attack and release."""
    n = int(length * SR)
    t = np.arange(n) / SR
    out = np.zeros((2, n))
    for ch, det in enumerate((-0.004, 0.004)):
        acc = np.zeros(n)
        for m in notes:
            f = hz(m)
            for d, w in ((-0.0022, 0.5), (0.0, 1.0), (0.0022, 0.5)):
                ff = f * (1 + d + det * 0.5)
                ph = 0.13 * m + d * 50
                for k in range(1, 7):
                    acc += w * np.sin(2 * np.pi * ff * k * t + ph * k) / (k**1.55)
        out[ch] = fft_band(acc, 0, 1400.0)
    e = np.clip(t / 0.30, 0, 1) * np.clip((length - t) / 0.35, 0, 1)
    return out * e * 0.11


def whoosh(length: float = 0.7) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    noise = rng.standard_normal(n)
    lo = fft_band(noise, 150.0, 900.0)
    hi = fft_band(noise, 1200.0, 7000.0)
    p = t / length
    env = np.sin(np.pi * np.clip(p, 0, 1)) ** 2 * np.exp(-p * 2.2)
    return (lo * (1 - p) * 0.9 + hi * p * 1.2) * env


def riser(length: float = 1.4) -> np.ndarray:
    n = int(length * SR)
    t = np.arange(n) / SR
    p = t / length
    noise = fft_band(rng.standard_normal(n), 600.0, 9000.0)
    sweep = np.sin(2 * np.pi * (180.0 * t + 90.0 * t * p))
    return (noise * 0.55 + sweep * 0.5) * (p**2.5)


def thud() -> np.ndarray:
    n = int(0.38 * SR)
    t = np.arange(n) / SR
    body = np.sin(2 * np.pi * (72.0 * t + (90.0 / 30.0) * (1 - np.exp(-30.0 * t))))
    body *= np.exp(-t * 12.0)
    paper = fft_band(rng.standard_normal(n), 300.0, 2500.0) * np.exp(-t * 60.0) * 0.5
    return np.tanh((body + paper) * 1.3)


def click() -> np.ndarray:
    n = int(0.045 * SR)
    t = np.arange(n) / SR
    blip = np.sin(2 * np.pi * 1900.0 * t) * np.exp(-t * 160.0)
    tick = fft_band(rng.standard_normal(n), 2500.0, 7000.0) * np.exp(-t * 300.0) * 0.5
    return blip + tick


def tick() -> np.ndarray:
    n = int(0.03 * SR)
    t = np.arange(n) / SR
    return fft_band(rng.standard_normal(n), 3200.0, 8000.0) * np.exp(-t * 220.0)


# ── arrangement ──────────────────────────────────────────────────────────────

# MIDI note sets: [bass root, chord tones]
PROGRESSION = [
    (45, [57, 60, 64]),  # Am
    (41, [53, 57, 60]),  # F
    (48, [60, 64, 67]),  # C
    (43, [55, 59, 62]),  # G
]

# Phase map by seconds.
def section(t: float) -> str:
    if t < 2.4:
        return "intro"
    if t < 11.6:
        return "groove"
    if t < 16.2:
        return "dark"
    if t < 26.6:
        return "full"
    return "outro"


music = np.zeros((2, N))

n_bars = int(np.ceil(DURATION / BAR))
for b in range(n_bars):
    bar_t = b * BAR
    root, chord = PROGRESSION[b % 4]
    sec = section(bar_t)

    # Pad for the whole bar (plus release tail).
    pad = pad_chord(chord, BAR + 0.35)
    i0 = int(bar_t * SR)
    n = min(pad.shape[1], N - i0)
    if n > 0:
        g = {"intro": 1.0, "groove": 0.85, "dark": 1.15, "full": 0.85, "outro": 1.0}[sec]
        music[:, i0 : i0 + n] += pad[:, :n] * g

    # Bass: beats 1 and 3 (plus syncopation in full).
    beats = [0.0, 2.0] if sec != "full" else [0.0, 1.5, 2.0, 3.5]
    if sec != "intro":
        for bt in beats:
            note = bass_note(root, BEAT * 0.95 if bt != 1.5 else BEAT * 0.45)
            place(music, bar_t + bt * BEAT, note, 0.42 if sec != "dark" else 0.36)

    # Pluck arp (8th notes), pattern over chord tones an octave up.
    arp = [chord[0] + 12, chord[1] + 12, chord[2] + 12, chord[1] + 12,
           chord[2] + 24, chord[1] + 12, chord[0] + 24, chord[1] + 12]
    if sec != "dark":
        for i, m in enumerate(arp):
            note = pluck_note(m)
            place(music, bar_t + i * (BEAT / 2), note,
                  0.12 if sec in ("intro", "outro") else 0.15,
                  pan=(-0.35 if i % 2 else 0.35))
            # ping-pong delay
            place(music, bar_t + i * (BEAT / 2) + BEAT * 0.75, note, 0.05, pan=(0.5 if i % 2 else -0.5))
            place(music, bar_t + i * (BEAT / 2) + BEAT * 1.5, note, 0.02, pan=(-0.4 if i % 2 else 0.4))
    else:
        # Sparse high pluck for tension.
        for i in (0, 3, 6):
            place(music, bar_t + i * (BEAT / 2), pluck_note(chord[2] + 24, 0.3), 0.07,
                  pan=(-0.3 if i else 0.3))

    # Drums.
    for bt in range(4):
        t = bar_t + bt * BEAT
        if t >= DURATION - 0.4:
            break
        if sec == "groove":
            if bt in (0, 2):
                place(music, t, kick(), 0.62)
            if bt in (1, 3):
                place(music, t + BEAT / 2, hat(), 0.17, pan=0.2)
                place(music, t, hat(0.035, 140), 0.08, pan=-0.25)
        elif sec == "dark":
            if bt in (0, 2):
                place(music, t, kick(), 0.36)
            place(music, t + BEAT / 2, tick(), 0.10, pan=0.15)
            if bt in (1, 3):
                place(music, t, tick(), 0.08, pan=-0.15)
        elif sec == "full":
            place(music, t, kick(), 0.66)
            if bt in (1, 3):
                place(music, t, clap(), 0.30, pan=0.05)
            place(music, t + BEAT / 2, hat(), 0.18, pan=0.2)
            place(music, t + BEAT * 0.25, hat(0.03, 150), 0.07, pan=-0.2)
            place(music, t + BEAT * 0.75, hat(0.03, 150), 0.08, pan=-0.2)
        elif sec == "outro" and bt == 0:
            place(music, t, kick(), 0.5)

# Sub drone in the dark section.
dark_i0, dark_i1 = int(11.6 * SR), int(16.2 * SR)
tn = np.arange(dark_i1 - dark_i0) / SR
drone = np.sin(2 * np.pi * 55.0 * tn) * (0.75 + 0.25 * np.sin(2 * np.pi * 4.0 * tn))
drone *= np.clip(tn / 0.5, 0, 1) * np.clip((16.2 - 11.6 - tn) / 0.4, 0, 1)
music[:, dark_i0:dark_i1] += drone * 0.11

# Sidechain pump on the pad/arp bus in groove/full sections.
t_all = np.arange(N) / SR
duck = np.ones(N)
for b in range(n_bars):
    for bt in range(4):
        t = b * BAR + bt * BEAT
        if t >= DURATION:
            continue
        if section(t) in ("groove", "full"):
            dt = t_all - t
            m = (dt >= 0) & (dt < 0.28)
            duck[m] *= 1.0 - 0.35 * np.exp(-dt[m] * 14.0)
music *= duck

# ── SFX ──────────────────────────────────────────────────────────────────────
sfx = np.zeros((2, N))

for c in CUTS:
    place(sfx, c - 0.45, whoosh(0.65), 0.26, pan=-0.1 if int(c * 10) % 2 else 0.1)
for i, w in enumerate(WORDS):
    place(sfx, w, thud(), 0.28, pan=(-0.12 if i % 2 else 0.12))
for s in STAMPS:
    place(sfx, s, thud(), 0.42)
for c in CLICKS:
    place(sfx, c, click(), 0.34, pan=0.15)
for t in TICKS:
    place(sfx, t, tick(), 0.055, pan=-0.2)

# Risers into the dark scene and into the end card.
place(sfx, 10.5, riser(1.1), 0.30)
place(sfx, 15.0, riser(1.2), 0.28)
place(sfx, 25.7, riser(0.9), 0.22)

# Final resolve chord at the end card.
final_pad = pad_chord([57, 60, 64, 69], 3.2)
i0 = int(26.6 * SR)
n = min(final_pad.shape[1], N - i0)
sfx[:, i0 : i0 + n] += final_pad[:, :n] * 1.1
place(sfx, 26.6, thud(), 0.5)
place(sfx, 26.6, kick(), 0.5)

mix = music * 0.92 + sfx * 0.85

# Master: gentle soft clip, fade in/out, normalise to -1 dBFS.
mix = np.tanh(mix * 1.15) / 1.15
fade_in = np.clip(t_all / 0.04, 0, 1)
fade_out = np.clip((DURATION - t_all) / 1.4, 0, 1) ** 1.5
mix *= fade_in * fade_out
peak = np.max(np.abs(mix))
mix *= 0.89 / peak if peak > 0 else 1.0

pcm = (np.clip(mix, -1, 1).T * 32767).astype("<i2")
out = Path(__file__).resolve().parent.parent / "public" / "audio" / "soundtrack.wav"
out.parent.mkdir(parents=True, exist_ok=True)
with wave.open(str(out), "wb") as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(SR)
    w.writeframes(pcm.tobytes())

rms = float(np.sqrt(np.mean(mix**2)))
print(f"wrote {out} ({len(pcm) / SR:.2f}s), peak {peak:.2f}, rms {20 * np.log10(rms):.1f} dBFS")
