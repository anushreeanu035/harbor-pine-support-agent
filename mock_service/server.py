"""Mock order service for the Harbor & Pine support agent.

This stands in for the real order/OMS API. The agent never reads store.db
directly: every order fact it states comes from an HTTP call to this service,
so swapping in the real API is a base-URL change plus a field mapping.

Run standalone:
    python3 mock_service/server.py --port 8111
Endpoints (all JSON, require header X-API-Key):
    GET /health
    GET /orders/{order_id}                 -> order + items + customer email
    GET /orders/{order_id}/shipment        -> shipment + events
    GET /orders/{order_id}/refunds         -> refund records
    GET /orders/{order_id}/refund-eligibility -> amount + rules
    GET /customers/{customer_id}/orders    -> recent order ids for that customer
    GET /customers/lookup?email=...        -> customer + recent orders by email
    GET /products/search?q=...&category=...
    GET /products/{sku}
    POST /refunds {"order_id","amount","reason","actor"} -> opens a refund request;
         the service itself refuses amounts above 150 USD unless actor is a supervisor.
Fault fixtures: ORD-1042 behaves like a dead upstream (503 on every call).
Send header `X-Simulate-Timeout: 1` to make any call hang past a 2s client timeout.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "..", "data", "store.db")
API_KEY = os.environ.get("ORDER_API_KEY", "dev-key-local")
DEAD_UPSTREAM_ORDERS = {"ORD-1042"}
REFUND_THRESHOLD = 150.0

_lock = threading.Lock()


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def get_order(oid):
    with _lock, db() as con:
        o = con.execute(
            """SELECT o.*, c.name AS customer_name, c.email AS customer_email
               FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.id = ?""",
            (oid,),
        ).fetchone()
        if not o:
            return None
        items = rows(con.execute(
            """SELECT i.sku, i.qty, i.unit_price, p.name, p.category, p.final_sale
               FROM order_items i LEFT JOIN products p ON p.sku = i.sku
               WHERE i.order_id = ?""",
            (oid,),
        ))
        out = dict(o)
        out["items"] = items
        return out


def get_shipment(oid):
    with _lock, db() as con:
        s = con.execute("SELECT * FROM shipments WHERE order_id = ?", (oid,)).fetchone()
        if not s:
            return None
        events = rows(con.execute(
            "SELECT ts, code, description FROM shipment_events WHERE order_id = ? ORDER BY ts",
            (oid,),
        ))
        out = dict(s)
        out["events"] = events
        return out


def get_refunds(oid):
    with _lock, db() as con:
        return rows(con.execute("SELECT * FROM refunds WHERE order_id = ?", (oid,)))


def refund_eligibility(oid):
    o = get_order(oid)
    if not o:
        return None
    shipment = get_shipment(oid)
    delivered_at = shipment.get("delivered_at") if shipment else None
    days_since = None
    if delivered_at:
        days_since = round((time.time() - time.mktime(time.strptime(delivered_at[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400, 1)
    final_sale = any(i.get("final_sale") for i in o["items"])
    return {
        "order_id": oid,
        "order_total": o["total"],
        "payment_method": o["payment_method"],
        "delivered_at": delivered_at,
        "days_since_delivery": days_since,
        "within_return_window": (days_since is not None and days_since <= 30),
        "contains_final_sale_item": final_sale,
        "max_self_service_refund": REFUND_THRESHOLD,
        "requires_human_approval": (
            o["total"] > REFUND_THRESHOLD
            or o["payment_method"] == "invoice"
            or (days_since is not None and days_since > 30)
        ),
        "open_refunds": get_refunds(oid),
    }


def search_products(q, category=None):
    with _lock, db() as con:
        sql = ("SELECT sku, name, category, price, material, weight_g, sizes, care, "
               "warranty_class, stock, returnable, final_sale, description FROM products")
        cond, args = [], []
        if q:
            like = f"%{q.lower()}%"
            cond.append("(lower(name) LIKE ? OR lower(description) LIKE ? OR lower(category) LIKE ? OR lower(sku) LIKE ?)")
            args += [like, like, like, like]
        if category:
            cond.append("lower(category) = ?")
            args.append(category.lower())
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY name LIMIT 100"
        return rows(con.execute(sql, args))


class Handler(BaseHTTPRequestHandler):
    server_version = "HP-OrderService/1.0"

    def log_message(self, fmt, *args):  # keep eval output clean
        if os.environ.get("ORDER_API_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _err(self, code, err, message, **extra):
        self._send(code, {"error": err, "message": message, **extra})

    def do_GET(self):
        if self.headers.get("X-Simulate-Timeout"):
            time.sleep(3.5)
            return self._err(504, "upstream_timeout", "Order service did not respond")
        if self.headers.get("X-API-Key") != API_KEY:
            return self._err(401, "unauthorized", "Missing or invalid X-API-Key")

        u = urlparse(self.path)
        parts = [p for p in u.path.split("/") if p]
        qs = parse_qs(u.query)

        if u.path == "/health":
            return self._send(200, {"status": "ok", "service": "order-service"})

        if len(parts) == 2 and parts[0] == "orders":
            oid = parts[1].upper()
            if oid in DEAD_UPSTREAM_ORDERS:
                return self._err(503, "upstream_unavailable",
                                 "Order service is unavailable, please retry later")
            o = get_order(oid)
            if not o:
                return self._err(404, "order_not_found", f"No order {oid}")
            o.pop("customer_name", None)
            return self._send(200, o)

        if len(parts) == 3 and parts[0] == "orders":
            oid = parts[1].upper()
            if oid in DEAD_UPSTREAM_ORDERS:
                return self._err(503, "upstream_unavailable",
                                 "Order service is unavailable, please retry later")
            if not get_order(oid):
                return self._err(404, "order_not_found", f"No order {oid}")
            if parts[2] == "shipment":
                s = get_shipment(oid)
                if not s:
                    return self._err(404, "shipment_not_found",
                                     f"Order {oid} has no shipment yet")
                return self._send(200, s)
            if parts[2] == "refunds":
                return self._send(200, {"order_id": oid, "refunds": get_refunds(oid)})
            if parts[2] == "refund-eligibility":
                return self._send(200, refund_eligibility(oid))

        if len(parts) == 2 and parts[0] == "customers" and parts[1] == "lookup":
            email = (qs.get("email") or [""])[0].strip().lower()
            if not email:
                return self._err(400, "missing_email", "email query parameter required")
            with _lock, db() as con:
                c = con.execute("SELECT * FROM customers WHERE lower(email) = ?", (email,)).fetchone()
                if not c:
                    return self._err(404, "customer_not_found", "No customer with that email")
                rs = rows(con.execute(
                    "SELECT id, status, placed_at, total FROM orders WHERE customer_id = ? ORDER BY placed_at DESC",
                    (c["id"],)))
            return self._send(200, {"customer": dict(c), "orders": rs})

        if len(parts) == 3 and parts[0] == "customers" and parts[2] == "orders":
            cid = parts[1].upper()
            with _lock, db() as con:
                rs = rows(con.execute(
                    "SELECT id, status, placed_at, total FROM orders WHERE customer_id = ? ORDER BY placed_at DESC",
                    (cid,)))
            if not rs:
                return self._err(404, "customer_not_found", f"No customer {cid}")
            return self._send(200, {"customer_id": cid, "orders": rs})

        if len(parts) == 2 and parts[0] == "products" and parts[1] == "search":
            q = (qs.get("q") or [""])[0]
            cat = (qs.get("category") or [None])[0]
            return self._send(200, {"query": q, "results": search_products(q, cat)})

        if len(parts) == 2 and parts[0] == "products":
            sku = parts[1].upper()
            with _lock, db() as con:
                r = con.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
            if not r:
                return self._err(404, "product_not_found", f"No product {sku}")
            return self._send(200, dict(r))

        return self._err(404, "not_found", f"No route {u.path}")

    def do_POST(self):
        if self.headers.get("X-API-Key") != API_KEY:
            return self._err(401, "unauthorized", "Missing or invalid X-API-Key")
        u = urlparse(self.path)
        if u.path != "/refunds":
            return self._err(404, "not_found", f"No route {u.path}")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            oid = str(payload["order_id"]).upper()
            amount = float(payload["amount"])
            reason = str(payload.get("reason") or "customer request")
            actor = str(payload.get("actor") or "agent")
        except (KeyError, ValueError, json.JSONDecodeError) as e:
            return self._err(400, "bad_request", f"invalid refund payload: {e}")
        if not get_order(oid):
            return self._err(404, "order_not_found", f"No order {oid}")
        if amount <= 0:
            return self._err(400, "bad_request", "amount must be positive")
        if amount > REFUND_THRESHOLD and actor != "supervisor":
            return self._err(
                409, "approval_required",
                f"Refunds above {REFUND_THRESHOLD:.0f} USD need supervisor approval; "
                f"agent may not open this refund",
                max_self_service_refund=REFUND_THRESHOLD)
        with _lock, db() as con:
            n = con.execute("SELECT COUNT(*) FROM refunds").fetchone()[0]
        rid = f"REF-{6000 + n}"
        with _lock, db() as con:
            con.execute(
                "INSERT INTO refunds (id, order_id, amount, status, reason, created_at) VALUES (?,?,?,?,?,?)",
                (rid, oid, amount, "open", reason, time.strftime("%Y-%m-%dT%H:%M:%S")))
        return self._send(201, {"refund_id": rid, "order_id": oid, "amount": amount,
                                "status": "open"})


def make_server(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("ORDER_API_PORT", 8111)))
    args = ap.parse_args()
    if not os.path.exists(DB_PATH):
        sys.exit(f"missing {DB_PATH}; run python3 data/seed_db.py first")
    srv = make_server(args.port)
    print(f"order service on http://127.0.0.1:{srv.server_address[1]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
