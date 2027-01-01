"""Who may do what in the admin dashboard (role-based access control)."""

from __future__ import annotations

ROLES = ("super_admin", "admin", "moderator", "support", "analyst")

LABELS = {
    "super_admin": "Super admin", "admin": "Administrator", "moderator": "Moderator",
    "support": "Support staff", "analyst": "Analyst",
}

# Every permission the dashboard knows about.
PERMS = {
    "overview.read": "See the totals and charts",
    "users.read": "See the user list (email and IP hidden)",
    "users.read_sensitive": "See email addresses and IP addresses",
    "users.ban": "Ban and unban accounts",
    "reports.read": "See reports",
    "chats.review": "Read chats flagged by the safety check (needs a fresh 2FA code)",
    "reports.resolve": "Handle reports",
    "verification.read": "See verification requests",
    "verification.decide": "Approve or reject verification requests",
    "verification.grant": "Give a verified badge for free (needs a fresh 2FA code)",
    "security.read": "See the login and security log",
    "audit.read": "See what admins did",
    "ads.manage": "Manage ads",
    "coins.grant": "Give coins to accounts",
    "content.read": "See the content review queue",
    "content.moderate": "Remove, restore or keep reported videos, tags and sounds",
    "settings.read": "See app settings and prices",
    "settings.write": "Change app settings (maintenance, banner, versions, switches, limits, prices)",
    "partners.read": "See free Premium and coin grants",
    "partners.grant": "Give free Premium and coins to partners (needs a fresh 2FA code)",
    "announce.read": "See sent announcements",
    "announce.send": "Send announcements to users (needs a fresh 2FA code)",
    "health.read": "See database, storage and cleanup health",
    "health.manage": "Run the media cleanup",
    "payments.read": "See payments and revenue",
    "payments.refund": "Record refunds (needs a fresh 2FA code)",
    "payouts.read": "See creator earnings and withdrawal requests",
    "payouts.manage": "Approve, pay or reject creator withdrawals (needs a fresh 2FA code)",
    "discovery.read": "See featured sounds, challenges and hashtag rules",
    "discovery.manage": "Manage featured sounds, challenges and trending hashtags",
    "users.sanction": "Give strikes and temporary suspensions",
    "admins.manage": "Add or remove admins, change roles, reset 2FA",
    "sessions.manage_all": "End other admins' sessions",
    "sessions.own": "See and end your own sessions",
}

_ALL = set(PERMS)
MATRIX: dict[str, set[str]] = {
    "super_admin": _ALL,
    "admin": {"overview.read", "users.read", "users.read_sensitive", "users.ban", "reports.read", "reports.resolve", "chats.review",
              "verification.read", "verification.decide", "verification.grant", "security.read", "audit.read", "ads.manage", "sessions.own",
              "content.read", "content.moderate", "settings.read", "settings.write", "partners.read", "partners.grant", "announce.read", "announce.send",
              "health.read", "health.manage", "payments.read", "payments.refund", "payouts.read", "payouts.manage", "discovery.read", "discovery.manage", "users.sanction"},
    "moderator": {"overview.read", "users.read", "users.ban", "reports.read", "reports.resolve", "sessions.own",
                  "content.read", "content.moderate", "discovery.read", "discovery.manage", "users.sanction"},
    "support": {"users.read", "verification.read", "sessions.own"},
    "analyst": {"overview.read", "sessions.own"},
}


def perms_for(role: str) -> set[str]:
    return set(MATRIX.get(role, set()))


def has_perm(role: str, perm: str) -> bool:
    return perm in MATRIX.get(role, set())


def mask_email(email: str) -> str:
    """jane.doe@gmail.com -> j*******@gmail.com (for roles that may not see full addresses)."""
    email = email or ""
    if "@" not in email:
        return "***"
    name, _, domain = email.partition("@")
    return (name[:1] + "*" * max(2, len(name) - 1)) + "@" + domain


def resolve_role(stored_role: str | None, username: str, is_admin_flag: bool, owner_usernames: list[str]) -> str | None:
    """The dashboard role of an account, or None when it is not an administrator at all.

    * has an explicit role row  -> that role
    * listed in ADMIN_USERNAMES -> super_admin (the owner)
    * any other account with role "admin" -> admin
    """
    if not is_admin_flag:
        return None
    if stored_role in ROLES:
        return stored_role
    if username in (owner_usernames or []):
        return "super_admin"
    return "admin"


_COMMON = {"password", "123456", "12345678", "qwerty", "letmein", "admin", "welcome", "iloveyou", "zuno", "playsphere"}


def admin_password_problem(pw: str) -> str | None:
    """Passwords of administrator accounts must be stronger than normal ones."""
    pw = pw or ""
    if len(pw) < 12:
        return "Admin passwords need at least 12 characters."
    if len(pw) > 128:
        return "Password is too long."
    classes = sum([any(c.islower() for c in pw), any(c.isupper() for c in pw),
                   any(c.isdigit() for c in pw), any(not c.isalnum() for c in pw)])
    if classes < 3:
        return "Use at least three of: lowercase, UPPERCASE, numbers, symbols."
    low = pw.lower()
    if any(w in low for w in _COMMON) or len(set(pw)) < 6:
        return "That password is too easy to guess."
    return None
