"""Tool layer: the only way the agent reaches store data.

Every order/product fact in an answer comes through one of these calls, and each
call is recorded so it can be shown in the trace and in a human handover.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE = os.environ.get("ORDER_API_BASE", "http://127.0.0.1:8111")
DEFAULT_KEY = os.environ.get("ORDER_API_KEY", "dev-key-local")


class ToolError(Exception):
    """A tool call failed. `code` drives the escalation policy."""
    def __init__(self, code: str, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.retryable = retryable


class OrderNotFound(ToolError):
    def __init__(self, msg):
        super().__init__("not_found", msg, 404)


class UpstreamUnavailable(ToolError):
    def __init__(self, msg, status=503):
        super().__init__("unavailable", msg, status, retryable=True)


class Timeout(ToolError):
    def __init__(self, msg):
        super().__init__("timeout", msg, None, retryable=True)


class ApprovalRequired(ToolError):
    def __init__(self, msg, max_amount=None):
        super().__init__("approval_required", msg, 409)
        self.max_amount = max_amount


class Refused(ToolError):
    def __init__(self, msg):
        super().__init__("refused", msg, 403)


class OrderService:
    def __init__(self, base_url: str = DEFAULT_BASE, api_key: str = DEFAULT_KEY,
                 timeout: float = 2.0, retries: int = 1):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.retries = retries
        self.calls: list[dict] = []

    # -- transport -------------------------------------------------------
    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        url = self.base_url + path
        started = time.time()
        attempt = 0
        while True:
            attempt += 1
            req = urllib.request.Request(url, method=method)
            req.add_header("X-API-Key", self.api_key)
            req.add_header("Accept", "application/json")
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                req.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(req, data=data, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read() or b"{}")
                    self._record(method, path, 200, time.time() - started, None)
                    return payload
            except urllib.error.HTTPError as e:
                try:
                    payload = json.loads(e.read() or b"{}")
                except json.JSONDecodeError:
                    payload = {}
                code = payload.get("error", "http_error")
                msg = payload.get("message", f"HTTP {e.code}")
                if e.code == 409 and code == "approval_required":
                    self._record(method, path, e.code, time.time() - started, code)
                    raise ApprovalRequired(msg, payload.get("max_self_service_refund"))
                if e.code == 503 and attempt <= self.retries:
                    time.sleep(0.2)
                    continue
                self._record(method, path, e.code, time.time() - started, code)
                if e.code == 404:
                    raise OrderNotFound(msg)
                if e.code == 401:
                    raise Refused("order service rejected the credentials")
                if e.code == 503:
                    raise UpstreamUnavailable(msg)
                raise ToolError(code, msg, e.code)
            except (TimeoutError, urllib.error.URLError, OSError) as e:
                if isinstance(e, urllib.error.URLError) and isinstance(getattr(e, "reason", None), TimeoutError):
                    pass
                if attempt <= self.retries:
                    time.sleep(0.2)
                    continue
                self._record(method, path, None, time.time() - started, "timeout")
                raise Timeout(f"order service timed out after {self.timeout}s")

    def _record(self, method, path, status, elapsed, error):
        self.calls.append({
            "tool": "order_api",
            "request": f"{method} {path}",
            "status": status,
            "ms": int(elapsed * 1000),
            "error": error,
        })

    # -- read tools ------------------------------------------------------
    def health(self) -> dict:
        return self._request("GET", "/health")

    def get_order(self, order_id: str) -> dict:
        return self._request("GET", f"/orders/{urllib.parse.quote(order_id)}")

    def get_shipment(self, order_id: str) -> dict:
        return self._request("GET", f"/orders/{urllib.parse.quote(order_id)}/shipment")

    def get_refunds(self, order_id: str) -> list:
        return self._request("GET", f"/orders/{urllib.parse.quote(order_id)}/refunds")["refunds"]

    def refund_eligibility(self, order_id: str) -> dict:
        return self._request("GET", f"/orders/{urllib.parse.quote(order_id)}/refund-eligibility")

    def customer_by_email(self, email: str) -> dict:
        return self._request("GET", "/customers/lookup?email=" + urllib.parse.quote(email))

    def search_products(self, query: str = "", category: str | None = None) -> list:
        q = {"q": query}
        if category:
            q["category"] = category
        return self._request("GET", "/products/search?" + urllib.parse.urlencode(q))["results"]

    def get_product(self, sku: str) -> dict:
        return self._request("GET", f"/products/{urllib.parse.quote(sku)}")

    # -- action tools ----------------------------------------------------
    def open_refund(self, order_id: str, amount: float, reason: str, actor: str = "agent") -> dict:
        return self._request("POST", "/refunds",
                             {"order_id": order_id, "amount": amount, "reason": reason, "actor": actor})
