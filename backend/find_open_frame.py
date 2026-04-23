"""
从舞蹈视频中自动选出最符合条件的一帧。

选帧条件：
  - 人物正面朝向镜头
  - 面部尽量展示正面
  - 手臂不遮挡胸部

依赖：
    pip install mediapipe opencv-python-headless pillow
"""

import cv2
import mediapipe as mp
from PIL import Image

# ── 固定参数 ──────────────────────────────────────────────────────────
_SAMPLE_RATE = 3          # 每隔多少帧采样一次（16fps 视频约 0.2s/帧）
_MODEL_COMPLEXITY = 2     # MediaPipe 模型精度（0/1/2，2 最准）
_MIN_DETECTION_CONF = 0.5
_MIN_TRACKING_CONF = 0.5

_LM = mp.solutions.pose.PoseLandmark


# ── 内部评分逻辑 ──────────────────────────────────────────────────────

def _vis_ok(lm, *indices, thr=0.5):
    return all(lm[i].visibility > thr for i in indices)


def _xy(lm, idx):
    return lm[idx].x, lm[idx].y


def _score(landmarks) -> float:
    """
    对一帧打分，返回综合得分（越高越好）。

    三个维度及权重：
      - 正面朝向（30%）：双肩可见 + 肩宽最大化
      - 面部朝向（45%）：鼻子偏离双肩中点越小越好
      - 胸部净空（25%）：肘/腕不落在肩-髋围成的胸部矩形内
    """
    lm = landmarks.landmark

    # ① 正面朝向
    front = 0.0
    if _vis_ok(lm, _LM.LEFT_SHOULDER, _LM.RIGHT_SHOULDER):
        ls_x, _ = _xy(lm, _LM.LEFT_SHOULDER)
        rs_x, _ = _xy(lm, _LM.RIGHT_SHOULDER)
        front += min(abs(ls_x - rs_x) * 3.0, 1.0)
        front += (lm[_LM.LEFT_SHOULDER].visibility + lm[_LM.RIGHT_SHOULDER].visibility) / 2 * 0.5

    # ② 面部朝向
    face = 0.0
    if _vis_ok(lm, _LM.NOSE, _LM.LEFT_SHOULDER, _LM.RIGHT_SHOULDER, thr=0.4):
        nose_x, _ = _xy(lm, _LM.NOSE)
        ls_x, _ = _xy(lm, _LM.LEFT_SHOULDER)
        rs_x, _ = _xy(lm, _LM.RIGHT_SHOULDER)
        face = max(0.0, 1.0 - abs(nose_x - (ls_x + rs_x) / 2) * 6.0)

    # ③ 胸部净空
    chest = 1.0
    sh = [(lm[i].x, lm[i].y) for i in [_LM.LEFT_SHOULDER, _LM.RIGHT_SHOULDER]
          if lm[i].visibility > 0.3]
    hip_ys = [lm[i].y for i in [_LM.LEFT_HIP, _LM.RIGHT_HIP] if lm[i].visibility > 0.3]

    if len(sh) == 2:
        cx1 = min(p[0] for p in sh)
        cx2 = max(p[0] for p in sh)
        cy1 = min(p[1] for p in sh)
        cy2 = sum(hip_ys) / len(hip_ys) if hip_ys else cy1 + 0.3
        margin = (cx2 - cx1) * 0.1
        cx1 += margin
        cx2 -= margin

        blocking = 0.0
        total = 0
        for idx in [_LM.LEFT_ELBOW, _LM.RIGHT_ELBOW, _LM.LEFT_WRIST, _LM.RIGHT_WRIST]:
            if lm[idx].visibility < 0.2:
                continue
            total += 1
            px, py = lm[idx].x, lm[idx].y
            if cx1 <= px <= cx2 and cy1 <= py <= cy2:
                half_w = (cx2 - cx1) / 2 + 1e-6
                overlap = 1.0 - min(abs(px - (cx1 + cx2) / 2) / half_w, 1.0)
                blocking += 0.5 + 0.5 * overlap

        if total > 0:
            chest = max(0.0, 1.0 - blocking / total)

    return front * 0.30 + face * 0.45 + chest * 0.25


# ── 公开接口 ──────────────────────────────────────────────────────────

def find_open_frame(video_path: str) -> Image.Image:
    """
    从视频中找出最符合条件的一帧并以 PIL.Image 返回。

    Args:
        video_path: 输入视频路径（支持 mp4/mov/avi 等 OpenCV 可读格式）

    Returns:
        PIL.Image.Image — RGB 模式的最优帧图像

    Raises:
        ValueError: 视频无法打开，或未检测到人物姿态
    """
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"无法打开视频：{video_path}")

    pose = mp.solutions.pose.Pose(
        static_image_mode=False,
        model_complexity=_MODEL_COMPLEXITY,
        min_detection_confidence=_MIN_DETECTION_CONF,
        min_tracking_confidence=_MIN_TRACKING_CONF,
    )

    best_score = -1.0
    best_bgr = None
    frame_no = 0

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            if frame_no % _SAMPLE_RATE == 0:
                result = pose.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                if result.pose_landmarks:
                    s = _score(result.pose_landmarks)
                    if s > best_score:
                        best_score = s
                        best_bgr = frame.copy()
            frame_no += 1
    finally:
        cap.release()
        pose.close()

    if best_bgr is None:
        raise ValueError("视频中未检测到人物姿态，请确认画面中有清晰的人物。")

    return Image.fromarray(cv2.cvtColor(best_bgr, cv2.COLOR_BGR2RGB))
