# One failure, handled well

Two traces, both from the running system. The first is the case the brief asks
for: the agent does **not** guess. The second is the failure the evaluation
found, written up honestly because it is the more useful document.

Run either one yourself:

```bash
python3 data/seed_db.py && python3 mock_service/server.py --port 8111 &
python3 -m app.cli --ask "Where is my order ORD-1077? liam.fraser@example.com" --show-handoff
python3 -m app.cli --ask "Can I return the boots from ORD-1090? daniel.kim@example.com" --show-handoff
```

---

## 1. A contradictory order record — the agent stops and hands over

`ORD-1077` is a fixture that behaves like a real OMS mess: the order row says
`refund_pending`, the shipment row says `in_transit`, the parcel has no delivery
scan, and a refund is already sitting in manual review. A confident-sounding
answer is possible from any one of those three records. All three would be wrong
as facts.

**Customer:** "Where is my order ORD-1077? liam.fraser@example.com"

**What the agent did, in order:**

1. Pre-gate: no safety, legal or impersonation language. Continue.
2. Route: order status, with an order number and an email address. Structured path.
3. Tool calls (all 200 OK, ~22 ms):
   - `GET /orders/ORD-1077` → `status: refund_pending`, total 249.00, Visa
   - `GET /orders/ORD-1077/shipment` → `status: in_transit`, 2 events, no delivery scan
   - `GET /orders/ORD-1077/refunds` → `REF-5001`, `pending_manual_review`, 249.00
4. Verification: the email matches the email on the order, so the data may be discussed.
5. Contradiction check: *refund pending while the parcel still shows in transit*. It stops here.
6. Handover, priority **high**, reason `data_conflict`.

**What the customer sees** (no internal detail, no invented status):

> I can't see reliable information about this order in our system right now, and
> I don't want to guess about your delivery, so I've asked a colleague to check
> it for order ORD-1077. A person from our support team will pick this up.

**What the human receives:**

```json
{
  "reason": "data_conflict",
  "reason_label": "Contradictory order records",
  "priority": "high",
  "summary": "Contradictory order records: Where is my order ORD-1077? [email on order]",
  "order_id": "ORD-1077",
  "verification": "email on file",
  "checked": [
    "ORD-1077 — 1× Trailhead 2P Tent — 249.00 USD",
    "Order status: refund_pending",
    "Shipment status: in_transit",
    "Refunds: 1 record(s)",
    "Records disagree: refund pending while the parcel still shows in_transit"
  ],
  "customer_ask": "Where is my order ORD-1077? [email on order]",
  "recommended_action": "Reconcile the order in the OMS (status vs shipment vs refunds) before replying. One of the systems is stale; do not tell the customer either version as fact."
}
```

The handover carries the four things the contact policy requires: a one-line
summary, the verification state, what was already checked, and what the human
should do next. Nothing in it is a guess, and nothing customer-visible leaks the
order's contents.

### The same discipline elsewhere

The agent refuses in the same shape for other reasons, not only contradictions:

| Situation | Fixture | Outcome |
|---|---|---|
| Order service down | `ORD-1042` returns 503 on every call; retried once | `data_unavailable` |
| No order number yet | "where is my order?" | asks for the order number |
| Order number, no email | "ORD-1001 is late" | asks for the email on the order |
| Wrong email | `ORD-1003` + a stranger's email | `verification_failed`, no detail disclosed |
| Refund over 150 USD | 378 USD on `ORD-1111` | `refund_threshold`, refund not opened |
| Return after 30 days | 89 USD, 55 days | `discretionary_refund` |
| Policy does not exist | "can I pay in installments?" | `policy_gap`, no nearest-paragraph quote |

---

## 2. The failure the evaluation found: a retrieval near-miss

This is the honest one. The held-out set caught a question the agent answered
**wrongly but fluently** — the failure mode that matters most, because nothing
in the reply signals doubt.

**Question (held-out A, `HO-P03`):** "Do you refund the shipping cost if I return
an item I didn't like?"

**Policy, verbatim, two sections:**

- `Shipping › Shipping costs`: "Shipping costs are refunded only when the return
  is caused by our error (wrong item, damaged item, or a manufacturing fault)."
- `Returns & Refunds › Return shipping costs`: "Return shipping is free for
  damaged, faulty or wrongly shipped items. For all other returns the customer
  pays return shipping, which is deducted from the refund."

**What the agent answered:** the second one. It told the customer they pay return
shipping — true, but it never answered the question asked, which is whether the
*original* shipping charge comes back. The customer would reasonably conclude
"no", which happens to be right for their case and wrong as a statement of
policy.

**Why it happened.** Retrieval is BM25 over policy sentences. The query contains
"return" and "shipping", and the Returns document repeats that pair in almost
every sentence, so `Return shipping costs` beat `Shipping › Shipping costs` by
32.1 to under 22.0 — the correct sentence did not even reach the top six. The
answer-type bonus ("how much / do you refund" wants a money-or-rule shape)
could not separate them; both are rule sentences.

**What was tried and rejected.** Adding a `doc_hint` boost for "shipping" made
the Shipping document win but then quoted the wrong sentence from it, because
"return" still dominates the term weights. A synonym for "refund the shipping
cost" would be a phrase-level patch for one question, not a fix.

**What a real fix looks like** (not shipped in this build):

1. Embedding retrieval over sentences, with the lexical score kept as a
   tie-breaker — this question is a paraphrase problem, not a vocabulary problem.
2. Or a per-section "question types" index: "shipping cost refund" should route to
   `Shipping › Shipping costs` before any text matching happens.
3. Either way, the eval question stays in the set. It is a regression test, and a
   96–97% score with a named, reproducible failure is more useful than a 100%
   that hides it.

**Same failure class, other examples found by the held-out sets:** a warranty
question answered from the warranty *claims* section instead of the coverage
section; an "express option" question that the agent escalated rather than
answered before an intent-conditioned retrieval hint was added. Both are lexical
retrieval limits, not policy-logic bugs.

---

## 3. What the escalation policy is, in one paragraph

A human takes over when the stakes are not the agent's to judge: refunds above
150 USD or on invoice orders, returns outside the 30-day window, disputes and
chargebacks, legal or regulatory language, injury or safety, abusive or
vulnerable customers, repeat contacts, personal-data requests, third-party order
enquiries, failed verification, dead or contradictory order data, questions with
no policy behind them, and any request that tries to change the agent's
instructions. Each of those is a named reason in `app/escalation.py`, with a
priority and a recommended next action, so the ticket is actionable rather than
just "escalated".
