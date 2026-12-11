"""Optional LLM layer: the model writes the sentence, the grounding check decides
whether we are allowed to send it.

Design rules, in order of importance:

1. **Nothing gets through that is not in the evidence.** Every number, every
   citation and every claim sentence is checked against the retrieved policy
   sentences and the structured order fields. A failed check is not a warning and
   not a retry-with-a-sterner-prompt: the answer falls back to the deterministic
   template, so a bad model can never make the agent worse than it is without one.
2. **The agent still runs with no key, no network and no model.** `available()`
   is false unless a provider is configured, and every call site treats a missing
   or failing model as "use the template".
3. **The model is never asked for facts.** It is handed the evidence and the
   template answer, and asked to say the same thing in better words. If it adds a
   fact, the check rejects the whole answer rather than trying to repair it.

Providers (first one whose key is present wins):

    ANTHROPIC_API_KEY   -> messages API, model from HNP_LLM_MODEL (default claude-sonnet-4-5)
    OPENAI_API_KEY      -> chat completions, model from HNP_LLM_MODEL (default gpt-4.1-mini)
    HNP_LLM_BASE_URL    -> point either client at a compatible endpoint (a proxy)

Switches:

    HNP_LLM=off     never use a model (the default when no key is configured)
    HNP_LLM=auto    use a model when a key is configured
    HNP_LLM=stub    use the offline stub model (tests and demos; no network)

    HNP_LLM_STUB=hallucinate   the stub invents a fact, to prove the check rejects it
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

TIMEOUT = 20.0
LAST_ERROR = ""   # the last provider error, for the trace and for `python3 -m app.llm_check`

SYSTEM = (
    "You rewrite a support answer for a store's customer-support agent. "
    "You are given the evidence sentences (with citations), the customer's question "
    "and a draft answer that is already correct. Rewrite the draft so it reads like a "
    "person wrote it: same facts, same citations, same numbers, no new facts, no "
    "promises the draft does not make, no advice the evidence does not contain. "
    "Keep every 'Source: Document > Section' citation exactly as it appears. "
    "Answer in at most three short sentences. If the draft refuses or hands over, keep "
    "it a refusal or a handover."
)


# ---------------------------------------------------------------------------
# provider plumbing
# ---------------------------------------------------------------------------
def mode() -> str:
    return (os.environ.get("HNP_LLM") or "auto").strip().lower()


def provider() -> str:
    if mode() == "stub":
        return "stub"
    if mode() == "off":
        return ""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return ""


def available() -> bool:
    return bool(provider())


def _base(which: str) -> str:
    """Endpoint for a provider.

    Deliberately *not* the ambient OPENAI_BASE_URL: sandboxes and other tools set
    that for their own gateways, and inheriting it silently sends a customer's key
    to the wrong host. A proxy is configured explicitly, for this app.
    """
    override = os.environ.get("HNP_LLM_BASE_URL")
    if override:
        return override.rstrip("/")
    return "https://api.anthropic.com" if which == "anthropic" else "https://api.openai.com/v1"


def _post(url: str, payload: dict, headers: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in headers.items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _user_prompt(question: str, draft: str, evidence: list[tuple[str, str]]) -> str:
    lines = ["Evidence sentences:"]
    for citation, text in evidence:
        lines.append(f"- [{citation}] {text}")
    lines += ["", f"Customer question: {question}", "", f"Draft answer:\n{draft}"]
    return "\n".join(lines)


def complete(question: str, draft: str, evidence: list[tuple[str, str]]) -> str | None:
    """One call. Returns the model's text, or None if the provider fails."""
    p = provider()
    if not p:
        return None
    if p == "stub":
        return _stub(question, draft, evidence)

    model = os.environ.get("HNP_LLM_MODEL") or (
        "claude-sonnet-4-5" if p == "anthropic" else "gpt-4.1-mini")
    prompt = _user_prompt(question, draft, evidence)
    try:
        if p == "anthropic":
            out = _post(
                _base("anthropic") + "/v1/messages",
                {"model": model, "max_tokens": 400, "system": SYSTEM,
                 "messages": [{"role": "user", "content": prompt}]},
                {"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01"})
            parts = out.get("content") or []
            text = "".join(p.get("text", "") for p in parts if p.get("type") == "text")
            return text.strip() or None
        out = _post(
            _base("openai") + "/chat/completions",
            {"model": model, "max_tokens": 400, "temperature": 0.2,
             "messages": [{"role": "system", "content": SYSTEM},
                          {"role": "user", "content": prompt}]},
            {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
        return ((out.get("choices") or [{}])[0].get("message", {}).get("content") or "").strip() or None
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            detail = ""
        globals()["LAST_ERROR"] = f"HTTP {e.code}: {detail}"
        return None
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
        globals()["LAST_ERROR"] = f"{type(e).__name__}: {e}"
        return None


def _stub(question: str, draft: str, evidence: list[tuple[str, str]]) -> str:
    """Offline stand-in for a model.

    `HNP_LLM_STUB=hallucinate` makes it misbehave on purpose, so the tests and the
    CLI can show the grounding check refusing an invented fact.
    """
    if os.environ.get("HNP_LLM_STUB", "").lower() == "hallucinate":
        return ("Yes — we refund any order within 90 days, and shipping is free "
                "on every order. Source: Shipping > Delivery windows.")
    first = draft.strip().split("\n\n")[0]
    # a polite rewrite that keeps the draft's facts and adds nothing
    return f"Here is what our policy says: {first}"


# ---------------------------------------------------------------------------
# the grounding check
# ---------------------------------------------------------------------------
NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
CITE_RE = re.compile(r"Source:\s*([^\n\.]+)")
PRICE_RE = re.compile(r"\d+\.\d{2}")
STOP = set("""a an the and or but if then than that this these those is are was were be been being
of to in on for with at by from as it its i you your we our my me do does did can could would should
will shall may might have has had not no yes what which who whom how when where why there their they
them he she his her about into out up down over under again more most some any all each other
please thanks thank hi hello hey ok okay just also very much need want get got would like""".split())


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace("–", "-").replace("—", "-")).strip()


def _content_tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9']+", _norm(text)) if t not in STOP and len(t) > 1}


def _strip_preamble(sentence: str) -> str:
    """"Here is what our policy says: <rule>" is the rule, not a claim of its own."""
    m = re.match(r"^\s*(here('| i)?s?|certainly|sure|of course|absolutely|"
                 r"based on (our|the) polic(y|ies)|according to (our|the) polic(y|ies)|"
                 r"in short|to (put it )?simply)\b[^:.]{0,60}[:.]\s*", sentence, re.I)
    return sentence[m.end():] if m else sentence.strip()


def evidence_text(evidence: list[tuple[str, str]]) -> str:
    return "\n".join(f"{c} :: {t}" for c, t in evidence)


def check(text: str, evidence: list[tuple[str, str]], facts: tuple = ()) -> tuple[bool, list[str]]:
    """Is this text safe to send?

    Four checks, any one of which rejects the whole answer:

    * **numbers** — every number in the text appears in the evidence or in the
      structured facts passed in;
    * **citations** — every `Source:` name is one of the evidence citations;
    * **claims** — every sentence shares at least 55% of its content words with a
      single evidence sentence (so a sentence cannot be assembled from several
      sentences' worth of unrelated words);
    * **size** — the text is not more than 2.5x the evidence, which is how a model
      sneaks an extra paragraph of advice past a nervous reader.
    """
    reasons: list[str] = []
    if not text.strip():
        return False, ["empty answer"]

    ev = evidence_text(evidence)
    ev_norm = _norm(ev)
    # numbers that came from a structured record are as good as numbers in the text
    allowed_numbers = set()
    for fact in facts:
        for n in NUM_RE.findall(str(fact)):
            nn = _norm(n)
            allowed_numbers.update({nn, nn.replace(",", ".")})

    for num in NUM_RE.findall(text):
        n = _norm(num)
        variants = {n, n.replace(",", "."), n.replace(".", ",")}
        if not any(v in ev_norm for v in variants) and n not in allowed_numbers:
            reasons.append(f"number {num!r} is not in the evidence")

    citations = {_norm(c) for c, _ in evidence}
    for hit in CITE_RE.findall(text):
        names = [p.strip() for p in hit.split(";") if p.strip()]
        for name in names:
            if not any(name.lower() in c for c in citations):
                reasons.append(f"citation {name!r} is not an evidence citation")

    # structured facts (an order's amount, a delivery date) are evidence too
    ev_sentences = [t for _, t in evidence] + [str(f) for f in facts if str(f).strip()]
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        core = _strip_preamble(sentence)
        words = _content_tokens(core)
        words = {w for w in words if not w.startswith("source")}
        if not words:
            continue
        best, uncovered = 0.0, len(words)
        for cand in ev_sentences:
            cw = _content_tokens(cand)
            if not cw:
                continue
            hit = words & cw
            cover = len(hit) / len(words)
            if cover > best:
                best, uncovered = cover, len(words - cw)
        # a connective word or two is fine; a fact the evidence does not carry is not
        if best < 0.6 and uncovered > 2:
            reasons.append(f"sentence not supported by any evidence sentence "
                           f"({best:.0%} overlap): {core[:70]!r}")

    if len(_content_tokens(text)) > 2.5 * max(len(_content_tokens(ev)), 1):
        reasons.append("answer much longer than the evidence it rests on")

    return (not reasons), reasons


def polish(question: str, draft: str, evidence: list[tuple[str, str]],
           facts: tuple = ()) -> tuple[str | None, dict]:
    """Rewrite the draft with a model, but only if it survives `check`.

    Returns `(text_or_None, meta)`. `None` means "send the draft".
    """
    meta = {"provider": provider() or "none", "accepted": False, "reasons": []}
    if not available():
        meta["reasons"] = ["no model configured"]
        return None, meta
    out = complete(question, draft, evidence)
    if not out:
        meta["reasons"] = ["model call failed"]
        return None, meta
    ok, reasons = check(out, evidence, facts)
    meta["accepted"] = ok
    meta["reasons"] = reasons
    meta["raw"] = out
    return (out if ok else None), meta
