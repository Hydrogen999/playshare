"""Gifts, earnings, withdrawals and going live: pure rules (no database, no network)."""

import re
from datetime import datetime, timedelta, timezone

MAX_GIFT_QTY = 99


def coins_for_cents(cents: int, coin_value_micro: int) -> int:
    """How many coins a gift costs. coin_value_micro 5000 means one coin is worth $0.005. Always rounds up."""
    if cents <= 0 or coin_value_micro <= 0:
        return 0
    return -(-cents * 10_000 // coin_value_micro)


def split(value_cents: int, commission_pct: int) -> tuple[int, int]:
    """(creator gets, Zuno keeps). The creator's part rounds down so Zuno never loses a cent."""
    pct = max(0, min(100, int(commission_pct)))
    creator = value_cents * (100 - pct) // 100
    return creator, value_cents - creator


def aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def available_at(now: datetime, hold_days: int) -> datetime:
    return now + timedelta(days=max(0, int(hold_days)))


def balances(entries, now: datetime) -> tuple[int, int]:
    """(available, pending) in cents from (amount_cents, available_at) pairs.
    Money taken out (negative) always comes off the available part first."""
    avail = pend = 0
    for amount, at in entries:
        if amount < 0 or aware(at) <= now:
            avail += amount
        else:
            pend += amount
    return avail, pend


def can_go_live(followers: int, verified: bool, m: dict) -> tuple[bool, str]:
    if m.get("live_require_verified", True) and not verified:
        return False, "Only verified accounts can go live. Get verified first."
    need = int(m.get("live_min_followers", 0))
    if followers < need:
        return False, f"You need {need:,} followers to go live. You have {followers:,}."
    return True, ""


_NAME = re.compile(r"^[A-Za-z0-9 .,'&()/-]{2,80}$")


def clean_account(bank_name, account_name, account_number) -> dict:
    bank, name, num = str(bank_name or "").strip(), str(account_name or "").strip(), re.sub(r"[\s-]", "", str(account_number or ""))
    if not _NAME.match(bank):
        raise ValueError("Enter your bank's name.")
    if not 2 <= len(name) <= 120:
        raise ValueError("Enter the account name exactly as the bank has it.")
    if not num.isdigit() or not 6 <= len(num) <= 20:
        raise ValueError("The account number must be 6 to 20 digits.")
    return {"bank_name": bank, "account_name": name, "account_number": num}


def mask(num: str) -> str:
    return ("*" * max(0, len(num) - 4)) + num[-4:]
