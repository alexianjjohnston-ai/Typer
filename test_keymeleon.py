"""Self-check for Keymeleon's pure logic. Run: python test_keymeleon.py"""

import random
import statistics
import tempfile
from pathlib import Path

import keymeleon as k

ENGLISH = (
    "It was a bright cold day in April, and the clocks were striking thirteen. "
    "Most people type in short bursts, pausing to think between sentences, and "
    "they make small mistakes that they quickly notice and correct. " * 5
)


def test_rhythm_keeps_wpm_calibration() -> None:
    factors = [k.rhythm_factor(ENGLISH[i - 1] if i else "", ch)
               for i, ch in enumerate(ENGLISH)]
    assert 0.95 <= statistics.mean(factors) <= 1.05, statistics.mean(factors)
    assert k.rhythm_factor("e", "d") > k.rhythm_factor("e", "j")  # same finger slower


def test_pace_scale() -> None:
    # 1000 chars left, 200 s left, 0.1 s/char at scale 1 -> need 0.2 s/char.
    assert abs(k.pace_scale(1000, 200, 0.1) - 2.0) < 1e-9
    assert k.pace_scale(1000, 10, 0.1) == k.PACE_MIN       # hopelessly behind
    assert k.pace_scale(10, 10_000, 0.1) == k.PACE_MAX     # far ahead
    assert k.pace_scale(1000, 200, 0.1, breaks=True) < 2.0  # time set aside
    assert k.pace_scale(0, 5, 0.1) == 1.0


def test_pace_converges_on_fake_clock() -> None:
    """Simulate the worker's feedback loop: finish 600 chars in 120 s."""
    chars, target, true_unit = 600, 120.0, 0.09   # ~0.09 s/char at scale 1
    scale, unit, t, done = 1.0, None, 0.0, 0
    while done < chars:
        word = min(6, chars - done)
        dt = word * true_unit * scale
        t += dt
        done += word
        sample = dt / word / scale
        unit = sample if unit is None else unit * 0.7 + sample * 0.3
        scale = k.pace_scale(chars - done, target - t, unit)
    assert abs(t - target) / target < 0.05, t


def test_rethink_start() -> None:
    text = "one two three four "
    assert text[k.rethink_start(text, len(text), 1):] == "four "
    assert text[k.rethink_start(text, len(text), 2):] == "three four "
    assert k.rethink_start("hi\nyo ", 6, 2) is None        # never crosses a line
    assert k.rethink_start("abc", 3, 1) is None             # must end in a space


def test_pick_typo() -> None:
    random.seed(1)
    kinds = {k.pick_typo("hello", 1) for _ in range(200)}
    assert kinds == {"neighbor", "swap", "skip", "double"}
    assert k.pick_typo("5 ", 0) is None
    assert k.pick_typo("ab", 1) in ("neighbor", "double")   # nothing after it


def test_settings_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "s.json"
        assert k.load_settings(path) == {}
        k.save_settings({"wpm": "90", "breaks": True}, path)
        assert k.load_settings(path) == {"wpm": "90", "breaks": True}
        path.write_text("{not json", encoding="utf-8")
        assert k.load_settings(path) == {}
        path.write_text("[1, 2]", encoding="utf-8")
        assert k.load_settings(path) == {}


def test_wpm_to_delays() -> None:
    lo, hi = k.wpm_to_delays(120, 0.02)
    assert abs((lo + hi) / 2 - (0.1 - 0.0024 - 0.02) / 1.35) < 1e-9


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
