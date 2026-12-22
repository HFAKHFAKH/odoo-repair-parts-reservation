"""Pure business logic for the repair module.

No Odoo imports here on purpose: every function below can be unit-tested
with a plain ``python3`` interpreter, without an Odoo server or database.
The Odoo models in ``models/`` are thin adapters around these functions.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

# ---------------------------------------------------------------------------
# Quote margin (parts + labour)
# ---------------------------------------------------------------------------


@dataclass
class QuoteLine:
    kind: str  # "part" or "labour"
    quantity: float
    unit_price: float  # selling price, excl. tax
    unit_cost: float  # purchase cost (part) or internal hourly cost (labour)
    discount_percent: float = 0.0

    @property
    def revenue(self) -> float:
        return self.quantity * self.unit_price * (1 - self.discount_percent / 100.0)

    @property
    def cost(self) -> float:
        return self.quantity * self.unit_cost

    @property
    def margin(self) -> float:
        return self.revenue - self.cost


@dataclass
class QuoteSummary:
    revenue_parts: float
    revenue_labour: float
    revenue_total: float
    cost_total: float
    margin_eur: float
    margin_percent: float  # margin / revenue * 100 (0 when revenue is 0)
    markup_percent: float  # margin / cost * 100 (0 when cost is 0)
    low_margin: bool
    negative_margin: bool


def summarise_quote(lines, low_margin_threshold_percent=20.0):
    """Aggregate quote lines and flag weak margins before sending."""
    revenue_parts = sum(l.revenue for l in lines if l.kind == "part")
    revenue_labour = sum(l.revenue for l in lines if l.kind == "labour")
    revenue_total = revenue_parts + revenue_labour
    cost_total = sum(l.cost for l in lines)
    margin = revenue_total - cost_total
    margin_percent = (margin / revenue_total * 100.0) if revenue_total else 0.0
    markup_percent = (margin / cost_total * 100.0) if cost_total else 0.0
    return QuoteSummary(
        revenue_parts=round(revenue_parts, 2),
        revenue_labour=round(revenue_labour, 2),
        revenue_total=round(revenue_total, 2),
        cost_total=round(cost_total, 2),
        margin_eur=round(margin, 2),
        margin_percent=round(margin_percent, 2),
        markup_percent=round(markup_percent, 2),
        low_margin=bool(revenue_total) and margin_percent < low_margin_threshold_percent,
        negative_margin=margin < 0,
    )


# ---------------------------------------------------------------------------
# Promised date: parts availability + workshop load
# ---------------------------------------------------------------------------


@dataclass
class PartNeed:
    product: str
    quantity_needed: float
    quantity_on_hand: float
    quantity_reserved_elsewhere: float = 0.0
    incoming_date: date | None = None  # next replenishment, if known
    supplier_lead_days: int | None = None  # fallback if no incoming date

    @property
    def quantity_available(self) -> float:
        return self.quantity_on_hand - self.quantity_reserved_elsewhere

    @property
    def in_stock(self) -> bool:
        return self.quantity_available >= self.quantity_needed


def parts_ready_date(parts, today):
    """Earliest date every part is available, or None if unknowable.

    A part short on stock with neither an incoming date nor a supplier
    lead time makes the whole promise unknowable: returning None is the
    honest answer, the UI must then show "date to confirm" instead of a
    made-up date.
    """
    ready = today
    for part in parts:
        if part.in_stock:
            continue
        if part.incoming_date is not None:
            candidate = max(part.incoming_date, today)
        elif part.supplier_lead_days is not None:
            candidate = today + timedelta(days=part.supplier_lead_days)
        else:
            return None
        ready = max(ready, candidate)
    return ready


def add_working_days(start, working_days):
    """Add whole working days (Mon-Fri) to ``start``.

    ``working_days == 0`` returns ``start`` moved forward to the next
    working day if it falls on a weekend.
    """
    current = start
    remaining = working_days
    while True:
        if current.weekday() < 5:  # Mon..Fri
            if remaining == 0:
                return current
            remaining -= 1
        current += timedelta(days=1)


@dataclass
class PromiseResult:
    promised_date: date | None
    parts_ready: date | None
    workshop_start: date | None
    queue_working_days: int
    repair_working_days: int
    unknown_parts: list = field(default_factory=list)


def promised_date(
    parts,
    today,
    queue_hours_ahead,
    repair_hours,
    workshop_hours_per_day=7.0,
):
    """Recalculate the promised date from stock and workshop load.

    The repair can only start once (a) all parts are ready and (b) the
    jobs already queued ahead of it are done. Queue and repair durations
    are converted to whole working days (rounded up: a half day of work
    still occupies that day for the customer promise).
    """
    if workshop_hours_per_day <= 0:
        raise ValueError("workshop_hours_per_day must be positive")
    unknown = [
        p.product
        for p in parts
        if not p.in_stock and p.incoming_date is None and p.supplier_lead_days is None
    ]
    ready = parts_ready_date(parts, today)
    queue_days = math.ceil(queue_hours_ahead / workshop_hours_per_day) if queue_hours_ahead > 0 else 0
    repair_days = max(1, math.ceil(repair_hours / workshop_hours_per_day)) if repair_hours > 0 else 1
    if ready is None:
        return PromiseResult(None, None, None, queue_days, repair_days, unknown)
    queue_done = add_working_days(today, queue_days)
    start = add_working_days(max(ready, queue_done), 0)
    # Repair occupies repair_days working days including its start day.
    promised = add_working_days(start, repair_days - 1)
    return PromiseResult(promised, ready, start, queue_days, repair_days, unknown)


# ---------------------------------------------------------------------------
# Temporary parts reservation
# ---------------------------------------------------------------------------


def reservation_expiry(accepted_at, ttl_hours=72):
    """A portal acceptance holds parts for ``ttl_hours`` (default 3 days)."""
    return accepted_at + timedelta(hours=ttl_hours)


def reservation_status(expires_at, now, consumed=False, released=False):
    if consumed:
        return "consumed"
    if released:
        return "released"
    return "expired" if now >= expires_at else "active"


def can_reserve(quantity_needed, quantity_on_hand, quantity_reserved_elsewhere):
    return quantity_needed <= quantity_on_hand - quantity_reserved_elsewhere


# ---------------------------------------------------------------------------
# Late alerts
# ---------------------------------------------------------------------------


@dataclass
class Alert:
    level: str  # "ok" | "at_risk" | "late" | "critical"
    reasons: list = field(default_factory=list)


def late_alert(
    today,
    promised,
    state,
    parts_ready=None,
    reservation_expires_at=None,
    now=None,
    at_risk_window_days=2,
    critical_after_days=3,
):
    """Classify one repair order for the daily alert scan.

    Finished/cancelled orders never alert. An order is at risk when the
    promise is close and the parts are not ready yet, or when its parts
    reservation is about to expire unused.
    """
    if state in ("done", "cancelled"):
        return Alert("ok", [])
    reasons = []
    if promised is None:
        return Alert("at_risk", ["no promised date (parts availability unknown)"])
    days_left = (promised - today).days
    if days_left < 0:
        level = "critical" if -days_left >= critical_after_days else "late"
        reasons.append(f"promised date passed {-days_left} day(s) ago")
        return Alert(level, reasons)
    if days_left <= at_risk_window_days:
        if parts_ready is None or parts_ready > today:
            reasons.append("parts not ready and promised date is close")
        if state in ("draft", "diagnostic", "quoted"):
            reasons.append("quote not accepted yet and promised date is close")
    if reservation_expires_at is not None and now is not None:
        if now >= reservation_expires_at and state not in ("in_repair", "done"):
            reasons.append("parts reservation expired before repair started")
    if reasons:
        return Alert("at_risk", reasons)
    return Alert("ok", [])


# ---------------------------------------------------------------------------
# History by serial number
# ---------------------------------------------------------------------------


def serial_history(orders, serial_number):
    """Past orders for one serial number, oldest first.

    ``orders`` items are dicts with at least ``serial_number`` and
    ``date`` (a ``date``). Matching is case-insensitive and ignores
    surrounding spaces, because serials get typed by hand.
    """
    if not serial_number:
        return []
    needle = serial_number.strip().lower()
    matches = [
        o for o in orders if (o.get("serial_number") or "").strip().lower() == needle
    ]
    return sorted(matches, key=lambda o: o["date"])


def repeat_failure_count(orders, serial_number, within_days=365, today=None):
    """How many previous repairs this serial had in the last year."""
    today = today or date.today()
    history = serial_history(orders, serial_number)
    return sum(1 for o in history if 0 <= (today - o["date"]).days <= within_days)
