"""화풍 변환 - ONNX 스타일 전이(AnimeGANv2) + OpenCV 필터.

모든 함수: RGB numpy(uint8, HxWx3) 입력 → RGB numpy(uint8) 출력.
InferenceSession은 모듈 전역으로 1회만 생성해 캐시.

목표 화풍(레퍼런스: 유재석 캐리커쳐 = 깔끔한 플랫 벡터 카툰)
  - 균일하고 굵은 검은 윤곽선 (사진 텍스처·모공 잡티 없음) → adaptiveThreshold
  - 평면 색면(cel-shading) — 그림자 리프트 후 kmeans 색 양자화
  - 배경 제거(흰색) — u2netp 세일런시 마스크 (grabCut 대체)
  - 피부 그림자 뭉침 방지 — 피부색 마스크 안에서 '그림자만' 들어올리기(lift-only,
    절대 어둡게 하지 않음) → 이목구비는 라인아트로 살아남음
"""
from pathlib import Path

import cv2
import numpy as np

_MODELS = Path(__file__).resolve().parent.parent / "models"
_anime_sess = None
_u2net_sess = None


# ----------------------------------------------------------------------------
# 공통 헬퍼
# ----------------------------------------------------------------------------
def _resize_long(img, target):
    """긴 변을 target 으로 리사이즈한 사본 + 원본→작업 배율 반환."""
    h, w = img.shape[:2]
    m = max(h, w)
    if m <= target:
        return img, 1.0
    s = target / m
    return cv2.resize(img, (max(1, round(w * s)), max(1, round(h * s))),
                      interpolation=cv2.INTER_AREA), s


def _quad_pts(p0, p1, p2, n=28):
    """2차 베지어 곡선 폴리라인 점들(int32, N×2) — p1 이 제어점."""
    t = np.linspace(0.0, 1.0, n)[:, None]
    p0 = np.asarray(p0, np.float32)
    p1 = np.asarray(p1, np.float32)
    p2 = np.asarray(p2, np.float32)
    pts = (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2
    return np.round(pts).astype(np.int32)


def _face_ellipse_mask(shape, bbox, grow_w=1.5, grow_up=1.2, grow_down=2.0):
    """얼굴 bbox 를 감싸는 부드러운 타원 마스크(float 0..1). bbox 없으면 None."""
    if bbox is None:
        return None
    h, w = shape[:2]
    x, y, fw, fh = bbox
    cx = x + fw / 2.0
    cy = y + fh / 2.0
    ax = fw * grow_w / 2.0
    # 위쪽은 이마, 아래쪽은 턱/목까지 더 길게
    ay_up = fh * grow_up / 2.0
    ay_down = fh * grow_down / 2.0
    cy_e = cy + (ay_down - ay_up) / 2.0
    ay = (ay_up + ay_down) / 2.0
    m = np.zeros((h, w), np.float32)
    cv2.ellipse(m, (int(cx), int(cy_e)), (int(ax), int(ay)), 0, 0, 360, 1.0, -1)
    k = max(3, int(round(min(ax, ay) * 0.25)) | 1)
    m = cv2.GaussianBlur(m, (k, k), 0)
    return np.clip(m, 0.0, 1.0)


def _person_hull(alpha, erode_px=0):
    """인물 alpha → 채워진 하드 실루엣(uint8 0/1). 배경 구멍 메움, 최대 덩어리만."""
    if alpha is None:
        return None
    h, w = alpha.shape[:2]
    m = (alpha > 0.5).astype(np.uint8) * 255
    if int(m.sum()) == 0:
        return None
    n, lbl, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n > 1:
        big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        m = np.where(lbl == big, 255, 0).astype(np.uint8)
    ff = m.copy()
    cv2.floodFill(ff, np.zeros((h + 2, w + 2), np.uint8), (0, 0), 255)
    m = m | cv2.bitwise_not(ff)
    if erode_px > 0:
        m = cv2.erode(m, np.ones((erode_px * 2 + 1, erode_px * 2 + 1), np.uint8))
    return (m > 0).astype(np.uint8)


def _skin_mask(img_rgb, bbox, hull=None):
    """얼굴 중앙에서 피부색(YCrCb)을 샘플링해 만든 피부 마스크(float 0..1).

    타원 범위 ∩ 색상거리 판정 ∩ (있으면)인물 실루엣. bbox 없으면 None.
    """
    if bbox is None:
        return None
    h, w = img_rgb.shape[:2]
    x, y, fw, fh = (int(round(v)) for v in bbox)
    cx0, cx1 = max(0, x + int(fw * 0.30)), min(w, x + int(fw * 0.70))
    cy0, cy1 = max(0, y + int(fh * 0.35)), min(h, y + int(fh * 0.72))
    if cx1 <= cx0 or cy1 <= cy0:
        return None

    ycc = cv2.cvtColor(cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR),
                       cv2.COLOR_BGR2YCrCb)
    patch = ycc[cy0:cy1, cx0:cx1].reshape(-1, 3).astype(np.float32)
    med = np.median(patch, axis=0)
    std = np.std(patch, axis=0)

    cr = ycc[:, :, 1].astype(np.float32)
    cb = ycc[:, :, 2].astype(np.float32)
    dcr = np.abs(cr - med[1]) / max(7.0, std[1] * 2.4 + 7.0)
    dcb = np.abs(cb - med[2]) / max(7.0, std[2] * 2.4 + 7.0)
    skin = ((dcr < 1.0) & (dcb < 1.0)).astype(np.uint8)

    ell = _face_ellipse_mask(img_rgb.shape, bbox, grow_w=1.35,
                             grow_up=1.05, grow_down=1.7)
    skin[ell <= 0.15] = 0
    if hull is not None:
        skin[hull == 0] = 0

    skin = cv2.morphologyEx(skin, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    skin = cv2.morphologyEx(skin, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
    k = max(3, int(min(fw, fh) * 0.06) | 1)
    return np.clip(cv2.GaussianBlur(skin.astype(np.float32), (k, k), 0), 0.0, 1.0)


def _flatten_face(img_rgb, face, strength=0.85, lift=0.0, hull=None):
    """얼굴 '피부'만 조명 평탄화 — L 저주파 그림자 제거 + 채도(a,b) 중앙값 수렴.

    - 피부색 픽셀만 대상(눈썹·머리·입술·콧구멍 등 짙은 부위는 제외 → 라인아트로 살림).
    - L 채널: 대형 블러(Lb)로 저주파 조명 그라디언트를 제거, 고주파 디테일만 유지.
      눈·콧구멍·입술선 같은 작은 어두운 디테일은 남고, 넓은 볼/눈두덩 그림자는 사라짐.
    - a,b 채널: 그림자의 붉은/노란 끼를 대표 피부색 쪽으로 당겨 '탁한 갈색 뭉침' 제거.

    lift 인자는 하위호환용(무시). strength 는 최종 blend 세기.
    """
    bbox = face.get("bbox") if face else None
    if bbox is None:
        return img_rgb
    ih, iw = img_rgb.shape[:2]
    fw = float(bbox[2])

    region = _face_ellipse_mask(img_rgb.shape, bbox, grow_w=1.15,
                                grow_up=0.9, grow_down=1.35)
    if region is None:
        return img_rgb
    if hull is not None:
        region = region * hull.astype(np.float32)
    sel = region > 0.15
    if not sel.any():
        return img_rgb

    lab = cv2.cvtColor(cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR), cv2.COLOR_BGR2LAB)
    L = lab[:, :, 0].astype(np.float32)
    A = lab[:, :, 1].astype(np.float32)
    B = lab[:, :, 2].astype(np.float32)

    # 얼굴 중앙-하단 패치에서 대표 피부 Lab 샘플(눈보다 아래, 볼)
    x, y, bw, bh = (int(round(v)) for v in bbox)
    px0, px1 = max(0, x + int(bw * 0.28)), min(iw, x + int(bw * 0.72))
    py0, py1 = max(0, y + int(bh * 0.52)), min(ih, y + int(bh * 0.80))
    patch = lab[py0:py1, px0:px1].reshape(-1, 3).astype(np.float32)
    if len(patch) < 20:
        return img_rgb
    mL, mA, mB = (float(v) for v in np.median(patch, axis=0))

    # 피부: 색상(a,b) 근접 + sel 안. 밝기는 넉넉히 허용(그림자 진 피부 포함).
    skin = sel & (np.abs(A - mA) < 16) & (np.abs(B - mB) < 18) & (L > mL - 58)
    skin = cv2.morphologyEx(skin.astype(np.uint8), cv2.MORPH_OPEN,
                            np.ones((3, 3), np.uint8))
    skin = cv2.morphologyEx(skin, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)) > 0
    if not skin.any():
        skin = sel

    base = float(np.median(L[skin]))
    Lfill = np.where(skin, L, base).astype(np.float32)
    # 작은 블러 → hi 는 '날카로운' 전이(콧방울·미소주름·눈꺼풀선)만. 넓은/중간
    # 스케일 볼·턱·눈두덩 그림자는 전부 사라지고 hi 도 절반으로 눌러 거의 단색면.
    Lb = cv2.GaussianBlur(Lfill, (0, 0), 3.0)
    hi = L - Lb
    flatL = base + np.clip(hi, -32.0, 12.0) * 0.5

    flatA = mA + (A - mA) * 0.15
    flatB = mB + (B - mB) * 0.15

    w = np.clip(region, 0.0, 1.0) * cv2.GaussianBlur(
        skin.astype(np.float32), (0, 0), 3.0)
    w = np.clip(w * (0.55 + 0.45 * strength), 0.0, 1.0)
    lab[:, :, 0] = np.clip(L * (1.0 - w) + flatL * w, 0, 255).astype(np.uint8)
    lab[:, :, 1] = np.clip(A * (1.0 - w) + flatA * w, 0, 255).astype(np.uint8)
    lab[:, :, 2] = np.clip(B * (1.0 - w) + flatB * w, 0, 255).astype(np.uint8)
    bgr = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


def _smooth(img_rgb, work=900, mean_shift=False, sp=10, sr=18):
    """색면 평탄화 — 가벼운 양방향 필터 + edgePreservingFilter. 저해상도 처리 후 복원.

    이목구비가 뭉개지지 않도록 약하게: bilateral 1패스 + 엣지보존필터.
    mean_shift 는 기본 off (얼굴을 뭉개는 주범).
    """
    h, w = img_rgb.shape[:2]
    small, _ = _resize_long(img_rgb, work)
    bgr = cv2.cvtColor(small, cv2.COLOR_RGB2BGR)
    bgr = cv2.bilateralFilter(bgr, d=7, sigmaColor=35, sigmaSpace=35)
    bgr = cv2.edgePreservingFilter(bgr, flags=1,  # RECURS_FILTER
                                   sigma_s=40, sigma_r=0.5)
    if mean_shift:
        bgr = cv2.pyrMeanShiftFiltering(bgr, sp=sp, sr=sr)
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    if rgb.shape[:2] != (h, w):
        rgb = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_LINEAR)
    return rgb


def _quantize(img_rgb, k=12, sample=240):
    """kmeans 색 양자화 → 평면 색면. 저해상도에서 센터 학습, 전체 픽셀 최근접 할당."""
    h, w = img_rgb.shape[:2]
    small, _ = _resize_long(img_rgb, sample)
    z = small.reshape(-1, 3).astype(np.float32)
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
    _, _, centers = cv2.kmeans(z, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
    centers = np.clip(centers, 0, 255).astype(np.uint8)
    c32 = centers.astype(np.int32)[None, :, :]                 # (1,k,3)

    flat = img_rgb.reshape(-1, 3).astype(np.int32)             # int32: 제곱합 오버플로 방지
    idx = np.empty(flat.shape[0], np.uint8)
    step = 400_000
    for i in range(0, flat.shape[0], step):
        chunk = flat[i:i + step][:, None, :]                   # (n,1,3)
        d = np.sum((chunk - c32) ** 2, axis=2)                 # (n,k)
        idx[i:i + step] = np.argmin(d, axis=1)
    return centers[idx].reshape(h, w, 3)


def _clean_lines(img_rgb, flat_rgb=None, person_alpha=None, face_bbox=None,
                 landmarks=None, block_frac=0.028, c=7, thickness=3,
                 min_area=36, rb_thresh=26, work=1000):
    """윤곽선 마스크(uint8, 255=선) — 깔끔한 플랫 벡터 윤곽.

    - adaptiveThreshold: 국소 대비 경계 추출(모공/텍스처는 blockSize·bilateral 로 억제)
    - flat_rgb 주면: 양자화 색면의 '큰' 경계선만 합성(rb_thresh) → 구조적 윤곽
    - face_bbox: 얼굴 영역 라인은 무조건 보존(작은 조각 제거·어두운색면 억제에서 제외)
    - person_alpha 주면: 배경 잡선 제거 + 인물 실루엣 한 줄. 인물 밖의
      큰 균일 어두운 색면(머리/양복) 내부 텍스처 선만 억제(얼굴은 건드리지 않음).
    """
    small, _ = _resize_long(img_rgb, work)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    for _ in range(2):
        gray = cv2.bilateralFilter(gray, d=7, sigmaColor=55, sigmaSpace=55)
    hh, ww = gray.shape[:2]
    sx = ww / float(img_rgb.shape[1])

    block = int(max(hh, ww) * block_frac) | 1                  # 홀수, 크기 비례
    block = max(9, block)
    edges = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV,
        blockSize=block, C=c,
    )
    edges = cv2.medianBlur(edges, 3)                           # 점 잡티 제거

    face_prot = np.zeros((hh, ww), np.uint8)
    if face_bbox is not None:
        fx, fy, fw, fh = (v * sx for v in face_bbox)
        cv2.rectangle(face_prot,
                      (int(fx - fw * 0.15), int(fy - fh * 0.12)),
                      (int(fx + fw * 1.15), int(fy + fh * 1.28)), 255, -1)

    # 이목구비: 랜드마크로 깔끔한 벡터 스트로크 합성(눈·눈썹·코·입).
    # 사진에서 뽑은 눈 주변 큰 어두운 색면이 solid blob 으로 채워지는 문제를
    # 원천 차단 — 안쪽 타원 영역의 raw edge 를 지우고 합성 선으로 대체.
    feat = None
    feat_zone = None
    if landmarks is not None and len(landmarks) >= 5:
        lm = np.asarray(landmarks, np.float32) * sx
        re, le, nose, rm, lmc = lm[0], lm[1], lm[2], lm[3], lm[4]
        eye_sp = float(np.hypot(*(le - re)))
        if eye_sp > 4.0:
            feat = np.zeros((hh, ww), np.uint8)
            # 편안한 눈매: 아몬드 아웃라인(위 눈꺼풀 굵게·아래 얇게) + 작은 동공
            ew, eh = eye_sp * 0.26, eye_sp * 0.12
            lt = max(2, int(round(eye_sp * 0.038)))
            for ec in (re, le):
                cx_, cy_ = int(ec[0]), int(ec[1])
                cv2.ellipse(feat, (cx_, cy_), (int(ew), int(eh)),
                            0, 180, 360, 255, lt + 1)          # 위 눈꺼풀
                cv2.ellipse(feat, (cx_, cy_), (int(ew), int(eh)),
                            0, 0, 180, 255, max(1, lt - 1))    # 아래 눈꺼풀
                cv2.circle(feat, (cx_, cy_), max(2, int(eh * 0.5)), 255, -1)
            # 눈썹: 낮고 얇고 완만한 아치
            brow_dy = eye_sp * 0.34
            for ec in (re, le):
                bx, by = ec[0], ec[1] - brow_dy
                pts = _quad_pts((bx - ew * 1.1, by + eh * 0.35),
                                (bx, by - eh * 0.15),
                                (bx + ew * 1.1, by + eh * 0.15))
                cv2.polylines(feat, [pts], False, 255, lt)
            cv2.ellipse(feat, (int(nose[0]), int(nose[1])),
                        (int(eye_sp * 0.12), int(eye_sp * 0.09)),
                        0, 30, 150, 255, lt)
            # 입: 따뜻하게 살짝 올라간 한 줄 미소
            mc = (rm + lmc) / 2.0
            smile = _quad_pts((rm[0], rm[1]),
                              (mc[0], mc[1] + eye_sp * 0.12),
                              (lmc[0], lmc[1]))
            cv2.polylines(feat, [smile], False, 255, lt + 1)

            feat_zone = np.zeros((hh, ww), np.uint8)
            zx = int((re[0] + le[0]) / 2)
            ztop = min(re[1], le[1]) - eye_sp * 0.85
            zbot = max(rm[1], lmc[1]) + eye_sp * 0.4
            cv2.ellipse(feat_zone, (zx, int((ztop + zbot) / 2)),
                        (int(eye_sp * 1.2), int((zbot - ztop) / 2)),
                        0, 0, 360, 255, -1)

    if flat_rgb is not None:                                   # 색면 경계선 합성
        fs, _ = _resize_long(flat_rgb, work)
        if fs.shape[:2] != (hh, ww):
            fs = cv2.resize(fs, (ww, hh), interpolation=cv2.INTER_NEAREST)
        grad = cv2.morphologyEx(fs, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
        rb = (grad.max(axis=2) > rb_thresh).astype(np.uint8) * 255
        edges = cv2.bitwise_or(edges, rb)

        # 어두운 큰 색면(머리카락/양복) 내부 잡선 제거 — 얼굴 밖에서만
        fg = cv2.cvtColor(fs, cv2.COLOR_RGB2GRAY)
        dk = cv2.erode((fg < 55).astype(np.uint8), np.ones((7, 7), np.uint8))
        dk[face_prot > 0] = 0
        edges[dk > 0] = 0

    if person_alpha is not None:
        hull = _person_hull(person_alpha, erode_px=0)
        if hull is not None:
            hz = cv2.resize(hull, (ww, hh), interpolation=cv2.INTER_NEAREST)
            keep_zone = cv2.dilate(hz, np.ones((5, 5), np.uint8))
            edges = cv2.bitwise_and(edges, edges, mask=keep_zone)  # 배경 잡선 제거
            sil = cv2.morphologyEx(hz, cv2.MORPH_GRADIENT,
                                   np.ones((3, 3), np.uint8)) * 255
            edges = cv2.bitwise_or(edges, sil)                     # 실루엣 한 줄

    if feat_zone is not None:                                  # 합성 영역 raw edge 제거
        edges[feat_zone > 0] = 0

    n, lbl, stats, cent = cv2.connectedComponentsWithStats(edges, connectivity=8)
    keep = np.zeros_like(edges)
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        if area >= min_area:
            keep[lbl == i] = 255
        elif area >= 6:                                        # 얼굴 안 작은 디테일 보존
            cxp, cyp = int(cent[i][0]), int(cent[i][1])
            if 0 <= cyp < hh and 0 <= cxp < ww and face_prot[cyp, cxp] > 0:
                keep[lbl == i] = 255

    keep = cv2.morphologyEx(keep, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    if thickness > 1:
        ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (thickness, thickness))
        keep = cv2.dilate(keep, ker)

    if feat is not None:                                       # 합성 이목구비 스트로크
        keep = cv2.bitwise_or(keep, feat)

    h, w = img_rgb.shape[:2]
    if keep.shape[:2] != (h, w):
        keep = cv2.resize(keep, (w, h), interpolation=cv2.INTER_NEAREST)
    return keep


def _fix_face_blobs(flat_rgb, face, dark_ratio=0.72):
    """양자화 후 얼굴 타원 안에서 '그림자 뭉침'(피부보다 크게 어두운 색면 덩어리)을
    피부색으로 대체. 이목구비(눈·코·입) 랜드마크 주변은 보호해 절대 건드리지 않음."""
    bbox = face.get("bbox") if face else None
    if bbox is None:
        return flat_rgb
    m = _face_ellipse_mask(flat_rgb.shape, bbox, grow_w=1.05,
                           grow_up=0.8, grow_down=1.05)
    if m is None:
        return flat_rgb
    hard = m > 0.5
    if int(hard.sum()) < 200:
        return flat_rgb

    fw, fh = float(bbox[2]), float(bbox[3])
    prot = np.zeros(flat_rgb.shape[:2], np.uint8)
    lms = face.get("landmarks") if face else None
    if lms is not None and len(lms) >= 5:
        eye_d = float(np.hypot(*(lms[0] - lms[1]))) or fw * 0.35
        r_eye = int(max(6, eye_d * 0.55))
        for px, py in lms[:3]:                                 # 양 눈 + 코끝
            cv2.circle(prot, (int(px), int(py)), r_eye, 255, -1)
        (mx1, my1), (mx2, my2) = lms[3], lms[4]                # 입꼬리 두 점
        cv2.line(prot, (int(mx1), int(my1)), (int(mx2), int(my2)), 255,
                 int(max(8, eye_d * 0.5)))
        cv2.circle(prot, (int((mx1 + mx2) / 2), int((my1 + my2) / 2)),
                   int(eye_d * 0.6), 255, -1)
    else:                                                      # 랜드마크 없으면 중앙 T존
        x, y = bbox[0], bbox[1]
        cv2.rectangle(prot, (int(x + fw * 0.18), int(y + fh * 0.18)),
                      (int(x + fw * 0.82), int(y + fh * 0.88)), 255, -1)
    prot = cv2.dilate(prot, np.ones((5, 5), np.uint8))

    g = cv2.cvtColor(flat_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    skinL = float(np.median(g[hard]))
    bright = hard & (g >= skinL * 0.95)
    src = bright if bright.any() else hard
    skin_rgb = np.median(flat_rgb[src].reshape(-1, 3), axis=0).astype(np.uint8)

    dark = (hard & (g < skinL * dark_ratio)).astype(np.uint8)
    dark[prot > 0] = 0
    n, lbl, stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    fill = np.zeros_like(dark)
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        bw = stats[i, cv2.CC_STAT_WIDTH]
        bh = stats[i, cv2.CC_STAT_HEIGHT]
        thin = min(bw, bh) < fh * 0.05                         # 눈썹·주름 등 선형
        if area > (fh * 0.11) ** 2 and not thin:
            fill[lbl == i] = 1
    if not fill.any():
        return flat_rgb
    fill = cv2.dilate(fill, np.ones((3, 3), np.uint8))
    fill[prot > 0] = 0
    out = flat_rgb.copy()
    out[fill > 0] = skin_rgb
    return out


def _synth_face(flat_rgb, face):
    """색면 레이어에서 눈·입·턱·목 주변 사진 그림자 얼룩을 지우고 깔끔한 이목구비로
    대체. _fix_face_blobs 뒤 / _composite_on_bg 앞에서 호출.

    - 눈 존: 두 눈을 덮는 타원을 대표 피부색으로 덮고, 흰자 아몬드 + 작은 동공을 그림.
    - 입 존: 피부색으로 덮어(흰 이빨 얼룩 제거) + 살짝 붉은 입술 라인 한 줄.
    - 턱/인중/목 존: '따뜻한' 어두운 픽셀(피부 그림자)만 피부색으로 평탄화(양복은 제외).
    """
    bbox = face.get("bbox") if face else None
    lms = face.get("landmarks") if face else None
    if bbox is None or lms is None or len(lms) < 5:
        return flat_rgb
    lms = np.asarray(lms, np.float32)
    re, le, nose, rm, lmc = lms[0], lms[1], lms[2], lms[3], lms[4]
    eye_sp = float(np.hypot(*(le - re)))
    if eye_sp < 6.0:
        return flat_rgb
    h, w = flat_rgb.shape[:2]
    out = flat_rgb.copy()
    cxf = float((re[0] + le[0]) / 2.0)

    # 대표 피부색 — 볼(코끝 아래) 패치의 밝은 픽셀 중앙값
    cy0, cy1 = int(nose[1]), int(nose[1] + eye_sp * 0.7)
    cx0, cx1 = int(cxf - eye_sp * 0.95), int(cxf + eye_sp * 0.95)
    patch = out[max(0, cy0):min(h, cy1), max(0, cx0):min(w, cx1)]
    if patch.size < 60:
        return flat_rgb
    gp = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
    bright = patch.reshape(-1, 3)[gp.reshape(-1) >= np.percentile(gp, 55)]
    skin_rgb = np.median(bright, axis=0).astype(np.uint8)
    skinL = float(skin_rgb.mean())

    # 눈 존
    eye_zone = np.zeros((h, w), np.uint8)
    ezc = (int(cxf), int((re[1] + le[1]) / 2.0))
    cv2.ellipse(eye_zone, ezc, (int(eye_sp * 1.18), int(eye_sp * 0.52)),
                0, 0, 360, 255, -1)
    out[eye_zone > 0] = skin_rgb
    for ec in (re, le):
        cx_, cy_ = int(ec[0]), int(ec[1])
        cv2.ellipse(out, (cx_, cy_),
                    (int(eye_sp * 0.23), int(eye_sp * 0.12)),
                    0, 0, 360, (249, 248, 245), -1)
        cv2.circle(out, (cx_, cy_), max(2, int(eye_sp * 0.085)), (46, 39, 35), -1)

    # 입 존 — 피부로 덮고 붉은 입술 라인
    mcx, mcy = int((rm[0] + lmc[0]) / 2.0), int((rm[1] + lmc[1]) / 2.0)
    mouth_w = float(np.hypot(*(lmc - rm))) or eye_sp
    mzone = np.zeros((h, w), np.uint8)
    cv2.ellipse(mzone, (mcx, mcy),
                (int(mouth_w * 0.72), int(mouth_w * 0.44)), 0, 0, 360, 255, -1)
    out[mzone > 0] = skin_rgb
    lip = _quad_pts((rm[0], rm[1]), (mcx, mcy + eye_sp * 0.11), (lmc[0], lmc[1]))
    cv2.polylines(out, [lip], False, (150, 92, 90),
                  max(2, int(eye_sp * 0.085)))

    # 턱 / 인중 / 목 — 따뜻한 그림자 평탄화(양복 navy 는 R<B 라 제외)
    x, y, bw, bh = (float(v) for v in bbox)
    jaw_y = float(nose[1] + eye_sp * 0.15)
    chin_y = float(y + bh * 1.12)
    low_zone = np.zeros((h, w), np.uint8)
    cv2.ellipse(low_zone, (int(cxf), int((jaw_y + chin_y) / 2.0)),
                (int(eye_sp * 1.55), int((chin_y - jaw_y) / 2.0)),
                0, 0, 360, 255, -1)
    cv2.rectangle(low_zone,
                  (int(cxf - eye_sp * 0.85), int(chin_y - eye_sp * 0.2)),
                  (int(cxf + eye_sp * 0.85), int(chin_y + eye_sp * 0.9)),
                  255, -1)
    g_all = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)
    rr = out[:, :, 0].astype(np.int16)
    bb = out[:, :, 2].astype(np.int16)
    shade = (low_zone > 0) & ((rr - bb) > 4) & (g_all < skinL * 0.99)
    shade[mzone > 0] = False
    out[shade] = skin_rgb
    # 입술 라인은 그림자 평탄화 뒤에 다시 한 번(덮이지 않도록)
    cv2.polylines(out, [lip], False, (150, 92, 90),
                  max(2, int(eye_sp * 0.085)))
    return out


def _recolor_hair(flat_rgb, face, alpha):
    """머리카락 색면을 균일한 플랫 그레이로 — 양자화가 갈색 톤으로 튀고 정수리가
    얼룩덜룩해지는 문제 정리. 양복(아주 어두움)은 건드리지 않음."""
    bbox = face.get("bbox") if face else None
    if bbox is None or alpha is None:
        return flat_rgb
    hull = _person_hull(alpha)
    if hull is None:
        return flat_rgb
    h, w = flat_rgb.shape[:2]
    x, y, bw, bh = (float(v) for v in bbox)
    g = cv2.cvtColor(flat_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)

    zone = np.zeros((h, w), np.uint8)
    cv2.ellipse(zone, (int(x + bw / 2.0), int(y + bh * 0.12)),
                (int(bw * 1.0), int(bh * 0.8)), 0, 0, 360, 255, -1)
    zone[int(y + bh * 0.52):, :] = 0
    zone = cv2.bitwise_and(zone, zone, mask=hull)
    if int((zone > 0).sum()) < 100:
        return flat_rgb

    face_ell = _face_ellipse_mask(flat_rgb.shape, bbox, grow_w=0.8,
                                  grow_up=0.5, grow_down=0.6)
    sel = face_ell > 0.5
    skinL = float(np.median(g[sel])) if sel.any() else 150.0

    hair = (zone > 0) & (g < skinL * 0.82) & (g > 16)
    hair = cv2.morphologyEx(hair.astype(np.uint8), cv2.MORPH_OPEN,
                            np.ones((3, 3), np.uint8))
    hair = cv2.morphologyEx(hair, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8)) > 0
    if int(hair.sum()) < 100:
        return flat_rgb
    lum = float(np.clip(np.median(g[hair]), 60, 125))
    grey = np.array([lum * 0.99, lum, lum * 1.03], np.float32)
    grey = np.clip(grey, 0, 255).astype(np.uint8)
    out = flat_rgb.copy()
    out[hair] = grey
    return out


def _composite_on_bg(img_rgb, alpha, bg_val=246, feather=1.5):
    """인물 밖(배경)만 균일한 밝은색으로. 채워진 하드 실루엣을 쓰므로 인물 내부
    (어두운 양복 등)는 절대 밝게 변하지 않음 — 양자화 후 배경 번짐만 정리."""
    if alpha is None:
        return img_rgb
    hull = _person_hull(alpha, erode_px=0)
    if hull is None:
        return img_rgb
    a = cv2.GaussianBlur(hull.astype(np.float32) * 255.0, (0, 0), feather) / 255.0
    a = a[..., None]
    bg = np.full_like(img_rgb, bg_val)
    return (img_rgb * a + bg * (1.0 - a)).astype(np.uint8)


# ----------------------------------------------------------------------------
# u2netp 세일런시 → 배경 제거
# ----------------------------------------------------------------------------
def _get_u2net_session():
    global _u2net_sess
    if _u2net_sess is None:
        import onnxruntime as ort

        model = _MODELS / "u2netp.onnx"
        if not model.exists():
            raise FileNotFoundError(
                f"u2netp 모델 없음: {model} — scripts/fetch_models.sh 실행 필요"
            )
        _u2net_sess = ort.InferenceSession(
            str(model),
            providers=["CoreMLExecutionProvider", "CPUExecutionProvider"],
        )
    return _u2net_sess


def _salient_mask(img_rgb):
    """u2netp 세일런시 맵 → float alpha [0,1], 원본 해상도."""
    sess = _get_u2net_session()
    h, w = img_rgb.shape[:2]
    inp = cv2.resize(img_rgb, (320, 320), interpolation=cv2.INTER_AREA)
    x = inp.astype(np.float32) / 255.0
    x = (x - np.array([0.485, 0.456, 0.406], np.float32)) / \
        np.array([0.229, 0.224, 0.225], np.float32)
    x = np.transpose(x, (2, 0, 1))[None, ...].astype(np.float32)
    iname = sess.get_inputs()[0].name
    d0 = sess.run(None, {iname: x})[0][0, 0]                   # 320x320
    d0 = (d0 - float(d0.min())) / (float(d0.max()) - float(d0.min()) + 1e-8)
    m = cv2.resize(d0.astype(np.float32), (w, h), interpolation=cv2.INTER_LINEAR)
    return np.clip(m, 0.0, 1.0)


def _cutout_bg(img_rgb, face=None, bg_val=246):
    """u2netp 로 인물만 남기고 배경을 밝은 회백색으로.

    반환: (합성 RGB, 인물 alpha float[0,1] HxW). 실패 시 (원본, None).
    """
    try:
        alpha = _salient_mask(img_rgb)
    except Exception as exc:                                   # noqa: BLE001
        print(f"[styles] u2netp 배경분리 실패, 원본 유지: {exc!r}")
        return img_rgb, None

    h, w = img_rgb.shape[:2]
    m = (alpha > 0.5).astype(np.uint8) * 255

    # 세일런시가 거의 안 잡히면(모델 실패) 얼굴 박스로 폴백
    if face is not None and face.get("bbox") is not None and m.sum() < 0.02 * m.size:
        x, y, fw, fh = (int(v) for v in face["bbox"])
        cv2.rectangle(m, (max(0, x - int(fw * 0.4)), max(0, y - int(fh * 0.5))),
                      (min(w, x + int(fw * 1.4)), h), 255, -1)

    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))

    n, lbl, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n > 1:                                                  # 가장 큰 덩어리만
        big = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        m = np.where(lbl == big, 255, 0).astype(np.uint8)

    # 구멍 메우기
    ff = m.copy()
    cv2.floodFill(ff, np.zeros((h + 2, w + 2), np.uint8), (0, 0), 255)
    m = m | cv2.bitwise_not(ff)

    a2 = cv2.GaussianBlur(m, (0, 0), 2.0).astype(np.float32) / 255.0
    a = a2[..., None]
    bg = np.full_like(img_rgb, bg_val)
    comp = (img_rgb * a + bg * (1.0 - a)).astype(np.uint8)
    return comp, a2


# ----------------------------------------------------------------------------
# AnimeGANv2 (face_paint_512_v2) — ONNX, CoreML EP
# ----------------------------------------------------------------------------
def _get_anime_session():
    global _anime_sess
    if _anime_sess is None:
        import onnxruntime as ort

        model = _MODELS / "animegan_face_paint_v2.onnx"
        if not model.exists():
            raise FileNotFoundError(
                f"AnimeGANv2 모델 없음: {model} — scripts/fetch_models.sh 실행 필요"
            )
        _anime_sess = ort.InferenceSession(
            str(model),
            providers=["CoreMLExecutionProvider", "CPUExecutionProvider"],
        )
    return _anime_sess


def anime(img_rgb, face=None, simplify_bg=False):
    """AnimeGANv2 face_paint_512_v2. 입출력 512x512 고정, 다시 원본 크기로 복원.

    모델 출력이 거의 상수(세션 실패)면 soft_cartoon 으로 폴백.
    """
    base = _cutout_bg(img_rgb, face)[0] if simplify_bg else img_rgb
    sess = _get_anime_session()
    h, w = base.shape[:2]
    inp = cv2.resize(base, (512, 512), interpolation=cv2.INTER_AREA)
    x = inp.astype(np.float32) / 127.5 - 1.0          # [-1, 1]
    x = np.transpose(x, (2, 0, 1))[None, ...]          # 1,3,512,512
    iname = sess.get_inputs()[0].name
    oname = sess.get_outputs()[0].name
    out = sess.run([oname], {iname: x})[0][0]          # 3,512,512
    out = np.transpose(out, (1, 2, 0))
    out = (out + 1.0) * 127.5                          # 0..255
    out = np.clip(out, 0, 255).astype(np.uint8)
    if float(out.std()) < 8.0:                         # 세션 실패 → 폴백
        return soft_cartoon(img_rgb, face=face, simplify_bg=simplify_bg)
    return cv2.resize(out, (w, h), interpolation=cv2.INTER_CUBIC)


# ----------------------------------------------------------------------------
# 필터 계열 (모델 없음)
# ----------------------------------------------------------------------------
def soft_cartoon(img_rgb, face=None, simplify_bg=False):
    """부드러운 만화 — 그림자 리프트 + 색 양자화(k16) + 얇은 회색 윤곽선."""
    alpha = None
    base = img_rgb
    if simplify_bg:
        base, alpha = _cutout_bg(img_rgb, face)
    hull = _person_hull(alpha) if alpha is not None else None
    lit = _flatten_face(base, face, strength=0.7, lift=0.55, hull=hull)
    sm = _smooth(lit)
    flat = _quantize(sm, k=16)
    flat = cv2.medianBlur(flat, 5)
    flat = _fix_face_blobs(flat, face)
    if face is not None:
        flat = _recolor_hair(flat, face, alpha)
        flat = _synth_face(flat, face)
    if alpha is not None:
        flat = _composite_on_bg(flat, alpha)
    lines = _clean_lines(sm, flat_rgb=flat, person_alpha=alpha,
                         face_bbox=face["bbox"] if face else None,
                         landmarks=face.get("landmarks") if face else None,
                         block_frac=0.022, c=6, thickness=2, min_area=26)
    out = flat.copy()
    out[lines > 0] = (70, 70, 70)
    return out


def bold_cartoon(img_rgb, face=None, simplify_bg=False):
    """플랫 벡터 캐리커쳐 — 배경 제거 + 그림자 리프트 + 색 양자화(k12) + 굵은 검은 윤곽선.

    레퍼런스(유재석 캐리커쳐) 화풍. simplify_bg=True 이면 u2netp 로 배경 흰색 처리.
    """
    alpha = None
    base = img_rgb
    if simplify_bg:
        base, alpha = _cutout_bg(img_rgb, face)
    hull = _person_hull(alpha) if alpha is not None else None
    lit = _flatten_face(base, face, strength=0.82, lift=0.68, hull=hull)
    sm = _smooth(lit)
    flat = _quantize(sm, k=12)
    flat = cv2.medianBlur(flat, 5)
    flat = _fix_face_blobs(flat, face)
    if face is not None:
        flat = _recolor_hair(flat, face, alpha)
        flat = _synth_face(flat, face)
    if alpha is not None:
        flat = _composite_on_bg(flat, alpha)
    lines = _clean_lines(sm, flat_rgb=flat, person_alpha=alpha,
                         face_bbox=face["bbox"] if face else None,
                         landmarks=face.get("landmarks") if face else None,
                         block_frac=0.028, c=7, thickness=3, min_area=36)
    out = flat.copy()
    out[lines > 0] = (20, 20, 20)
    return out


def pencil_sketch(img_rgb, face=None, simplify_bg=False):
    """연필 스케치 — dodge blend + 대비 스트레치. 그림자 리프트로 뭉침 억제."""
    lit = _flatten_face(img_rgb, face, strength=0.6, lift=0.5)
    gray = cv2.cvtColor(lit, cv2.COLOR_RGB2GRAY)
    gray = cv2.bilateralFilter(gray, d=9, sigmaColor=60, sigmaSpace=60)
    inv = 255 - gray
    blur = cv2.GaussianBlur(inv, (0, 0), sigmaX=18)
    inv_blur = 255 - blur
    sketch = cv2.divide(gray, inv_blur, scale=256.0)
    sketch = cv2.normalize(sketch, None, 15, 255, cv2.NORM_MINMAX)
    sketch = np.clip(((sketch / 255.0) ** 1.2) * 255.0, 0, 255).astype(np.uint8)
    return cv2.cvtColor(sketch, cv2.COLOR_GRAY2RGB)


# ----------------------------------------------------------------------------
# 이미지 필터 8종 (모델 없음, <1s) — 얼굴 없어도 동작. face 인자는 무시.
# 색상 상수는 전부 RGB 순서(styles 모듈 규약: RGB in/out).
# ----------------------------------------------------------------------------
def watercolor(img_rgb, face=None, simplify_bg=False):
    """수채화 — edge-aware 평탄화로 번지는 색면 + 부드러운 경계."""
    return cv2.stylization(img_rgb, sigma_s=60, sigma_r=0.45)


def oil_paint(img_rgb, face=None, simplify_bg=False):
    """유화 — 붓터치 느낌의 두꺼운 색면. (cv2.xphoto 미탑재 → 폴백 경로)"""
    try:
        return cv2.xphoto.oilPainting(img_rgb, 7, 1)
    except Exception:                                          # noqa: BLE001
        t = cv2.medianBlur(cv2.bilateralFilter(img_rgb, 15, 80, 80), 7)
        return cv2.stylization(t, sigma_s=40, sigma_r=0.6)


def sepia(img_rgb, face=None, simplify_bg=False):
    """세피아 빈티지 — 갈색 톤 매핑 + 비네팅."""
    k = np.array([[0.393, 0.769, 0.189],
                  [0.349, 0.686, 0.168],
                  [0.272, 0.534, 0.131]], np.float32)
    sep = np.clip(cv2.transform(img_rgb, k), 0, 255).astype(np.uint8)
    h, w = sep.shape[:2]
    Y, X = np.ogrid[:h, :w]
    d = np.sqrt((X - w / 2.0) ** 2 + (Y - h / 2.0) ** 2)
    vig = np.clip(1.15 - (d / d.max()) * 0.95, 0.22, 1.0)
    return (sep * vig[..., None]).astype(np.uint8)


def duotone(img_rgb, face=None, simplify_bg=False):
    """듀오톤 — 밝기에 따라 어두운 남색 ↔ 밝은 크림색 2색 그라디언트 매핑."""
    g = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    lo = np.array([25, 35, 90], np.float32)          # 그림자
    hi = np.array([255, 240, 170], np.float32)       # 하이라이트
    g = g[..., None]
    return (lo * (1.0 - g) + hi * g).astype(np.uint8)


def pop_poster(img_rgb, face=None, simplify_bg=False):
    """팝아트 포스터 — HOPE 포스터풍 4색 포스터라이즈."""
    gg = cv2.equalizeHist(cv2.cvtColor(img_rgb, cv2.COLOR_RGB2GRAY))
    pal = np.array([[30, 45, 80],       # 어두운 블루
                    [190, 45, 60],      # 레드
                    [105, 175, 200],    # 라이트 블루
                    [230, 225, 205]], np.uint8)  # 크림
    return pal[np.digitize(gg, [64, 128, 192])]


def neon_glow(img_rgb, face=None, simplify_bg=False):
    """네온 글로우 — Orton 효과. 원본 + 블러를 더해 빛이 번지는 몽환적 톤."""
    bl = cv2.GaussianBlur(img_rgb, (0, 0), 9)
    return cv2.addWeighted(img_rgb, 0.5, bl, 0.6, 0)


def hdr_detail(img_rgb, face=None, simplify_bg=False):
    """HDR 디테일 — 국소 대비를 끌어올려 질감·디테일 강조."""
    return cv2.detailEnhance(img_rgb, sigma_s=12, sigma_r=0.15)


# anime / soft_cartoon / bold_cartoon 함수는 보존하되 서비스에서는 미사용(dormant).
_STYLES = {
    "pencil_sketch": pencil_sketch,
    "watercolor": watercolor,
    "oil_paint": oil_paint,
    "sepia": sepia,
    "duotone": duotone,
    "pop_poster": pop_poster,
    "neon_glow": neon_glow,
    "hdr_detail": hdr_detail,
}


def apply(img_rgb, style, face=None, simplify_bg=False):
    fn = _STYLES.get(style)
    if fn is None:
        raise ValueError(f"알 수 없는 style: {style}")
    return fn(img_rgb, face=face, simplify_bg=simplify_bg)
