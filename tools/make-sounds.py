#!/usr/bin/env python3
"""Makes the built-in on/off sounds (applet/nerd-natter@z-tb/sounds/<style>/on.wav and off.wav).

Every sound is synthesised here from plain sine waves and a little noise, so there is nothing
to license: they are original, written to feel like the cues in well made voice products
(short, soft attack, no harsh highs, over well inside the 0.35 s the microphone is held closed).
Run it from the project folder to remake them:  python3 tools/make-sounds.py
The "gentle" style is the original pair of soft notes and is not made here.
"""
import os
import wave

import numpy as np

RATE = 44100
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "applet", "nerd-natter@z-tb", "sounds")
rng = np.random.default_rng(7)             # the same noise every time


def t_axis(seconds):
    return np.arange(int(RATE * seconds)) / RATE


def decay(t, attack, tau):
    """Fast, smooth attack then an exponential fade: how struck things sound."""
    return np.minimum(1.0, t / attack) ** 2 * np.exp(-t / tau)


def bell(freq, seconds, tau):
    """A struck bell or marimba bar: the note plus two quieter overtones that die away sooner."""
    t = t_axis(seconds)
    parts = ((1.0, 1.0, tau), (2.0, 0.30, tau * 0.55), (3.0, 0.10, tau * 0.30))
    return sum(a * np.sin(2 * np.pi * freq * m * t) * decay(t, 0.003, tt) for m, a, tt in parts)


def place(signal, start, into):
    i = int(RATE * start)
    into[i:i + len(signal)] += signal


def mix(seconds, *layers):
    out = np.zeros(int(RATE * seconds))
    for start, signal in layers:
        place(signal, start, out)
    return out


def sweep(f0, f1, seconds, tau):
    """A tone gliding from f0 to f1: the 'bloop' of a bubble."""
    t = t_axis(seconds)
    freq = f0 * (f1 / f0) ** (t / seconds)
    phase = 2 * np.pi * np.cumsum(freq) / RATE
    return (np.sin(phase) + 0.18 * np.sin(2 * phase)) * decay(t, 0.006, tau)


def tone(freq, seconds, fade=0.006):
    """A plain tone with soft edges."""
    t = t_axis(seconds)
    edge = np.minimum(1.0, np.minimum(t, seconds - t) / fade)
    return np.sin(2 * np.pi * freq * t) * (0.5 - 0.5 * np.cos(np.pi * edge))


def hiss(seconds, tau, low=800.0):
    """Short burst of noise with the low end taken out: a radio's squelch."""
    t = t_axis(seconds)
    noise = rng.standard_normal(len(t))
    spectrum = np.fft.rfft(noise)
    freqs = np.fft.rfftfreq(len(t), 1 / RATE)
    spectrum[freqs < low] = 0
    spectrum[freqs > 7000] = 0
    return np.fft.irfft(spectrum, len(t)) * decay(t, 0.001, tau)


def click(freq, tau, seconds=0.05):
    """A small mechanical click: a damped ring over a soft low thump."""
    t = t_axis(seconds)
    return (np.sin(2 * np.pi * freq * t) * np.exp(-t / tau)
            + 0.7 * np.sin(2 * np.pi * freq / 2.4 * t) * np.exp(-t / (tau * 2.2)))


STYLES = {
    # two struck notes, a fifth apart: up when it starts listening, down when it stops
    "chime": (mix(0.30, (0.0, bell(659.25, 0.18, 0.075)), (0.085, bell(987.77, 0.21, 0.09))),
              mix(0.30, (0.0, bell(987.77, 0.18, 0.075)), (0.085, bell(659.25, 0.21, 0.09)))),
    # a single rising or falling bubble
    "bubble": (sweep(420, 1000, 0.13, 0.05), sweep(1000, 420, 0.13, 0.05)),
    # radio push-to-talk: squelch and a short beep on, beep and a fading squelch off
    "radio": (mix(0.20, (0.0, 0.5 * hiss(0.03, 0.01)), (0.03, 0.8 * tone(1000, 0.085))),
              mix(0.20, (0.0, 0.8 * tone(700, 0.085)), (0.085, 0.5 * hiss(0.08, 0.025)))),
    # a small switch: press when it turns on, a softer, lower release when it turns off
    "click": (click(2400, 0.004), 0.75 * click(1700, 0.0045)),
}


def finish(x, rms=0.15, peak=0.85):
    x = x - x.mean()
    x = x * (rms / np.sqrt(np.mean(x ** 2)))
    x = x * min(1.0, peak / np.max(np.abs(x)))          # short clicks are limited by their peak
    fade = int(RATE * 0.004)
    x[-fade:] *= np.linspace(1, 0, fade)                # never end on a step
    return (x * 32767).astype("<i2")


def save(path, samples):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.tobytes())


if __name__ == "__main__":
    for style, (on, off) in STYLES.items():
        for name, signal in (("on", on), ("off", off)):
            save(os.path.join(OUT, style, name + ".wav"), finish(signal))
            print(style, name, "%.2f s" % (len(signal) / RATE))
