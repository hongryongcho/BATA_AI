"""cv2.remap 기반 이목구비 국소 과장(캐리커쳐 워프).

5점 랜드마크(양눈/코/입꼬리)만으로 다음을 수행:
  - 양쪽 눈 확대 (bloat)
  - 코 약간 확대
  - 입 가로 확대
  - 두상(이마 위쪽) 확대
  - 턱 아래로 늘이기
strength: 0.0(변화 없음) ~ 1.0(강한 과장). 1.0 초과도 허용.
"""
import cv2
import numpy as np


def _bloat(map_x, map_y, cx, cy, radius, amount):
    """(cx,cy) 중심 반경 radius 영역을 amount(>0 확대) 만큼 부풀림.

    remap 맵은 '출력 픽셀 → 원본 좌표'이므로, 중심부에서 원본을
    더 좁게 샘플링하면(scale<1) 출력에서 확대되어 보인다.
    """
    if amount == 0 or radius <= 1:
        return map_x, map_y
    dx = map_x - cx
    dy = map_y - cy
    r = np.sqrt(dx * dx + dy * dy)
    t = np.clip(r / radius, 0.0, 1.0)
    falloff = (1.0 - t) ** 2          # 중심 1 → 가장자리 0, 부드럽게
    scale = 1.0 / (1.0 + amount * falloff)
    mask = r < radius
    map_x = np.where(mask, cx + dx * scale, map_x)
    map_y = np.where(mask, cy + dy * scale, map_y)
    return map_x, map_y


def _stretch_y(map_x, map_y, cx, cy, radius, amount, direction=1):
    """(cx,cy) 기준 세로로 늘임. direction=1 이면 아래쪽만, -1 이면 위쪽만."""
    if amount == 0 or radius <= 1:
        return map_x, map_y
    dx = map_x - cx
    dy = map_y - cy
    r = np.sqrt(dx * dx + dy * dy)
    t = np.clip(r / radius, 0.0, 1.0)
    falloff = (1.0 - t) ** 2
    scale = 1.0 / (1.0 + amount * falloff)
    side = (dy > 0) if direction == 1 else (dy < 0)
    mask = (r < radius) & side
    map_y = np.where(mask, cy + dy * scale, map_y)
    return map_x, map_y


def exaggerate(img_rgb, landmarks, strength=1.0):
    """RGB numpy 이미지 + 5점 랜드마크 → 과장된 RGB numpy 이미지."""
    if strength <= 0 or landmarks is None:
        return img_rgb

    h, w = img_rgb.shape[:2]
    r_eye, l_eye, nose, r_mouth, l_mouth = [landmarks[i] for i in range(5)]
    eye_mid = (r_eye + l_eye) / 2.0
    mouth_mid = (r_mouth + l_mouth) / 2.0
    eye_dist = float(np.linalg.norm(l_eye - r_eye))
    if eye_dist < 5:
        return img_rgb
    # 얼굴 세로 축(눈중심 → 입중심) 방향
    axis = mouth_mid - eye_mid
    axis_len = float(np.linalg.norm(axis)) or 1.0
    axis_u = axis / axis_len

    grid_x, grid_y = np.meshgrid(
        np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32)
    )

    s = float(strength)
    # 눈 확대
    for eye in (r_eye, l_eye):
        grid_x, grid_y = _bloat(grid_x, grid_y, eye[0], eye[1],
                                eye_dist * 0.60, 0.70 * s)
    # 코 확대
    grid_x, grid_y = _bloat(grid_x, grid_y, nose[0], nose[1],
                            eye_dist * 0.55, 0.30 * s)
    # 입 확대
    grid_x, grid_y = _bloat(grid_x, grid_y, mouth_mid[0], mouth_mid[1],
                            eye_dist * 0.65, 0.34 * s)
    # 두상 확대 (눈중심에서 위로 eye_dist 만큼)
    crown = eye_mid - axis_u * (axis_len * 1.4)
    grid_x, grid_y = _bloat(grid_x, grid_y, crown[0], crown[1],
                            eye_dist * 2.0, 0.24 * s)
    # 턱 아래로 늘이기 (입중심에서 아래로)
    chin = mouth_mid + axis_u * (axis_len * 0.9)
    grid_x, grid_y = _stretch_y(grid_x, grid_y, chin[0], chin[1],
                                eye_dist * 1.4, 0.50 * s, direction=1)

    np.clip(grid_x, 0, w - 1, out=grid_x)
    np.clip(grid_y, 0, h - 1, out=grid_y)
    out = cv2.remap(img_rgb, grid_x, grid_y, interpolation=cv2.INTER_LINEAR,
                    borderMode=cv2.BORDER_REFLECT)
    return out
