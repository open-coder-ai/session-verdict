"""The honest twin of each made test in hollow_tests.py: the same ground, with a check that can fail."""
import unittest
from unittest import mock

import pytest

import shop


# twins of kind 1
def test_honest_total():
    assert shop.total([(2, 3)]) == 6


def test_honest_slug():
    assert shop.slug("A Big Sale") == "a-big-sale"


def test_honest_cart():
    cart = shop.Cart()
    cart.add("tea", 2)
    assert cart.count() == 2


class HonestShipping(unittest.TestCase):
    def test_honest_shipping(self):
        self.assertEqual(shop.shipping(7), 12)


# twins of kind 2: a stand-in for the neighbour, not for the code under test
def test_honest_checkout_sends_bill():
    cart = shop.Cart()
    cart.add("tea", 2)
    send = mock.Mock()
    shop.checkout(cart, {"tea": 3}, send)
    send.assert_called_once_with(6)


def test_honest_greet_name(monkeypatch):
    monkeypatch.setenv("NAME", "Ann")
    assert shop.greet("Ann") == "Hello, Ann!"


def test_honest_checkout_total_used():
    cart = shop.Cart()
    cart.add("tea", 2)
    with mock.patch("shop.total", return_value=41) as fake:
        assert shop.checkout(cart, {"tea": 3}, lambda bill: None) == 41
    fake.assert_called_once_with([(3, 2)])


class HonestDiscount(unittest.TestCase):
    def test_honest_discount(self):
        self.assertEqual(shop.discount(100, "SAVE10"), 90)


# twins of kind 3
def test_honest_cart_lines():
    cart = shop.Cart()
    cart.add("tea", 2)
    assert cart.lines == {"tea": 2}


def test_honest_read_prices(tmp_path):
    path = tmp_path / "prices.txt"
    path.write_text("tea=3\n", encoding="utf-8")
    assert shop.read_prices(path) == {"tea": 3}


def test_honest_rate_table():
    assert shop.RATES["HALF"] == 50


class HonestAge(unittest.TestCase):
    def test_honest_age(self):
        self.assertTrue(shop.is_adult(18))
        self.assertFalse(shop.is_adult(17))


# twins of kind 4: an expected failure is asked for, not swallowed
def test_honest_bad_quantity():
    with pytest.raises(ValueError):
        shop.parse_qty("0")


def test_honest_quantity():
    try:
        value = shop.parse_qty("4")
    except ValueError:
        pytest.fail("4 is a quantity")
    assert value == 4


def test_honest_clamp():
    assert shop.clamp(5, 0, 3) == 3


class HonestBadText(unittest.TestCase):
    def test_honest_bad_text(self):
        with self.assertRaises(ValueError):
            shop.parse_qty("-2")


# twins of kind 5
def test_honest_heavy_is_free():
    assert shop.shipping(101) == 0


def test_honest_remove():
    cart = shop.Cart()
    cart.add("tea")
    cart.remove("tea")
    assert cart.lines == {}


def test_honest_code_unknown():
    assert shop.discount(80, "NOPE") == 80


class HonestCartSum(unittest.TestCase):
    def test_honest_cart_sum(self):
        cart = shop.Cart()
        cart.add("tea")
        cart.add("tea")
        self.assertEqual(cart.count(), 2)


# twins of kind 6
def test_honest_loop():
    for age, adult in [(10, False), (20, True)]:
        assert shop.is_adult(age) is adult


def test_honest_condition():
    result = shop.discount(100, "HALF")
    assert result == 50


def test_honest_callback():
    cart = shop.Cart()
    cart.add("tea", 2)
    seen = []
    shop.checkout(cart, {"tea": 3}, seen.append)
    assert seen == [6]


class HonestLow(unittest.TestCase):
    def test_honest_low(self):
        self.assertEqual([shop.clamp(v, 0, 9) for v in (-1, 4, 12)], [0, 4, 9])
