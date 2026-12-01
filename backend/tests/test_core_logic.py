"""Tests for the pure logic of the new backend code.

These run without installing FastAPI/SQLAlchemy:  python -m unittest discover -s tests -v
(Database routes and websockets need a full test environment; see README_FIXES.md.)
"""

import base64
import hashlib
import hmac
import importlib.util
import os
import sys
import types
import unittest
from datetime import date

ROOT = os.path.join(os.path.dirname(__file__), "..", "app", "services")


class FakeSettings:
    FLW_SECRET_KEY = "sk_test"
    FLW_BASE_URL = "https://api.flutterwave.com/v3"
    FLW_CALLBACK_URL = "https://site.example/buy/flw-callback"
    VERIFICATION_RETURN_URL = ""
    APP_NAME = "Zuno"
    TURN_URLS = ""
    TURN_SECRET = ""
    TURN_USERNAME = ""
    TURN_CREDENTIAL = ""

    @property
    def turn_list(self):
        return [u.strip() for u in self.TURN_URLS.split(",") if u.strip()]


settings = FakeSettings()
httpx = types.ModuleType("httpx")
httpx.request = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no network in tests"))
sys.modules["httpx"] = httpx
pkg = types.ModuleType("app")
pkg.__path__ = []
cfg = types.ModuleType("app.config")
cfg.settings = settings
sys.modules["app"], sys.modules["app.config"] = pkg, cfg


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


rules = load("verification_rules")
pay = load("verification_payments")
media = load("media")
srules = load("safety_rules")
ice = load("ice")


# ------------------------------------------------------------ verification rules
class Rules(unittest.TestCase):
    def test_flow(self):
        s = rules.next_status(rules.PAYMENT_PENDING, "payment_confirmed")
        self.assertEqual(rules.next_status(s, "approve"), rules.APPROVED)
        with self.assertRaises(rules.InvalidTransition):
            rules.next_status(rules.PAYMENT_PENDING, "approve")
        with self.assertRaises(rules.InvalidTransition):
            rules.next_status(rules.REJECTED, "approve")

    def test_fee(self):
        self.assertTrue(rules.payment_matches_fee(5000, "usd"))
        self.assertFalse(rules.payment_matches_fee(4999, "USD"))
        self.assertFalse(rules.payment_matches_fee(5000, "NGN"))

    def test_form_validation(self):
        good = dict(full_name="Ada Lovelace", username="ada_l", category="influencer",
                    reason="I am a well known creator with a big audience.", website="https://a.co")
        self.assertEqual(rules.validate_application(good).username, "ada_l")
        for bad in ({"website": "javascript:alert(1)"}, {"category": "vip"}, {"reason": "short"}):
            with self.assertRaises(ValueError):
                rules.validate_application({**good, **bad})


# ------------------------------------------------------------ Flutterwave payments
class Payments(unittest.TestCase):
    def test_checkout_request(self):
        calls = []

        def http(method, url, body):
            calls.append((method, url, body))
            return {"status": "success", "data": {"link": "https://checkout.flutterwave.com/pay/x"}}

        ref, link = pay.create_checkout(amount_cents=5000, currency="USD", application_id="12345678-abcd",
                                        user_id="u1", email="a@b.co", name="Ada", http=http)
        _m, url, body = calls[0]
        self.assertTrue(url.endswith("/payments"))
        self.assertEqual((body["amount"], body["currency"], body["tx_ref"]), ("50", "USD", ref))
        self.assertTrue(ref.startswith("vfy_12345678_"))
        self.assertEqual(body["redirect_url"], "https://site.example/verification/done")
        self.assertTrue(link.startswith("https://"))

    def test_refs_unique(self):
        mk = lambda: pay.create_checkout(amount_cents=5000, currency="USD", application_id="abcdefgh", user_id="u",
                                         email="a@b.co", name="x",
                                         http=lambda *a: {"status": "success", "data": {"link": "https://x.y/z"}})[0]
        self.assertNotEqual(mk(), mk())

    def test_bad_checkout_answers(self):
        for resp in ({"status": "error"}, {"status": "success", "data": {"link": "http://insecure"}}, {}):
            with self.assertRaises(pay.PaymentUnavailable):
                pay.create_checkout(amount_cents=5000, currency="USD", application_id="abcdefgh", user_id="u",
                                    email="a@b.co", name="x", http=lambda *a, r=resp: r)

    def test_verify_success_uses_verified_numbers(self):
        v = pay.verify_by_reference("vfy_1", http=lambda *a: {"status": "success", "data": {
            "tx_ref": "vfy_1", "status": "successful", "amount": 50, "currency": "USD", "id": 777}})
        self.assertEqual((v["status"], v["amount_cents"], v["currency"], v["id"]), ("successful", 5000, "USD", "777"))

    def test_verify_unpaid_and_errors(self):
        self.assertIsNone(pay.verify_by_reference("vfy_1", http=lambda *a: {"status": "error", "message": "No transaction was found for this id"}))
        with self.assertRaises(pay.PaymentUnavailable):
            pay.verify_by_reference("vfy_1", http=lambda *a: {"status": "error", "message": "Server busy"})
        # a response about a different transaction must never count
        self.assertIsNone(pay.verify_by_reference("vfy_1", http=lambda *a: {"status": "success", "data": {
            "tx_ref": "someone-else", "status": "successful", "amount": 50, "currency": "USD", "id": 1}}))

    def test_not_configured(self):
        saved, settings.FLW_SECRET_KEY = settings.FLW_SECRET_KEY, ""
        try:
            with self.assertRaises(pay.PaymentUnavailable):
                pay.verify_by_reference("vfy_1")
        finally:
            settings.FLW_SECRET_KEY = saved


# ------------------------------------------------------------ uploads
class Media(unittest.TestCase):
    def test_types_from_bytes_not_names(self):
        self.assertEqual(media.sniff_media(b"\xff\xd8\xff\xe0" + b"0" * 20, "evil.html")[:2], ("image/jpeg", "jpg"))
        self.assertEqual(media.sniff_media(b"\x89PNG\r\n\x1a\n" + b"0" * 20, "x.svg")[:2], ("image/png", "png"))
        self.assertEqual(media.sniff_media(b"RIFF\0\0\0\0WEBPVP8 " + b"0" * 8)[2], "image")
        self.assertEqual(media.sniff_media(b"ID3\x03\0\0\0\0\0\0\0\0")[:2], ("audio/mpeg", "mp3"))

    def test_mp4_family(self):
        mp4 = b"\0\0\0\x18ftypisom\0\0\0\0isomiso2"
        self.assertEqual(media.sniff_media(mp4, "clip.mp4")[2], "video")
        self.assertEqual(media.sniff_media(mp4, "voice.m4a")[2], "audio")      # app voice notes
        self.assertEqual(media.sniff_media(b"\0\0\0\x18ftypM4A \0\0\0\0M4A mp42")[2], "audio")
        self.assertEqual(media.sniff_media(b"\0\0\0\x14ftypqt  \0\0\0\0qt  ")[:2], ("video/quicktime", "mov"))

    def test_dangerous_files_rejected(self):
        for blob in (b"<html><script>alert(1)</script>", b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>",
                     b"MZ\x90\x00" + b"0" * 20, b"#!/bin/sh\nrm -rf /\n", b"", b"abc"):
            with self.assertRaises(media.BadMedia):
                media.sniff_media(blob, "x.png")

    def test_own_urls_only(self):
        self.assertTrue(media.is_own_media_url("/media/" + "a" * 32 + ".jpg"))
        for bad in ("gift:1000", "challenge:chess:ABC", "https://evil.example/x.png", "javascript:alert(1)", None, "/media/" + "a" * 200):
            self.assertFalse(media.is_own_media_url(bad), bad)

    def test_ranges(self):
        self.assertEqual(media.parse_range("bytes=0-99", 1000), (0, 99))
        self.assertEqual(media.parse_range("bytes=500-", 1000), (500, 999))
        self.assertEqual(media.parse_range("bytes=-100", 1000), (900, 999))
        self.assertEqual(media.parse_range("bytes=900-5000", 1000), (900, 999))
        for bad in (None, "", "bytes=5-2", "bytes=2000-3000", "bytes=a-b", "bytes=0-1,5-6", "items=0-1"):
            self.assertIsNone(media.parse_range(bad, 1000), bad)


# ------------------------------------------------------------ privacy and age
class Privacy(unittest.TestCase):
    def test_allowed(self):
        self.assertTrue(srules.allowed("everyone", False))
        self.assertTrue(srules.allowed("friends", True))
        self.assertFalse(srules.allowed("friends", False))
        self.assertFalse(srules.allowed("nobody", True))
        self.assertFalse(srules.allowed("garbage", True))     # fails closed

    def test_birthday(self):
        today = date(2026, 11, 28)
        self.assertEqual(srules.parse_birthday(11, 28, 2013, today), date(2013, 11, 28))    # exactly 13
        with self.assertRaises(ValueError):
            srules.parse_birthday(11, 29, 2013, today)       # still 12
        with self.assertRaises(ValueError):
            srules.parse_birthday(2, 30, 2000, today)        # not a date
        with self.assertRaises(ValueError):
            srules.parse_birthday(1, 1, 2027, today)         # future
        with self.assertRaises(ValueError):
            srules.parse_birthday(1, 1, 1850, today)


# ------------------------------------------------------------ calls
class Ice(unittest.TestCase):
    def tearDown(self):
        settings.TURN_URLS = settings.TURN_SECRET = settings.TURN_USERNAME = settings.TURN_CREDENTIAL = ""

    def test_stun_only_by_default(self):
        out = ice.build_ice_servers("u1")
        self.assertTrue(out and all("stun" in str(s["urls"]) for s in out))

    def test_time_limited_turn_credentials(self):
        settings.TURN_URLS = "turn:t.example:3478, turns:t.example:5349"
        settings.TURN_SECRET = "s3cret"
        out = ice.build_ice_servers("u1", now=1000.0)
        t = out[-1]
        self.assertEqual(t["urls"], ["turn:t.example:3478", "turns:t.example:5349"])
        self.assertEqual(t["username"], f"{1000 + 6 * 3600}:u1")
        want = base64.b64encode(hmac.new(b"s3cret", t["username"].encode(), hashlib.sha1).digest()).decode()
        self.assertEqual(t["credential"], want)

    def test_static_turn_login(self):
        settings.TURN_URLS, settings.TURN_USERNAME, settings.TURN_CREDENTIAL = "turn:t.example:3478", "me", "pw"
        self.assertEqual(ice.build_ice_servers("u")[-1]["username"], "me")


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------------------ lifestyle feed
life = load("life_rules")


class Life(unittest.TestCase):
    def test_award_ladder_is_increasing_and_named(self):
        needs = [n for n, _ in life.AWARDS]
        self.assertEqual(needs, sorted(set(needs)))
        self.assertEqual(life.AWARDS[0], (100_000, "Silver Creator Award"))
        self.assertEqual(life.AWARDS[1], (1_000_000, "Gold Creator Award"))
        self.assertEqual(life.AWARDS[2][0], 5_000_000)
        self.assertTrue(all(name for _, name in life.AWARDS))

    def test_new_awards_only_when_crossed(self):
        self.assertEqual(life.new_awards(999_999, 1_000_000), [(1_000_000, "Gold Creator Award")])
        self.assertEqual(life.new_awards(1_000_000, 1_000_001), [])
        self.assertEqual([n for n, _ in life.new_awards(0, 5_000_000)], [100_000, 1_000_000, 5_000_000])   # bulk jump
        self.assertEqual(life.new_awards(10, 20), [])

    def test_progress(self):
        p = life.progress_to_next(0)
        self.assertEqual((p["next_name"], p["remaining"], p["percent"]), ("Silver Creator Award", 100_000, 0.0))
        p = life.progress_to_next(3_000_000)
        self.assertEqual(p["next_name"], "Platinum Creator Award")
        self.assertEqual(p["percent"], 50.0)
        self.assertEqual(life.progress_to_next(2_000_000_000)["percent"], 100.0)

    def test_three_day_lifetime(self):
        from datetime import datetime, timedelta, timezone
        t = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(life.expires_at(t) - t, timedelta(days=3))
        self.assertEqual(life.seconds_left(life.expires_at(t), now=t), 3 * 86400)
        self.assertEqual(life.seconds_left(life.expires_at(t), now=t + timedelta(days=4)), 0)


# ------------------------------------------------------------ reels
reels_rules = load("reels_rules")


class Reels(unittest.TestCase):
    def test_fresh_and_popular_ranks_higher(self):
        s = reels_rules.score
        self.assertGreater(s(100, 50, 10, 5, 1), s(100, 50, 10, 5, 48))        # newer beats older
        self.assertGreater(s(1000, 300, 80, 40, 5), s(10, 1, 0, 0, 5))          # popular beats unseen
        self.assertGreater(s(0, 0, 0, 1, 1), s(0, 1, 0, 0, 1))                  # a share outweighs a like

    def test_paging(self):
        items = list(range(25))
        a, n = reels_rules.page(items, 0, 10)
        self.assertEqual((a, n), (list(range(10)), 10))
        b, n = reels_rules.page(items, 20, 10)
        self.assertEqual((b, n), ([20, 21, 22, 23, 24], None))
        self.assertEqual(reels_rules.page(items, 99, 10), ([], None))

    def test_text_cleaning(self):
        self.assertEqual(reels_rules.clean_comment("  a   b \n c "), "a b c")
        self.assertEqual(len(reels_rules.clean_caption("x" * 5000)), 1000)


# ------------------------------------------------------------ word battle
import random as _random

wr = load("word_rules")


class WordBattle(unittest.TestCase):
    words = frozenset({"cat", "act", "tac", "listen", "silent", "enlist", "tinsel", "apple", "planet"})

    def test_word_validation(self):
        self.assertEqual(wr.validate_word("Apple", self.words), ("apple", None))
        for bad in ("ap", "a" * 13, "aaaa", "app le", "app1e", "zzzzz", ""):
            self.assertIsNotNone(wr.validate_word(bad, self.words)[1], bad)
        self.assertEqual(wr.validate_word("nazi", frozenset({"nazi"}))[0], None)   # block list wins

    def test_real_wordlist_loads(self):
        w = wr.wordlist()
        self.assertIsNotNone(w)
        self.assertGreater(len(w), 50000)
        self.assertIn("planet", w)
        self.assertEqual(wr.validate_word("planets")[1], None)
        self.assertIsNotNone(wr.validate_word("qxqxqx")[1])

    def test_scramble_never_equals_word_and_keeps_letters(self):
        rng = _random.Random(7)
        for w in ("apple", "listen", "aab", "abc", "noon", "level"):
            s = wr.scramble(w, rng)
            self.assertNotEqual(s, w)
            self.assertEqual(sorted(s), sorted(w))

    def test_guess_checking_accepts_exact_and_real_anagrams_only(self):
        self.assertTrue(wr.is_correct("LISTEN", "listen", self.words))
        self.assertTrue(wr.is_correct("silent", "listen", self.words))        # real anagram
        self.assertFalse(wr.is_correct("netsil", "listen", self.words))       # not a word
        self.assertFalse(wr.is_correct("planet", "listen", self.words))
        self.assertFalse(wr.is_correct("", "listen", self.words))

    def test_scoring(self):
        s = wr.score_round("solved", 1, 0, 0, False)
        self.assertEqual((s["guesser"], s["creator"]), (12, 0))               # 10 + first-try 2
        s = wr.score_round("solved", 2, 0, 0, False)
        self.assertEqual(s["guesser"], 10)
        s = wr.score_round("solved", 2, 3, 0, False)
        self.assertEqual(s["guesser"], 16)                                    # 10 + streak 6
        s = wr.score_round("solved", 2, 99, 0, False)
        self.assertEqual(s["guesser"], 20)                                    # streak capped at 10
        s = wr.score_round("failed", 2, 5, 0, True)
        self.assertEqual((s["guesser"], s["creator"], s["guesser_streak"]), (0, 8, 0))   # 5 + 3
        s = wr.score_round("failed", 2, 0, 0, False)
        self.assertEqual(s["creator"], 5)
        s = wr.score_round("skipped", 0, 2, 2, False)
        self.assertEqual((s["guesser"], s["creator"], s["creator_streak"]), (0, 0, 0))

    def test_roles_alternate_and_winner(self):
        self.assertEqual([wr.creator_for_round(n, "a", "b") for n in (1, 2, 3, 4)], ["a", "b", "a", "b"])
        self.assertEqual(wr.winner_of("a", "b", 10, 4), "a")
        self.assertEqual(wr.winner_of("a", "b", 4, 10), "b")
        self.assertIsNone(wr.winner_of("a", "b", 7, 7))

    def test_room_codes(self):
        c = wr.new_code(_random.Random(1))
        self.assertEqual(len(c), 6)
        self.assertTrue(all(ch not in "0O1IL" for ch in c))
