import numpy as np
import pygame


def startup_chime(sample_rate=48000):
    duration = 3.65
    t = np.arange(round(sample_rate * duration), dtype=np.float32) / sample_rate
    left, right = np.zeros_like(t), np.zeros_like(t)
    voices = ((98.0, .02, .20), (196.0, .07, .29), (293.665, .13, .20),
              (391.995, .21, .18), (493.883, .29, .13), (880.0, .39, .045))
    for index, (frequency, delay, gain) in enumerate(voices):
        local = np.maximum(0, t - delay)
        envelope = (1 - np.exp(-local * (10 if index == 0 else 15))) * np.exp(-local * (1.45 if index < 2 else 1.7))
        for ratio, amplitude, decay in ((1, 1, 0), (2.004, .20, 1.0), (3.997, .07, 2.1), (5.03, .018, 3.0)):
            partial = envelope * np.exp(-local * decay) * gain * amplitude
            left += np.sin(np.pi * 2 * frequency * ratio * local) * partial
            right += np.sin(np.pi * 2 * frequency * ratio * 1.0012 * local) * partial
    rng = np.random.default_rng(5)
    noise = rng.uniform(-1, 1, len(t)).astype(np.float32)
    air = np.convolve(noise, np.ones(18, dtype=np.float32) / 18, mode="same")
    air -= np.convolve(noise, np.ones(120, dtype=np.float32) / 120, mode="same")
    air *= (1 - np.exp(-t * 9)) * np.exp(-t * 2.4) * .045
    left += air
    right += np.roll(air, round(sample_rate * .006)) * .91
    dry_left, dry_right = left.copy(), right.copy()
    for delay, gain in ((.109, .21), (.173, .18), (.271, .16), (.389, .13), (.557, .09), (.733, .06)):
        samples = round(sample_rate * delay)
        left[samples:] += dry_right[:-samples] * gain
        right[samples:] += dry_left[:-samples] * gain
    tail = np.clip((duration - t) / .85, 0, 1)
    fade = np.sin(tail * np.pi / 2) ** 2
    left *= fade
    right *= fade
    peak = max(float(np.max(np.abs(left))), float(np.max(np.abs(right))))
    if peak:
        left *= .58 / peak
        right *= .58 / peak
    left[0] = right[0] = left[-1] = right[-1] = 0
    return left, right


class SoundManager:
    def __init__(self):
        self.enabled = False
        self.available = False
        self._cache = {}
        self.volume = 0.75
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=48000, size=-16, channels=2, buffer=512)
            self.enabled = True
            self._generate_all()
            self.available = self.enabled
        except Exception:
            self.enabled = False

    def _make_sound(self, wave_l, wave_r=None):
        if wave_r is None:
            wave_r = wave_l
        wave_l = (np.clip(wave_l, -1.0, 1.0) * 32767).astype(np.int16)
        wave_r = (np.clip(wave_r, -1.0, 1.0) * 32767).astype(np.int16)
        stereo = np.column_stack((wave_l, wave_r))
        if pygame.mixer.get_init()[2] == 1:
            stereo = ((wave_l.astype(np.int32) + wave_r.astype(np.int32)) // 2).astype(np.int16)
        return pygame.sndarray.make_sound(np.ascontiguousarray(stereo))

    def _generate_all(self):
        sr = pygame.mixer.get_init()[0]
        try:
            d_nav = 0.045
            t = np.linspace(0, d_nav, int(sr * d_nav), dtype=np.float32)
            thump = (
                np.sin(2 * np.pi * 82 * t) * 0.5 +
                np.sin(2 * np.pi * 164 * t) * 0.2 +
                np.sin(2 * np.pi * 246 * t) * 0.1
            ) * np.exp(-t * 120)
            click_len = int(sr * 0.0015)
            thump[:click_len] += (np.random.random(click_len) * 2 - 1) * np.exp(-np.linspace(0, 30, click_len)) * 0.15
            self._cache['navigate'] = self._make_sound(thump * 0.3)

            d_sel = 0.28
            t = np.linspace(0, d_sel, int(sr * d_sel), dtype=np.float32)
            env = np.exp(-t * 18) * (1 - np.exp(-t * 200))
            left = (
                np.sin(2 * np.pi * 783.99 * t) * 0.35 +
                np.sin(2 * np.pi * 1174.66 * t) * 0.25
            ) * env
            right = (
                np.sin(2 * np.pi * 783.99 * t) * 0.35 +
                np.sin(2 * np.pi * 1174.66 * t) * 0.25
            ) * env * 0.95
            self._cache['select'] = self._make_sound(left, right)

            d_back = 0.1
            t = np.linspace(0, d_back, int(sr * d_back), dtype=np.float32)
            env = np.exp(-t * 35) * (1 - np.exp(-t * 150))
            back = np.sin(2 * np.pi * 587.33 * t) * env * 0.25
            self._cache['back'] = self._make_sound(back)

            d_whoosh = 0.22
            t = np.linspace(0, d_whoosh, int(sr * d_whoosh), dtype=np.float32)
            noise = np.random.random(len(t)) * 2 - 1
            kernel_size = 8
            noise = np.convolve(noise, np.ones(kernel_size)/kernel_size, mode='same')
            sweep_env = np.maximum(0, np.sin(np.pi * t / d_whoosh)) ** 1.5
            freq_sweep = 800 + 3000 * (t / d_whoosh) ** 0.7
            whoosh = noise * sweep_env * 0.12
            whoosh += np.sin(2 * np.pi * freq_sweep * t) * sweep_env * 0.03
            whoosh = np.nan_to_num(whoosh)
            self._cache['whoosh'] = self._make_sound(whoosh)

            self._cache['boot'] = self._make_sound(*startup_chime(sr))

            d_tog = 0.035
            t = np.linspace(0, d_tog, int(sr * d_tog), dtype=np.float32)
            toggle = np.sin(2 * np.pi * 1200 * t) * np.exp(-t * 150) * 0.2
            self._cache['toggle'] = self._make_sound(toggle)

            t = np.arange(round(sr * 1.05), dtype=np.float32) / sr
            trophy = np.zeros_like(t)
            for frequency, delay in ((1174.66, 0), (1479.98, .075), (1760.0, .15)):
                local = np.maximum(0, t - delay)
                trophy += np.sin(2 * np.pi * frequency * local) * (1 - np.exp(-local * 180)) * np.exp(-local * 7) * .11
            trophy_right = trophy.copy()
            reflection = round(sr * .12)
            trophy_right[reflection:] += trophy[:-reflection] * .21
            self._cache['trophy'] = self._make_sound(trophy, trophy_right)

        except Exception as e:
            print(f"Sound generation error: {e}")
            self.enabled = False

    def play(self, name):
        if not self.enabled:
            return
        snd = self._cache.get(name)
        if snd:
            try:
                snd.set_volume(self.volume)
                snd.play()
            except Exception:
                pass

    def play_navigate(self):
        self.play('navigate')

    def play_select(self):
        self.play('select')

    def play_back(self):
        self.play('back')

    def play_whoosh(self):
        self.play('whoosh')

    def play_boot(self):
        self.play('boot')

    def play_toggle(self):
        self.play('toggle')

    def play_trophy(self):
        self.play('trophy')
