"""Seeded synthetic shop data: customers, orders, payments, and a CDC-style feed.

Nothing here is a real person or a real order. The seed is fixed so a break of the
pipeline is the same on every machine. Daily counts are small on purpose (tens of
orders, not tens of thousands) so DuckDB builds in seconds; weekends are quieter
than weekdays, which is the shape the volume check compares against.

    python demo_shop/generate.py
    python demo_shop/generate.py --seed 7 --out /tmp/shop
"""
from __future__ import annotations

import argparse
import csv
import json
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SEED = 20261128
AS_OF = date(2026, 11, 27)  # Friday
N_DAYS = 21
N_CUSTOMERS = 30
FIRST = ("Amina", "Bao", "Chiara", "Diego", "Elena", "Farid", "Greta", "Hiro", "Imani", "Jules")
LAST = ("Adler", "Berg", "Costa", "Dutta", "Ellis", "Farouk", "Gomez", "Hansen", "Ibarra", "Jensen")
STATUSES = ("completed", "completed", "completed", "completed", "shipped", "placed", "returned")
METHODS = ("card", "paypal", "bank_transfer", "gift_card")

ROOT = Path(__file__).resolve().parent


def _day_rng(seed: int, day: date) -> random.Random:
    return random.Random(f"{seed}:{day.isoformat()}")


def _orders_on(rng: random.Random, day: date) -> int:
    if day.weekday() >= 5:
        return rng.randint(8, 12)
    return rng.randint(22, 28)


def generate(seed: int = SEED, today_scale: float = 1.0) -> dict[str, Any]:
    """Return CSV rows. `today_scale` shrinks the as-of day only.

    Skipped orders are never written, and CDC lsns are assigned only to rows that
    are written, so a quiet day stays contiguous. History for the volume check is
    the unscaled counts of the earlier days.
    """
    customers = []
    for i in range(1, N_CUSTOMERS + 1):
        customers.append({
            "id": str(i),
            "first_name": FIRST[(i - 1) % len(FIRST)],
            "last_name": LAST[(i * 3) % len(LAST)],
            "email": f"customer{i}@example.com",
            "created_at": (AS_OF - timedelta(days=120 - i)).isoformat(),
        })

    orders: list[dict[str, str]] = []
    cdc: list[dict[str, str]] = []
    daily: list[tuple[date, int]] = []
    order_id = 0
    lsn = 0
    start = AS_OF - timedelta(days=N_DAYS - 1)

    for offset in range(N_DAYS):
        day = start + timedelta(days=offset)
        rng = _day_rng(seed, day)
        n = _orders_on(rng, day)
        daily.append((day, n))
        keep = n
        if day == AS_OF and today_scale < 1:
            keep = max(1, int(round(n * today_scale)))
        for j in range(n):
            order_id += 1
            if j >= keep:
                continue
            status = rng.choice(STATUSES)
            amount = rng.randint(800, 25000)
            customer_id = rng.randint(1, N_CUSTOMERS)
            orders.append({
                "id": str(order_id),
                "customer_id": str(customer_id),
                "order_date": day.isoformat(),
                "status": status,
                "amount_cents": str(amount),
            })
            lsn += 1
            emitted = datetime(day.year, day.month, day.day, 8, tzinfo=timezone.utc) + timedelta(seconds=lsn)
            cdc.append({
                "lsn": str(lsn),
                "op": "I",
                "emitted_at": emitted.isoformat(),
                "order_id": str(order_id),
                "customer_id": str(customer_id),
                "status": status,
                "amount_cents": str(amount),
            })

    # Every third order is paid in two parts, so a join without aggregation fans out.
    payments: list[dict[str, str]] = []
    payment_id = 0
    rng_pay = random.Random(f"{seed}:payments")
    for order in orders:
        amount = int(order["amount_cents"])
        parts = 2 if int(order["id"]) % 3 == 0 else 1
        split = [amount // parts] * parts
        split[-1] += amount - sum(split)
        for part in split:
            payment_id += 1
            payments.append({
                "id": str(payment_id),
                "order_id": order["id"],
                "payment_method": rng_pay.choice(METHODS),
                "amount_cents": str(part),
            })

    # A few updates at the end of the feed, still contiguous lsns.
    updates = [o for o in orders if int(o["id"]) % 10 == 0]
    for order in updates:
        lsn += 1
        emitted = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 18, tzinfo=timezone.utc) + timedelta(seconds=lsn)
        cdc.append({
            "lsn": str(lsn),
            "op": "U",
            "emitted_at": emitted.isoformat(),
            "order_id": order["id"],
            "customer_id": order["customer_id"],
            "status": "completed",
            "amount_cents": order["amount_cents"],
        })

    history = []
    for day, n in daily:
        if day == AS_OF:
            continue
        at = datetime(day.year, day.month, day.day, 8, tzinfo=timezone.utc).isoformat()
        history.append({"v": n, "at": at, "flagged": False})

    return {
        "raw_customers": customers,
        "raw_orders": orders,
        "raw_payments": payments,
        "raw_cdc_orders": cdc,
        "_history": history,
        "_daily": daily,
    }


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def write(project: Path, seed: int = SEED, today_scale: float = 1.0) -> dict:
    """Write seeds and volume_history.json under a dbt project directory."""
    data = generate(seed, today_scale=today_scale)
    seeds = project / "seeds"
    for name in ("raw_customers", "raw_orders", "raw_payments", "raw_cdc_orders"):
        _write_csv(seeds / f"{name}.csv", data[name])
    history = {"row_count:orders_today": data["_history"]}
    (project / "volume_history.json").write_text(json.dumps(history, indent=2))
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description="Write synthetic shop seeds into a dbt project.")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--out", type=Path, default=ROOT)
    parser.add_argument("--today-scale", type=float, default=1.0)
    args = parser.parse_args()
    data = write(args.out, seed=args.seed, today_scale=args.today_scale)
    print(
        f"wrote {len(data['raw_customers'])} customers, {len(data['raw_orders'])} orders, "
        f"{len(data['raw_payments'])} payments, {len(data['raw_cdc_orders'])} cdc events to {args.out}"
    )


if __name__ == "__main__":
    main()
