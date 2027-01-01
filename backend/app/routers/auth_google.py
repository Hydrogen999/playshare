"""Sign in with Google. An existing email account is linked only after its password is given."""
import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.google_link import GoogleLink
from app.models.user import Profile, User
from app.security import create_access_token, hash_password, verify_password
from app.services import ip_log
from app.services.ratelimit import guard, hit
from app.services.safety import get_safety
from app.services.safety_rules import parse_birthday

router = APIRouter(prefix="/api/v1/auth/google", tags=["auth"])


class GoogleIn(BaseModel):
    id_token: str = Field(max_length=4096)
    password: str = Field("", max_length=128)
    username: str = Field("", max_length=24)
    date_of_birth: str = Field("", max_length=10)


def _client_id() -> str:
    return os.environ.get("GOOGLE_CLIENT_ID", "").strip()


def verify(token: str) -> dict:
    return id_token.verify_oauth2_token(token, google_requests.Request(), _client_id())


@router.get("/config")
def config():
    return {"client_id": _client_id()}


@router.post("")
def google_sign_in(data: GoogleIn, request: Request, db: Session = Depends(get_db)):
    guard(request, "google", 30, 600)
    if not _client_id():
        raise HTTPException(503, "Google sign-in is not set up yet.")
    try:
        who = verify(data.id_token)
    except Exception:
        raise HTTPException(401, "Google sign-in failed. Try again.") from None
    email = str(who.get("email", "")).lower()
    if not who.get("sub") or not email or who.get("email_verified") is not True:
        raise HTTPException(401, "Your Google email is not verified.")

    link = db.get(GoogleLink, who["sub"])
    user = db.get(User, link.user_id) if link else None
    if not user:
        user = db.query(User).filter(User.email == email).first()
        if user:
            if user.role != "user":
                raise HTTPException(403, "Sign in with your password.")
            if not data.password:
                return {"need": "password"}
            if not hit(f"login-acct:{email}", 12, 600):
                raise HTTPException(429, "Too many attempts. Please wait a few minutes.")
            if not verify_password(data.password, user.password_hash):
                raise HTTPException(401, "Wrong password.")
        else:
            if not data.username or not data.date_of_birth:
                return {"need": "signup"}
            name = data.username.strip()
            if len(name) < 3 or not all(c.isascii() and (c.isalnum() or c == "_") for c in name):
                raise HTTPException(400, "Username: 3 to 24 letters, numbers or _.")
            if db.query(User).filter(func.lower(User.username) == name.lower()).first():
                raise HTTPException(400, "That username is taken.")
            try:
                y, m, d = (int(x) for x in data.date_of_birth.split("-"))
                born = parse_birthday(m, d, y)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            user = User(email=email, username=name, password_hash=hash_password(secrets.token_urlsafe(32)))
            user.profile = Profile()
            db.add(user)
            db.commit()
            row = get_safety(db, user.id)
            row.birth_month, row.birth_day, row.birth_year = born.month, born.day, born.year
        db.merge(GoogleLink(sub=who["sub"], user_id=user.id))
        db.commit()
    if user.is_banned:
        raise HTTPException(403, "Account banned")
    ip_log.record_request(user.id, request, "login")
    return {"access_token": create_access_token(sub=user.id)}
