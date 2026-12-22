from app.services import ops
from app.services.gifts import split


def test_split_adds_up():
    assert split(50000, 30) == (15000, 35000)
    assert sum(split(7, 50)) == 7


def test_default_gifts_are_valid():
    d = ops.DEFAULTS["gifts"]
    assert ops.validate("gifts", d) == d
