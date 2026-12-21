"""The terminal size a browser may ask for."""
from app.shell import _size


def test_size_is_taken_within_bounds():
    assert _size({"cols": 100, "rows": 30}) == (100, 30)
    assert _size({"cols": 100000, "rows": 0}) == (500, 5)


def test_size_falls_back_on_nonsense():
    assert _size({"cols": "wide", "rows": None}) == (120, 32)
    assert _size(None) == (120, 32)
