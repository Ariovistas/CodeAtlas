"""Ledgerly: a mid-sized synthetic invoicing app (Python service + TypeScript web client).

Used by the demo and the evaluation lab. Three commits:
  1. initial service and web client
  2. refunds, currency conversion and overdue reminders
  3. rename utils/format.ts -> utils/money.ts, delete a scratch file, harden CSV export

All content is original sample code written for CodeAtlas. Credentials in it
are obviously fake placeholders.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .tinyshop import git, write

V1: dict[str, str] = {
    "README.md": """# Ledgerly

Ledgerly is a small invoicing service used as a sample repository.

- `ledgerly/billing` creates, finalizes and voids invoices and records payments.
- `ledgerly/auth` hashes passwords, issues sessions and checks roles.
- `ledgerly/reports.py` builds revenue and ageing reports.
- `web/` is the TypeScript client.

Money is stored as integer minor units (paise / cents) to avoid float rounding.
""",
    "SCRATCH.md": "temporary notes, delete before release\n",
    "ledgerly/__init__.py": '"""Ledgerly invoicing service."""\n\n__version__ = "1.0.0"\n',
    "ledgerly/config.py": '''"""Settings loaded from environment variables."""

import os
from dataclasses import dataclass


@dataclass
class Settings:
    database_url: str
    smtp_host: str
    default_currency: str = "INR"
    session_hours: int = 12
    reminder_after_days: int = 14


def load_settings(env: dict | None = None) -> Settings:
    """Read settings from the environment, falling back to safe local defaults."""
    env = os.environ if env is None else env
    return Settings(
        database_url=env.get("LEDGERLY_DB", "sqlite:///ledgerly.db"),
        smtp_host=env.get("LEDGERLY_SMTP", "localhost"),
        default_currency=env.get("LEDGERLY_CURRENCY", "INR"),
        session_hours=int(env.get("LEDGERLY_SESSION_HOURS", "12")),
        reminder_after_days=int(env.get("LEDGERLY_REMIND_DAYS", "14")),
    )
''',
    "ledgerly/money.py": '''"""Integer money arithmetic. Amounts are minor units (paise, cents)."""

from dataclasses import dataclass

MINOR_UNITS = {"INR": 100, "USD": 100, "EUR": 100, "JPY": 1}


@dataclass(frozen=True)
class Money:
    minor: int
    currency: str = "INR"

    def __add__(self, other: "Money") -> "Money":
        if other.currency != self.currency:
            raise ValueError("cannot add different currencies")
        return Money(self.minor + other.minor, self.currency)

    def scaled(self, factor: float) -> "Money":
        """Multiply by a factor, rounding half up to the nearest minor unit."""
        return Money(int(self.minor * factor + 0.5), self.currency)


def to_minor_units(amount: str, currency: str = "INR") -> int:
    """Parse a decimal string such as "12.50" into minor units without floats."""
    whole, _, frac = amount.strip().partition(".")
    digits = len(str(MINOR_UNITS[currency])) - 1
    frac = (frac + "0" * digits)[:digits]
    sign = -1 if whole.startswith("-") else 1
    return sign * (abs(int(whole or "0")) * MINOR_UNITS[currency] + int(frac or "0"))


def format_amount(money: Money) -> str:
    """Human readable amount with two decimals and the currency code."""
    unit = MINOR_UNITS[money.currency]
    return f"{money.minor / unit:,.2f} {money.currency}"
''',
    "ledgerly/tax.py": '''"""Indirect tax rules."""

from .money import Money

GST_RATES = {"standard": 0.18, "reduced": 0.05, "exempt": 0.0}


def tax_rate_for(category: str) -> float:
    """GST rate for a product category; unknown categories use the standard rate."""
    return GST_RATES.get(category, GST_RATES["standard"])


def apply_gst(net: Money, category: str = "standard") -> Money:
    """Add GST on top of a net amount."""
    return net.scaled(1 + tax_rate_for(category))
''',
    "ledgerly/models.py": '''"""Domain objects."""

from dataclasses import dataclass, field
from datetime import date

from .money import Money
from .tax import apply_gst


@dataclass
class Customer:
    customer_id: int
    name: str
    email: str


@dataclass
class LineItem:
    description: str
    unit_price: Money
    quantity: int = 1
    tax_category: str = "standard"

    def gross(self) -> Money:
        """Price times quantity including GST."""
        return apply_gst(self.unit_price.scaled(self.quantity), self.tax_category)


@dataclass
class Invoice:
    invoice_id: int
    customer: Customer
    issued_on: date
    due_on: date
    lines: list[LineItem] = field(default_factory=list)
    status: str = "draft"  # draft | open | paid | void
    paid: Money = field(default_factory=lambda: Money(0))

    def total(self) -> Money:
        """Sum of all line items including tax."""
        result = Money(0, self.lines[0].unit_price.currency if self.lines else "INR")
        for line in self.lines:
            result = result + line.gross()
        return result
''',
    "ledgerly/storage.py": '''"""In-memory persistence used by the service and tests."""

from .models import Customer, Invoice


class InvoiceRepository:
    def __init__(self) -> None:
        self._invoices: dict[int, Invoice] = {}
        self._customers: dict[int, Customer] = {}

    def save_invoice(self, invoice: Invoice) -> None:
        self._invoices[invoice.invoice_id] = invoice

    def get_invoice(self, invoice_id: int) -> Invoice:
        """Load one invoice or raise KeyError."""
        return self._invoices[invoice_id]

    def list_invoices(self, status: str | None = None) -> list[Invoice]:
        return [i for i in self._invoices.values() if status is None or i.status == status]

    def save_customer(self, customer: Customer) -> None:
        self._customers[customer.customer_id] = customer

    def delete_customer(self, customer_id: int) -> int:
        """Remove a customer and their draft invoices; returns how many invoices were dropped."""
        self._customers.pop(customer_id, None)
        drafts = [i for i in self._invoices.values() if i.customer.customer_id == customer_id and i.status == "draft"]
        for inv in drafts:
            del self._invoices[inv.invoice_id]
        return len(drafts)
''',
    "ledgerly/auth/__init__.py": "",
    "ledgerly/auth/passwords.py": '''"""Password hashing with PBKDF2-HMAC-SHA256."""

import hashlib
import hmac
import os

ITERATIONS = 310_000


def hash_password(password: str) -> str:
    """Salted PBKDF2 hash encoded as iterations$salt$digest."""
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"{ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time comparison against a stored hash."""
    iterations, salt, digest = stored.split("$")
    calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    return hmac.compare_digest(calc.hex(), digest)
''',
    "ledgerly/auth/sessions.py": '''"""Opaque session tokens kept server side."""

import secrets
import time


class SessionStore:
    def __init__(self, ttl_seconds: int = 12 * 3600) -> None:
        self.ttl_seconds = ttl_seconds
        self._sessions: dict[str, tuple[int, float]] = {}

    def create_session(self, user_id: int) -> str:
        """Issue a random token that expires after the configured lifetime."""
        token = secrets.token_urlsafe(32)
        self._sessions[token] = (user_id, time.time() + self.ttl_seconds)
        return token

    def user_for(self, token: str) -> int | None:
        entry = self._sessions.get(token)
        if entry is None or entry[1] < time.time():
            return None
        return entry[0]

    def revoke(self, token: str) -> None:
        """Log the user out by forgetting the token."""
        self._sessions.pop(token, None)
''',
    "ledgerly/auth/permissions.py": '''"""Role checks."""

ROLE_ORDER = ["viewer", "accountant", "admin"]


class Forbidden(Exception):
    pass


def require_role(user_role: str, needed: str) -> None:
    """Raise Forbidden unless the user's role is at least the needed role."""
    if ROLE_ORDER.index(user_role) < ROLE_ORDER.index(needed):
        raise Forbidden(f"{needed} role required")


def can_edit_invoice(user_role: str, invoice_status: str) -> bool:
    """Only draft invoices are editable, and only by accountants or admins."""
    return invoice_status == "draft" and user_role in ("accountant", "admin")
''',
    "ledgerly/billing/__init__.py": "",
    "ledgerly/billing/invoices.py": '''"""Invoice lifecycle: draft -> open -> paid, or void."""

from datetime import date, timedelta

from ..models import Customer, Invoice, LineItem
from ..money import Money
from ..storage import InvoiceRepository

PAYMENT_TERMS_DAYS = 30


def create_invoice(repo: InvoiceRepository, invoice_id: int, customer: Customer, today: date) -> Invoice:
    """Start a draft invoice due after the standard payment terms."""
    inv = Invoice(invoice_id, customer, today, today + timedelta(days=PAYMENT_TERMS_DAYS))
    repo.save_invoice(inv)
    return inv


def add_line_item(invoice: Invoice, description: str, unit_price: Money, quantity: int = 1) -> None:
    if invoice.status != "draft":
        raise ValueError("only draft invoices can change")
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    invoice.lines.append(LineItem(description, unit_price, quantity))


def finalize_invoice(repo: InvoiceRepository, invoice_id: int) -> Invoice:
    """Lock a draft so it can be sent and paid."""
    inv = repo.get_invoice(invoice_id)
    if not inv.lines:
        raise ValueError("cannot finalize an empty invoice")
    inv.status = "open"
    repo.save_invoice(inv)
    return inv


def void_invoice(repo: InvoiceRepository, invoice_id: int) -> None:
    """Cancel an unpaid invoice. Paid invoices must be refunded instead."""
    inv = repo.get_invoice(invoice_id)
    if inv.status == "paid":
        raise ValueError("refund a paid invoice instead of voiding it")
    inv.status = "void"
    repo.save_invoice(inv)
''',
    "ledgerly/billing/payments.py": '''"""Recording customer payments."""

from ..money import Money
from ..storage import InvoiceRepository


def outstanding_balance(repo: InvoiceRepository, invoice_id: int) -> Money:
    """What the customer still owes on an invoice."""
    inv = repo.get_invoice(invoice_id)
    total = inv.total()
    return Money(total.minor - inv.paid.minor, total.currency)


def record_payment(repo: InvoiceRepository, invoice_id: int, amount: Money) -> str:
    """Apply a payment; marks the invoice paid once nothing is outstanding."""
    inv = repo.get_invoice(invoice_id)
    if inv.status != "open":
        raise ValueError("payments are only accepted on open invoices")
    inv.paid = inv.paid + amount
    if outstanding_balance(repo, invoice_id).minor <= 0:
        inv.status = "paid"
    repo.save_invoice(inv)
    return inv.status
''',
    "ledgerly/notify/__init__.py": "",
    "ledgerly/notify/email.py": '''"""Outgoing email."""

import smtplib
from email.message import EmailMessage

TEMPLATES = {
    "invoice": "Hello {name}, your invoice #{invoice_id} for {amount} is attached.",
    "overdue": "Hello {name}, invoice #{invoice_id} was due on {due_on}. Please pay {amount}.",
}


def render_template(kind: str, **fields: str) -> str:
    """Fill a plain-text template; unknown kinds raise KeyError."""
    return TEMPLATES[kind].format(**fields)


class EmailClient:
    def __init__(self, host: str, sender: str = "billing@ledgerly.example") -> None:
        self.host, self.sender = host, sender

    def send_email(self, to: str, subject: str, body: str) -> None:
        """Deliver one message through the configured SMTP relay."""
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject
        msg.set_content(body)
        with smtplib.SMTP(self.host) as smtp:
            smtp.send_message(msg)
''',
    "ledgerly/reports.py": '''"""Finance reports."""

import csv
import io
from collections import defaultdict
from datetime import date

from .storage import InvoiceRepository


def monthly_revenue(repo: InvoiceRepository) -> dict[str, int]:
    """Paid revenue in minor units grouped by YYYY-MM of the issue date."""
    totals: dict[str, int] = defaultdict(int)
    for inv in repo.list_invoices("paid"):
        totals[inv.issued_on.strftime("%Y-%m")] += inv.total().minor
    return dict(totals)


def aging_report(repo: InvoiceRepository, today: date) -> dict[str, int]:
    """Count open invoices by how many days past due they are."""
    buckets = {"current": 0, "1-30": 0, "31-60": 0, "60+": 0}
    for inv in repo.list_invoices("open"):
        late = (today - inv.due_on).days
        key = "current" if late <= 0 else "1-30" if late <= 30 else "31-60" if late <= 60 else "60+"
        buckets[key] += 1
    return buckets


def export_csv(repo: InvoiceRepository) -> str:
    """All invoices as CSV for spreadsheets."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["invoice_id", "customer", "status", "total_minor"])
    for inv in repo.list_invoices():
        writer.writerow([inv.invoice_id, inv.customer.name, inv.status, inv.total().minor])
    return out.getvalue()
''',
    "ledgerly/ratelimit.py": '''"""Token bucket used to throttle login attempts and API calls."""

import time


class TokenBucket:
    def __init__(self, capacity: int, refill_per_second: float) -> None:
        self.capacity = capacity
        self.refill_per_second = refill_per_second
        self.tokens = float(capacity)
        self.updated = time.monotonic()

    def allow(self, cost: float = 1.0) -> bool:
        """Spend tokens if available; refills continuously over time."""
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.refill_per_second)
        self.updated = now
        if self.tokens >= cost:
            self.tokens -= cost
            return True
        return False
''',
    "ledgerly/api.py": '''"""HTTP-style handlers (framework-free so they are easy to test)."""

from datetime import date

from .auth.passwords import verify_password
from .auth.permissions import require_role
from .auth.sessions import SessionStore
from .billing.invoices import create_invoice, finalize_invoice
from .billing.payments import record_payment
from .money import Money, to_minor_units
from .ratelimit import TokenBucket
from .storage import InvoiceRepository

LOGIN_LIMIT = TokenBucket(capacity=5, refill_per_second=0.1)
# Placeholder fixture credential for tests; not a real secret.
DEMO_PASSWORD_HASH = "310000$00$00"


def handle_login(sessions: SessionStore, user_id: int, password: str, stored_hash: str) -> dict:
    """Check the password under a rate limit and start a session."""
    if not LOGIN_LIMIT.allow():
        return {"status": 429, "error": "too many attempts"}
    if not verify_password(password, stored_hash):
        return {"status": 401, "error": "wrong credentials"}
    return {"status": 200, "token": sessions.create_session(user_id)}


def handle_create_invoice(repo: InvoiceRepository, role: str, invoice_id: int, customer) -> dict:
    require_role(role, "accountant")
    inv = create_invoice(repo, invoice_id, customer, date.today())
    return {"status": 201, "invoice_id": inv.invoice_id}


def handle_finalize(repo: InvoiceRepository, role: str, invoice_id: int) -> dict:
    require_role(role, "accountant")
    finalize_invoice(repo, invoice_id)
    return {"status": 200}


def handle_pay(repo: InvoiceRepository, invoice_id: int, amount: str, currency: str = "INR") -> dict:
    """Parse the amount and record a payment against an invoice."""
    status = record_payment(repo, invoice_id, Money(to_minor_units(amount, currency), currency))
    return {"status": 200, "invoice_status": status}
''',
    "ledgerly/cli.py": '''"""Command line entry point."""

import sys

from .config import load_settings
from .reports import export_csv
from .storage import InvoiceRepository


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    settings = load_settings()
    if args[:1] == ["export"]:
        print(export_csv(InvoiceRepository()))
        return 0
    print(f"ledgerly using {settings.database_url}")
    return 0
''',
    "tests/test_money.py": '''from ledgerly.money import Money, to_minor_units


def test_parse_minor_units():
    assert to_minor_units("12.50") == 1250


def test_add_same_currency():
    assert (Money(100) + Money(50)).minor == 150
''',
    "web/package.json": '{"name": "ledgerly-web", "private": true, "type": "module"}\n',
    "web/src/utils/format.ts": '''/** Format minor units as a localized currency string. */
export function formatMoney(minor: number, currency = "INR"): string {
  return new Intl.NumberFormat("en-IN", { style: "currency", currency }).format(minor / 100);
}

/** Parse user input like "1,250.50" into minor units. */
export function parseAmount(input: string): number {
  const clean = input.replace(/[^0-9.]/g, "");
  return Math.round(parseFloat(clean) * 100);
}
''',
    "web/src/utils/dates.ts": '''/** Whole days between the due date and today (0 when not late). */
export function daysOverdue(due: string, today: Date = new Date()): number {
  const diff = today.getTime() - new Date(due).getTime();
  return Math.max(0, Math.floor(diff / 86_400_000));
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-IN");
}
''',
    "web/src/api/client.ts": '''import { parseAmount } from "../utils/format";

export interface InvoiceRow {
  id: number;
  customer: string;
  status: "draft" | "open" | "paid" | "void";
  totalMinor: number;
  dueOn: string;
}

/** Thin wrapper around the Ledgerly HTTP API. */
export class ApiClient {
  constructor(private baseUrl: string, private token?: string) {}

  private headers(): Record<string, string> {
    return this.token ? { Authorization: `Bearer ${this.token}` } : {};
  }

  async fetchInvoices(): Promise<InvoiceRow[]> {
    const res = await fetch(`${this.baseUrl}/invoices`, { headers: this.headers() });
    if (!res.ok) throw new Error(`invoices failed: ${res.status}`);
    return res.json();
  }

  /** Send a payment for an invoice; the amount comes from a text field. */
  async payInvoice(id: number, amountText: string): Promise<void> {
    const minor = parseAmount(amountText);
    await fetch(`${this.baseUrl}/invoices/${id}/pay`, {
      method: "POST",
      headers: { ...this.headers(), "Content-Type": "application/json" },
      body: JSON.stringify({ minor }),
    });
  }

  async login(user: string, password: string): Promise<string> {
    const res = await fetch(`${this.baseUrl}/login`, { method: "POST", body: JSON.stringify({ user, password }) });
    const data = await res.json();
    this.token = data.token;
    return data.token;
  }
}
''',
    "web/src/state/session.ts": '''import { ApiClient } from "../api/client";

/** Keeps the signed-in user's token in memory only. */
export class SessionState {
  private token: string | null = null;

  constructor(private api: ApiClient) {}

  async signIn(user: string, password: string): Promise<boolean> {
    this.token = await this.api.login(user, password);
    return this.isSignedIn();
  }

  signOut(): void {
    this.token = null;
  }

  isSignedIn(): boolean {
    return this.token !== null;
  }
}
''',
    "web/src/components/InvoiceTable.ts": '''import { formatMoney } from "../utils/format";
import { daysOverdue, formatDate } from "../utils/dates";
import type { InvoiceRow } from "../api/client";

/** Overdue invoices first, then by due date. */
export function sortInvoices(rows: InvoiceRow[], today: Date = new Date()): InvoiceRow[] {
  return [...rows].sort((a, b) => daysOverdue(b.dueOn, today) - daysOverdue(a.dueOn, today) || a.dueOn.localeCompare(b.dueOn));
}

/** Render invoices as table rows (plain DOM, no framework). */
export function renderInvoiceTable(rows: InvoiceRow[], target: HTMLElement): void {
  target.replaceChildren();
  for (const row of sortInvoices(rows)) {
    const tr = document.createElement("tr");
    for (const text of [String(row.id), row.customer, row.status, formatMoney(row.totalMinor), formatDate(row.dueOn)]) {
      const td = document.createElement("td");
      td.textContent = text;
      tr.appendChild(td);
    }
    target.appendChild(tr);
  }
}
''',
}

V2: dict[str, str] = {
    "ledgerly/billing/payments.py": '''"""Recording customer payments and refunds."""

from ..money import Money
from ..storage import InvoiceRepository


def outstanding_balance(repo: InvoiceRepository, invoice_id: int) -> Money:
    """What the customer still owes on an invoice."""
    inv = repo.get_invoice(invoice_id)
    total = inv.total()
    return Money(total.minor - inv.paid.minor, total.currency)


def record_payment(repo: InvoiceRepository, invoice_id: int, amount: Money) -> str:
    """Apply a payment; marks the invoice paid once nothing is outstanding."""
    inv = repo.get_invoice(invoice_id)
    if inv.status != "open":
        raise ValueError("payments are only accepted on open invoices")
    inv.paid = inv.paid + amount
    if outstanding_balance(repo, invoice_id).minor <= 0:
        inv.status = "paid"
    repo.save_invoice(inv)
    return inv.status


def refund_payment(repo: InvoiceRepository, invoice_id: int, amount: Money) -> Money:
    """Give money back on a paid invoice; reopens it if the refund leaves a balance."""
    inv = repo.get_invoice(invoice_id)
    if inv.status != "paid":
        raise ValueError("only paid invoices can be refunded")
    if amount.minor <= 0 or amount.minor > inv.paid.minor:
        raise ValueError("refund must be positive and no more than what was paid")
    inv.paid = Money(inv.paid.minor - amount.minor, inv.paid.currency)
    if outstanding_balance(repo, invoice_id).minor > 0:
        inv.status = "open"
    repo.save_invoice(inv)
    return inv.paid
''',
    "ledgerly/fx.py": '''"""Currency conversion with a fixed daily rate table."""

from .money import MINOR_UNITS, Money

# Units of the quote currency per 1 unit of the base currency (sample values).
DAILY_RATES = {("USD", "INR"): 83.2, ("EUR", "INR"): 90.1, ("INR", "USD"): 0.012}


class MissingRate(LookupError):
    pass


def exchange_rate(base: str, quote: str) -> float:
    """Rate from base to quote; the inverse pair is used when only it is known."""
    if base == quote:
        return 1.0
    if (base, quote) in DAILY_RATES:
        return DAILY_RATES[(base, quote)]
    if (quote, base) in DAILY_RATES:
        return 1 / DAILY_RATES[(quote, base)]
    raise MissingRate(f"no rate for {base}->{quote}")


def convert(amount: Money, to_currency: str) -> Money:
    """Convert between currencies, respecting each currency's minor units."""
    rate = exchange_rate(amount.currency, to_currency)
    major = amount.minor / MINOR_UNITS[amount.currency]
    return Money(int(major * rate * MINOR_UNITS[to_currency] + 0.5), to_currency)
''',
    "ledgerly/billing/reminders.py": '''"""Overdue invoice reminders."""

from datetime import date

from ..config import Settings
from ..money import format_amount
from ..notify.email import EmailClient, render_template
from ..storage import InvoiceRepository
from .payments import outstanding_balance


def overdue_invoices(repo: InvoiceRepository, today: date, grace_days: int) -> list:
    """Open invoices more than `grace_days` past their due date."""
    return [inv for inv in repo.list_invoices("open") if (today - inv.due_on).days > grace_days]


def send_overdue_reminders(repo: InvoiceRepository, mailer: EmailClient, settings: Settings, today: date) -> int:
    """Email every customer with an overdue invoice; returns how many emails were sent."""
    sent = 0
    for inv in overdue_invoices(repo, today, settings.reminder_after_days):
        body = render_template(
            "overdue", name=inv.customer.name, invoice_id=str(inv.invoice_id),
            due_on=inv.due_on.isoformat(), amount=format_amount(outstanding_balance(repo, inv.invoice_id)),
        )
        mailer.send_email(inv.customer.email, f"Invoice #{inv.invoice_id} is overdue", body)
        sent += 1
    return sent
''',
}

V3: dict[str, str] = {
    "ledgerly/reports.py": '''"""Finance reports."""

import csv
import io
from collections import defaultdict
from datetime import date

from .storage import InvoiceRepository

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\\t", "\\r")


def monthly_revenue(repo: InvoiceRepository) -> dict[str, int]:
    """Paid revenue in minor units grouped by YYYY-MM of the issue date."""
    totals: dict[str, int] = defaultdict(int)
    for inv in repo.list_invoices("paid"):
        totals[inv.issued_on.strftime("%Y-%m")] += inv.total().minor
    return dict(totals)


def aging_report(repo: InvoiceRepository, today: date) -> dict[str, int]:
    """Count open invoices by how many days past due they are."""
    buckets = {"current": 0, "1-30": 0, "31-60": 0, "60+": 0}
    for inv in repo.list_invoices("open"):
        late = (today - inv.due_on).days
        key = "current" if late <= 0 else "1-30" if late <= 30 else "31-60" if late <= 60 else "60+"
        buckets[key] += 1
    return buckets


def safe_cell(value: object) -> str:
    """Neutralise spreadsheet formulas (CSV injection) by prefixing a quote."""
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def export_csv(repo: InvoiceRepository) -> str:
    """All invoices as CSV for spreadsheets, with formula-looking cells escaped."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["invoice_id", "customer", "status", "total_minor"])
    for inv in repo.list_invoices():
        writer.writerow([inv.invoice_id, safe_cell(inv.customer.name), inv.status, inv.total().minor])
    return out.getvalue()
''',
}
V3_RENAMES = {"web/src/utils/format.ts": "web/src/utils/money.ts"}
V3_DELETES = ["SCRATCH.md"]
V3_EDITS = {  # files whose import path changes with the rename
    "web/src/api/client.ts": ('from "../utils/format"', 'from "../utils/money"'),
    "web/src/components/InvoiceTable.ts": ('from "../utils/format"', 'from "../utils/money"'),
}


def make(dest: Path) -> Path:
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    git(dest, "init", "-q", "-b", "main", date="2026-02-01T09:00:00")
    write(dest, V1)
    git(dest, "add", "-A", date="2026-02-01T09:00:00")
    git(dest, "commit", "-q", "-m", "Ledgerly: invoices, payments, auth, reports and web client", date="2026-02-01T09:00:00")
    write(dest, V2)
    git(dest, "add", "-A", date="2026-02-08T09:00:00")
    git(dest, "commit", "-q", "-m", "Refunds, currency conversion and overdue reminders", date="2026-02-08T09:00:00")
    write(dest, V3)
    for old, new in V3_RENAMES.items():
        (dest / new).write_bytes((dest / old).read_bytes())
        (dest / old).unlink()
    for rel, (a, b) in V3_EDITS.items():
        p = dest / rel
        p.write_text(p.read_text(encoding="utf-8").replace(a, b), encoding="utf-8", newline="\n")
    for rel in V3_DELETES:
        (dest / rel).unlink()
    git(dest, "add", "-A", date="2026-02-15T09:00:00")
    git(dest, "commit", "-q", "-m", "Escape CSV formulas; rename format.ts to money.ts", date="2026-02-15T09:00:00")
    return dest
