"""Generate deterministic seed data for the demo dbt project.

Run from the repository root:  python scripts/generate_seeds.py
"""
import csv
import random
from datetime import date, timedelta
from pathlib import Path

SEEDS = Path(__file__).resolve().parent.parent / "demo_dbt" / "seeds"
FIRST = ["Alice", "Bruno", "Chloé", "David", "Emma", "Farid", "Gabriel", "Hana", "Inès", "Jules",
         "Karim", "Léa", "Malik", "Nina", "Oscar", "Paul", "Quentin", "Rose", "Sami", "Théo"]
LAST = ["Martin", "Bernard", "Dubois", "Thomas", "Robert", "Richard", "Petit", "Durand", "Leroy", "Moreau"]
STATUSES = ["placed", "shipped", "completed", "completed", "completed", "returned"]
METHODS = ["credit_card", "credit_card", "bank_transfer", "gift_card", "paypal"]


def main() -> None:
    rng = random.Random(42)
    SEEDS.mkdir(parents=True, exist_ok=True)

    with open(SEEDS / "raw_customers.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "first_name", "last_name", "email"])
        for i in range(1, 101):
            fn, ln = rng.choice(FIRST), rng.choice(LAST)
            w.writerow([i, fn, ln, f"{fn.lower()}.{ln.lower()}{i}@example.com"])

    start = date(2026, 1, 1)
    with open(SEEDS / "raw_orders.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "customer_id", "order_date", "status"])
        for i in range(1, 301):
            d = start + timedelta(days=rng.randint(0, 300))
            w.writerow([i, rng.randint(1, 100), d.isoformat(), rng.choice(STATUSES)])

    with open(SEEDS / "raw_payments.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "order_id", "payment_method", "amount"])
        pid = 1
        for order_id in range(1, 301):
            for _ in range(rng.choice([1, 1, 1, 2])):
                w.writerow([pid, order_id, rng.choice(METHODS), rng.randint(500, 25000)])
                pid += 1


if __name__ == "__main__":
    main()
