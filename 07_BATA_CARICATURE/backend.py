"""BATA 포토 필터 - FastAPI 백엔드.

- GET  /api/health       → {"status": "ok"}
- GET  /api/presets      → 프리셋 8종 메타
- POST /api/caricature   → multipart(image + preset|style+intensity) → {"url": "/outputs/<uuid>.png"}
- /outputs/<file>        → 결과 PNG 정적 서빙
- /                      → 바닐라 프론트 (파일 맨 끝 마운트)

결과·업로드 파일은 APScheduler로 24h 경과 시 삭제.
"""
import io
import time
import uuid
from pathlib import Path
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError

from pipeline import run

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "data" / "outputs"
UP_DIR = ROOT / "data" / "uploads"
OUT_DIR.mkdir(parents=True, exist_ok=True)
UP_DIR.mkdir(parents=True, exist_ok=True)

MAX_BYTES = 10 * 1024 * 1024          # 10 MB
TTL_SECONDS = 24 * 60 * 60            # 24 h

app = FastAPI(title="BATA 포토 필터")
_scheduler = None


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/presets")
def presets():
    return {
        "presets": [
            {"id": pid, "name": cfg["name"], "style": cfg["style"]}
            for pid, cfg in run.PRESETS.items()
        ]
    }


@app.post("/api/caricature")
async def caricature(
    image: UploadFile = File(...),
    preset: Optional[int] = Form(None),
    style: Optional[str] = Form(None),
    intensity: Optional[float] = Form(None),
):
    if preset is None and style is None:
        raise HTTPException(400, "preset(1~8) 또는 style 중 하나가 필요합니다.")
    if preset is not None and int(preset) not in run.PRESETS:
        raise HTTPException(400, "preset 은 1~8 이어야 합니다.")

    ctype = (image.content_type or "").lower()
    if not ctype.startswith("image/"):
        raise HTTPException(415, "이미지 파일만 업로드할 수 있습니다.")

    raw = await image.read()
    if not raw:
        raise HTTPException(400, "빈 파일입니다.")
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, "이미지는 최대 10MB 까지 허용됩니다.")

    try:
        Image.open(io.BytesIO(raw)).verify()
    except (UnidentifiedImageError, OSError):
        raise HTTPException(400, "이미지를 읽을 수 없습니다.")

    try:
        t0 = time.time()
        result = run.process(
            raw,
            preset=int(preset) if preset is not None else None,
            style=style,
            intensity=intensity,
        )
        dt = time.time() - t0
    except Exception as exc:                       # noqa: BLE001
        print(f"[caricature] 처리 실패: {exc!r}")
        raise HTTPException(500, "이미지 처리에 실패했습니다.")

    name = f"{uuid.uuid4().hex}.png"
    result.save(OUT_DIR / name)
    print(f"[caricature] preset={preset} style={style} {dt:.2f}s -> {name}")
    return {"url": f"/outputs/{name}", "elapsed": round(dt, 2)}


def _cleanup_old_files():
    cutoff = time.time() - TTL_SECONDS
    removed = 0
    for d in (OUT_DIR, UP_DIR):
        for p in d.glob("*"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                pass
    if removed:
        print(f"[caricature] 오래된 파일 {removed}개 삭제")


@app.on_event("startup")
def _start_scheduler():
    global _scheduler
    print("[caricature] startup")
    _scheduler = BackgroundScheduler()
    _scheduler.add_job(
        _cleanup_old_files, "interval", hours=1,
        id="cleanup", replace_existing=True, max_instances=1,
    )
    _scheduler.start()
    _cleanup_old_files()


@app.on_event("shutdown")
def _stop_scheduler():
    if _scheduler:
        _scheduler.shutdown(wait=False)


app.mount("/outputs", StaticFiles(directory=OUT_DIR), name="outputs")
app.mount("/", StaticFiles(directory=ROOT, html=True), name="static")
