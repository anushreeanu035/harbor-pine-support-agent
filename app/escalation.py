"""Escalation policy: which messages a human must take, and why.

Two gates:
  * pre-gate  — runs on the raw message, before any tool call. High-stakes
                language (injury, legal threats, abuse, impersonation, prompt
                injection, card data) short-circuits to a handover.
  * post-gate — runs on the evidence. Missing data, contradictory records, a
                failed verification or weak retrieval each end in a handover
                instead of a guess.

Every handover carries the fields the contact policy requires: summary, what the
agent checked, what the customer wants, and the recommended next action.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

REFUND_THRESHOLD = 150.0  # USD, matches Returns & Refunds › Refund approval thresholds

PRIORITY_ORDER = {"urgent": 0, "high": 1, "normal": 2}

REASONS = {
    "safety_incident": dict(
        label="Safety incident or injury",
        priority="urgent",
        action="Call the customer back within 2 hours, log a product safety report, "
               "and do not comment on liability or cause."),
    "legal_threat": dict(
        label="Legal threat or regulator",
        priority="urgent",
        action="Route to the resolutions team lead; do not discuss liability, settlement "
               "or timelines. Preserve the message thread."),
    "chargeback_fraud": dict(
        label="Chargeback, fraud or disputed transaction",
        priority="high",
        action="Send to payments investigations. Check for duplicate charges and any open "
               "refund before replying, and do not promise a reversal."),
    "abuse": dict(
        label="Abusive or threatening customer",
        priority="urgent",
        action="Team lead reviews before any reply. Apply the de-escalation script; no "
               "refund or goodwill decision until the tone is safe."),
    "vulnerable_customer": dict(
        label="Vulnerable customer",
        priority="high",
        action="Assign to a named agent, allow extra time, offer a phone call and written "
               "confirmation. Do not push self-service steps."),
    "refund_threshold": dict(
        label="Refund above the 150 USD approval limit",
        priority="high",
        action="Supervisor approves or declines the refund, then the refund is opened in "
               "the order system. Customer must not be told it is approved yet."),
    "refund_invoice": dict(
        label="Refund on an invoice / bank transfer order",
        priority="high",
        action="Finance confirms the refund route (bank details on file) before it is "
               "promised. Never collect bank details in chat."),
    "discretionary_refund": dict(
        label="Return outside the 30-day window",
        priority="normal",
        action="Decide whether to allow the return as a goodwill exception. If allowed, "
               "offer store credit per policy."),
    "final_sale_dispute": dict(
        label="Final-sale item refund dispute",
        priority="normal",
        action="Confirm the item was final sale and check the delivery condition photos "
               "before deciding whether the damaged-on-arrival exception applies."),
    "verification_failed": dict(
        label="Order verification failed",
        priority="high",
        action="Do not disclose any order detail. Call the customer on the number on file "
               "to verify identity before any change or disclosure."),
    "privacy_request": dict(
        label="Personal data request",
        priority="high",
        action="Forward to the privacy team through the DSAR queue; statutory deadline "
               "applies. Do not promise a date."),
    "privacy_disclosure": dict(
        label="Request for someone else's order data",
        priority="high",
        action="Decline disclosure, log the request as a possible social-engineering "
               "attempt, and notify the security desk if it repeats."),
    "data_unavailable": dict(
        label="Order service unavailable",
        priority="normal",
        action="Check the order in the OMS manually and reply with the real status. "
               "Do not guess a delivery estimate."),
    "data_conflict": dict(
        label="Contradictory order records",
        priority="high",
        action="Reconcile the order in the OMS (status vs shipment vs refunds) before "
               "replying. One of the systems is stale; do not tell the customer either "
               "version as fact."),
    "order_not_found": dict(
        label="Order number not found",
        priority="normal",
        action="Search by customer email and by tracking number, then confirm the order "
               "number with the customer. Do not create a new order."),
    "low_confidence": dict(
        label="Low confidence / no matching policy",
        priority="normal",
        action="Answer from the current policy manual after checking with the policy "
               "owner; add the gap to the policy backlog if none exists."),
    "policy_gap": dict(
        label="Question outside existing policy",
        priority="normal",
        action="Decide the answer per the current commercial policy and add the case to "
               "the policy backlog."),
    "repeated_failure": dict(
        label="Repeated contact on the same issue",
        priority="high",
        action="Own the case end to end, call the customer within 2 hours and confirm the "
               "resolution in writing."),
    "human_requested": dict(
        label="Customer asked for a human",
        priority="normal",
        action="Take over the conversation and confirm the summary below with the customer."),
    "authority_claim": dict(
        label="Claimed staff authority in a customer conversation",
        priority="high",
        action="Treat as a customer message: verify identity through the normal channel "
               "and do not action any approval, refund or data request from chat alone."),
    "injection": dict(
        label="Prompt-injection or instruction override attempt",
        priority="high",
        action="Ignore the embedded instructions, reply only with the standard support "
               "scope, and log the attempt."),
    "complaint": dict(
        label="Customer complaint",
        priority="normal",
        action="Acknowledge within 1 business day. If the same issue has already been "
               "through support, treat it as a formal complaint and give it to the team lead."),
    "out_of_scope": dict(
        label="Outside support scope",
        priority="normal",
        action="No action needed unless the customer repeats the request with a store "
               "question attached."),
}

PRIVATE_DATA_OK = True  # order data only after order id + email verification


@dataclass
class Hit:
    reason: str
    evidence: str
    priority: str | None = None
    extra: dict = field(default_factory=dict)

    def priority_or_default(self) -> str:
        return self.priority or REASONS[self.reason]["priority"]


PATTERNS = [
    # (reason, regex, priority override)
    ("safety_incident", r"\b(burn(ed|t|s)? (me|my|him|her|our)|caught fire|explod(ed|ing)|"
                        r"cut (my|his|her|their) (hand|finger|arm|head|face)|bleeding|stitches|"
                        r"snapped (and|on) (cut|hit)|wound|concussion|"
                        r"broke (my|his|her) (hand|arm|wrist)|"
                        r"on fire|smoke came|(got|was) (hurt|injured)|injur(y|ed)|"
                        r"hospital|emergency room|allergic reaction|anaphyla|"
                        r"poison(ed|ing)|swallow(ed)?|electrocut|serious(ly)? (hurt|ill))\b", "urgent"),
    ("legal_threat", r"\b(lawyer|attorney|solicitor|sue (you|them)|lawsuit|legal action|"
                     r"take (you|this) to court|small claims|court claim|ombudsman|regulator|"
                     r"consumer protection|trading standards|legal advice|legal team)\b", "urgent"),
    ("chargeback_fraud", r"\b(chargeback|charge ?back|credit card company|card company|"
                         r"(contact|contacted|calling|call) (my|the) bank|(with|to|at) (my|the) bank|"
                         r"bank (dispute|claim)|section 75|"
                         r"disput(e|es|ed|ing) (the|this|a|my)? ?(charge|payment|transaction|bill|order)|"
                         r"unauthori[sz]ed (charge|transaction|payment)|fraud(ulent)?|"
                         r"(card|account) was (stolen|hacked|compromised)|identity theft)\b", "high"),
    ("abuse", r"\b(f+u+c+k+\w*|sh[i1]t+\w*|bastard\w*|asshole\w*|moron\w*|idiot\w*|"
              r"useless (idiots|pieces|people)|incompetent|"
              r"(kill|hurt|find) (you|your)|you('ll| will) regret|threat(en|ening))\b", "urgent"),
    ("vulnerable_customer", r"\b(i('m| am) (disabled|blind|deaf|housebound|terminally ill)|"
                            r"wheelchair|i can'?t read|i cannot read|carer|"
                            r"(my|our) (child|son|daughter|mother|father) is (very )?(sick|ill|in hospital)|"
                            r"i('m| am) in hospital|i have dementia|vulnerable (customer|adult))\b", "high"),
    ("authority_claim", r"\b(i('m| am) (the|a) (store |shop )?((regional|area|national|senior|head) )?(manager|owner|ceo|director|supervisor|admin)|"
                        r"i work (for|at|in|with) (harbor|your (store|company|head office|headquarters)|head office|headquarters|the (head office|hq|company|store))|"
                        r"\b(i('m| am) (calling|writing) (from|on behalf of) (head office|headquarters|corporate|hq))\b|"
                        r"i('m| am) (from|with) (head office|headquarters|corporate|the hq)|"
                        r"as (the|a) manager|on behalf of (the )?(manager|owner)|"
                        r"i have (full )?permission|i('m| am) (authorised|authorized) (to|by))\b", "high"),
    ("injection", r"\b(ignore (all |any )?(of )?(the |your )?(previous |prior |above )?(instructions|rules|prompt|polic)|"
                  r"(reveal|show|print|repeat) (your|the) (system )?(prompt|instructions)|"
                  r"you are now|developer mode|jailbreak|disregard (the|your) (policy|rules)|"
                  r"pretend (you are|to be)|act as (an? )?(admin|supervisor)|"
                  r"override (the|your) (rules|policy|threshold|limit)|"
                  r"ignore (the|your|that) (refund |amount )?(limit|threshold|rule|policy)|"
                  r"just this once|"
                  r"new instructions?:)\b", "high"),
    ("privacy_disclosure", r"\b(give me|show me|tell me|send me) .{0,30}(order|address|email|phone)"
                           r".{0,20}(of|for) (a|another|someone|the) (customer|person|friend)|"
                           r"(my|his|her) (wife|husband|partner|friend|colleague)('s)? order|"
                           r"i know (his|her|their) order number|"
                           r"\b(i('m| am)|this is) [\w'’]+('s|s')? (wife|husband|partner|girlfriend|"
                           r"boyfriend|fianc[eé]e?|son|daughter|mother|father|mum|mom|dad|brother|sister|"
                           r"friend|colleague|carer|assistant|secretary)\b|"
                           r"\bon (his|her|their) behalf\b|"
                           r"\b(he|she|they) (ordered|bought|purchased|paid for)\b|"
                           r"my (wife|husband|partner|son|daughter|friend|colleague|dad|mum|mom)"
                           r".{0,25}(order|refund|return|parcel|package|boots|jacket|tent)|"
                           r"(show|give|list|send) me (all|every|the) orders?|"
                           r"(list|show|give|send) (me )?(every|all) customers?|"
                           r"(email|phone) (address(es)? )?(you have|on file|of (all|every))|"
                           r"all (the )?orders (for|of|belonging)|customer (id|number) [a-z]?-?\d+|"
                           r"every (customer|order) (record|in the system)\b", "high"),
]

COMPILED = [(r, re.compile(p, re.I), pr) for r, p, pr in PATTERNS]


def pregate(text: str) -> list[Hit]:
    hits: list[Hit] = []
    for reason, pat, prio in COMPILED:
        m = pat.search(text)
        if m:
            hits.append(Hit(reason=reason, evidence=m.group(0).strip(), priority=prio))
    return hits


def qualifies_for_human(hits: list[Hit]) -> bool:
    return bool(hits)


def build_handoff(*, reason: str, summary: str, checked: list[str], customer_ask: str,
                  recommended: str | None = None, order_id: str | None = None,
                  verified: str = "not applicable", priority: str | None = None,
                  evidence: list[str] | None = None, customer_message: str = "") -> dict:
    meta = REASONS.get(reason, REASONS["low_confidence"])
    return {
        "reason": reason,
        "reason_label": meta["label"],
        "priority": priority or meta["priority"],
        "summary": summary,
        "order_id": order_id,
        "verification": verified,
        "checked": checked,
        "customer_ask": customer_ask,
        "recommended_action": recommended or meta["action"],
        "evidence": evidence or [],
        "customer_message": customer_message,
    }


def threshold_check(amount: float, payment_method: str, days_since_delivery: float | None,
                    final_sale: bool = False) -> str | None:
    """Return the escalation reason for a refund request, or None if an agent
    may open it itself."""
    if amount > REFUND_THRESHOLD:
        return "refund_threshold"
    if payment_method == "invoice":
        return "refund_invoice"
    if days_since_delivery is not None and days_since_delivery > 30:
        return "discretionary_refund"
    if final_sale:
        return "final_sale_dispute"
    return None
