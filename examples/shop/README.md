# Example: shop

A small shop. `checkout` prices a cart, charges the customer and sends a receipt. These two files are the same in both versions:

`src/shop/cart.py`
```python
from dataclasses import dataclass, field


@dataclass
class Item:
    sku: str
    price: float
    quantity: int = 1


@dataclass
class Cart:
    items: list[Item] = field(default_factory=list)

    def add(self, item: Item) -> None:
        self.items.append(item)

    def subtotal(self) -> float:
        return sum(item.price * item.quantity for item in self.items)
```

`src/shop/checkout.py`
```python
from shop.cart import Cart
from shop.pricing import PricingService


class PaymentGateway:
    def charge(self, customer: str, amount: float) -> str:
        return f"txn-{customer}-{int(amount * 100)}"


def send_receipt(customer: str, amount: float, transaction_id: str) -> str:
    return f"Receipt for {customer}: ${amount:.2f} ({transaction_id})"


def checkout(cart: Cart, customer: str) -> str:
    total = PricingService().price(cart)
    transaction_id = PaymentGateway().charge(customer, total)
    return send_receipt(customer, total, transaction_id)
```

## Before

`src/shop/pricing.py`
```python
from shop.cart import Cart


class PricingService:
    TAX_RATE = 0.08

    def price(self, cart: Cart) -> float:
        subtotal = cart.subtotal()
        discounted = self._apply_discount(subtotal)
        total = discounted + self._tax(discounted)
        return self._round_money(total)

    def _apply_discount(self, amount: float) -> float:
        if amount > 100:
            return amount * 0.9
        return amount

    def _tax(self, amount: float) -> float:
        return amount * self.TAX_RATE

    def _round_money(self, amount: float) -> float:
        return round(amount, 2)
```

## After

Discounts move into a new `DiscountPolicy` class, orders over $500 get an extra $5 off (which calls `cart.subtotal()` a second time), tax is clamped at zero, and `_apply_discount` and `_round_money` are removed.

`src/shop/pricing.py`
```python
from shop.cart import Cart
from shop.discounts import DiscountPolicy


class PricingService:
    TAX_RATE = 0.08

    def __init__(self) -> None:
        self.discounts = DiscountPolicy()

    def price(self, cart: Cart) -> float:
        discounted = self.discounts.apply(cart.subtotal())
        if cart.subtotal() > 500:
            discounted -= 5
        return round(discounted + self._tax(discounted), 2)

    def _tax(self, amount: float) -> float:
        taxable = max(amount, 0)
        return taxable * self.TAX_RATE
```

`src/shop/discounts.py` (new)
```python
class DiscountPolicy:
    THRESHOLD = 100
    BULK_RATE = 0.10

    def qualifies(self, amount: float) -> bool:
        return amount > self.THRESHOLD

    def apply(self, amount: float) -> float:
        if self.qualifies(amount):
            return amount * (1 - self.BULK_RATE)
        return amount
```

## The diff

`uv run codeflow diff HEAD~1 HEAD --out diffs` produces:

![codeflow diff of the "customer checks out" scenario](diff.png)
