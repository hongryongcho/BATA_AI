"""프리셋 → 파이프라인 오케스트레이션.

처리 순서:
  1. 이미지 로드(Pillow) → RGB numpy
  2. warp_strength > 0 이면: face.primary_face() → warp.exaggerate()
  3. styles.apply(img, preset.style)
  4. blend < 1.0 이면 Image.blend(원본리사이즈, 스타일결과, blend)
  5. PIL.Image 반환
"""
import io
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import face, styles, warp

MAX_SIDE = 1536

# 프리셋: {이름, style, warp_strength, blend, bg(배경 흰색화)}
# 이미지 필터 8종 — 전부 모델 없음, <1s, 얼굴 없어도 동작. warp/blend/bg 미사용.
PRESETS = {
    1: {"name": "연필 스케치", "style": "pencil_sketch", "warp": 0.0, "blend": 1.0, "bg": False},
    2: {"name": "수채화", "style": "watercolor", "warp": 0.0, "blend": 1.0, "bg": False},
    3: {"name": "유화", "style": "oil_paint", "warp": 0.0, "blend": 1.0, "bg": False},
    4: {"name": "세피아 빈티지", "style": "sepia", "warp": 0.0, "blend": 1.0, "bg": False},
    5: {"name": "듀오톤", "style": "duotone", "warp": 0.0, "blend": 1.0, "bg": False},
    6: {"name": "팝아트 포스터", "style": "pop_poster", "warp": 0.0, "blend": 1.0, "bg": False},
    7: {"name": "네온 글로우", "style": "neon_glow", "warp": 0.0, "blend": 1.0, "bg": False},
    8: {"name": "HDR 디테일", "style": "hdr_detail", "warp": 0.0, "blend": 1.0, "bg": False},
}

_STYLE_BY_INTENSITY = {}


def _load_rgb(source):
    """경로/바이트/PIL.Image → EXIF 보정된 RGB numpy(uint8), 최대변 MAX_SIDE."""
    if isinstance(source, Image.Image):
        img = source
    elif isinstance(source, (bytes, bytearray)):
        img = Image.open(io.BytesIO(source))
    else:
        img = Image.open(source)
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    scale = MAX_SIDE / max(w, h)
    if scale < 1.0:
        img = img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    return np.asarray(img, dtype=np.uint8)


def process(source, preset=None, style=None, intensity=None):
    """이미지 필터 처리. preset(1~8) 또는 (style + intensity) 지정.

    반환: PIL.Image (RGB)
    """
    if preset is not None:
        cfg = PRESETS[int(preset)]
        style = cfg["style"]
        warp_strength = cfg["warp"]
        blend = cfg["blend"]
        simplify_bg = cfg["bg"]
    else:
        if style is None:
            raise ValueError("preset 또는 style 중 하나는 필요")
        warp_strength = float(intensity) if intensity is not None \
            else _STYLE_BY_INTENSITY.get(style, 0.0)
        blend = 1.0
        simplify_bg = False

    rgb = _load_rgb(source)
    original = rgb.copy()

    # 2. 얼굴 검출(1회) — 과장 + 배경 단순화 시드에 공용
    f = face.primary_face(rgb)

    # 2b. 이목구비 과장
    if warp_strength > 0 and f is not None:
        rgb = warp.exaggerate(rgb, f["landmarks"], warp_strength)

    # 3. 화풍 변환
    styled = styles.apply(rgb, style, face=f, simplify_bg=simplify_bg)

    # 4. 원본 블렌드 (과장 전 원본 기준)
    styled_img = Image.fromarray(styled)
    if blend < 1.0:
        base = Image.fromarray(original).resize(styled_img.size, Image.LANCZOS)
        styled_img = Image.blend(base, styled_img, blend)

    return styled_img


# ---------------------------------------------------------------------------
# CLI: 로컬 샘플로 8개 프리셋 결과 PNG 생성 + 처리시간 측정
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("사용법: python -m pipeline.run <입력이미지> [출력디렉토리]")
        sys.exit(1)
    src = sys.argv[1]
    out_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("data/outputs")
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(src).stem

    for pid, cfg in PRESETS.items():
        t0 = time.time()
        result = process(src, preset=pid)
        dt = time.time() - t0
        dst = out_dir / f"{stem}_preset{pid}_{cfg['style']}.png"
        result.save(dst)
        print(f"[preset {pid}] {cfg['name']:20s} {dt:5.2f}s -> {dst}")
