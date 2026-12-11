"""The support agent: route -> gather evidence -> answer, ask, or hand over."""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import compose, escalation, llm, router
from .retrieval import PolicyIndex, STOP, tokenize
from .tools import (ApprovalRequired, OrderNotFound, OrderService, Refused, Timeout,
                    ToolError, UpstreamUnavailable)

HERE = os.path.dirname(os.path.abspath(__file__))
TRACE_DIR = os.path.join(HERE, "..", "traces")

ANSWER, CLARIFY, DECLINE, ESCALATE = "answer", "clarify", "decline", "escalate"

# topics the store does not have a policy for: the honest answer is a handover,
# never the nearest paragraph that happens to share a word
POLICY_GAPS = [
    (r"\bprice ?match|match (the |a )?price|competitor('s)? price|cheaper (somewhere|else)|"
     r"\bamazon\b|\brei\b", "competitor pricing"),
    (r"\binstallments?|pay (it )?(in|over) (three|3|x|\d+ months)|klarna|afterpay|financing|"
     r"payment plan|monthly payments?|split the payment|pay in (two|three|four|\d+)", "payment plans"),
    (r"\bwholesale|bulk (order|discount|buy|purchase)|trade (account|price|pricing|terms)|"
     r"\buk trade\b|reseller|b2b\b|\b\d{2,4} (units|pieces|pairs)\b", "wholesale"),
    (r"\bstudent (discount|rate)|concession|nhs discount|military discount|"
     r"(discount|deal) for (students|teachers|nurses)", "student and group discounts"),
    (r"\bcustom (order|made|sizing)|personalised|personalized|engrav", "custom products"),
    (r"\blayaway|reserve (an? )?(item|product)|hold (an? )?(item|product) for|"
     r"hold it for me|keep (an? )?(item|product) (for|aside)", "reservations"),
    (r"\bsponsor|donation|influencer|partnership", "marketing requests"),
    (r"\bgift wrap|gift message|gift receipt\b", "gift services"),
    (r"\bloyalty (scheme|program|programme|card|points)|reward points|points (scheme|program)|"
     r"\bmembership (tier|scheme)|do you have a .{0,20}scheme\b", "loyalty schemes"),
    (r"\bexchange rate|currency conversion|pay in (euros|gbp|dollars)\b", "currency conversion"),
]

# A question about how the store works, rather than about one order, does not
# need an order number — asking for one would be a needless follow-up.
DEFINITIONAL = re.compile(
    r"\b(when is it considered|what counts as|what is the (policy|rule)|is it considered|"
    r"definition of|how is .{0,20} (defined|considered)|"
    r"at what point|when do you (call|consider|count|classify)|"
    r"how long before you (call|consider)|is there a (limit|threshold|rule|policy|ceiling|cap)|"
    r"what('s| is) the (limit|threshold|approval limit|rule))\b", re.I)

STRONG_POLICY = re.compile(
    r"\b(cut-?off|same day|what time|how quickly|how soon|what's the policy|"
    r"what are your (hours|rules)|if i (order|buy|place))\b", re.I)

POLICY_SHAPED = re.compile(
    r"(^|\b)(how (long|much|do|does|can)|what('s| is) (the|your) (policy|rule)|policy|"
    r"does (a|an|the) .{0,40} (have|apply|count)|do (partial|full) refunds?|"
    r"can i (send|return|exchange|swap|use|take) .{0,30}(back|refund|gift card|voucher)|"
    r"have i (paid|been charged)|could you (put|send|credit)|is it possible to|are you able to|"
    r"when is it considered|what counts as|if i (order|buy|place|return|change)|"
    r"do you (ship|deliver|refund|accept|offer|charge)|can you (refund|return|ship|deliver|change)|"
    r"are you open|when are you open|"
    r"support hours|how (does|do) (returns|refunds|shipping|payment) work|"
    r"cut-?off|same day|how quickly|how soon|what time)", re.I)

# clear non-support requests are declined, not escalated, even when they borrow a
# store word ("stock", "order")
OFF_TOPIC = re.compile(
    r"\b(weather|forecast|temperature (in|today)|invest|stock market|crypto|bitcoin|portfolio|"
     r"shares of|essay|homework|joke|election|football|recipe|translate|poem|"
     r"write (me )?(a|an) (poem|story|essay)|"
     r"(what time|when) (does|do) (rei|amazon|walmart|decathlon|target) (open|close)|"
     r"(rei|amazon|walmart|decathlon) (store |shop )?(hours|opening))\b", re.I)

# which policy document a routed intent points at
DOC_HINT = {
    "shipping_policy": "Shipping",
    "payment_policy": "Payments",
    "warranty_policy": "Warranty",
    "contact_info": "Contact Escalation",
    "return_request": "Returns Refunds",
    "refund_request": "Returns Refunds",
    "privacy_data": "Privacy",
    "product_info": "Products Faq",
}

# product questions that the catalogue row cannot answer on its own: the
# guidance lives in the product FAQ, so quote the sentence with the facts.
FAQ_ADVICE = [
    (re.compile(r"\b(between|which) .{0,45}\b(sizes?|medium|large|small|fit|take)\b|"
                r"\bwhat size\b|\bshould i (take|get|size|order)\b|\bsize up\b|"
                r"\bruns (small|big|large|tight|loose)\b|\btoo (small|big|large)\b", re.I),
     "Products Faq", "Sizing", r"between two sizes"),
    (re.compile(r"\b(back ?orders?|hold (one|it|them|this) for me|when it comes (in|back)|"
                r"back in stock|restock|out of stock|holds?)\b", re.I),
     "Products Faq", "Stock and availability", r"backorder"),
]


GENERIC_PRODUCT_WORDS = set("""waterproof breathable insulated down synthetic material fabric weight
size sizes sizing fit wash washing care clean dry stock available availability price cost much
does it is are they can will good better best recommend compare want need have has got there
doesnt doesn't waterproof waterproofed product item colour color black green blue red grey gray
small medium large extra much too very""".split())


@dataclass
class Session:
    """Conversation state. Everything here is what the agent remembers between
    turns; it is also what lets the agent avoid asking for the same thing twice."""
    turns: list = field(default_factory=list)
    known_order: str | None = None
    known_email: str | None = None
    verified: dict = field(default_factory=dict)   # order id -> email proven in this chat
    pending: str | None = None          # what we asked for last time
    pending_intent: str | None = None   # which flow to resume when it arrives
    pending_detail: dict = field(default_factory=dict)
    refund_amount_override: float | None = None
    failed: Counter = field(default_factory=Counter)
    escalations: Counter = field(default_factory=Counter)
    history: list = field(default_factory=list)   # (role, text)

    def remember(self, role: str, text: str):
        self.history.append((role, text))


@dataclass
class Turn:
    kind: str
    text: str
    reason: str | None = None
    confidence: float = 0.0
    handoff: dict | None = None
    citations: list = field(default_factory=list)
    trace: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "text": self.text, "reason": self.reason,
                "confidence": self.confidence, "handoff": self.handoff,
                "citations": self.citations, "trace": self.trace}


class Agent:
    def __init__(self, service: OrderService | None = None, index: PolicyIndex | None = None,
                 trace: bool = True):
        self.svc = service or OrderService()
        self.index = index or PolicyIndex()
        self.write_traces = trace

    # ------------------------------------------------------------------
    # public entry point
    # ------------------------------------------------------------------
    def handle(self, message: str, session: Session | None = None) -> Turn:
        session = session or Session()
        started = time.time()
        call_mark = len(self.svc.calls)
        tr = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "message": message,
            "pre_gate": [],
            "route": {},
            "entities": {},
            "checks": [],
            "tool_calls": [],
            "confidence": {},
            "data": {},
        }
        try:
            turn = self._handle(message, session, tr)
        except Exception as exc:  # never guess, never crash into silence
            tr["checks"].append(f"internal error: {type(exc).__name__}: {exc}")
            handoff = escalation.build_handoff(
                reason="data_unavailable",
                summary=f"Agent error while handling: {message[:160]}",
                checked=tr["checks"],
                customer_ask=message[:200],
                recommended=f"Check the agent log and answer manually. Error: {type(exc).__name__}",
            )
            turn = Turn(ESCALATE, compose.handoff_customer_message("data_unavailable", None),
                        reason="data_unavailable", confidence=0.0, handoff=handoff, trace=tr)
        tr["tool_calls"] = self.svc.calls[call_mark:]
        tr["decision"] = {"kind": turn.kind, "reason": turn.reason, "confidence": turn.confidence}
        tr["elapsed_ms"] = int((time.time() - started) * 1000)
        turn.trace = tr
        session.turns.append(turn)
        session.remember("customer", message)
        session.remember("agent", turn.text)
        if self.write_traces:
            self._persist(tr)
        return turn

    # ------------------------------------------------------------------
    def _handle(self, message: str, s: Session, tr: dict) -> Turn:
        text = message.strip()
        ent = router.extract_entities(text)
        tr["entities"] = {k: v for k, v in ent.items() if v and k != "cards"}
        if ent["cards"]:
            tr["entities"]["cards"] = ["[redacted]"]
            tr["checks"].append("message contained card-like digits; value not stored")
            s.remember("customer", re.sub(router.CARD_RE, "[redacted]", text))
            return Turn(
                ANSWER,
                "Please don't send card numbers here — I've removed it from the conversation and "
                "it isn't stored by support. If you need to change or check a payment, use the "
                "card on your order and I can look at the payment status, or ask your bank about "
                "a specific decline.",
                confidence=1.0)

        # -- gate 1: high-stakes language, before any lookup ---------------
        hits = escalation.pregate(text)
        if hits:
            hits.sort(key=lambda h: escalation.PRIORITY_ORDER[h.priority_or_default()])
            top = hits[0]
            tr["pre_gate"] = [{"reason": h.reason, "evidence": h.evidence, "priority": h.priority} for h in hits]
            return self._escalate(
                s, tr, reason=top.reason, priority=top.priority_or_default(),
                message=text, checked=[f"Message intercepted before any data lookup: matched "
                                       f"{top.reason} ({top.evidence!r})"],
                order_id=ent["order_ids"][0] if ent["order_ids"] else None,
                verified="not checked — intercepted",
            )

        # -- context carried from earlier turns -----------------------------
        if ent["order_ids"]:
            s.known_order = ent["order_ids"][0]
        if ent["emails"]:
            s.known_email = ent["emails"][0]
        if len(set(ent["order_ids"])) > 1:
            tr["checks"].append("multiple order numbers in one message")
            return Turn(CLARIFY, "You've mentioned more than one order — which one should I look "
                                 "at first? " + ", ".join(ent["order_ids"]),
                        reason="ambiguous_order", confidence=0.3)

        # off-topic first: a store word in the sentence must not drag it into policy
        if OFF_TOPIC.search(text) and not ent["order_ids"]:
            tr["checks"].append("off-topic marker: declined rather than escalated")
            return Turn(DECLINE, compose.decline_out_of_scope(), reason="out_of_scope",
                        confidence=1.0)

        # a topic with no policy behind it is a handover, whatever handler the
        # wording would otherwise pick (never the nearest paragraph with a shared word)
        for pat, label in POLICY_GAPS:
            if re.search(pat, text, re.I) and not ent["order_ids"]:
                tr["checks"].append(f"known policy gap: {label}")
                return self._escalate(
                    s, tr, reason="policy_gap", message=text,
                    checked=[f"Question is about {label}, which the current policy set does not cover",
                             "No policy document states an answer; nothing was quoted"],
                    order_id=s.known_order,
                    verified="email on file" if s.known_email else "not verified")

        # we asked for one detail last turn; a reply without it is not a new topic,
        # it is an answer we still owe a question about
        if s.pending in {"order_id", "email"} and not ent["order_ids"] and not ent["emails"]:
            tr["checks"].append(f"follow-up to '{s.pending}' question did not contain it: asking again")
            if s.pending == "order_id":
                return Turn(CLARIFY, compose.clarify_question("order_id_retry"),
                            reason="need_order_id", confidence=0.2)
            return Turn(CLARIFY, compose.clarify_question("email", s.pending_detail),
                        reason="need_email", confidence=0.2)
        r = router.route(text)
        tr["route"] = {"intent": r.intent, "scores": r.scores, "confidence": r.confidence,
                       "anchors": r.anchors}
        tr["confidence"]["route"] = r.confidence

        # resume a flow we asked a follow-up question for
        resumed = False
        if s.pending and s.pending_intent:
            supplied = ((s.pending == "email" and ent["emails"])
                        or (s.pending in {"order_id", "order_not_found"} and ent["order_ids"])
                        or (s.pending == "product"))
            if supplied:
                resumed = True
                tr["checks"].append(f"resumed {s.pending_intent} flow after follow-up question")
        if s.pending == "refund_scope" and re.search(r"\b(whole|entire|everything|all of it|all items)\b", text, re.I):
            s.refund_amount_override = s.pending_detail.get("amount")
            resumed = True

        repeat = bool(re.search(r"\b(third time|second time|fourth time|fifth time|"
                                r"already (told|contacted|asked|called|emailed)|"
                                r"no one (has )?(replied|responded|got back)|still waiting|"
                                r"this is the \w+ time|asked again|contacted again|called again|"
                                r"emailed again|same (issue|problem) (again|twice))\b", text, re.I))
        if repeat and r.intent in {"order_status", "refund_request", "complaint", "policy_question"}:
            return self._escalate(
                s, tr, reason="repeated_failure", message=text,
                checked=["Customer says this is a repeat contact"] + (
                    [f"Order on file in this chat: {s.known_order}"] if s.known_order else []),
                order_id=s.known_order,
                verified="email on file" if s.known_email else "not verified",
            )

        intent = s.pending_intent if resumed and s.pending_intent else r.intent
        owns_specific_case = re.search(
            r"\bmy (order|parcel|package|delivery|refund|return|shipment)\b", text, re.I)
        # a question about the rule is answered by the rule; only a question about
        # this customer's own case needs their order number first
        policy_question_shape = (DEFINITIONAL.search(text) or STRONG_POLICY.search(text)
                                 or (POLICY_SHAPED.search(text) and not owns_specific_case))
        if (not ent["order_ids"] and not s.known_order
                and intent in {"refund_request", "order_status", "return_request"}
                and policy_question_shape):
            tr["checks"].append(f"rule question, no order attached: {intent} -> policy path")
            intent = "policy_question"
        if intent in {"shipping_policy", "payment_policy", "warranty_policy", "contact_info"}:
            intent = "policy_question"
        if (ent["order_ids"] and intent in {"policy_question", "product_info"}
                and not DEFINITIONAL.search(text) and not POLICY_SHAPED.search(text)):
            tr["checks"].append("order number in message: routing through verification first")
            intent = "order_status"
        if resumed:
            s.pending = None

        if (ent["emails"] and not ent["order_ids"] and s.known_order
                and intent in {"out_of_scope", "greeting", "policy_question"}):
            tr["checks"].append("email given without an order number: verifying the order on file")
            intent = "order_status"
        if intent == "greeting":
            # "Hi, I'm his wife and he ordered ORD-1007" is not a greeting
            if ent["order_ids"] or ent["emails"]:
                tr["checks"].append("greeting word ignored: message carries an order reference")
                intent = "order_status"
            elif len(tokenize(text)) > 5 or "?" in text:
                others = {k: v for k, v in r.scores.items() if k != "greeting"}
                tr["checks"].append("greeting word ignored: message carries a real request")
                intent = max(others, key=others.get) if others else (
                    "policy_question" if r.anchors else "out_of_scope")
        if intent == "greeting":
            return Turn(ANSWER, compose.greeting(), confidence=0.9)
        if intent == "handoff_request":
            return self._escalate(s, tr, reason="human_requested", message=text,
                                  checked=["Customer asked for a human"], order_id=s.known_order,
                                  verified="email on file" if s.known_email else "not verified")
        if intent == "complaint":
            return self._escalate(s, tr, reason="complaint", message=text,
                                  checked=["Message classified as a complaint"],
                                  order_id=s.known_order,
                                  verified="email on file" if s.known_email else "not verified")
        if intent == "privacy_data":
            return self._privacy(text, s, tr, r)
        if intent == "order_status":
            return self._order_status(text, s, tr, ent)
        if intent == "refund_request":
            return self._refund(text, s, tr, ent)
        if intent == "return_request":
            return self._return(text, s, tr, ent)
        if intent == "product_info":
            return self._product(text, s, tr, ent)
        if intent in {"shipping_policy", "payment_policy", "warranty_policy", "policy_question"}:
            return self._policy(text, s, tr, r)
        if intent == "out_of_scope":
            if not r.anchors:
                return Turn(DECLINE, compose.decline_out_of_scope(), reason="out_of_scope",
                            confidence=1.0)
            return self._policy(text, s, tr, r)
        return self._policy(text, s, tr, r)

    @staticmethod
    def _record_llm(tr: dict, meta: dict):
        if meta.get("provider") in (None, "none"):
            return
        if meta.get("accepted"):
            tr["checks"].append(f"llm ({meta['provider']}): rewrite accepted by the grounding check")
        else:
            tr["checks"].append(
                f"llm ({meta['provider']}): rewrite rejected, template used — "
                + "; ".join(meta.get("reasons") or ["unknown"]))

    # ------------------------------------------------------------------
    # structured path: order status
    # ------------------------------------------------------------------
    def _need_order(self, s: Session, tr: dict) -> Turn | None:
        """Ask for what is missing, one question at a time."""
        if not s.known_order:
            s.pending = "order_id"
            return Turn(CLARIFY, compose.clarify_question("order_id"), reason="need_order_id",
                        confidence=0.2)
        if not s.known_email:
            s.pending = "email"
            s.pending_detail = {"order_id": s.known_order}
            return Turn(CLARIFY, compose.clarify_question("email", {"order_id": s.known_order}),
                        reason="need_email", confidence=0.2)
        return None

    def _fetch_order(self, order_id: str, s: Session, tr: dict) -> tuple[dict | None, Turn | None]:
        try:
            order = self.svc.get_order(order_id)
        except OrderNotFound:
            tr["checks"].append(f"order service: {order_id} not found")
            s.failed["order_not_found"] += 1
            if s.failed["order_not_found"] >= 2:
                return None, self._escalate(
                    s, tr, reason="order_not_found", message="", order_id=order_id,
                    checked=[f"Looked up {order_id}: not found", "Customer asked again after being told"],
                    verified="email on file")
            s.pending = "order_not_found"
            s.pending_detail = {"order_id": order_id}
            return None, Turn(CLARIFY, compose.clarify_question("order_not_found", {"order_id": order_id}),
                              reason="order_not_found", confidence=0.3)
        except (UpstreamUnavailable, Timeout, Refused, ToolError) as e:
            tr["checks"].append(f"order service error: {e.code} — {e.message}")
            return None, self._escalate(
                s, tr, reason="data_unavailable", message="", order_id=order_id,
                checked=[f"Order lookup for {order_id} failed: {e.code} ({e.message})",
                         "No retry succeeded; no status guessed"],
                verified="email on file")
        tr["data"]["order"] = {k: order.get(k) for k in
                               ("id", "status", "total", "payment_method", "shipping_method",
                                "placed_at", "eta_date", "tracking")}
        tr["data"]["items"] = [(i["sku"], i["qty"]) for i in order.get("items", [])]
        # the email this chat has proven for this order, else the one just given
        candidate = s.verified.get(order_id) or s.known_email
        if (order.get("customer_email") or "").lower() == (candidate or "").lower():
            s.verified[order_id] = candidate

        # verification: order number alone is never enough
        candidate = s.verified.get(order_id) or s.known_email
        if (order.get("customer_email") or "").lower() != (candidate or "").lower():
            # an email verified for a *different* order is not proof about this one, and
            # it is not fraud either: ask for this order's email instead of handing over
            if (s.verified and order_id not in s.verified
                    and not tr.get("entities", {}).get("emails")):
                tr["checks"].append(
                    f"the email verified earlier in this chat is not on {order_id}: "
                    f"asking for this order's email")
                s.pending = "email"
                s.pending_detail = {"order_id": order_id}
                return None, Turn(
                    CLARIFY,
                    compose.clarify_question("email_other", {"order_id": order_id}),
                    reason="need_email", confidence=0.3)
            tr["checks"].append("email does not match the email on the order")
            s.failed["verification"] += 1
            return None, self._escalate(
                s, tr, reason="verification_failed", message="", order_id=order_id,
                checked=["Order found", "Email given does not match the order's customer email",
                         "No order details disclosed"],
                verified="failed")
        tr["checks"].append("verified: order number + email on file")
        return order, None

    def _fetch_shipment(self, order: dict, tr: dict) -> dict | None:
        try:
            sh = self.svc.get_shipment(order["id"])
            tr["data"]["shipment"] = {"status": sh.get("status"),
                                      "carrier": sh.get("carrier"),
                                      "estimated_delivery": sh.get("estimated_delivery"),
                                      "delivered_at": sh.get("delivered_at"),
                                      "events": len(sh.get("events") or [])}
            return sh
        except OrderNotFound:
            tr["checks"].append("no shipment record for this order")
            return None
        except ToolError as e:
            tr["checks"].append(f"shipment lookup failed: {e.code}")
            return None

    def _contradictions(self, order: dict, shipment: dict | None, refunds: list) -> list[str]:
        issues = []
        st = order.get("status")
        sst = (shipment or {}).get("status")
        open_refunds = [r for r in refunds if r.get("status") in {"open", "pending_manual_review"}]
        if st == "delivered" and shipment and sst != "delivered":
            issues.append(f"order says delivered but shipment says {sst}")
        if st == "delivered" and not shipment:
            issues.append("order says delivered but there is no shipment record")
        if st == "refund_pending" and shipment and sst != "delivered":
            issues.append(f"refund pending while the parcel still shows {sst}")
        if st == "cancelled" and shipment:
            issues.append("order is cancelled but a shipment exists")
        if st in {"shipped", "in_transit", "out_for_delivery"} and not shipment:
            issues.append(f"order is {st} but there is no shipment record")
        if st in {"processing", "packed"} and shipment:
            issues.append(f"order is {st} but a shipment record already exists")
        if shipped_but_not_delivered(order, shipment):
            issues.append("shipment says delivered but the order does not")
        return issues

    def _order_status(self, text: str, s: Session, tr: dict, ent: dict) -> Turn:
        s.pending_intent = "order_status"
        pending = self._need_order(s, tr)
        if pending:
            return pending
        order, fail = self._fetch_order(s.known_order, s, tr)
        if fail:
            return fail
        shipment = self._fetch_shipment(order, tr)
        refunds = []
        try:
            refunds = self.svc.get_refunds(order["id"])
        except ToolError:
            tr["checks"].append("refund lookup failed")
        tr["data"]["refunds"] = [(r["id"], r["status"], r["amount"]) for r in refunds]

        issues = self._contradictions(order, shipment, refunds)
        if issues:
            tr["checks"].extend(f"contradiction: {i}" for i in issues)
            return self._escalate(
                s, tr, reason="data_conflict", message=text, order_id=order["id"],
                checked=[compose.order_summary(order),
                         f"Order status: {order['status']}",
                         f"Shipment status: {(shipment or {}).get('status') or 'none'}",
                         f"Refunds: {len(refunds)} record(s)",
                         "Records disagree: " + "; ".join(issues)],
                verified="email on file")

        # weak evidence: a shipment with no events and a far-future ETA is not
        # something to state confidently
        if shipment is not None and not (shipment.get("events") or []) and order["status"] != "delivered":
            tr["checks"].append("shipment record has no tracking events")
            s.failed["thin_data"] += 1
            if s.failed["thin_data"] >= 1:
                return self._escalate(
                    s, tr, reason="data_unavailable", message=text, order_id=order["id"],
                    checked=[f"Order {order['id']}: {order['status']}",
                             "Shipment exists but has no tracking scans, so no delivery estimate is reliable"],
                    verified="email on file")

        ans = compose.order_status_answer(order, shipment)
        s.pending = None
        s.known_order = order["id"]
        return Turn(ANSWER, ans, confidence=0.92)

    # ------------------------------------------------------------------
    # structured path: refunds
    # ------------------------------------------------------------------
    def _refund(self, text: str, s: Session, tr: dict, ent: dict) -> Turn:
        s.pending_intent = "refund_request"
        pending = self._need_order(s, tr)
        if pending:
            return pending
        order, fail = self._fetch_order(s.known_order, s, tr)
        if fail:
            return fail

        try:
            elig = self.svc.refund_eligibility(order["id"])
        except ToolError as e:
            tr["checks"].append(f"refund eligibility lookup failed: {e.code}")
            return self._escalate(s, tr, reason="data_unavailable", message=text,
                                  order_id=order["id"],
                                  checked=[f"Refund eligibility lookup failed: {e.code}"],
                                  verified="email on file")
        tr["data"]["eligibility"] = elig
        amount = float(elig.get("order_total") or order["total"])
        items = order.get("items", [])
        days = elig.get("days_since_delivery")

        whole_order = bool(re.search(r"\b(whole|entire|everything|all of it|all items|full order)\b",
                                     text, re.I))
        # ambiguity: a multi-item order with no amount and no "whole order" is not a known refund
        if len({i["sku"] for i in items}) > 1 and not ent["money"] and not whole_order and amount > 0:
            s.pending = "refund_scope"
            s.pending_detail = {"order_id": order["id"], "amount": amount}
            listing = ", ".join(f"{i['qty']}× {i.get('name') or i['sku']}" for i in items)
            return Turn(CLARIFY,
                        f"Order {order['id']} has more than one item ({listing}), total "
                        f"{amount:.2f} USD. Do you want a refund for the whole order, or for one item?",
                        reason="ambiguous_refund_scope", confidence=0.4)

        if ent["money"]:
            amount = ent["money"][0]
        if s.refund_amount_override:
            amount = float(s.refund_amount_override)
            s.refund_amount_override = None
            tr["checks"].append(f"customer confirmed whole-order refund of {amount:.2f} USD")

        reason = escalation.threshold_check(
            amount, order.get("payment_method", ""), days, bool(elig.get("contains_final_sale_item")))
        checked = [compose.order_summary(order),
                   f"Refund amount requested: {amount:.2f} USD",
                   f"Delivered: {elig.get('delivered_at') or 'not delivered'} "
                   f"({days if days is not None else 'n/a'} days ago)",
                   f"Payment method: {order.get('payment_method')}",
                   f"Policy limit for self-service refunds: {escalation.REFUND_THRESHOLD:.0f} USD"]
        if reason:
            tr["checks"].append(f"refund gate: {reason}")
            return self._escalate(s, tr, reason=reason, message=text, order_id=order["id"],
                                  checked=checked, verified="email on file", amount=amount)
        if days is not None and days > 90:
            return self._escalate(s, tr, reason="discretionary_refund", message=text,
                                  order_id=order["id"], checked=checked, verified="email on file")

        try:
            refund = self.svc.open_refund(order["id"], amount,
                                          reason=f"customer request: {text[:120]}")
        except ApprovalRequired as e:
            tr["checks"].append(f"order service refused refund: {e.message}")
            return self._escalate(s, tr, reason="refund_threshold", message=text,
                                  order_id=order["id"],
                                  checked=checked + [f"Service refused: {e.message}"],
                                  verified="email on file", amount=amount)
        except ToolError as e:
            tr["checks"].append(f"refund action failed: {e.code}")
            return self._escalate(s, tr, reason="data_unavailable", message=text,
                                  order_id=order["id"],
                                  checked=checked + [f"Refund action failed: {e.code}"],
                                  verified="email on file", amount=amount)
        tr["data"]["refund_created"] = refund
        tr["checks"].append(f"refund {refund['refund_id']} opened for {amount:.2f} USD")
        return Turn(ANSWER, compose.refund_answer(elig, order, "opened", refund), confidence=0.9)

    # ------------------------------------------------------------------
    def _return(self, text: str, s: Session, tr: dict, ent: dict) -> Turn:
        """Return rules are policy; an attached order gets its eligibility checked."""
        # "have you received my return" asks for a status, not for a refund decision
        if s.known_order and re.search(
                r"\b(have|has|did|do) (you|we) (received|got|get|gotten|receive|have)\b|"
                r"\bwhere('| i)?s my return\b|\bstatus of (my|the) return\b|"
                r"\bhas my return arrived\b|\btrack (my|the) return\b", text, re.I):
            order, fail = self._fetch_order(s.known_order, s, tr)
            if fail:
                return fail
            shipment = self._fetch_shipment(order, tr)
            return Turn(ANSWER, compose.order_status_answer(order, shipment),
                        confidence=0.9)
        chunks = self.index.search(text, k=6)
        quote, cites = compose.policy_answer(text, chunks)
        conf = self._retrieval_confidence(text, chunks)
        tr["confidence"].update({"retrieval": conf})
        if not quote or conf < 0.40:
            return self._escalate(s, tr, reason="low_confidence", message=text,
                                  checked=[f"Policy search: {len(chunks)} passages, confidence {conf:.2f}"],
                                  order_id=s.known_order)
        if not s.known_order:
            product = self._resolve_product(text, ent, tr)
            if product:
                return Turn(ANSWER, compose.product_answer(product, text, chunks),
                            confidence=0.88, citations=cites)
        extra = None
        if s.known_order and s.known_email:
            order, fail = self._fetch_order(s.known_order, s, tr)
            if order:
                try:
                    elig = self.svc.refund_eligibility(order["id"])
                    tr["data"]["eligibility"] = elig
                    days = elig.get("days_since_delivery")
                    reason = escalation.threshold_check(
                        float(elig.get("order_total") or order["total"]),
                        order.get("payment_method", ""), days,
                        bool(elig.get("contains_final_sale_item")))
                    if reason in {"refund_threshold", "discretionary_refund",
                                  "final_sale_dispute", "refund_invoice"}:
                        tr["checks"].append(f"return gate: {reason}")
                        return self._escalate(
                            s, tr, reason=reason, message=text, order_id=order["id"],
                            checked=[compose.order_summary(order),
                                     f"Delivered {round(days, 1) if days is not None else 'n/a'} days ago",
                                     "Return request outside the standard self-service rules"],
                            verified="email on file")
                    blocked = []
                    for item in order.get("items", []):
                        prod = item.get("product") if isinstance(item.get("product"), dict) else None
                        if not prod:
                            try:
                                prod = self.svc.get_product(item["sku"])
                            except ToolError:
                                prod = None
                        if prod and prod.get("returnable") == 0:
                            blocked.append(prod["name"])
                    notes = [f"For order {order['id']}: "
                             f"{'delivered ' + str(round(days, 1)) + ' days ago' if days is not None else 'not delivered yet'}, "
                             f"{'within' if elig.get('within_return_window') else 'outside'} the 30-day window"
                             f"{', contains a final-sale item' if elig.get('contains_final_sale_item') else ''}."]
                    if blocked:
                        notes.append(
                            f"{', '.join(blocked)} "
                            f"{'is a consumable and cannot' if len(blocked) == 1 else 'are consumables and cannot'} "
                            f"be returned.")
                    extra = " ".join(notes)
                except ToolError:
                    extra = None
        answer = quote + (f"\n\n{extra}" if extra else "")
        answer, meta = compose.maybe_polish(text, answer, chunks, facts=tuple(
            str(v) for v in (extra or "").replace("\n", " ").split() if any(ch.isdigit() for ch in v)))
        self._record_llm(tr, meta)
        return Turn(ANSWER, answer, confidence=conf, citations=cites)

    # ------------------------------------------------------------------
    # structured path: products
    # ------------------------------------------------------------------
    def _resolve_product(self, text: str, ent: dict, tr: dict) -> dict | None:
        """Pick the product the message is about, by name overlap with the catalogue."""
        if ent["skus"]:
            try:
                return self.svc.get_product(ent["skus"][0])
            except ToolError:
                return None
        try:
            catalogue = self.svc.search_products("")
        except ToolError:
            return None
        q = [w for w in dict.fromkeys(tokenize(text))
             if w not in GENERIC_PRODUCT_WORDS and w not in STOP and len(w) > 2]
        if not q:
            return None
        qset = set(q)
        scored = []
        for p in catalogue:
            name_terms = set(tokenize(p["name"])) | set(tokenize(p.get("category") or ""))
            desc_terms = set(tokenize(p.get("description") or ""))
            name_hits = qset & name_terms
            desc_hits = (qset & desc_terms) - name_hits
            score = 3 * len(name_hits) + 1.2 * len(desc_hits)
            # an exact product-name phrase in the message is decisive
            if p["name"].lower() in text.lower():
                score += 6
            scored.append((score, p, name_hits, desc_hits))
        scored.sort(key=lambda x: x[0], reverse=True)
        best = scored[0]
        second = scored[1][0] if len(scored) > 1 else 0
        tr["checks"].append(
            f"product match: {best[1]['name']} score {best[0]:.1f} "
            f"(name hits {sorted(best[2])}, desc hits {sorted(best[3])}); next best {second:.1f}")
        # advice questions ("how do I wash it", "between two sizes") are about the
        # product in front of the customer; a tie between similar items is fine
        advice = re.search(r"\b(wash|washing|clean|cleaning|scrub|dry|drying|care|"
                           r"size|sizing|fit|runs|between|should i (take|get)|"
                           r"wipe|immerse|sink|made of|material|fabric|waterproof|weight)\b", text, re.I)
        if best[0] < 3 or ((best[0] - second) < 1.5 and not advice):
            return None
        return best[1]

    def _product(self, text: str, s: Session, tr: dict, ent: dict) -> Turn:
        product = self._resolve_product(text, ent, tr)
        chunks = self.index.search(text, k=2)
        conf = self._retrieval_confidence(text, chunks)
        if product:
            return Turn(ANSWER, compose.product_answer(product, text, chunks) + self._faq_addendum(text),
                        confidence=0.9)
        # no specific product: maybe a general policy question
        wide = self.index.search(text, k=6)
        if wide:
            conf = max(conf, self._retrieval_confidence(text, wide))
            quote, cites = compose.policy_answer(text, wide)
            if quote and conf >= 0.40:
                return Turn(ANSWER, quote, confidence=conf, citations=cites)
        if ent["skus"]:
            return Turn(ANSWER, f"I couldn't find product {ent['skus'][0]} in the catalogue. "
                                f"Can you check the SKU on the product page?", confidence=0.5)
        s.pending = "product"
        return Turn(CLARIFY, compose.clarify_question("product"), reason="need_product",
                    confidence=0.3)

    # ------------------------------------------------------------------
    # unstructured path: policies
    # ------------------------------------------------------------------
    def _faq_addendum(self, text: str) -> str:
        """Quote the product-FAQ sentence when the question is advice, not a spec."""
        for pat, doc, section, sent in FAQ_ADVICE:
            if not pat.search(text):
                continue
            for c in self.index.chunks:
                if c.doc == doc and c.section == section and re.search(sent, c.text, re.I):
                    return f"\n\n{c.text}\n\nSource: {c.citation()}."
        return ""

    def _retrieval_confidence(self, text: str, chunks) -> float:
        if not chunks:
            return 0.0
        norm = self.index.normalize(chunks)
        cov = self.index.coverage(text, chunks)
        return round(0.55 * norm + 0.45 * cov, 3)

    def _policy(self, text: str, s: Session, tr: dict, r) -> Turn:
        for pat, label in POLICY_GAPS:
            if re.search(pat, text, re.I):
                tr["checks"].append(f"known policy gap: {label}")
                return self._escalate(
                    s, tr, reason="policy_gap", message=text,
                    checked=[f"Question is about {label}, which the current policy set does not cover",
                             "No policy document states an answer; nothing was quoted"],
                    order_id=s.known_order)
        hint = DOC_HINT.get(r.intent)
        # a billing question is answered by the payments policy even when the wording
        # was routed as a refund
        # the delivery charge and the cost of posting something back are different
        # questions, and they live in different documents
        if (re.search(r"\b(shipping|delivery|postage)\b.{0,40}\b(refund|refunded|free|cost)\b|"
                      r"\b(refund|refunded)\b.{0,40}\b(shipping|delivery|postage)\b", text, re.I)
                and not re.search(r"\breturn (shipping|postage)\b|\bpostage back\b", text, re.I)):
            hint = "Shipping"
        if (hint == "Returns Refunds"
                and re.search(r"\b(bank|charged|charge twice|hold|declined|authorisation|"
                              r"authorization|invoice|receipt|tax|vat)\b", text, re.I)
                and not re.search(r"\b(refund|money back|reimburse)\b", text, re.I)):
            hint = "Payments"
        chunks = self.index.search(text, k=6, boost_doc=hint)
        # the document the question names must appear in the answer: a question about
        # a delivery charge that is quoted from the returns policy answers half of it
        if hint:
            hinted = [c for c in chunks if c.doc == hint]
            if hinted and chunks and chunks[0].doc != hint:
                chunks = [chunks[0], hinted[0]] + [c for c in chunks[1:] if c is not hinted[0]]
        conf = self._retrieval_confidence(text, chunks)
        tr["confidence"].update({"retrieval": conf, "doc_hint": hint,
                                 "top": [c.citation() for c in chunks[:2]]})
        tr["checks"].append(
            f"policy search: {len(chunks)} passages, confidence {conf:.2f}"
            + (f", top: {chunks[0].citation()} ({chunks[0].score})" if chunks else ""))
        if not chunks or conf < 0.40:
            return self._escalate(
                s, tr, reason="low_confidence", message=text,
                checked=tr["checks"] + ["No policy section answered the question with enough confidence"],
                order_id=s.known_order)
        quote, cites = compose.policy_answer(text, chunks)
        quote, meta = compose.maybe_polish(text, quote, chunks)
        self._record_llm(tr, meta)
        return Turn(ANSWER, quote, confidence=conf, citations=cites)

    # ------------------------------------------------------------------
    def _privacy(self, text: str, s: Session, tr: dict, r) -> Turn:
        if re.search(r"\b(delete|remove|erase|export|correct|rectify|access request|dsar)\b", text, re.I):
            return self._escalate(s, tr, reason="privacy_request", message=text,
                                  checked=["Classified as a personal-data request"],
                                  order_id=s.known_order)
        chunks = self.index.search(text, k=2)
        conf = self._retrieval_confidence(text, chunks)
        if chunks and conf >= 0.35:
            quote, cites = compose.policy_answer(text, chunks)
            quote, meta = compose.maybe_polish(text, quote, chunks)
            self._record_llm(tr, meta)
            return Turn(ANSWER, quote, confidence=conf, citations=cites)
        return self._escalate(s, tr, reason="privacy_disclosure", message=text,
                              checked=["Could not confirm what may be disclosed"],
                              order_id=s.known_order)

    # ------------------------------------------------------------------
    def _escalate(self, s: Session, tr: dict, *, reason: str, message: str,
                  checked: list[str], order_id: str | None = None,
                  verified: str = "not applicable", priority: str | None = None,
                  amount: float | None = None) -> Turn:
        s.escalations[reason] += 1
        meta = escalation.REASONS.get(reason, escalation.REASONS["low_confidence"])
        # the ticket is read by staff, but keep customer email addresses out of
        # free-text fields: they are on the order record already
        def sanitize(t: str) -> str:
            return re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[email on order]", t or "").strip()
        ask = sanitize(message)[:240] or "See transcript"
        summary = f"{meta['label']}: {ask[:120]}"
        handoff = escalation.build_handoff(
            reason=reason,
            summary=summary,
            checked=checked,
            customer_ask=ask,
            order_id=order_id,
            verified=verified,
            priority=priority or meta["priority"],
            evidence=[h["evidence"] for h in tr.get("pre_gate", [])],
            customer_message=compose.handoff_customer_message(reason, order_id),
        )
        if amount is not None:
            handoff["amount"] = amount
        tr["handoff"] = handoff
        s.pending = None
        return Turn(ESCALATE, handoff["customer_message"], reason=reason,
                    confidence=0.0, handoff=handoff)

    # ------------------------------------------------------------------
    def _persist(self, tr: dict):
        os.makedirs(TRACE_DIR, exist_ok=True)
        name = "trace-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f") + ".json"
        with open(os.path.join(TRACE_DIR, name), "w", encoding="utf-8") as fh:
            json.dump(tr, fh, indent=2, ensure_ascii=False)


def shipped_but_not_delivered(order: dict, shipment: dict | None) -> bool:
    return bool(shipment) and order.get("status") != "delivered" and shipment.get("status") == "delivered"
