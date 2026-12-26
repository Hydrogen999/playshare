import os

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.deps import get_current_user
from app.models.user import User
from app.services.ratelimit import hit

router = APIRouter(prefix="/api/v1/maps", tags=["maps"])
ORS = "https://api.openrouteservice.org"


def _get(url, params):
    try:
        r = httpx.get(url, params=params, headers={"User-Agent": "zuno-app"}, timeout=12.0)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "The map service is not available right now.")


@router.get("/search")
def search(q: str, me: User = Depends(get_current_user)):
    q = q.strip()[:120]
    if len(q) < 2 or not hit(f"mapsearch:{me.id}", 30, 300):
        raise HTTPException(429, "Please wait a moment before searching again.")
    key = os.getenv("ORS_API_KEY", "")
    if key:
        data = _get(f"{ORS}/geocode/search", {"api_key": key, "text": q, "size": 5})
        return [{"display_name": f["properties"].get("label", q), "lat": f["geometry"]["coordinates"][1],
                 "lon": f["geometry"]["coordinates"][0]} for f in data.get("features", [])]
    # Testing fallback without a key. This free service allows about one search a second.
    if not hit("nominatim", 1, 1):
        raise HTTPException(429, "Search is busy. Try again.")
    data = _get("https://nominatim.openstreetmap.org/search", {"q": q, "format": "jsonv2", "limit": 5})
    return [{"display_name": x["display_name"], "lat": float(x["lat"]), "lon": float(x["lon"])} for x in data]


@router.get("/route")
def route(from_lat: float, from_lng: float, to_lat: float, to_lng: float, me: User = Depends(get_current_user)):
    """Road route as [[lat, lng], ...]. Empty without a key, and the app draws a straight line."""
    key = os.getenv("ORS_API_KEY", "")
    if not key or not hit(f"route:{me.id}", 30, 300):
        return {"points": []}
    data = _get(f"{ORS}/v2/directions/driving-car",
                {"api_key": key, "start": f"{from_lng},{from_lat}", "end": f"{to_lng},{to_lat}"})
    try:
        line = data["features"][0]["geometry"]["coordinates"]
    except (KeyError, IndexError):
        return {"points": []}
    return {"points": [[lat, lng] for lng, lat, *_ in line]}
