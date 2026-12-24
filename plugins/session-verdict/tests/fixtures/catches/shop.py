"""The code the made tests run: small shop functions with something to break in each."""

LIMIT = 100
RATES = {"SAVE10": 10, "HALF": 50}


def total(items):
    """The sum of price times count."""
    result = 0
    for price, count in items:
        result += price * count
    return result


def discount(price, code):
    """The price after a known code."""
    rate = RATES.get(code, 0)
    return price - price * rate // 100


def is_adult(age):
    """Whether age is 18 or more."""
    return age >= 18


def slug(title):
    """A title as a url part."""
    words = title.lower().split()
    return "-".join(words)


def parse_qty(text):
    """A positive count from text; anything else raises."""
    value = int(text)
    if value <= 0:
        raise ValueError("quantity must be positive")
    return value


def shipping(weight):
    """Free above the limit, else by weight."""
    if weight > LIMIT:
        return 0
    return 5 + weight


def greet(name):
    """A greeting."""
    return "Hello, " + name + "!"


def clamp(value, low, high):
    """value kept inside low and high."""
    if value < low:
        return low
    if value > high:
        return high
    return value


class Cart:
    """Lines of a basket."""

    def __init__(self):
        self.lines = {}

    def add(self, name, count=1):
        """Add count of name."""
        self.lines[name] = self.lines.get(name, 0) + count

    def count(self):
        """How many things are in the cart."""
        return sum(self.lines.values())

    def remove(self, name):
        """Take a line out."""
        self.lines.pop(name, None)


def checkout(cart, prices, send):
    """Send the bill for a cart and return it."""
    bill = total([(prices[name], count) for name, count in cart.lines.items()])
    send(bill)
    return bill


def read_prices(path):
    """name=price lines of a file."""
    prices = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            name, _, price = line.strip().partition("=")
            prices[name] = int(price)
    return prices
