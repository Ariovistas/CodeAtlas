"""TinyShop: a small synthetic Git repository with two commits (used by the demo and tests).

All content is original sample code written for CodeAtlas.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

V1 = {
    "README.md": """# TinyShop

A tiny sample shop used to demo CodeAtlas.

## How checkout works

`checkout()` asks the cart for its total, charges the payment method and
returns a receipt. Prices include tax.
""",
    "NOTES.txt": "Remember to add discount codes before launch.\n",
    "src/tinyshop/__init__.py": '"""TinyShop sample package."""\n',
    "src/tinyshop/pricing.py": '''"""Money helpers."""

TAX_RATE = 0.18


def round_money(amount: float) -> float:
    """Round to two decimal places."""
    return round(amount + 1e-9, 2)


def apply_tax(amount: float) -> float:
    """Add tax to a pre-tax amount."""
    return round_money(amount * (1 + TAX_RATE))
''',
    "src/tinyshop/cart.py": '''"""Shopping cart."""

from dataclasses import dataclass, field

from .pricing import apply_tax


@dataclass
class Item:
    sku: str
    price: float
    qty: int = 1


@dataclass
class Cart:
    items: list[Item] = field(default_factory=list)

    def add_item(self, sku: str, price: float, qty: int = 1) -> None:
        if qty <= 0:
            raise ValueError("qty must be positive")
        self.items.append(Item(sku, price, qty))

    def remove_item(self, sku: str) -> None:
        self.items = [i for i in self.items if i.sku != sku]

    def subtotal(self) -> float:
        return sum(i.price * i.qty for i in self.items)

    def total(self) -> float:
        return apply_tax(self.subtotal())
''',
    "src/tinyshop/checkout.py": '''"""Checkout flow."""

import json

from .cart import Cart
from .pricing import round_money


def build_receipt(cart: Cart, total: float) -> str:
    lines = [{"sku": i.sku, "qty": i.qty} for i in cart.items]
    return json.dumps({"items": lines, "total": round_money(total)})


def checkout(cart: Cart, payment) -> str:
    """Charge the payment method for the cart total and return a receipt."""
    if not cart.items:
        raise ValueError("cart is empty")
    total = cart.total()
    payment.charge(total)
    return build_receipt(cart, total)
''',
    "web/format.ts": '''export function formatPrice(amount: number, currency = "INR"): string {
  return new Intl.NumberFormat("en-IN", { style: "currency", currency }).format(amount);
}
''',
    "web/api.ts": '''import { formatPrice } from "./format";

export interface CartLine {
  sku: string;
  qty: number;
}

export class CartClient {
  constructor(private baseUrl: string) {}

  async fetchCart(): Promise<CartLine[]> {
    const res = await fetch(`${this.baseUrl}/cart`);
    return res.json();
  }

  async showTotal(total: number): Promise<string> {
    return formatPrice(total);
  }
}
''',
}

V2_CHANGES = {
    "src/tinyshop/pricing.py": '''"""Money helpers."""

TAX_RATE = 0.18

DISCOUNTS = {"WELCOME10": 0.10, "FESTIVE25": 0.25}


def round_money(amount: float) -> float:
    """Round to two decimal places."""
    return round(amount + 1e-9, 2)


def apply_tax(amount: float) -> float:
    """Add tax to a pre-tax amount."""
    return round_money(amount * (1 + TAX_RATE))


def apply_discount(amount: float, code: str | None) -> float:
    """Reduce a pre-tax amount by a known discount code. Unknown codes change nothing."""
    rate = DISCOUNTS.get((code or "").upper(), 0.0)
    return round_money(amount * (1 - rate))
''',
    "src/tinyshop/cart.py": '''"""Shopping cart."""

from dataclasses import dataclass, field

from .pricing import apply_discount, apply_tax


@dataclass
class Item:
    sku: str
    price: float
    qty: int = 1


@dataclass
class Cart:
    items: list[Item] = field(default_factory=list)
    discount_code: str | None = None

    def add_item(self, sku: str, price: float, qty: int = 1) -> None:
        if qty <= 0:
            raise ValueError("qty must be positive")
        self.items.append(Item(sku, price, qty))

    def remove_item(self, sku: str) -> None:
        self.items = [i for i in self.items if i.sku != sku]

    def subtotal(self) -> float:
        return sum(i.price * i.qty for i in self.items)

    def total(self) -> float:
        """Discount first, then tax."""
        discounted = apply_discount(self.subtotal(), self.discount_code)
        return apply_tax(discounted)
''',
    "web/api.ts": '''import { formatPrice } from "./money";

export interface CartLine {
  sku: string;
  qty: number;
}

export class CartClient {
  constructor(private baseUrl: string) {}

  async fetchCart(): Promise<CartLine[]> {
    const res = await fetch(`${this.baseUrl}/cart`);
    return res.json();
  }

  async applyCoupon(code: string): Promise<void> {
    await fetch(`${this.baseUrl}/cart/coupon`, { method: "POST", body: JSON.stringify({ code }) });
  }

  async showTotal(total: number): Promise<string> {
    return formatPrice(total);
  }
}
''',
}
V2_RENAMES = {"web/format.ts": "web/money.ts"}
V2_DELETES = ["NOTES.txt"]


def git(repo: Path, *args: str, date: str) -> None:
    """Run git with a fixed author and date so commit ids are reproducible."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Demo Author", "GIT_AUTHOR_EMAIL": "demo@example.invalid",
        "GIT_COMMITTER_NAME": "Demo Author", "GIT_COMMITTER_EMAIL": "demo@example.invalid",
        "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date,
    }
    subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)


def write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")


def make(dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    git(dest, "init", "-q", "-b", "main", date="2026-01-01T10:00:00")
    write(dest, V1)
    git(dest, "add", "-A", date="2026-01-01T10:00:00")
    git(dest, "commit", "-q", "-m", "TinyShop: cart, pricing and checkout", date="2026-01-01T10:00:00")
    write(dest, V2_CHANGES)
    for old, new in V2_RENAMES.items():
        (dest / new).write_bytes((dest / old).read_bytes())
        (dest / old).unlink()
    for rel in V2_DELETES:
        (dest / rel).unlink()
    git(dest, "add", "-A", date="2026-01-02T10:00:00")
    git(dest, "commit", "-q", "-m", "Add discount codes; rename format.ts", date="2026-01-02T10:00:00")
    return dest
