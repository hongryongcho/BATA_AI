"""YuNet(OpenCV FaceDetectorYN) 얼굴 검출 + 5점 랜드마크.

랜드마크 순서(YuNet): [오른눈, 왼눈, 코끝, 오른입꼬리, 왼입꼬리]
(이미지 기준 좌우 — 피사체 기준 아님)
"""
from pathlib import Path

import cv2
import numpy as np

_MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "yunet.onnx"
_detector = None


def _get_detector():
    global _detector
    if _detector is None:
        if not _MODEL_PATH.exists():
            raise FileNotFoundError(
                f"YuNet 모델 없음: {_MODEL_PATH} — scripts/fetch_models.sh 실행 필요"
            )
        _detector = cv2.FaceDetectorYN_create(
            str(_MODEL_PATH), "", (320, 320),
            score_threshold=0.6, nms_threshold=0.3, top_k=5000,
        )
    return _detector


def detect_faces(img_rgb):
    """RGB numpy 이미지 → 얼굴 리스트.

    각 항목: {"bbox": (x, y, w, h), "landmarks": np.ndarray shape (5, 2), "score": float}
    큰 얼굴 순으로 정렬.
    """
    det = _get_detector()
    h, w = img_rgb.shape[:2]
    det.setInputSize((w, h))
    img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
    _, faces = det.detect(img_bgr)
    out = []
    if faces is None:
        return out
    for f in faces:
        x, y, fw, fh = f[0:4]
        lms = f[4:14].reshape(5, 2).astype(np.float32)
        out.append({
            "bbox": (float(x), float(y), float(fw), float(fh)),
            "landmarks": lms,
            "score": float(f[14]),
        })
    out.sort(key=lambda d: d["bbox"][2] * d["bbox"][3], reverse=True)
    return out


def primary_face(img_rgb):
    """가장 큰 얼굴 1개 또는 None."""
    faces = detect_faces(img_rgb)
    return faces[0] if faces else None
