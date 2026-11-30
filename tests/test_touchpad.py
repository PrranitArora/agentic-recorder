"""The gesture logic, fed finger positions directly."""

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="touchpad reader is Windows-only")


def run(frames, gap_ms=10):
    from agentic_recorder.platform_windows.touchpad import GestureTracker

    tracker, done, t = GestureTracker(), [], 0
    for fingers in frames:
        t += gap_ms * 1_000_000
        done += tracker.update(t, fingers)
    done += tracker.idle(t + 400_000_000)
    return [g[2] for g in done]


def test_two_finger_scroll():
    frames = [{1: (0.4, 0.3 + i * 0.02), 2: (0.6, 0.3 + i * 0.02)} for i in range(12)]
    (gesture,) = run(frames)
    assert gesture["kind"] == "scroll" and gesture["contacts"] == 2
    assert gesture["dy"] == pytest.approx(0.22, abs=0.01) and abs(gesture["dx"]) < 0.01


def test_pinch_out():
    frames = [{1: (0.5 - 0.02 * i, 0.5), 2: (0.5 + 0.02 * i, 0.5)} for i in range(1, 12)]
    (gesture,) = run(frames)
    assert gesture["kind"] == "pinch_out" and gesture["spread_change"] > 0.1


def test_one_finger_is_not_a_gesture_and_tap_is_a_tap():
    assert run([{1: (0.1 * i, 0.5)} for i in range(8)]) == []
    (gesture,) = run([{1: (0.4, 0.5), 2: (0.6, 0.5)}] * 3)
    assert gesture["kind"] == "tap"


def test_lifting_a_finger_ends_the_gesture_and_three_fingers_is_a_swipe():
    frames = [{1: (0.3, 0.2 + i * 0.03), 2: (0.5, 0.2 + i * 0.03), 3: (0.7, 0.2 + i * 0.03)} for i in range(8)]
    frames += [{1: (0.3, 0.5)}] * 3
    gestures = run(frames)
    assert [g["kind"] for g in gestures] == ["swipe"] and gestures[0]["contacts"] == 3
