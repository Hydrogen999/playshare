from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy import LargeBinary, func
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.deps import get_current_user
from app.models.safety import MediaFile
from app.models.user import User
from app.services import cloud_media
from app.services.media import MAX_ANY, STREAM_CHUNK, BadMedia, parse_range, plan_media_response, save_media

router = APIRouter(tags=["media"])

_SAFE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "cross-origin",
    "Cache-Control": "public, max-age=86400",
    "Accept-Ranges": "bytes",
}


def _slice(db: Session, mid: str, start: int, length: int) -> bytes:
    """Read just `length` bytes of a stored file, starting at byte `start` (0-based)."""
    val = db.query(func.substr(MediaFile.data, start + 1, length, type_=LargeBinary)).filter(MediaFile.id == mid).scalar()
    return bytes(val or b"")


def _stream_pieces(mid: str, size: int):
    for start in range(0, size, STREAM_CHUNK):
        with SessionLocal() as s:
            yield _slice(s, mid, start, min(STREAM_CHUNK, size - start))


@router.get("/media/{name}")
def get_media(name: str, request: Request, db: Session = Depends(get_db)):
    mid = name.split(".")[0]
    if len(mid) != 32 or not all(c in "0123456789abcdef" for c in mid):
        raise HTTPException(404, "Not found")
    cloud_url = cloud_media.get_url(db, mid)
    if cloud_url:        # hosted on Cloudinary: a tiny redirect, Cloudinary sends the bytes
        return RedirectResponse(cloud_url, status_code=302, headers={"Cache-Control": "public, max-age=3600"})
    meta = db.query(MediaFile.mime, MediaFile.size).filter(MediaFile.id == mid).first()
    if not meta:
        raise HTTPException(404, "Not found")
    mime, size = meta
    try:
        plan = plan_media_response(size, request.headers.get("range"))
        if plan[0] == "partial":      # video/audio players ask for pieces (esp. on iPhone)
            _, a, b = plan
            return Response(content=_slice(db, mid, a, b - a + 1), status_code=206, media_type=mime,
                            headers={**_SAFE_HEADERS, "Content-Range": f"bytes {a}-{b}/{size}"})
        if plan[0] == "stream":
            return StreamingResponse(_stream_pieces(mid, size), media_type=mime,
                                     headers={**_SAFE_HEADERS, "Content-Length": str(size)})
        return Response(content=_slice(db, mid, 0, size), media_type=mime, headers=_SAFE_HEADERS)
    except Exception:
        # Safety net: if the piece-by-piece read ever fails, use the old whole-file way.
        row = db.get(MediaFile, mid)
        if not row:
            raise HTTPException(404, "Not found")
        data, size = row.data, row.size
        rng = parse_range(request.headers.get("range"), size)
        if rng:
            a, b = rng
            return Response(content=data[a:b + 1], status_code=206, media_type=row.mime,
                            headers={**_SAFE_HEADERS, "Content-Range": f"bytes {a}-{b}/{size}"})
        return Response(content=data, media_type=row.mime, headers=_SAFE_HEADERS)


def _drain_cloud_queue() -> None:
    with SessionLocal() as s:
        cloud_media.run_delete_queue(s)


@router.post("/api/v1/media")
async def upload_media(background: BackgroundTasks, file: UploadFile = File(...), me: User = Depends(get_current_user), db: Session = Depends(get_db)):
    data = await file.read(MAX_ANY + 1)
    try:
        url = save_media(db, me.id, data, file.filename or "")
    except BadMedia as e:
        raise HTTPException(400, str(e))
    db.commit()
    if cloud_media.enabled():
        background.add_task(_drain_cloud_queue)
    return {"url": url}
