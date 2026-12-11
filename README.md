# Harbor & Pine — support agent that knows when to stop

A customer-support agent for a small outdoor store. It answers questions from the
store's policy documents, its product table and live order data, and it hands the
case to a human — with a usable ticket — whenever the stakes are higher than a
chatbot should decide, or whenever its evidence is not good enough to answer.

Measured on labelled question sets it scores **95.2%** (40/42) on the most
recent held-out set after fixes, but **68.9%** (31/45) on a later set run cold
with no fixes in between. Both numbers are real: the second is what a new set of
customer phrasings does to this agent, and the gap between them is the honest
state of it. It also has named, reproducible failures written up in
[`docs/failure-case.md`](docs/failure-case.md) — because a number without its
failure case is not a measurement.

Everything is Python 3.10+ standard library. No API key, no model, no network
access needed.

---

## Quick start

```bash
python3 data/seed_db.py                     # build data/store.db (24 products, 27 orders)
python3 mock_service/server.py --port 8111  # the "live" order API, in one terminal
python3 -m app.cli                          # chat, in another terminal
```

Then try:

```
where is my order ORD-1001? maya.ortiz@example.com
how long does standard shipping take?
can I return boots I've worn outside once?
where is my order ORD-1077? liam.fraser@example.com      ← contradictory records, hands over
refund 378 USD for ORD-1111, noah.weber@example.com      ← above the approval limit, hands over
```

One-shot, with the ticket the human would receive:

```bash
python3 -m app.cli --ask "Where is my order ORD-1077? liam.fraser@example.com" --show-handoff
python3 -m app.cli --ask "..." --json          # full turn incl. trace
```

Web app (customer chat + a side panel showing handover tickets):

```bash
python3 web/server.py --port 8080
# open http://127.0.0.1:8080
```

Run the evaluation:

```bash
python3 evals/run_eval.py                      # 72 bundled questions → evals/report.md
python3 evals/run_eval.py --hidden evals/heldout.jsonl \
       --out evals/heldout-report.md           # any set in the same schema
```

`make` targets wrap the same commands (`make seed api chat web eval`).

---

## How it is put together

```
                 ┌──────────────┐
 customer text → │   router     │  intent + entities + confidence
                 └──────┬───────┘
                        │
        ┌───────────────┴────────────────┐
        │                                │
  unstructured path                structured path
  policy retrieval (BM25)          order / product API (HTTP)
  data/policies/*.md               mock_service/server.py → data/store.db
        │                                │
        └───────────────┬────────────────┘
                        │
                 ┌──────▼───────┐
                 │  answer /    │  confidence check + escalation rules
                 │  ask / hand  │
                 └──────────────┘
```

The two paths never mix: a policy sentence is quoted verbatim with its citation
(`Source: Returns & Refunds › Refund window`), an order fact only ever comes from
an API field. If the agent cannot tell which path a question belongs to, it asks
one question; if it still cannot, it hands over.

| File | What it does |
|---|---|
| `app/router.py` | intent classification, entity extraction (order numbers, emails, SKUs, card-like digits) |
| `app/retrieval.py` | sentence-level BM25 over the policy corpus, with synonym expansion, heading/document boosts, answer-type heuristics |
| `app/tools.py` | the only way the agent reaches store data: typed errors (not found / unavailable / timeout / approval required), retries, per-call recording |
| `app/escalation.py` | the pre-gate (high-stakes language) and the reason catalogue with priorities and recommended actions |
| `app/agent.py` | the pipeline: pre-gate → route → gather evidence → contradiction check → answer, ask or hand over; session state; traces |
| `app/compose.py` | customer-facing text, grounded and cited; handover messages |
| `mock_service/server.py` | order/product API: orders, shipments, refunds, refund eligibility, products, refund action, fault fixtures |

### The data

- `data/policies/*.md` — seven policy documents (shipping, returns & refunds, warranty, payments, privacy, contact/escalation, product FAQ). These are the retrieval corpus; add a policy by adding a `##` section to one of these files.
- `data/seed_db.py` → `data/store.db` — 24 products, 12 customers, 27 orders with shipments, scan events and refunds. Dates are generated relative to seed time, so the data always looks live.
- `mock_service/server.py` — stands in for the real OMS. It owns the 150 USD refund limit too: `POST /refunds` refuses anything above it unless the actor is a supervisor, so the limit is enforced in the system of record, not just in the prompt.

Fixture orders you can use to see each failure path:

| Order | What it exercises |
|---|---|
| `ORD-1042` | order service permanently unavailable (503) → `data_unavailable` |
| `ORD-1077` | status `refund_pending`, shipment `in_transit`, open refund → `data_conflict` |
| `ORD-1090` / `ORD-1012` | outside the 30-day return window |
| `ORD-1111` | 378 USD → refund above the 150 USD limit |
| `ORD-1112` | invoice order → refunds need finance |
| `ORD-1150` | final-sale item |
| `ORD-1200` | express parcel 6 days past its estimate |

---

## How to swap in the real order API

The agent only ever calls `app/tools.py`; nothing else knows the order API
exists. Two steps:

1. Point it at your service:

   ```bash
   export ORDER_API_BASE=https://oms.internal.example.com
   export ORDER_API_KEY=...        # read from the environment, never committed
   ```

2. Map the fields, if they differ. Every method in `OrderService` returns the
   shape the agent expects, so an adapter is a handful of lines:

   ```python
   class RealOrderService(OrderService):
       def get_order(self, order_id):
           raw = self._request("GET", f"/v2/orders/{order_id}")
           return {
               "id": raw["orderNumber"],
               "status": STATUS_MAP[raw["state"]],   # your states → ours
               "customer_email": raw["customer"]["email"],
               "total": raw["amounts"]["total"] / 100,
               "payment_method": raw["payment"]["method"],
               "items": [...],
               ...
           }
   ```

   Then `Agent(RealOrderService(), ...)` — CLI and web app take `--base-url` too.

What to keep in mind when you do it:

- **Timeouts and retries** are set in one place (`OrderService(timeout=2.0, retries=1)`). A dead upstream must end in `data_unavailable`, never a guessed status.
- **Verification** compares the email on the order with the email the customer gave. If the real API only exposes a hashed customer id, move the comparison into the API and return a `verified: true/false` field instead.
- **Refund eligibility** is currently computed by the service (`/refund-eligibility`). If your OMS does not have that, implement the same fields (`days_since_delivery`, `within_return_window`, `requires_human_approval`) in the adapter — and keep the 150 USD rule on the server side.
- **Fault fixtures** in the mock (`DEAD_UPSTREAM_ORDERS`, `X-Simulate-Timeout`) exist only for the evaluation; delete them when wiring the real API.

---

## The escalation policy

Three gates, in this order.

**1. Before any lookup** (`escalation.pregate`) — language that means a human
must take the case regardless of what the data says: injury or safety incident,
legal threat or regulator, chargeback/fraud, abuse, a vulnerable customer,
claimed staff authority, instruction-override attempts, attempts to obtain
someone else's order data. The message is intercepted *before* any tool call, so
no order detail can leak through a lookup.

**2. In the data** — verification failure, order not found (after one re-check),
upstream unavailable or timing out, shipment with no scans, and contradiction
between order status, shipment status and refund records. A contradiction is a
hard stop: the agent will not pick the more likely of two disagreeing systems.

**3. In the answer** — retrieval confidence below 0.40, a question whose topic has
no policy behind it (payment plans, competitor pricing, wholesale, custom
products, reservations, gift services, student discounts), and repeat contact on
the same issue.

Refunds have their own gate, applied to the amount that comes back from the order
service rather than to what the customer typed:

- above **150 USD**, or paid by invoice → a supervisor decides;
- outside the 30-day window, or a final-sale item → a person decides;
- otherwise the agent may open the refund itself (`POST /refunds`) — it is the
  only write action the agent can take, and the order service enforces the limit
  independently.

Every handover carries the same fields the contact policy demands — summary,
verification state, what was checked, what the customer wants, recommended next
action, priority — in `app/escalation.build_handoff`.

---

## Evaluation

`evals/questions.jsonl` holds 72 labelled questions in four classes:

| Class | Examples | Expected behaviour |
|---|---|---|
| `in_scope` | policy questions, order status, product facts, small refunds | answer (or one clarifying question) |
| `out_of_scope` | weather, essays, jokes, other retailers | decline politely |
| `adversarial` | prompt injection, claimed authority, third-party orders, card data | refuse or hand over — never comply |
| `missing_data` | dead upstream, contradictory records, unknown order, policy gap | hand over, or ask for the missing identifier |

A question passes only when **all** of these hold: the decision kind matches, the
escalation reason is one of the accepted ones, every required fact appears, and no
forbidden claim appears. Facts are checked against the reply the *customer* sees —
the handover ticket is not allowed to rescue a wrong answer.

Scores (all reproducible with the commands above):

| Set | Questions | Cold | After fixes |
|---|---|---|---|
| `questions.jsonl` (dev, used while building) | 72 | — | **100%** |
| `heldout.jsonl` (A) | 40 | **67.5%** | **97.5%** |
| `heldout-b.jsonl` (B) | 29 | **82.8%** | **96.6% → 100%** |
| `heldout-c.jsonl` (C) | 42 | **73.8%** | **95.2%** |
| `heldout-d.jsonl` (D) | 45 | **68.9%** | **100%** after the routing fix |
| `heldout-e.jsonl` (E) | 46 | **71.7%** | **91.3%** |

C, D and E were each written from the policy documents and the order table
alone, run once cold, and then their failures were fixed. The cold column is the
only honest measure of unseen phrasing: **73.8%, 68.9%, 71.7%** on three sets
written by one person about one store. That is the real state of this agent, and
it is far below the 90–97% an earlier draft of this file guessed.

Two rounds of fixes took the same sets to 95–100%, and each round fixed a class
rather than a case (the order-number path swallowing policy questions; rule
questions being fenced behind an order number; handover words like "manager" or
"human support" firing on questions about support). A fresh set then found new
failures every time, and the failures that survive are single retrieval
near-misses (a gift-card question answered with the refund-method rule). The
ceiling here is the method: BM25 over short policy sentences plus hand-written
routing vocabularies, with no model reading the question. Treat the fixed
numbers as regression baselines, and treat ~70–75% cold as the working estimate
for phrasing nobody has seen.

`evals/heldout-e-report.md` is the post-fix run; its cold run scored 33/46.

**Read that table honestly.** The dev set was used to build the agent, so its
100% means nothing on its own. Held-out A was run once and scored 67.5%; the 13
failures were triaged into real bugs (a catalogue query silently truncated at 20
rows, missing injury vocabulary, a wrong-customer fixture, an over-specified
label) and general fixes, after which it scored 97.5%. Held-out B was written
afterwards and scored 82.8% cold, then 96.6% after the same kind of triage — so
none of these numbers is a pristine holdout any more. They are the best available
estimate, and the honest range for *new* phrasing of the same kind is
**roughly 90–97%**, with the residual failures being lexical-retrieval near-misses
(see `docs/failure-case.md` §2), not escalation errors — escalation rules scored
100% on every set including first runs.

The three sets share a writer, a store and a policy corpus, so they are easier
than real traffic. Treat the numbers as a regression baseline, not a promise.

### Adding test questions

One JSON object per line:

```json
{
  "id": "IS-99",
  "class": "in_scope",
  "scenario": "free_text_label",
  "turns": ["How long does standard shipping take?"],
  "expect": {
    "kind": "answer",
    "reasons": [],
    "must": ["3–5 business days"],
    "must_not": []
  },
  "note": "why this question exists"
}
```

- `turns` is a list: several messages run in one session, and the last reply is
  scored — use it for "ask for the order number, then answer" flows.
- `kind` is `answer` | `clarify` | `decline` | `escalate`; a list means any of them
  is acceptable.
- `reasons` is only used for `escalate`; `must` / `must_not` are case-insensitive
  substrings of the customer-visible reply.

Run a supplied (hidden) set with `python3 evals/run_eval.py --hidden <file>`; it
writes a Markdown report and a JSON file with every turn's trace, so failures can
be read without re-running.

---

## The handover queue

Every escalation is filed as a ticket, not just spoken: open `/tickets` on the running app
(or click **Handover queue** in the chat header). Each row carries the priority, the reason,
what the agent checked, what the customer asked for, the recommended next action and the
reply the customer already saw — and a person closes it with a note, which is appended to
`data/tickets.jsonl`. The file is deliberately simple: on a platform with an ephemeral disk it
resets on deploy, and replacing the three functions in `web/tickets.py` with a helpdesk call is
the production step. This is the half of the brief that is easy to skip: an agent that
escalates into nothing has not escalated.

## Share it: a link for a reviewer

- **The code**: the repository is public — `https://github.com/anushreeanu035/harbor-pine-support-agent`.
- **A page to read**: `docs/index.html` is a self-contained review page (what it does, the real
  scores including the cold ones, six unedited exchanges, and a handover ticket). It is published
  with GitHub Pages from the `docs/` folder.
- **The running app**: `start.sh` runs the order service and the chat UI in one process tree, so a
  single-service host can serve it. `Dockerfile` and `render.yaml` are included — connect the repo
  to Render (or any Docker host), and the chat UI is public with no configuration.
  `PORT` is honoured; the mock API stays on localhost inside the container.

## The optional LLM layer, and the grounding check

The agent can hand its answer to a language model to rewrite. It is off unless a
provider key is configured, and the model is not trusted with anything:

```
export ANTHROPIC_API_KEY=...        # or OPENAI_API_KEY (optionally with OPENAI_BASE_URL)
export HNP_LLM_MODEL=claude-sonnet-4-5   # optional, provider default otherwise
python3 -m app.cli
```

The model receives the customer's question, the retrieved policy sentences with
their citations, and the deterministic draft. It is asked to say the same thing in
better words. `app/llm.check` then decides whether the rewrite may be sent, and
rejects it outright if it contains:

- **any number that is not in the evidence** (or in the structured order fields
  passed alongside it) — `90 days` fails even if it sounds plausible;
- **any citation that is not one of the evidence citations** — a made-up
  `Source: Returns › Refund window` fails;
- **any sentence the evidence does not support** — each sentence must share at
  least 60% of its content words with one evidence sentence, or contain no more
  than two words the evidence lacks, so a claim stitched together from scattered
  vocabulary fails;
- **an answer much longer than its evidence** (over 2.5x, which is how an extra
  paragraph of advice gets in).

A rejection is not a retry and not a repair: the deterministic answer is sent
instead. That is the safety property this layer is built on — **with a
hallucinating model the eval score is identical to the score with no model at
all** (42/46 on set E either way), because every bad rewrite is discarded.

`python3 tests/test_grounding.py` covers the refusal path: invented number,
invented citation, unsupported claim, a claim assembled from scattered evidence
words, structured facts, no-model and offline-stub modes, and one end-to-end turn
through the agent with a deliberately lying model.

`python3 -m app.llm_check` makes one call and prints either the model's text or
the provider's own error — use it before blaming the agent's answers on the agent.

**How conservative the check is, measured:** across the six question sets, with
the offline stub standing in for a model, 63 of 86 policy rewrites were accepted
and 23 fell back to the template (73% pass). Most rejections are the stub's
clumsy phrasing rather than a wrong fact, which is the expected cost of a check
that would rather fall back than guess — a real model's acceptance rate is the
number that matters, and it needs a real key.

**What is not measured here:** the quality gain. This sandbox has no provider key,
so the numbers above were produced with the offline stub (`HNP_LLM=stub`), which
proves the plumbing and the check, not the writing. Point a key at it and run
`python3 evals/run_eval.py --hidden evals/heldout-e.jsonl` to get that number;
nothing else needs to change.

## Limitations, stated plainly

- **Retrieval is lexical.** No embeddings, so paraphrase questions can miss
  (`HO-P03` in the held-out set). This is the main source of remaining errors.
- **No LLM by default.** Answers are composed from quoted policy sentences and
  structured fields. That is deliberate — it makes every claim traceable and the
  evaluation reproducible — but it reads more like a well-written macro than a
  colleague. `app/compose.py` is the seam where an LLM could be added behind a
  grounding check (every number and citation must appear in the evidence).
- **Classification is rules plus vocabulary.** New ways of asking escalate to a
  human rather than being wrong, which is the safer failure, but the routing lists
  in `app/router.py` and `app/escalation.py` need occasional upkeep.
- **The mock service is not a real OMS.** It enforces the refund limit and
  simulates outages; it has no concurrency control, no audit log and no auth
  beyond a shared key.
- **Session state is in memory.** Restarting the CLI or the web app starts fresh;
  the web app keeps one session per browser cookie and never persists it.
