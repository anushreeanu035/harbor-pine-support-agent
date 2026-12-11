"""Composition: turn evidence into a customer-facing answer.

Two rules hold everywhere in this file:
  * a policy claim carries its citation (`Source: Returns & Refunds › Return window`);
  * an order claim carries only fields that came back from the order service,
    and missing fields are described as missing, never filled in.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

STATUS_LABEL = {
    "processing": "being prepared (not dispatched yet)",
    "packed": "packed, waiting for carrier collection",
    "shipped": "handed to the carrier",
    "in_transit": "in transit",
    "out_for_delivery": "out for delivery",
    "delivered": "delivered",
    "cancelled": "cancelled",
    "refund_pending": "refund pending",
    "returned": "returned",
}

EVENT_LABEL = {
    "accepted": "accepted at the carrier's origin hub",
    "in_transit": "in transit",
    "out_for_delivery": "out for delivery",
    "delivered": "delivered",
    "exception": "carrier reported an exception",
}

CORPUS_TEXT = ""


def fmt_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[:10]
    return dt.strftime("%a %d %b %Y")


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _score_sentence(s: str, qterms: set[str]) -> float:
    toks = set(re.findall(r"[a-z0-9]+", s.lower()))
    overlap = len(toks & qterms)
    # numbers are usually the answer ("3–5 business days", "150 USD")
    numbers = len(re.findall(r"\d", s))
    return overlap * 2 + min(numbers, 6) * 0.35 - len(s) / 400


def policy_quote(question: str, chunks, max_sentences: int = 3) -> tuple[str, list[str]]:
    """Quote the sentence that answers the question, plus the rule it hangs on.

    Everything quoted comes from the top-ranked *section*: a policy section is
    written topic-first, so its lead sentence states the rule and the matched
    sentence gives the detail. Staying inside one section keeps an answer from
    drifting into an unrelated policy.
    """
    if not chunks:
        return "", []
    primary = chunks[0]
    top = primary.score or 1.0
    # a compound question ("how fast … and what does it cost") needs both sections
    multi = bool(re.search(r"\band\b", question, re.I)) and len(
        set(re.findall(r"\b(how|what|when|where)\b", question.lower()))) >= 2
    # or a question that clearly spans two policy documents ("refund the shipping cost")
    if not multi and len(chunks) > 2:
        docs = []
        for ch in chunks[:3]:
            if ch.doc not in docs:
                docs.append(ch.doc)
        if len(docs) >= 2 and chunks[1].score >= 0.70 * (chunks[0].score or 1):
            multi = True
    chosen, cites = [], []
    if primary.lead and primary.lead != primary.text:
        chosen.append(primary.lead)
    if not any(_similar(primary.text, x) for x in chosen):
        chosen.append(primary.text)
    candidates = chunks[1:]
    if multi:
        # a compound question needs the second policy area before a third
        # sentence from the first one
        candidates = sorted(candidates, key=lambda ch: (
            0 if ch.doc != primary.doc else 1,
            0 if ch.section != primary.section else 1, -ch.score))
    for chunk in candidates:
        if len(chosen) >= max_sentences:
            break
        same_section = chunk.section == primary.section and chunk.doc == primary.doc
        if not same_section:
            near_tie = chunk.score >= 0.90 * top and chunk.doc == primary.doc
            if not ((multi and chunk.score >= 0.70 * top) or near_tie) or len(cites) >= 2:
                continue
        elif chunk.score < 0.35 * top:
            continue
        if any(_similar(chunk.text, x) for x in chosen):
            continue
        chosen.append(chunk.text)
        if chunk.citation() not in cites:
            cites.append(chunk.citation())
    cites.insert(0, primary.citation())
    return " ".join(chosen), list(dict.fromkeys(cites))


def _similar(a: str, b: str) -> bool:
    ta = set(re.findall(r"[a-z0-9]+", a.lower()))
    tb = set(re.findall(r"[a-z0-9]+", b.lower()))
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) > 0.75


def policy_answer(question: str, chunks, extra_note: str | None = None,
                  with_caveat: bool = True) -> tuple[str, list[str]]:
    if not chunks:
        return "", []
    quote, cites = policy_quote(question, chunks)
    body = f"{quote}\n\nSource: {'; '.join(dict.fromkeys(cites))}."
    if extra_note:
        body += f"\n\n{extra_note}"
    if with_caveat:
        body += "\n\nIf your situation is different from this — for example a different order date or an item bought on sale — tell me the details and I'll check the exact rule."
    return body, cites


def maybe_polish(question: str, template: str, chunks, facts: tuple = ()):
    """Let an optional model rewrite the answer — but only if the grounding check
    passes. Returns `(text, meta)`; `text` is the template whenever the model is
    absent, silent, or caught adding something the evidence does not contain."""
    from . import llm
    meta = {"provider": "none", "accepted": False, "reasons": []}
    if not llm.available() or not chunks:
        return template, meta
    evidence = [(c.citation(), c.text) for c in chunks]
    text, meta = llm.polish(question, template, evidence, facts)
    return (text or template), meta


def order_summary(order: dict) -> str:
    items = ", ".join(f"{i['qty']}× {i.get('name') or i['sku']}" for i in order.get("items", []))
    return f"{order['id']} — {items} — {order.get('total', 0):.2f} USD"


def order_status_answer(order: dict, shipment: dict | None, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    lines = [f"Order {order['id']} ({order_summary(order).split(' — ', 1)[1]}) is {STATUS_LABEL.get(order['status'], order['status'])}."]

    if shipment:
        carrier = shipment.get("carrier")
        track = shipment.get("tracking")
        if track:
            lines.append(f"Carrier: {carrier}, tracking number {track}.")
        events = shipment.get("events") or []
        if events:
            last = events[-1]
            when = fmt_date(last["ts"])
            lines.append(f"Latest scan: {EVENT_LABEL.get(last['code'], last['code'])} on {when}.")
        if order["status"] == "delivered" and shipment.get("delivered_at"):
            lines.append(f"Delivered on {fmt_date(shipment['delivered_at'])}.")
        else:
            eta = shipment.get("estimated_delivery") or order.get("eta_date")
            if eta:
                eta_dt = datetime.fromisoformat(eta.replace("Z", "+00:00"))
                late_days = (now - eta_dt).days
                if late_days > 0 and order["status"] not in {"delivered", "cancelled", "returned"}:
                    lines.append(f"The estimated delivery date was {fmt_date(eta)}, so it is {late_days} day(s) past that estimate.")
                else:
                    lines.append(f"Estimated delivery: {fmt_date(eta)}.")
    else:
        if order["status"] in {"processing", "packed"}:
            lines.append("It has not been dispatched yet, so there is no tracking number.")
        else:
            lines.append("The order service has no shipment record for this order.")
        # the order row carries the estimate even before a shipment exists
        eta = order.get("eta_date")
        if eta and order["status"] not in {"delivered", "cancelled", "returned"}:
            eta_dt = datetime.fromisoformat(eta.replace("Z", "+00:00"))
            late_days = (now - eta_dt).days
            if late_days > 0:
                lines.append(f"The estimated delivery date was {fmt_date(eta)}, so it is {late_days} day(s) past that estimate.")
            else:
                lines.append(f"Estimated delivery: {fmt_date(eta)}.")

    if order.get("status") == "cancelled":
        lines.append("This order was cancelled, so nothing is on its way.")
    return " ".join(lines)


def product_answer(product: dict, question: str, policy_chunks=None) -> str:
    name = product["name"]
    facts = []
    price = product.get("price")
    if price is not None:
        facts.append(f"price {price:.2f} USD")
    if product.get("material"):
        facts.append(f"material: {product['material']}")
    if product.get("weight_g"):
        facts.append(f"weight {product['weight_g']} g")
    if product.get("sizes"):
        facts.append(f"sizes: {product['sizes']}")
    stock = product.get("stock")
    stock_line = (f"{stock} in stock" if stock else "currently out of stock")
    lines = [f"{name} ({product['sku']}) — {', '.join(facts)}; {stock_line}."]
    if product.get("description"):
        lines.append(product["description"])
    if product.get("care"):
        lines.append(f"Care: {product['care']}.")
    if product.get("returnable") == 0:
        lines.append("This is a consumable and cannot be returned.")
    elif product.get("final_sale"):
        lines.append("This item is final sale: it can be refunded only if it arrives damaged or faulty.")
    if policy_chunks:
        q, cites = policy_quote(question, policy_chunks, max_sentences=1)
        if q and not any(_similar(q, line) for line in lines):
            lines.append(f"{q} (Source: {'; '.join(dict.fromkeys(cites))}.)")
    return " ".join(lines)


def refund_answer(eligibility: dict, order: dict, outcome: str, refund: dict | None = None) -> str:
    amount = eligibility.get("order_total", order.get("total", 0))
    if outcome == "opened" and refund:
        return (
            f"I've opened refund request {refund['refund_id']} for order {order['id']} "
            f"for {refund['amount']:.2f} USD. It's within the 30-day window and under the "
            f"150 USD limit, so no supervisor approval is needed. The money goes back to the "
            f"original payment method ({order.get('payment_method')}) within 5 business days of "
            f"the return being inspected, and your bank may take another 3–10 business days to "
            f"show it.\n\nSource: Returns & Refunds › Refund method and timing."
        )
    if outcome == "eligible_damaged":
        return (
            f"Order {order['id']} contains a damaged or faulty item within 14 days of delivery, "
            f"so return shipping is free and a replacement or full refund applies, including "
            f"original shipping.\n\nSource: Returns & Refunds › Damaged or faulty on arrival."
        )
    return (
        f"Order {order['id']} is {amount:.2f} USD in total, paid by {order.get('payment_method')}. "
        f"I can't approve this one myself, so I've passed it to a person who can."
    )


def clarify_question(kind: str, detail: dict | None = None) -> str:
    detail = detail or {}
    if kind == "order_id_retry":
        return ("I don't see an order number in that. It looks like ORD-1234 and is in the order "
                "confirmation email — send just that, and the email address it was placed with.")
    if kind == "order_id":
        return ("I can check that for you — what's the order number? It starts with ORD- and is "
                "on the confirmation email.")
    if kind == "email":
        return (f"To open order {detail.get('order_id', '')} I need to confirm it's yours — "
                f"what's the email address used on the order?")
    if kind == "email_other":
        return (f"That order isn't on the email verified earlier in this chat. What email was "
                f"{detail.get('order_id', 'the order')} placed with?")
    if kind == "order_not_found":
        return (f"I can't find an order with the number {detail.get('order_id')}. Can you check "
                f"the order number on your confirmation email? It looks like ORD-1234.")
    if kind == "product":
        return ("Which product is this about? A product name or the SKU (for example HN-JKT-51) "
                "lets me check it exactly.")
    if kind == "topic":
        return detail.get("question") or "Could you tell me a bit more about what you need?"
    return "Could you tell me a bit more so I can check the right thing?"


def decline_out_of_scope() -> str:
    return ("That's outside what I can help with here — I look after Harbor & Pine orders, "
            "deliveries, returns, refunds and product questions. If it's about a product or an "
            "order, tell me the details and I'll take it from there.")


def greeting() -> str:
    return ("Hi — I'm the Harbor & Pine support assistant. I can check an order's status, "
            "explain shipping, returns and refunds, and answer product questions. "
            "What can I help with?")


def handoff_customer_message(reason: str, order_id: str | None, extra: str = "") -> str:
    """What the customer is told when the case goes to a human. No internal
    details, no promises about outcomes, no policy guesses."""
    tail = " A person from our support team will pick this up"
    if reason in {"safety_incident"}:
        body = ("I'm sorry — that's a safety matter, and I don't want to give you the wrong "
                "information about it. I've flagged it as urgent for our product safety team")
    elif reason in {"legal_threat"}:
        body = ("I've passed this to our resolutions team, who handle these conversations")
    elif reason in {"chargeback_fraud"}:
        body = ("Payments issues like this need a person from our payments team to look at the "
                "actual transaction, so I've passed it to them")
    elif reason in {"abuse"}:
        body = ("I've stopped the automated replies here and asked a team lead to take over")
    elif reason in {"vulnerable_customer"}:
        body = ("I've asked a member of our support team to take this over personally")
    elif reason in {"refund_threshold", "refund_invoice"}:
        body = ("That refund is above what I'm allowed to approve on my own, or needs a policy "
                "decision, so I've passed it to a supervisor with the details")
        tail = " They'll review it and come back to you"
    elif reason in {"discretionary_refund", "final_sale_dispute"}:
        body = ("This return sits outside the standard self-service rules, so it needs a person "
                "to decide whether we can accept it")
        tail = " They'll look at the order and come back to you"
    elif reason in {"verification_failed"}:
        body = ("I can't verify that this order belongs to you from the details given, so I've "
                "asked a colleague to check it through the account's contact details")
        tail = " They'll be in touch"
    elif reason in {"privacy_request"}:
        body = ("Personal data requests go to our privacy team, so I've forwarded yours to them")
    elif reason in {"privacy_disclosure"}:
        body = ("I can only discuss an order with the person who placed it, so I can't share that")
        tail = ""
    elif reason in {"data_unavailable", "data_conflict", "order_not_found"}:
        body = ("I can't see reliable information about this order in our system right now, and "
                "I don't want to guess about your delivery, so I've asked a colleague to check it")
    elif reason in {"repeated_failure"}:
        body = ("You've had to come back to us more than once on this, so I've made it a priority "
                "case for a person to own")
    elif reason in {"human_requested"}:
        body = ("Of course — I've asked a member of the team to take over")
    elif reason in {"low_confidence", "policy_gap"}:
        body = ("I don't have a reliable answer for that in our current policies, and I'd rather "
                "not guess, so I've passed it to a colleague who can confirm it")
    else:
        body = ("I've passed this to a member of our support team")
    suffix = ""
    if order_id:
        suffix = f" for order {order_id}"
    return f"{body}{suffix}.{tail}{('.' if not tail.endswith('.') else '')}{(' ' + extra) if extra else ''}".replace("..", ".")
