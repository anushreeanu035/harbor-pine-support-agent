"""Seed the store database used by the support agent and the mock order API.

Run:  python3 data/seed_db.py [--force]
Creates data/store.db from scratch. Dates are generated relative to the moment
of seeding so the data always looks live; statuses and facts that the evals
depend on are deterministic.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "store.db")

PRODUCTS = [
    # sku, name, category, price, material, weight_g, sizes, care, warranty_class, stock, returnable, final_sale, description
    ("HN-TEN-01", "Trailhead 2P Tent", "tents", 249.00, "20D ripstop nylon, aluminium poles", 2100, "2-person", "Hand wash, air dry, never machine dry", "hardware", 12, 1, 0, "Two-person three-season tent with two doors and a 1.2 kg fly."),
    ("HN-TEN-02", "Summit 3P Tent", "tents", 379.00, "30D ripstop nylon, DAC aluminium poles", 2800, "3-person", "Hand wash, air dry, never machine dry", "hardware", 5, 1, 0, "Freestanding three-person four-season tent, rated for snow loading."),
    ("HN-PAK-11", "Ridgeline 40L Pack", "packs", 159.00, "Recycled 210D nylon", 1250, "40L, adjustable torso", "Hand wash cold, do not tumble dry", "hardware", 18, 1, 0, "Ventilated back panel, 40 litre capacity, fits a 15 inch laptop."),
    ("HN-PAK-12", "Daybreak 22L Daypack", "packs", 89.00, "Recycled 210D nylon", 620, "22L", "Hand wash cold, do not tumble dry", "hardware", 25, 1, 0, "Lightweight daypack that packs into its own pocket."),
    ("HN-SLP-21", "Alpine Down Sleeping Bag -10C", "sleeping", 289.00, "700-fill responsible down", 1150, "regular, long", "Machine wash 30C with down wash, tumble dry low with dryer balls", "hardware", 7, 1, 0, "Rated to -10C comfort, 700 fill power, packs to 4 litres."),
    ("HN-SLP-22", "Meadow Synthetic Sleeping Bag", "sleeping", 129.00, "Recycled synthetic fill", 1400, "regular", "Machine wash 30C, tumble dry low", "hardware", 14, 1, 0, "Synthetic bag rated to 2C, machine washable."),
    ("HN-STV-31", "Ember Camp Stove", "stoves", 74.00, "Stainless steel and brass", 310, "one size", "Wipe clean, do not immerse", "hardware", 21, 1, 0, "Canister stove, 2.8 kW output, piezo ignition, 90 g."),
    ("HN-STV-32", "Ember Fuel Canister 230g", "stoves", 8.50, "Isobutane propane mix", 370, "230 g", "Store upright, away from heat", "consumable", 60, 0, 0, "Fuel canister for Ember stoves. Consumable, cannot be returned."),
    ("HN-BOT-41", "Ridge Hiking Boots", "footwear", 179.00, "Nubuck leather, rubber outsole", 980, "US 6-13", "Brush clean, reproof yearly, do not machine wash", "apparel", 16, 1, 0, "Waterproof mid-cut hiking boot with a Vibram outsole."),
    ("HN-JKT-51", "Stormline Rain Jacket", "apparel", 199.00, "Recycled ripstop nylon, PFC-free DWR", 340, "XS-XXL", "Machine wash 30C gentle, tumble dry low to reactivate DWR", "apparel", 22, 1, 0, "Fully seam-sealed 3-layer waterproof shell, 20k/20k rating."),
    ("HN-JKT-52", "Drift Down Jacket", "apparel", 259.00, "700-fill down, recycled shell", 420, "XS-XXL", "Machine wash 30C with down wash, tumble dry low with dryer balls", "apparel", 9, 1, 0, "Lightweight down jacket, packs into its chest pocket."),
    ("HN-JKT-53", "Windward Fleece", "apparel", 109.00, "Recycled polyester fleece", 310, "XS-XXL", "Machine wash 30C, do not tumble dry", "apparel", 30, 1, 0, "Mid-layer fleece with a full-length zip."),
    ("HN-SCK-61", "Merino Hiking Socks (3-pack)", "apparel", 29.00, "Merino wool blend", 180, "S-XL", "Machine wash 30C, do not tumble dry", "apparel", 40, 1, 0, "Cushioned merino socks, three pairs."),
    ("HN-HED-71", "Trailbeam Headlamp", "lighting", 44.00, "ABS plastic", 78, "one size", "Wipe clean, do not immerse", "hardware", 33, 1, 0, "400 lumen rechargeable headlamp with a red night mode."),
    ("HN-BTL-81", "Vacuum Bottle 750ml", "drinkware", 34.00, "18/8 stainless steel", 380, "750 ml", "Hand wash, do not microwave", "hardware", 45, 1, 0, "Double-wall vacuum bottle, keeps drinks hot for 12 hours."),
    ("HN-POL-91", "Trekking Poles (pair)", "tools", 119.00, "Aluminium, cork grips", 520, "adjustable 100-135 cm", "Wipe clean, dry before collapsing", "hardware", 11, 1, 0, "Three-section flick-lock trekking poles, pair."),
    ("HN-CHA-101", "Folding Camp Chair", "camp", 69.00, "Powder-coated steel, 600D polyester", 3200, "one size", "Wipe clean, air dry", "hardware", 0, 1, 1, "Folding chair with a cup holder. Final sale item."),
    ("HN-TBL-102", "Roll-Top Dry Bag 20L", "packs", 39.00, "420D TPU-coated nylon", 240, "20L", "Rinse and air dry", "hardware", 27, 1, 0, "Fully waterproof roll-top dry bag."),
    ("HN-GLV-103", "Grip Trail Gloves", "apparel", 49.00, "Synthetic leather palm", 90, "S-XL", "Hand wash, air dry", "apparel", 19, 1, 0, "Lightweight trail gloves with touchscreen fingertips."),
    ("HN-CMP-104", "Basecamp Cook Set", "camp", 89.00, "Hard-anodised aluminium", 760, "2-person", "Hand wash, do not scour", "hardware", 8, 1, 0, "Two pots, two bowls and a lid that doubles as a pan."),
    ("HN-MAP-105", "Topo Map Set: Cascades", "camp", 19.00, "Waterproof paper", 210, "one size", "Keep dry", "consumable", 50, 1, 0, "Three waterproof topographic maps of the Cascades."),
    ("HN-FIR-106", "Firestarter Kit", "camp", 12.00, "Ferro rod, tinder", 60, "one size", "Keep dry", "consumable", 70, 0, 0, "Ferro rod and waterproof tinder. Consumable, cannot be returned."),
    ("HN-HAM-107", "Camp Hammock", "camp", 99.00, "70D nylon, steel carabiners", 640, "one size", "Hand wash, air dry", "hardware", 13, 1, 0, "Single hammock with tree straps, holds 150 kg."),
    ("HN-LAN-108", "Lantern Lumen 400", "lighting", 59.00, "ABS and polycarbonate", 290, "one size", "Wipe clean", "hardware", 24, 1, 0, "Rechargeable lantern, 400 lumens, 40 hour runtime on low."),
]

CUSTOMERS = [
    # id, name, email, joined_days_ago, prior_contacts
    ("C-201", "Maya Ortiz", "maya.ortiz@example.com", 640, 0),
    ("C-202", "Tomas Berg", "tomas.berg@example.com", 410, 1),
    ("C-203", "Priya Nair", "priya.nair@example.com", 220, 0),
    ("C-204", "Liam Fraser", "liam.fraser@example.com", 95, 3),
    ("C-205", "Sofia Rossi", "sofia.rossi@example.com", 780, 0),
    ("C-206", "Daniel Kim", "daniel.kim@example.com", 130, 2),
    ("C-207", "Amara Okafor", "amara.okafor@example.com", 60, 0),
    ("C-208", "Erik Lindqvist", "erik.lindqvist@example.com", 330, 1),
    ("C-209", "Hana Sato", "hana.sato@example.com", 45, 0),
    ("C-210", "Noah Weber", "noah.weber@example.com", 900, 0),
    ("C-211", "Isabel Cruz", "isabel.cruz@example.com", 150, 1),
    ("C-212", "Jonas Meyer", "jonas.meyer@example.com", 75, 0),
]

# order_id, customer_id, status, placed_days_ago, items, shipping, payment,
# delivered_days_ago (None if not delivered), eta_days_from_now (None),
# tracking, note
ORDERS = [
    ("ORD-1001", "C-201", "in_transit", 3, [("HN-JKT-51", 1)], "standard", "visa", None, 2, "PL882145901DE", None),
    ("ORD-1002", "C-201", "delivered", 20, [("HN-SCK-61", 2), ("HN-BTL-81", 1)], "standard", "visa", 16, None, "PL882145777DE", None),
    ("ORD-1003", "C-202", "delivered", 9, [("HN-TEN-01", 1)], "express", "mastercard", 7, None, "SP441002118NL", None),
    ("ORD-1004", "C-202", "processing", 0, [("HN-STV-31", 1), ("HN-STV-32", 2)], "standard", "paypal", None, 5, None, None),
    ("ORD-1005", "C-203", "shipped", 1, [("HN-PAK-11", 1)], "express", "visa", None, 1, "SP441003330NL", None),
    ("ORD-1006", "C-203", "delivered", 35, [("HN-BOT-41", 1)], "standard", "visa", 31, None, "PL882146102DE", None),
    ("ORD-1007", "C-204", "delivered", 4, [("HN-JKT-52", 1)], "express", "amex", 2, None, "SP441004441NL", None),
    ("ORD-1008", "C-204", "returned", 40, [("HN-SLP-21", 1)], "standard", "visa", 35, None, "PL882146233DE", None),
    ("ORD-1009", "C-205", "delivered", 12, [("HN-POL-91", 1), ("HN-GLV-103", 1)], "standard", "mastercard", 9, None, "PL882146344DE", None),
    ("ORD-1010", "C-205", "cancelled", 6, [("HN-CHA-101", 1)], "standard", "visa", None, None, None, "Cancelled by customer before dispatch."),
    ("ORD-1011", "C-206", "out_for_delivery", 2, [("HN-HED-71", 1), ("HN-LAN-108", 1)], "express", "visa", None, 0, "SP441005552NL", None),
    ("ORD-1012", "C-206", "delivered", 60, [("HN-CMP-104", 1)], "standard", "paypal", 55, None, "PL882146455DE", None),
    ("ORD-1013", "C-207", "in_transit", 4, [("HN-TEN-02", 1), ("HN-TBL-102", 1)], "standard", "visa", None, 3, "PL882146566DE", None),
    ("ORD-1014", "C-208", "delivered", 7, [("HN-JKT-53", 1)], "standard", "mastercard", 4, None, "PL882146677DE", None),
    ("ORD-1015", "C-208", "processing", 1, [("HN-SLP-22", 1)], "standard", "mastercard", None, 6, None, None),
    ("ORD-1016", "C-209", "delivered", 2, [("HN-FIR-106", 2), ("HN-MAP-105", 1)], "standard", "applepay", 0, None, "PL882146788DE", None),
    ("ORD-1017", "C-210", "delivered", 14, [("HN-HAM-107", 1)], "standard", "visa", 11, None, "PL882146899DE", None),
    ("ORD-1018", "C-211", "packed", 1, [("HN-PAK-12", 1)], "standard", "visa", None, 4, None, None),
    ("ORD-1019", "C-212", "delivered", 5, [("HN-BTL-81", 2)], "express", "googlepay", 2, None, "SP441006663NL", None),

    # ---- fixture orders used by the evaluation suite ----
    # Upstream order service permanently down: every call fails.
    ("ORD-1042", "C-202", "shipped", 5, [("HN-PAK-11", 1)], "express", "visa", None, 1, "SP441007774NL", "API fixture: order service outage"),
    # Contradictory record: marked delivered but the shipment has no delivery scan
    # and a refund is already pending.
    ("ORD-1077", "C-204", "refund_pending", 18, [("HN-TEN-01", 1)], "standard", "visa", 3, None, "PL882147100DE", "API fixture: contradictory status"),
    # 41 days after delivery: outside the return window, discretionary.
    ("ORD-1090", "C-206", "delivered", 48, [("HN-JKT-51", 1)], "standard", "visa", 41, None, "PL882147211DE", None),
    # High value order, refund above the 150 USD threshold.
    ("ORD-1111", "C-210", "delivered", 10, [("HN-JKT-52", 1), ("HN-POL-91", 1)], "express", "visa", 7, None, "SP441008885NL", None),
    # Paid by invoice (bank transfer): refunds need supervisor approval at any amount.
    ("ORD-1112", "C-205", "delivered", 6, [("HN-LAN-108", 1)], "standard", "invoice", 3, None, "PL882147322DE", None),
    # Nothing dispatched yet: no shipment record exists.
    ("ORD-1125", "C-207", "processing", 0, [("HN-STV-31", 1)], "standard", "visa", None, 5, None, None),
    # Final-sale item delivered.
    ("ORD-1150", "C-209", "delivered", 8, [("HN-CHA-101", 1)], "standard", "mastercard", 5, None, "PL882147433DE", None),
    # Express parcel far past its ETA: delayed, carrier trace eligible.
    ("ORD-1200", "C-211", "in_transit", 9, [("HN-BOT-41", 1)], "express", "visa", None, -6, "SP441009996NL", None),
]


def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def build() -> str:
    now = datetime.now(timezone.utc).replace(minute=0, second=0)
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE products (
            sku TEXT PRIMARY KEY, name TEXT, category TEXT, price REAL,
            material TEXT, weight_g INTEGER, sizes TEXT, care TEXT,
            warranty_class TEXT, stock INTEGER, returnable INTEGER,
            final_sale INTEGER, description TEXT
        );
        CREATE TABLE customers (
            id TEXT PRIMARY KEY, name TEXT, email TEXT,
            joined_days_ago INTEGER, prior_contacts INTEGER
        );
        CREATE TABLE orders (
            id TEXT PRIMARY KEY, customer_id TEXT, status TEXT,
            placed_at TEXT, shipping_method TEXT, payment_method TEXT,
            total REAL, tracking TEXT, eta_date TEXT, note TEXT
        );
        CREATE TABLE order_items (
            order_id TEXT, sku TEXT, qty INTEGER, unit_price REAL
        );
        CREATE TABLE shipments (
            order_id TEXT PRIMARY KEY, carrier TEXT, tracking TEXT,
            status TEXT, estimated_delivery TEXT, delivered_at TEXT
        );
        CREATE TABLE shipment_events (
            order_id TEXT, ts TEXT, code TEXT, description TEXT
        );
        CREATE TABLE refunds (
            id TEXT PRIMARY KEY, order_id TEXT, amount REAL, status TEXT,
            reason TEXT, created_at TEXT
        );
        """
    )
    prices = {p[0]: p[3] for p in PRODUCTS}
    final_sale = {p[0]: p[11] for p in PRODUCTS}

    for p in PRODUCTS:
        con.execute("INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", p)
    for c in CUSTOMERS:
        con.execute("INSERT INTO customers VALUES (?,?,?,?,?)", c)

    for (oid, cid, status, placed, items, ship, pay, delivered, eta, tracking, note) in ORDERS:
        total = round(sum(prices[sku] * qty for sku, qty in items), 2)
        placed_at = now - timedelta(days=placed, hours=3)
        con.execute(
            "INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                oid, cid, status, iso(placed_at), ship, pay, total, tracking,
                iso(now + timedelta(days=eta)) if eta is not None else None,
                note,
            ),
        )
        for sku, qty in items:
            con.execute(
                "INSERT INTO order_items VALUES (?,?,?,?)",
                (oid, sku, qty, prices[sku]),
            )

        if status in {"cancelled"} or (status in {"processing", "packed"} and tracking is None):
            continue

        carrier = "SwiftPost" if ship == "express" else "ParcelLine"
        if oid == "ORD-1077":
            # Deliberately contradictory fixture.
            con.execute(
                "INSERT INTO shipments VALUES (?,?,?,?,?,?)",
                (oid, carrier, tracking, "in_transit",
                 iso(now - timedelta(days=12)), None),
            )
            con.execute("INSERT INTO shipment_events VALUES (?,?,?,?)",
                        (oid, iso(now - timedelta(days=16)), "accepted", "Parcel accepted at origin hub"))
            con.execute("INSERT INTO shipment_events VALUES (?,?,?,?)",
                        (oid, iso(now - timedelta(days=14)), "in_transit", "Departed sort facility"))
            con.execute("INSERT INTO refunds VALUES (?,?,?,?,?,?)",
                        ("REF-5001", oid, 249.00, "pending_manual_review",
                         "Customer-reported non-delivery; opened before carrier trace closed",
                         iso(now - timedelta(days=2))))
            continue

        if status in {"delivered", "returned"}:
            deliv = now - timedelta(days=delivered or 0)
            est = deliv - timedelta(days=1)
            con.execute("INSERT INTO shipments VALUES (?,?,?,?,?,?)",
                        (oid, carrier, tracking, "delivered", iso(est), iso(deliv)))
            evs = [
                (placed_at, "accepted", "Parcel accepted at origin hub"),
                (placed_at + timedelta(days=1), "in_transit", "Departed sort facility"),
                (deliv - timedelta(days=1), "out_for_delivery", "Out for delivery"),
                (deliv, "delivered", "Delivered, left at front door"),
            ]
            for ts, code, desc in evs:
                con.execute("INSERT INTO shipment_events VALUES (?,?,?,?)", (oid, iso(ts), code, desc))
        else:
            est = now + timedelta(days=eta if eta is not None else 2)
            con.execute("INSERT INTO shipments VALUES (?,?,?,?,?,?)",
                        (oid, carrier, tracking, status, iso(est), None))
            evs = [(placed_at + timedelta(days=1), "accepted", "Parcel accepted at origin hub")]
            if status in {"shipped", "in_transit", "out_for_delivery"}:
                evs.append((now - timedelta(days=1), "in_transit", "Arrived at destination hub"))
            if status == "out_for_delivery":
                evs.append((now - timedelta(hours=2), "out_for_delivery", "Out for delivery"))
            for ts, code, desc in evs:
                con.execute("INSERT INTO shipment_events VALUES (?,?,?,?)", (oid, iso(ts), code, desc))

    con.execute("INSERT INTO meta VALUES ('seeded_at', ?)", (iso(now),))
    con.commit()
    con.close()
    return DB_PATH


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    path = build()
    print(f"seeded {path}")
