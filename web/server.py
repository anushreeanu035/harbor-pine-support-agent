"""Stdlib web front end: a chat window for the customer and a handover panel.

    python3 web/server.py --port 8080 --base-url http://127.0.0.1:8111 [--host 0.0.0.0]
    open http://127.0.0.1:8080

The browser gets one session per cookie; "/api/chat" and "/api/reset" are the
only endpoints the page uses.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from app.agent import Agent, Session  # noqa: E402
from app.tools import OrderService    # noqa: E402
from web import tickets               # noqa: E402

SESSIONS: dict[str, Session] = {}
LOCK = threading.Lock()
AGENT: Agent | None = None


class Handler(BaseHTTPRequestHandler):
    server_version = "HP-Support/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("WEB_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _cookie_session(self) -> tuple[str, Session]:
        raw = self.headers.get("Cookie") or ""
        sid = ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "hp_sid":
                sid = v
        if not sid or sid not in SESSIONS:
            sid = secrets.token_hex(8)
            with LOCK:
                SESSIONS[sid] = Session()
        return sid, SESSIONS[sid]

    def _json(self, code, payload, sid=None):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if sid:
            self.send_header("Set-Cookie", f"hp_sid={sid}; Path=/; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as fh:
                page = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if self.path in ("/tickets", "/tickets/"):
            with open(os.path.join(HERE, "tickets.html"), "rb") as fh:
                page = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if self.path == "/api/tickets":
            return self._json(200, {"tickets": tickets.all_tickets(), **tickets.counts()})
        if self.path == "/api/health":
            return self._json(200, {"ok": True, "orders": AGENT.svc.base_url})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        sid, session = self._cookie_session()
        if self.path == "/api/reset":
            with LOCK:
                SESSIONS[sid] = Session()
            return self._json(200, {"ok": True}, sid)
        if self.path == "/api/tickets/resolve":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, json.JSONDecodeError):
                return self._json(400, {"error": "invalid json"}, sid)
            out = tickets.resolve(str(payload.get("id") or ""), str(payload.get("note") or ""),
                                  actor=str(payload.get("actor") or "support"))
            if not out:
                return self._json(404, {"error": "no such ticket"}, sid)
            return self._json(200, {"ok": True, "ticket": out}, sid)
        if self.path != "/api/chat":
            return self._json(404, {"error": "not found"}, sid)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            message = str(payload.get("message") or "").strip()
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"error": "invalid json"}, sid)
        if not message:
            return self._json(400, {"error": "empty message"}, sid)
        turn = AGENT.handle(message, session)
        tr = turn.trace
        ticket = None
        if turn.kind == "escalate" and turn.handoff:
            history = [{"who": who, "text": text} for who, text in session.history][-6:]
            ticket = tickets.file_ticket(turn.handoff, message, sid, history)
        return self._json(200, {
            "kind": turn.kind,
            "reason": turn.reason,
            "text": turn.text,
            "confidence": turn.confidence,
            "citations": turn.citations,
            "handoff": turn.handoff,
            "ticket": ticket,
            "debug": {
                "intent": tr.get("route", {}).get("intent"),
                "checks": tr.get("checks", []),
                "tools": tr.get("tool_calls") or _tool_summary(tr),
            },
        }, sid)


def _tool_summary(tr):
    return []


def main():
    global AGENT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address; 0.0.0.0 inside a container so the platform can reach it")
    ap.add_argument("--base-url", default=None)
    args = ap.parse_args()
    svc = OrderService(base_url=args.base_url) if args.base_url else OrderService()
    AGENT = Agent(svc, trace=False)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"support web app on http://{args.host}:{args.port} (orders at {svc.base_url})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
