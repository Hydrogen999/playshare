"""Create (or reset) an admin console account.

    python -m scripts.create_console_admin you@example.com

You type the password yourself (it is never shown or stored in plain text). The script
prints a 2-factor secret and a link: add it to Google Authenticator / Authy. Run it on the
server (Render shell). There is no public sign-up for the console.
"""

import getpass
import sys

from app.database import Base, SessionLocal, engine
import app.models  # noqa: F401  (makes sure every table is known)
from app.models.console import AdminAccount
from app.security import hash_password
from app.services import console_auth as ca


def main() -> int:
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        print("usage: python -m scripts.create_console_admin <email>")
        return 2
    email = sys.argv[1].strip().lower()
    pw = getpass.getpass("Password (12+ characters, upper, lower, number): ")
    problem = ca.strong_password(pw)
    if problem:
        print(problem)
        return 1
    if getpass.getpass("Repeat password: ") != pw:
        print("The passwords do not match.")
        return 1
    Base.metadata.create_all(bind=engine)      # creates the admin tables if the server has not done it yet
    secret = ca.new_totp_secret()
    with SessionLocal() as db:
        a = db.query(AdminAccount).filter(AdminAccount.email == email).first() or AdminAccount(email=email, password_hash="", totp_secret="")
        a.password_hash, a.totp_secret, a.is_active, a.failed_attempts, a.locked_until = hash_password(pw), secret, True, 0, None
        db.add(a)
        db.commit()
    print("\nAdmin account saved:", email)
    print("2-factor secret (type it into your authenticator app):", secret)
    print("Or open this link on your phone:", ca.otpauth_uri(email, secret))
    print("Open /console on your site and sign in with email + password + the 6-digit code.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
