"""Command-line front end.

    python3 -m app.cli                       # interactive
    python3 -m app.cli --ask "where is ORD-1001?" --email maya.ortiz@example.com
    python3 -m app.cli --ask "..." --json    # machine-readable turn, trace included
"""
from __future__ import annotations

import argparse
import json
import sys

from .agent import Agent, Session
from .tools import OrderService

BLUE, DIM, RED, YELLOW, RESET = "\033[34m", "\033[2m", "\033[31m", "\033[33m", "\033[0m"


def show(turn, session: Session, show_handoff: bool):
    if turn.kind == "escalate":
        print(f"\n{YELLOW}[handover → human]{RESET} reason={turn.reason}")
    elif turn.kind == "clarify":
        print(f"\n{DIM}[asking a follow-up]{RESET}")
    print(f"\nAgent: {turn.text}")
    if turn.citations:
        print(f"{DIM}cites: {', '.join(turn.citations)}{RESET}")
    if show_handoff and turn.handoff:
        print(f"{DIM}--- handover ticket ---{RESET}")
        print(json.dumps(turn.handoff, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Harbor & Pine support agent")
    ap.add_argument("--ask", help="one question, then exit")
    ap.add_argument("--base-url", default=None, help="order service base URL")
    ap.add_argument("--email", help="email on the order (convenience for one-shot use)")
    ap.add_argument("--order", help="order id (convenience for one-shot use)")
    ap.add_argument("--json", action="store_true", help="print the full turn as JSON")
    ap.add_argument("--show-handoff", action="store_true", help="print the handover ticket")
    ap.add_argument("--no-traces", action="store_true", help="do not write traces to disk")
    args = ap.parse_args(argv)

    svc = OrderService(base_url=args.base_url) if args.base_url else OrderService()
    agent = Agent(svc, trace=not args.no_traces)
    session = Session()
    if args.email:
        session.known_email = args.email
    if args.order:
        session.known_order = args.order

    if args.ask:
        turn = agent.handle(args.ask, session)
        if args.json:
            print(json.dumps(turn.to_dict(), indent=2))
        else:
            show(turn, session, args.show_handoff)
        return 0

    print("Harbor & Pine support agent — type a customer message, Ctrl-D to exit.")
    print(f"{DIM}order service: {agent.svc.base_url}{RESET}")
    while True:
        try:
            msg = input("\nCustomer: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not msg:
            continue
        turn = agent.handle(msg, session)
        show(turn, session, args.show_handoff)


if __name__ == "__main__":
    sys.exit(main())
