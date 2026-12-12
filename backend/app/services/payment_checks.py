"""One shared check for "does the payment provider's own record match what we asked for?".

Never trust the app or the redirect page. After the provider confirms a payment, compare:
amount (at least what we asked), currency (the same one) and reference (the same one).
A field the provider leaves out is skipped; a field that is present must match.
"""

from __future__ import annotations


def check_payment(tx: dict, *, expected_amount_minor: int, expected_currency: str, reference: str,
                  amount_in_major_units: bool = False) -> str | None:
    """Returns None when everything matches, otherwise a short reason.

    expected_amount_minor: what we asked for in the smallest unit (kobo / cents).
    amount_in_major_units: True for Flutterwave (it reports 5.00 for $5), False for Paystack (kobo).
    """
    try:
        amount = float(tx.get("amount", 0))
    except (TypeError, ValueError):
        return "Amount missing"
    if amount_in_major_units:
        if round(amount * 100) < expected_amount_minor:
            return "Amount mismatch"
    elif amount < expected_amount_minor:
        return "Amount mismatch"
    cur = str(tx.get("currency") or "").upper()
    if cur and cur != str(expected_currency or "").upper():
        return "Currency mismatch"
    got_ref = tx.get("tx_ref") or tx.get("txRef") or tx.get("reference")
    if got_ref and str(got_ref) != str(reference):
        return "Reference mismatch"
    return None
