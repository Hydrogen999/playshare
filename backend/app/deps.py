import jwt
from fastapi import Request
from app.models import access_event  # noqa: F401  (registers the table before create_all)
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.security import decode_token
from app.services.token_guard import token_ok

bearer = HTTPBearer(auto_error=False)


def get_current_user(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if not creds or not creds.credentials:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = decode_token(creds.credentials)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token payload")

    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    if user.is_banned:
        raise HTTPException(status_code=403, detail="Account banned")
    from app.services.ops import active_suspension
    susp = active_suspension(db, user.id)
    if susp:
        until = susp.expires_at.strftime("%d %b %Y") if susp.expires_at else "further notice"
        raise HTTPException(status_code=403, detail=f"Your account is suspended until {until}. Reason: {susp.reason}")
    if not token_ok(db, user.id, payload.get("iat")):
        raise HTTPException(status_code=401, detail="Session ended. Please sign in again.")
    from app.services.access import record
    record(db, user.id, request)
    from app.services.activity import mark
    mark(user.id)
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    return user
from app.models import identity as _identity  # noqa: E402,F401  (table must exist at startup)
from app.models import relay as _relay  # noqa: E402,F401  (table must exist at startup)
from app.models import payout_transfer as _pt  # noqa: E402,F401  (table must exist at startup)
from app.models import battle as _battle  # noqa: E402,F401  (table must exist at startup)
from app.models import support as _support_model  # noqa: E402,F401  (table must exist at startup)
from app.models import payout_route as _pr  # noqa: E402,F401  (table must exist at startup)
from app.models import reel_social as _reel_social  # noqa: E402,F401  (table must exist at startup)
from app.models import engagement as _engagement  # noqa: E402,F401  (table must exist at startup)
