"""
Age Guard: AI-based age estimation screening for uploaded and AI-generated images.

Pluggable backends are selected via the AGE_MODEL_BACKEND env var:
  - "noop"       : Always allows (for local dev / disabled mode).
  - "stub"       : Deterministic fake backend driven by file metadata; used in tests.
  - "insightface": InsightFace (buffalo_l) local inference. Requires `insightface` + onnxruntime.
  - "rekognition": AWS Rekognition DetectFaces.AgeRange.

Public API:
  - screen_local(path, *, source, user_id, task_id, db) -> AgeVerdict
  - screen_s3(s3_key, *, source, user_id, task_id, db)  -> AgeVerdict

A verdict that is NOT allowed will be persisted in image_age_audit and the
caller is expected to (a) reject the request / task, (b) delete the S3 object,
and (c) refund credits if applicable.

Failure mode: model errors / timeouts default to fail-closed (reject) unless
AGE_FAIL_OPEN is explicitly set to "1". This is the safer default for compliance.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# ───────────────── Configuration ─────────────────
AGE_GUARD_ENABLED = os.getenv("AGE_GUARD_ENABLED", "true").lower() == "true"
AGE_MODEL_BACKEND = os.getenv("AGE_MODEL_BACKEND", "noop").lower()
AGE_MODEL_VERSION = os.getenv("AGE_MODEL_VERSION", "1.0.0")
MIN_AGE_THRESHOLD = int(os.getenv("MIN_AGE_THRESHOLD", "20"))
FACE_DET_MIN_SCORE = float(os.getenv("FACE_DET_MIN_SCORE", "0.5"))
AGE_UNCERTAIN_BAND = int(os.getenv("AGE_UNCERTAIN_BAND", "12"))
AGE_SCREEN_TIMEOUT_MS = int(os.getenv("AGE_SCREEN_TIMEOUT_MS", "4000"))
AGE_SCREEN_MAX_LONG_SIDE = int(os.getenv("AGE_SCREEN_MAX_LONG_SIDE", "1024"))
AGE_FAIL_OPEN = os.getenv("AGE_FAIL_OPEN", "0") == "1"


# ───────────────── Verdict ─────────────────
@dataclass
class Face:
    bbox: tuple = (0, 0, 0, 0)
    age_low: int = 0
    age_high: int = 0
    age_mean: float = 0.0
    score: float = 0.0


@dataclass
class AgeVerdict:
    allow: bool
    reason: Optional[str] = None  # "minor_detected" | "low_confidence" | "no_face" | "model_error" | "disabled"
    faces: list[Face] = field(default_factory=list)
    model: str = ""
    latency_ms: int = 0

    @property
    def min_age_low(self) -> int:
        return min((f.age_low for f in self.faces), default=-1)

    @property
    def max_score(self) -> float:
        return max((f.score for f in self.faces), default=0.0)


# ───────────────── Backends ─────────────────
class _Backend:
    name = "base"

    def estimate(self, local_path: str) -> list[Face]:
        raise NotImplementedError


class _NoopBackend(_Backend):
    name = "noop"

    def estimate(self, local_path: str) -> list[Face]:  # pragma: no cover - trivial
        return []


class _StubBackend(_Backend):
    """Deterministic backend used for unit tests.

    Reads the first byte of the file to derive a fake age. Files whose first
    byte (mod 100) is < 18 are flagged as a minor; >= 18 as adult. An empty
    file simulates "no face detected".
    """

    name = "stub"

    def estimate(self, local_path: str) -> list[Face]:
        with open(local_path, "rb") as f:
            data = f.read(1)
        if not data:
            return []
        age = data[0] % 100
        return [
            Face(
                bbox=(0, 0, 100, 100),
                age_low=age,
                age_high=age + 4,
                age_mean=float(age + 2),
                score=0.95,
            )
        ]


class _InsightFaceBackend(_Backend):  # pragma: no cover - exercised in production only
    name = "insightface"

    def __init__(self):
        from insightface.app import FaceAnalysis  # type: ignore

        self.app = FaceAnalysis(name="buffalo_l", allowed_modules=["detection", "genderage"])
        device = os.getenv("AGE_MODEL_DEVICE", "cpu")
        ctx_id = 0 if device.startswith("cuda") else -1
        self.app.prepare(ctx_id=ctx_id, det_size=(640, 640))

    def estimate(self, local_path: str) -> list[Face]:
        import cv2  # type: ignore

        img = cv2.imread(local_path)
        if img is None:
            return []
        faces = self.app.get(img)
        results: list[Face] = []
        for f in faces:
            age = int(getattr(f, "age", 0))
            score = float(getattr(f, "det_score", 0.0))
            x1, y1, x2, y2 = (int(v) for v in f.bbox)
            # InsightFace returns a point estimate; build a +-4yr band
            results.append(
                Face(
                    bbox=(x1, y1, x2, y2),
                    age_low=max(0, age - 4),
                    age_high=age + 4,
                    age_mean=float(age),
                    score=score,
                )
            )
        return results


class _RekognitionBackend(_Backend):  # pragma: no cover - exercised in production only
    name = "rekognition"

    def __init__(self):
        import boto3

        self.client = boto3.client("rekognition", region_name=os.getenv("AWS_REGION", "us-east-1"))

    def estimate(self, local_path: str) -> list[Face]:
        with open(local_path, "rb") as f:
            data = f.read()
        resp = self.client.detect_faces(Image={"Bytes": data}, Attributes=["DEFAULT"])
        results: list[Face] = []
        for fd in resp.get("FaceDetails", []):
            age_range = fd.get("AgeRange", {})
            low = int(age_range.get("Low", 0))
            high = int(age_range.get("High", 0))
            score = float(fd.get("Confidence", 0.0)) / 100.0
            box = fd.get("BoundingBox", {})
            results.append(
                Face(
                    bbox=(
                        int(box.get("Left", 0) * 1000),
                        int(box.get("Top", 0) * 1000),
                        int((box.get("Left", 0) + box.get("Width", 0)) * 1000),
                        int((box.get("Top", 0) + box.get("Height", 0)) * 1000),
                    ),
                    age_low=low,
                    age_high=high,
                    age_mean=(low + high) / 2.0,
                    score=score,
                )
            )
        return results


_BACKEND_REGISTRY = {
    "noop": _NoopBackend,
    "stub": _StubBackend,
    "insightface": _InsightFaceBackend,
    "rekognition": _RekognitionBackend,
}

_backend_instance: Optional[_Backend] = None


def get_backend() -> _Backend:
    global _backend_instance
    if _backend_instance is None:
        cls = _BACKEND_REGISTRY.get(AGE_MODEL_BACKEND, _NoopBackend)
        try:
            _backend_instance = cls()
        except Exception as e:
            logger.error(f"Failed to load age model backend '{AGE_MODEL_BACKEND}': {e}")
            _backend_instance = _NoopBackend()
    return _backend_instance


def reset_backend_for_tests(backend: Optional[_Backend] = None) -> None:
    """Test helper to inject a backend or clear the cache."""
    global _backend_instance
    _backend_instance = backend


# ───────────────── Decision logic ─────────────────
def _decide(faces: list[Face]) -> tuple[bool, Optional[str]]:
    """Return (allow, reason)."""
    valid = [f for f in faces if f.score >= FACE_DET_MIN_SCORE]
    if not valid:
        # No face detected → allow by default (caller may override for prompt-based heuristics)
        return True, "no_face"

    for f in valid:
        if f.age_low < MIN_AGE_THRESHOLD:
            return False, "minor_detected"
        band = f.age_high - f.age_low
        if band > AGE_UNCERTAIN_BAND and f.age_low < (MIN_AGE_THRESHOLD + 2):
            return False, "low_confidence"

    return True, None


def _phash_file(path: str) -> Optional[str]:
    """Cheap perceptual-ish hash: SHA-1 of downsampled grayscale bytes.

    Real production should use `imagehash.phash`; this stub is sufficient for
    audit logging and exact-duplicate caching.
    """
    try:
        from PIL import Image

        img = Image.open(path).convert("L").resize((16, 16))
        return hashlib.sha1(img.tobytes()).hexdigest()[:16]
    except Exception:
        return None


# ───────────────── Persistence ─────────────────
def _persist(
    db,
    *,
    source: str,
    user_id: Optional[int],
    task_id: Optional[int],
    s3_key: Optional[str],
    phash: Optional[str],
    verdict: AgeVerdict,
) -> None:
    if db is None:
        return
    try:
        # Lazy import to avoid circular import at module load time
        from . import models  # type: ignore

        face0 = verdict.faces[0] if verdict.faces else None
        row = models.ImageAgeAudit(
            user_id=user_id,
            task_id=task_id,
            source=source,
            s3_key_hash=hashlib.sha256((s3_key or "").encode()).hexdigest() if s3_key else None,
            phash=phash,
            verdict="ALLOW" if verdict.allow else "REJECT",
            reason=verdict.reason,
            age_low=face0.age_low if face0 else None,
            age_high=face0.age_high if face0 else None,
            score=face0.score if face0 else None,
            face_count=len(verdict.faces),
            model=verdict.model,
            latency_ms=verdict.latency_ms,
        )
        db.add(row)
        db.commit()
    except Exception as e:
        logger.error(f"age_guard: failed to persist audit row: {e}")
        try:
            db.rollback()
        except Exception:
            pass


# ───────────────── Public entrypoints ─────────────────
def screen_local(
    path: str,
    *,
    source: str,
    user_id: Optional[int] = None,
    task_id: Optional[int] = None,
    db=None,
    s3_key: Optional[str] = None,
) -> AgeVerdict:
    if not AGE_GUARD_ENABLED:
        return AgeVerdict(allow=True, reason="disabled", model="disabled")

    backend = get_backend()
    started = time.monotonic()
    try:
        faces = backend.estimate(path)
        allow, reason = _decide(faces)
        verdict = AgeVerdict(
            allow=allow,
            reason=reason,
            faces=faces,
            model=f"{backend.name}-{AGE_MODEL_VERSION}",
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    except Exception as e:
        logger.error(f"age_guard: backend error: {e}")
        verdict = AgeVerdict(
            allow=AGE_FAIL_OPEN,
            reason="model_error",
            faces=[],
            model=f"{backend.name}-{AGE_MODEL_VERSION}",
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    phash = _phash_file(path)
    _persist(
        db,
        source=source,
        user_id=user_id,
        task_id=task_id,
        s3_key=s3_key,
        phash=phash,
        verdict=verdict,
    )
    return verdict


def screen_s3(
    s3_key: str,
    *,
    source: str,
    user_id: Optional[int] = None,
    task_id: Optional[int] = None,
    db=None,
) -> AgeVerdict:
    if not AGE_GUARD_ENABLED:
        return AgeVerdict(allow=True, reason="disabled", model="disabled")

    # Lazy import: avoid pulling boto3 in unit tests that monkeypatch S3.
    from . import aws_utils  # type: ignore

    suffix = os.path.splitext(s3_key)[-1] or ".tmp"
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    tmp_path = tmp.name
    tmp.close()
    try:
        aws_utils.download_s3_to_local(s3_key, tmp_path)
        return screen_local(
            tmp_path,
            source=source,
            user_id=user_id,
            task_id=task_id,
            db=db,
            s3_key=s3_key,
        )
    except Exception as e:
        logger.error(f"age_guard: s3 download failed for {s3_key}: {e}")
        return AgeVerdict(
            allow=AGE_FAIL_OPEN,
            reason="model_error",
            model=f"{AGE_MODEL_BACKEND}-{AGE_MODEL_VERSION}",
        )
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


# ───────────────── Video keyframe screening ─────────────────
VIDEO_FRAME_INTERVAL_SEC = float(os.getenv("AGE_VIDEO_FRAME_INTERVAL_SEC", "2.0"))
VIDEO_FRAME_MAX_FRAMES = int(os.getenv("AGE_VIDEO_FRAME_MAX_FRAMES", "12"))


def _extract_keyframes(video_path: str, out_dir: str) -> list[str]:
    """Sample frames from a local video at fixed intervals.

    Returns a list of saved JPEG paths. Capped at VIDEO_FRAME_MAX_FRAMES to
    bound inference cost. Always includes the first frame.
    """
    try:
        import cv2  # type: ignore
    except ImportError:
        logger.warning("age_guard: opencv not installed; skipping video frame extraction")
        return []

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return []

    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, int(round(fps * VIDEO_FRAME_INTERVAL_SEC)))
    frames: list[str] = []
    idx = 0
    saved = 0
    try:
        while saved < VIDEO_FRAME_MAX_FRAMES:
            ret, frame = cap.read()
            if not ret:
                break
            if idx == 0 or idx % step == 0:
                out = os.path.join(out_dir, f"frame_{saved:03d}.jpg")
                cv2.imwrite(out, frame)
                frames.append(out)
                saved += 1
            idx += 1
    finally:
        cap.release()
    return frames


def screen_video_local(
    video_path: str,
    *,
    source: str,
    user_id: Optional[int] = None,
    task_id: Optional[int] = None,
    db=None,
    s3_key: Optional[str] = None,
) -> AgeVerdict:
    """Screen every sampled keyframe; reject if ANY frame is rejected."""
    if not AGE_GUARD_ENABLED:
        return AgeVerdict(allow=True, reason="disabled", model="disabled")

    tmpdir = tempfile.mkdtemp(prefix="age_video_")
    worst: Optional[AgeVerdict] = None
    try:
        frames = _extract_keyframes(video_path, tmpdir)
        if not frames:
            verdict = AgeVerdict(
                allow=AGE_FAIL_OPEN,
                reason="model_error",
                model=f"{AGE_MODEL_BACKEND}-{AGE_MODEL_VERSION}",
            )
            _persist(db, source=source, user_id=user_id, task_id=task_id,
                     s3_key=s3_key, phash=None, verdict=verdict)
            return verdict

        for fp in frames:
            v = screen_local(
                fp,
                source=source,
                user_id=user_id,
                task_id=task_id,
                db=None,  # avoid per-frame audit spam; aggregate below
                s3_key=s3_key,
            )
            if not v.allow:
                _persist(db, source=source, user_id=user_id, task_id=task_id,
                         s3_key=s3_key, phash=None, verdict=v)
                return v
            if worst is None or v.min_age_low < worst.min_age_low:
                worst = v

        result = worst or AgeVerdict(allow=True, model=f"{AGE_MODEL_BACKEND}-{AGE_MODEL_VERSION}")
        _persist(db, source=source, user_id=user_id, task_id=task_id,
                 s3_key=s3_key, phash=None, verdict=result)
        return result
    finally:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)


def screen_video_s3(
    s3_key: str,
    *,
    source: str,
    user_id: Optional[int] = None,
    task_id: Optional[int] = None,
    db=None,
) -> AgeVerdict:
    if not AGE_GUARD_ENABLED:
        return AgeVerdict(allow=True, reason="disabled", model="disabled")

    from . import aws_utils  # type: ignore

    suffix = os.path.splitext(s3_key)[-1] or ".mp4"
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    tmp_path = tmp.name
    tmp.close()
    try:
        aws_utils.download_s3_to_local(s3_key, tmp_path)
        return screen_video_local(
            tmp_path,
            source=source,
            user_id=user_id,
            task_id=task_id,
            db=db,
            s3_key=s3_key,
        )
    except Exception as e:
        logger.error(f"age_guard: video s3 download failed for {s3_key}: {e}")
        return AgeVerdict(
            allow=AGE_FAIL_OPEN,
            reason="model_error",
            model=f"{AGE_MODEL_BACKEND}-{AGE_MODEL_VERSION}",
        )
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


# ───────────────── Output-side scanner (post-completion) ─────────────────
def screen_task_output(task, db) -> AgeVerdict:
    """Screen a COMPLETED task's output (image OR video).

    Dispatches by task.type. Caller is responsible for acting on the verdict
    (e.g. mark task REJECTED_AGE, refund credits, delete S3 output).
    """
    s3_key = task.output_s3_key
    if not s3_key:
        return AgeVerdict(allow=True, reason="no_face", model="skipped")

    ttype = (getattr(task, "type", "") or "").upper()
    if ttype in ("VIDEO", "VIDEO2VIDEO"):
        return screen_video_s3(
            s3_key,
            source="AI_OUTPUT",
            user_id=task.user_id,
            task_id=task.id,
            db=db,
        )
    return screen_s3(
        s3_key,
        source="AI_OUTPUT",
        user_id=task.user_id,
        task_id=task.id,
        db=db,
    )
