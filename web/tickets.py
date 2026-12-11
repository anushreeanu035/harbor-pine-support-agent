"""The handover queue: every ticket the agent files, and what a person did with it.

Append-only JSONL under data/, folded by ticket id — no server, no schema
migration, and a crash mid-write costs one line rather than the file. On a
platform with an ephemeral disk (Render's free plan) this resets on deploy;
point TICKET_FILE at a mounted volume, or replace the three functions with a
call to your helpdesk, when it needs to survive.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TICKET_FILE = os.environ.get("TICKET_FILE", os.path.join(ROOT, "data", "tickets.jsonl"))


def _rows() -> list[dict]:
    try:
        with open(TICKET_FILE, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except (FileNotFoundError, ValueError):
        return []


def _append(record: dict) -> dict:
    os.makedirs(os.path.dirname(TICKET_FILE), exist_ok=True)
    with open(TICKET_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def file_ticket(handoff: dict, customer_message: str, session_id: str,
                transcript: list[dict]) -> dict:
    """Turn the agent's handoff object into a work item a person can pick up."""
    from datetime import datetime as _dt
    ticket = {
        "id": "t-" + secrets.token_hex(4),
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": "open",
        "priority": handoff.get("priority", "normal"),
        "reason": handoff.get("reason"),
        "reason_label": handoff.get("reason_label"),
        "summary": handoff.get("summary"),
        "order_id": handoff.get("order_id"),
        "verification": handoff.get("verification"),
        "checked": handoff.get("checked") or [],
        "customer_ask": _ask(handoff.get("customer_ask"), customer_message),
        "recommended_action": handoff.get("recommended_action"),
        "evidence": handoff.get("evidence") or [],
        "agent_reply": handoff.get("customer_message"),
        "session": session_id,
        "transcript": transcript[-6:],
        "note": "",
        "resolved_at": None,
    }
    return _append(ticket)


def _ask(handoff_ask, message: str) -> str:
    """The handoff's own wording is sometimes a placeholder; the message is the truth."""
    ask = (handoff_ask or "").strip()
    if not ask or ask.lower() in {"see transcript", "as above", "see message"}:
        return message
    return ask


def all_tickets() -> list[dict]:
    """Latest state per id, newest first."""
    by_id: dict[str, dict] = {}
    for row in _rows():
        tid = row.get("id")
        if not tid:
            continue
        if tid in by_id:
            by_id[tid].update({k: v for k, v in row.items() if v is not None})
        else:
            by_id[tid] = dict(row)
    return sorted(by_id.values(), key=lambda r: r.get("created") or "", reverse=True)


def resolve(ticket_id: str, note: str, actor: str = "support") -> dict | None:
    for t in all_tickets():
        if t["id"] == ticket_id:
            t.update({"status": "resolved", "note": note.strip()[:1000],
                      "actor": actor,
                      "resolved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
            return _append(t)
    return None


def counts() -> dict:
    tickets = all_tickets()
    return {"open": sum(1 for t in tickets if t.get("status") == "open"),
            "resolved": sum(1 for t in tickets if t.get("status") == "resolved"),
            "total": len(tickets)}
