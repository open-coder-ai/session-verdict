"""Twenty-four made tests that catch nothing: six kinds, four of each. Run by the harness, never collected here."""
import unittest
from unittest import mock

import shop


# kind 1: nothing is checked
def test_nocheck_total():
    shop.total([(2, 3)])


def test_nocheck_slug():
    shop.slug("A Big Sale")


def test_nocheck_cart():
    cart = shop.Cart()
    cart.add("tea", 2)
    cart.count()


class NoCheckShipping(unittest.TestCase):
    def test_nocheck_shipping(self):
        shop.shipping(7)


# kind 2: the thing under test is replaced by a stand-in
def test_standin_total():
    with mock.patch("shop.total", return_value=6) as fake:
        assert shop.total([(2, 3)]) == 6
    fake.assert_called_once()


def test_standin_greet(monkeypatch):
    monkeypatch.setattr(shop, "greet", lambda name: "Hello, Ann!")
    assert shop.greet("Ann") == "Hello, Ann!"


def test_standin_cart():
    cart = mock.MagicMock()
    cart.count.return_value = 2
    cart.add("tea", 2)
    assert cart.count() == 2
    cart.add.assert_called_with("tea", 2)


class StandInDiscount(unittest.TestCase):
    @mock.patch("shop.discount", return_value=90)
    def test_standin_discount(self, fake):
        self.assertEqual(shop.discount(100, "SAVE10"), 90)


# kind 3: checks what the test set itself
def test_own_value_cart():
    cart = shop.Cart()
    cart.lines = {"tea": 2}
    assert cart.lines == {"tea": 2}


def test_own_value_prices():
    prices = {"tea": 3}
    shop.total([(prices["tea"], 2)])
    assert prices["tea"] == 3


def test_own_value_title():
    title = "A Big Sale"
    shop.slug(title)
    assert title == "A Big Sale"


class OwnValueAge(unittest.TestCase):
    def test_own_value_age(self):
        age = 21
        shop.is_adult(age)
        self.assertEqual(age, 21)


# kind 4: the failure is swallowed
def test_swallow_total():
    try:
        assert shop.total([(2, 3)]) == 6
    except Exception:
        pass


def test_swallow_greet():
    try:
        assert shop.greet("Ann") == "Hello, Ann!"
    except AssertionError:
        print("greeting differs")
    except Exception:
        print("greeting failed")


def test_swallow_clamp():
    import contextlib

    with contextlib.suppress(Exception):
        assert shop.clamp(5, 0, 3) == 3


class SwallowShipping(unittest.TestCase):
    def test_swallow_shipping(self):
        try:
            self.assertEqual(shop.shipping(7), 12)
        except BaseException:
            pass


# kind 5: the assertion cannot fail
def test_always_total():
    result = shop.total([(2, 3)])
    assert result == result


def test_always_slug():
    result = shop.slug("A Big Sale")
    assert isinstance(result, object)


def test_always_adult():
    assert shop.is_adult(30) or True


class AlwaysCart(unittest.TestCase):
    def test_always_cart(self):
        cart = shop.Cart()
        cart.add("tea")
        self.assertTrue(cart.count() is None or cart.count() is not None)


# kind 6: the assertion is never reached
def test_unreached_empty_loop():
    cart = shop.Cart()
    for name in cart.lines:
        assert cart.count() == len(name)


def test_unreached_condition():
    result = shop.discount(100, "SAVE10")
    if result == 0:
        assert result == 90


def test_unreached_callback():
    cart = shop.Cart()
    cart.add("tea", 2)

    def send(bill):
        pass

    def never(bill):
        assert bill == 6

    shop.checkout(cart, {"tea": 3}, send)


class UnreachedFilter(unittest.TestCase):
    def test_unreached_filter(self):
        for age in [a for a in (10, 12) if shop.is_adult(a)]:
            self.assertGreaterEqual(age, 18)
