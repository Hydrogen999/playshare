"""Look INSIDE an uploaded video before accepting it as a Reel.

`sniff_media` (services/media.py) only checks the first bytes. This module asks
ffprobe to actually parse the file, so a renamed or corrupted file, an
over-long clip, an absurd resolution or a file with no video track is
rejected on the server, whatever the app claimed.

ffprobe is optional: when it is not installed on the host (some PaaS images do
not ship it) the probe is skipped and only the byte-level checks apply.
`probe_available()` tells you which case you are in.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

log = logging.getLogger("reels.probe")

MAX_DURATION_S = 93.0           # app allows 90 s; a little slack for container rounding
MAX_SIDE = 4096
MAX_STREAMS = 6
ALLOWED_VIDEO_CODECS = {"h264", "hevc", "vp8", "vp9", "av1", "mpeg4"}
PROBE_TIMEOUT_S = 15


class BadVideo(Exception):
    pass


@dataclass
class VideoInfo:
    duration_s: float
    width: int
    height: int
    video_codec: str
    has_audio: bool


def probe_available() -> bool:
    return shutil.which("ffprobe") is not None


def parse_probe(raw: dict) -> VideoInfo:
    """Turn ffprobe's JSON into VideoInfo, raising BadVideo for unacceptable files.
    Pure function so it can be tested without ffprobe."""
    streams = raw.get("streams") or []
    if not streams or len(streams) > MAX_STREAMS:
        raise BadVideo("This video file is damaged or unsupported.")
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise BadVideo("This file has no video in it.")
    codec = str(video.get("codec_name", "")).lower()
    if codec not in ALLOWED_VIDEO_CODECS:
        raise BadVideo("This video format is not supported. Try recording it again.")
    try:
        w, h = int(video.get("width", 0)), int(video.get("height", 0))
    except (TypeError, ValueError):
        raise BadVideo("This video file is damaged or unsupported.") from None
    if w <= 0 or h <= 0 or w > MAX_SIDE or h > MAX_SIDE:
        raise BadVideo("This video's size is not supported.")
    dur = None
    for src in (raw.get("format") or {}, video):
        try:
            d = float(src.get("duration"))
            if d > 0:
                dur = d
                break
        except (TypeError, ValueError):
            continue
    if dur is None:
        raise BadVideo("Could not read how long this video is.")
    try:
        from app.services import ops as _ops
        cap = int(_ops.get("limits")["reel_max_seconds"])
    except Exception:
        cap = 90
    if dur > cap + (MAX_DURATION_S - 90):
        raise BadVideo(f"Reels can be up to {cap} seconds long.")
    return VideoInfo(dur, w, h, codec, any(s.get("codec_type") == "audio" for s in streams))


def probe_bytes(data: bytes) -> VideoInfo | None:
    """Validate video bytes. Returns None when ffprobe is not installed."""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    fd, path = tempfile.mkstemp(suffix=".bin")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            out = subprocess.run(
                [exe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
                capture_output=True, timeout=PROBE_TIMEOUT_S, check=False,
            )
        except subprocess.TimeoutExpired:
            raise BadVideo("This video took too long to check. Try a shorter clip.") from None
        if out.returncode != 0:
            raise BadVideo("This video file is damaged or unsupported.")
        try:
            raw = json.loads(out.stdout or b"{}")
        except ValueError:
            raise BadVideo("This video file is damaged or unsupported.") from None
        return parse_probe(raw)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# ------------------------------------------------------------------ audio files (Sounds)
MAX_AUDIO_SECONDS = 93.0


def parse_audio_probe(raw: dict) -> float:
    """Length in seconds of an audio file, or BadVideo if it is not usable audio."""
    streams = raw.get("streams") or []
    if not streams or len(streams) > MAX_STREAMS or not any(s.get("codec_type") == "audio" for s in streams):
        raise BadVideo("This file has no sound in it.")
    for src in (raw.get("format") or {}, next(s for s in streams if s.get("codec_type") == "audio")):
        try:
            d = float(src.get("duration"))
            if d > 0:
                if d > MAX_AUDIO_SECONDS:
                    raise BadVideo("A sound can be up to 90 seconds long.")
                return d
        except (TypeError, ValueError):
            continue
    raise BadVideo("Could not read how long this sound is.")


def probe_audio_bytes(data: bytes) -> float | None:
    """Validate audio bytes. Returns the length in seconds, or None when ffprobe is not installed."""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    fd, path = tempfile.mkstemp(suffix=".bin")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            out = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
                                 capture_output=True, timeout=PROBE_TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired:
            raise BadVideo("This file took too long to check.") from None
        if out.returncode != 0:
            raise BadVideo("This audio file is damaged or unsupported.")
        try:
            raw = json.loads(out.stdout or b"{}")
        except ValueError:
            raise BadVideo("This audio file is damaged or unsupported.") from None
        return parse_audio_probe(raw)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
