"""Emergency tool: turn off two-factor for ONE admin so they can set it up again.

Use it only when every super admin is locked out (lost phone AND lost recovery codes).
Run on the server (Render shell) from the backend folder:

    python scripts/admin_reset_2fa.py USERNAME

It also ends all of that admin's dashboard sessions. The change is recorded in the security log.
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.database import SessionLocal  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services import admin_auth as aa  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    username = sys.argv[1].strip()
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == username).first()
        if user is None or user.role != "admin":
            print(f"No admin account named {username!r}.")
            return 1
        mfa = aa.get_mfa(db, user.id)
        if mfa is None:
            print("Two-factor was never set up for this admin: just sign in at /admin and set it up.")
            return 0
        mfa.enabled, mfa.version, mfa.last_step, mfa.recovery_json = False, mfa.version + 1, 0, "[]"
        db.commit()
        n = aa.revoke_all_sessions(db, user.id, "2FA reset (command line)")
        aa.log_event(db, "mfa_reset", user_id=user.id, ok=True, detail="reset from the command line")
        print(f"Done. Two-factor reset for {username}; {n} session(s) ended. Sign in at /admin to set it up again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
