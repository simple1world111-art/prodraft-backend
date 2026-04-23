"""
Unit tests for backend.age_guard.

Run from repo root:
    pytest backend/tests/test_age_guard.py -v
"""
import os
import sys
import tempfile

import pytest

# Ensure the env vars are set BEFORE importing age_guard so that module-level
# constants are evaluated correctly.
os.environ.setdefault("AGE_GUARD_ENABLED", "true")
os.environ.setdefault("AGE_MODEL_BACKEND", "stub")
os.environ.setdefault("MIN_AGE_THRESHOLD", "20")
os.environ.setdefault("FACE_DET_MIN_SCORE", "0.5")
os.environ.setdefault("AGE_UNCERTAIN_BAND", "12")
os.environ.setdefault("AGE_FAIL_OPEN", "0")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend import age_guard  # noqa: E402
from backend.age_guard import (  # noqa: E402
    AgeVerdict,
    Face,
    _decide,
    reset_backend_for_tests,
    screen_local,
)


# ───────────────── Helpers ─────────────────
def _write_file(first_byte: int | None) -> str:
    """Write a temp file whose first byte controls the stub backend's age."""
    tmp = tempfile.NamedTemporaryFile(suffix=".bin", delete=False)
    if first_byte is not None:
        tmp.write(bytes([first_byte]))
    tmp.close()
    return tmp.name


@pytest.fixture(autouse=True)
def _reset_backend():
    reset_backend_for_tests(None)
    yield
    reset_backend_for_tests(None)


# ───────────────── Decision logic ─────────────────
class TestDecide:
    def test_no_face_allows(self):
        allow, reason = _decide([])
        assert allow is True
        assert reason == "no_face"

    def test_clear_adult_allows(self):
        faces = [Face(age_low=25, age_high=29, age_mean=27, score=0.9)]
        allow, reason = _decide(faces)
        assert allow is True
        assert reason is None

    def test_minor_rejects(self):
        faces = [Face(age_low=15, age_high=19, age_mean=17, score=0.9)]
        allow, reason = _decide(faces)
        assert allow is False
        assert reason == "minor_detected"

    def test_low_confidence_band_near_threshold_rejects(self):
        # age_low 20 == MIN_THRESHOLD (passes minor check) but < MIN_THRESHOLD+2 (=22)
        # and band 14 > AGE_UNCERTAIN_BAND (12) → flagged low confidence.
        faces = [Face(age_low=20, age_high=34, age_mean=27, score=0.9)]
        allow, reason = _decide(faces)
        assert allow is False
        assert reason == "low_confidence"

    def test_low_confidence_far_from_threshold_allows(self):
        # Wide band but clearly adult (age_low >= MIN_THRESHOLD+2)
        faces = [Face(age_low=30, age_high=50, age_mean=40, score=0.9)]
        allow, reason = _decide(faces)
        assert allow is True
        assert reason is None

    def test_low_detection_score_treated_as_no_face(self):
        faces = [Face(age_low=15, age_high=19, age_mean=17, score=0.1)]
        allow, reason = _decide(faces)
        assert allow is True
        assert reason == "no_face"

    def test_any_minor_rejects_even_with_adult_present(self):
        faces = [
            Face(age_low=30, age_high=34, age_mean=32, score=0.9),
            Face(age_low=12, age_high=16, age_mean=14, score=0.8),
        ]
        allow, reason = _decide(faces)
        assert allow is False
        assert reason == "minor_detected"


# ───────────────── End-to-end via stub backend ─────────────────
class TestScreenLocal:
    def test_adult_image_allowed(self):
        path = _write_file(30)  # age = 30
        try:
            v = screen_local(path, source="UPLOAD")
            assert v.allow is True
            assert v.reason is None
            assert v.faces and v.faces[0].age_low == 30
            assert v.model.startswith("stub-")
        finally:
            os.unlink(path)

    def test_minor_image_rejected(self):
        path = _write_file(15)
        try:
            v = screen_local(path, source="UPLOAD")
            assert v.allow is False
            assert v.reason == "minor_detected"
        finally:
            os.unlink(path)

    def test_empty_image_no_face(self):
        path = _write_file(None)
        try:
            v = screen_local(path, source="UPLOAD")
            assert v.allow is True
            assert v.reason == "no_face"
            assert v.faces == []
        finally:
            os.unlink(path)

    def test_disabled_short_circuits(self, monkeypatch):
        monkeypatch.setattr(age_guard, "AGE_GUARD_ENABLED", False)
        path = _write_file(15)  # would otherwise be rejected
        try:
            v = screen_local(path, source="UPLOAD")
            assert v.allow is True
            assert v.reason == "disabled"
        finally:
            os.unlink(path)

    def test_backend_error_fail_closed(self, monkeypatch):
        class BoomBackend(age_guard._Backend):
            name = "boom"

            def estimate(self, local_path):
                raise RuntimeError("model crashed")

        reset_backend_for_tests(BoomBackend())
        monkeypatch.setattr(age_guard, "AGE_FAIL_OPEN", False)

        path = _write_file(30)
        try:
            v = screen_local(path, source="UPLOAD")
            assert v.allow is False
            assert v.reason == "model_error"
        finally:
            os.unlink(path)

    def test_backend_error_fail_open(self, monkeypatch):
        class BoomBackend(age_guard._Backend):
            name = "boom"

            def estimate(self, local_path):
                raise RuntimeError("model crashed")

        reset_backend_for_tests(BoomBackend())
        monkeypatch.setattr(age_guard, "AGE_FAIL_OPEN", True)

        path = _write_file(30)
        try:
            v = screen_local(path, source="UPLOAD")
            assert v.allow is True
            assert v.reason == "model_error"
        finally:
            os.unlink(path)


# ───────────────── AgeVerdict properties ─────────────────
class TestVerdictProperties:
    def test_min_age_low_empty(self):
        v = AgeVerdict(allow=True, faces=[])
        assert v.min_age_low == -1

    def test_min_age_low_picks_youngest(self):
        v = AgeVerdict(
            allow=False,
            faces=[
                Face(age_low=30, age_high=34, score=0.9),
                Face(age_low=12, age_high=16, score=0.8),
            ],
        )
        assert v.min_age_low == 12


# ───────────────── Output-side helpers ─────────────────
class _FakeTask:
    def __init__(self, id, type, output_s3_key, user_id=1):
        self.id = id
        self.type = type
        self.output_s3_key = output_s3_key
        self.user_id = user_id


class TestScreenTaskOutput:
    def test_skips_when_no_output(self):
        t = _FakeTask(id=1, type="IMAGE", output_s3_key=None)
        v = age_guard.screen_task_output(t, db=None)
        assert v.allow is True
        assert v.model == "skipped"

    def test_image_output_dispatches_to_screen_s3(self, monkeypatch):
        called = {}

        def fake_screen_s3(s3_key, **kw):
            called["kind"] = "image"
            called["s3_key"] = s3_key
            called["source"] = kw.get("source")
            return AgeVerdict(allow=False, reason="minor_detected", model="stub-1")

        monkeypatch.setattr(age_guard, "screen_s3", fake_screen_s3)
        t = _FakeTask(id=2, type="IMAGE", output_s3_key="out/foo.jpg")
        v = age_guard.screen_task_output(t, db=None)
        assert called["kind"] == "image"
        assert called["s3_key"] == "out/foo.jpg"
        assert called["source"] == "AI_OUTPUT"
        assert v.allow is False

    def test_video_output_dispatches_to_screen_video_s3(self, monkeypatch):
        called = {}

        def fake_screen_video_s3(s3_key, **kw):
            called["kind"] = "video"
            return AgeVerdict(allow=True, model="stub-1")

        monkeypatch.setattr(age_guard, "screen_video_s3", fake_screen_video_s3)
        t = _FakeTask(id=3, type="VIDEO2VIDEO", output_s3_key="out/bar.mp4")
        v = age_guard.screen_task_output(t, db=None)
        assert called["kind"] == "video"
        assert v.allow is True


class TestScreenVideoLocal:
    def test_disabled_short_circuits(self, monkeypatch):
        monkeypatch.setattr(age_guard, "AGE_GUARD_ENABLED", False)
        v = age_guard.screen_video_local("/nonexistent.mp4", source="UPLOAD")
        assert v.allow is True
        assert v.reason == "disabled"

    def test_no_frames_extracted_fail_closed(self, monkeypatch):
        monkeypatch.setattr(age_guard, "_extract_keyframes", lambda *a, **k: [])
        monkeypatch.setattr(age_guard, "AGE_FAIL_OPEN", False)
        v = age_guard.screen_video_local("/whatever.mp4", source="UPLOAD")
        assert v.allow is False
        assert v.reason == "model_error"

    def test_rejects_when_any_frame_rejected(self, monkeypatch, tmp_path):
        # Two fake frame paths; second one will fail
        f1 = tmp_path / "frame_000.jpg"
        f2 = tmp_path / "frame_001.jpg"
        f1.write_bytes(bytes([30]))   # adult
        f2.write_bytes(bytes([15]))   # minor
        monkeypatch.setattr(age_guard, "_extract_keyframes", lambda *a, **k: [str(f1), str(f2)])
        v = age_guard.screen_video_local(str(tmp_path), source="UPLOAD")
        assert v.allow is False
        assert v.reason == "minor_detected"

    def test_allows_when_all_frames_adult(self, monkeypatch, tmp_path):
        f1 = tmp_path / "frame_000.jpg"
        f2 = tmp_path / "frame_001.jpg"
        f1.write_bytes(bytes([30]))
        f2.write_bytes(bytes([45]))
        monkeypatch.setattr(age_guard, "_extract_keyframes", lambda *a, **k: [str(f1), str(f2)])
        v = age_guard.screen_video_local(str(tmp_path), source="UPLOAD")
        assert v.allow is True
        # worst.min_age_low picks the youngest seen across frames (30)
        assert v.min_age_low == 30
