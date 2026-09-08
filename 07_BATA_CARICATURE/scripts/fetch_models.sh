#!/bin/bash
# BATA Caricature - 모델 다운로드 (최초 1회). 이미 있으면 건너뜀.
# 모두 온디바이스 추론용 오픈소스 ONNX. 유료 API 미사용.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p models

# 1) YuNet 얼굴검출 (face_detection_yunet_2023mar) - License: MIT (opencv/opencv_zoo)
#    Git LFS 파일이므로 media.githubusercontent.com 엔드포인트 사용 (raw는 포인터 텍스트만 반환)
YUNET="models/yunet.onnx"
if [ ! -s "$YUNET" ]; then
  echo "[fetch] YuNet -> $YUNET"
  curl -fsSL -o "$YUNET" \
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
else
  echo "[skip] $YUNET"
fi

# 2) AnimeGANv2 face_paint_512_v2 - License: MIT
#    (upstream: bryandlee/animegan2-pytorch MIT / onnx export: Kazuhito00/AnimeGANv2-ONNX-Sample)
ANIME="models/animegan_face_paint_v2.onnx"
if [ ! -s "$ANIME" ]; then
  echo "[fetch] AnimeGANv2 -> $ANIME"
  curl -fsSL -o "$ANIME" \
    "https://raw.githubusercontent.com/Kazuhito00/AnimeGANv2-ONNX-Sample/main/model/face_paint_512_v2_0.onnx"
else
  echo "[skip] $ANIME"
fi

echo "[done] models:"
ls -la models/
