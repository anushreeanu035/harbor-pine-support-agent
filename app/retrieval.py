"""Policy retrieval: BM25 over the store's policy documents.

This is the *unstructured* path. It is deliberately separate from the order /
product lookups in tools.py: policy answers are quoted from here with a
citation, order answers come from the API, and the two are never mixed in one
claim.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
POLICY_DIR = os.path.join(HERE, "..", "data", "policies")

STOP = set("""a an the and or but if then than that this these those is are was were be been being
of to in on for with at by from as it its i you your we our my me do does did can could would should
will shall may might have has had not no yes what which who whom how when where why there their they
them he she his her about into out up down over under again more most some any all each other
please thanks thank hi hello hey ok okay just also very much need want get got would like""".split())

# domain synonym expansion: query term -> extra terms that mean the same thing
SYNONYMS = {
    "refund": ["refunds", "refunded", "money", "back", "reimburse", "reimbursement"],
    "return": ["returns", "returned", "send", "back", "post", "ship"],
    "send": ["return", "returned", "back", "post", "ship", "dispatch"],
    "back": ["return", "returns", "returned", "refund"],
    "dropped": ["drop", "drops", "price", "adjustment", "cheaper"],
    "replacement": ["replace", "exchange", "exchanged", "reserved", "kept"],
    "aside": ["reserve", "reserved", "kept", "hold", "keeps"],
    "keep": ["kept", "reserve", "reserved", "holds", "days"],
    "other": ["different", "another"],
    "card": ["cards", "payment", "method"],
    "twice": ["double", "duplicate", "second", "two"],
    "second": ["twice", "duplicate", "double", "another"],
    "charge": ["charged", "charges", "hold", "authorisation", "authorization", "transaction"],
    "statement": ["bank", "card", "transaction", "ledger"],
    "paid": ["pay", "charge", "charged", "capture", "captured"],
    "bank": ["card", "issuer"],
    "transfer": ["transfers", "bank"],
    "take": ["accept", "accepted", "use"],
    "post": ["ship", "shipping", "deliver", "delivery"],
    "different": ["exchange", "replacement", "another", "size"],
    "scrub": ["wipe", "clean", "wash", "immerse"],
    "sink": ["immerse", "wipe", "clean"],
    "dry": ["drying", "tumble", "air", "loft"],
    "loft": ["down", "dry", "dryer", "balls"],
    "ripped": ["torn", "damaged", "faulty", "broken"],
    "answer": ["answered", "respond", "reply", "response"],
    "drop": ["dropped", "drops", "price", "adjustment"],
    "difference": ["adjustment", "refund", "cheaper"],
    "hear": ["heard", "reply", "respond", "answer", "back"],
    "quickly": ["quick", "fast", "soon", "minutes", "hours"],
    "arrives": ["arrived", "arrival", "delivery", "delivered", "receipt", "return"],
    "arrive": ["arrived", "arrival", "delivery", "delivered", "return"],
    "charged": ["charge", "cost", "costs", "pay", "paid", "price", "fee"],
    "charge": ["charged", "cost", "costs", "pay", "price", "fee"],
    "basket": ["order", "orders", "total"],
    "dollars": ["usd", "price", "spend"],
    "deliver": ["delivery", "ship", "shipping", "delivers", "international", "countries"],
    "deliveries": ["delivery", "international", "countries"],
    "ship": ["shipping", "shipped", "delivery", "deliver", "dispatch", "dispatched", "parcel", "courier"],
    "arrive": ["arrives", "arrived", "arrival", "delivery", "eta"],
    "delayed": ["late", "delay", "delays", "stuck", "overdue"],
    "warranty": ["guarantee", "repair", "manufacturing"],
    "payment": ["pay", "paid", "card", "charged", "charge", "transaction"],
    "returnable": ["return", "returns", "refundable", "non-returnable", "consumable"],
    "underwear": ["intimate", "apparel", "briefs", "hygiene", "swimwear"],
    "sale": ["final", "discount", "promotion", "clearance", "reduced"],
    "quick": ["fast", "express", "speed", "soon", "quickly"],
    "fast": ["quick", "express", "speed", "same"],
    "option": ["service"],
    "discount": ["sale", "code", "promotion", "voucher"],
    "briefs": ["underwear", "intimate", "hygiene"],
    "cutoff": ["cut", "dispatch", "same", "day"],
    "size": ["sizing", "sizes", "fit", "measurements"],
    "care": ["wash", "washing", "clean", "cleaning", "dry"],
    "using": ["use", "used", "worn", "wearing", "condition", "washing", "signs"],
    "exchange": ["exchanges", "swap", "size"],
    "used": ["use", "using", "worn", "second hand", "condition"],
    "worn": ["used", "wearing", "use", "condition", "washing", "tags", "packaging", "unused"],
    "stock": ["available", "availability", "in", "out"],
    "address": ["addresses", "delivery", "change"],
    "cancel": ["cancelled", "cancellation", "cancel"],
    "gift": ["voucher", "card"],
    "data": ["privacy", "personal", "gdpr", "delete", "export"],
    "tracking": ["track", "tracking", "parcel", "where"],
    "price": ["pricing", "cost", "price", "cheaper", "adjustment"],
    "see": ["share", "shared", "disclose", "visible", "confidential", "privacy", "access"],
    "long": ["days", "time", "how"],
    "zealand": ["international", "countries", "regions", "outside", "abroad"],
    "australia": ["international", "countries", "regions"],
    "canada": ["international", "countries", "regions"],
    "japan": ["international", "countries", "regions", "abroad"],
    "china": ["international", "countries", "regions", "abroad"],
    "india": ["international", "countries", "regions", "abroad"],
    "brazil": ["international", "countries", "regions", "abroad"],
    "mexico": ["international", "countries", "regions", "abroad"],
    "switzerland": ["international", "countries", "regions", "abroad"],
    "norway": ["international", "countries", "regions", "abroad"],
    "country": ["countries", "regions", "international"],
    "countries": ["country", "regions", "international"],
    "overseas": ["international", "countries"],
    "abroad": ["international", "countries"],
    "take": ["days", "long", "arrive"],
    "where": ["track", "tracking", "status", "location"],
    "someone": ["agent", "human", "person", "supervisor"],
    "broken": ["faulty", "defect", "damaged", "warranty", "repair"],
    "damaged": ["faulty", "broken", "defect", "arrived", "shipping"],
    "installment": ["pay", "payments", "invoice", "credit"],
    "price": ["pricing", "cost", "cheaper", "adjustment", "match"],
    "internationally": ["international", "overseas", "abroad", "customs", "duties"],
    "international": ["internationally", "overseas", "abroad", "customs", "duties"],
    "countries": ["country", "international", "regions", "region", "worldwide", "shipping"],
    "country": ["countries", "international", "regions", "region", "worldwide", "shipping"],
    "never": ["lost", "missing", "not", "arrived"],
    "lost": ["missing", "never", "unreceived", "trace"],
    "safe": ["safety", "danger", "unsafe", "ventilated", "indoors", "injury"],
    "unsafe": ["safe", "safety", "danger", "ventilated", "injury"],
    "stove": ["canister", "fuel", "gas", "burner"],
    "weekend": ["saturday", "sunday", "business", "holidays"],
    "saturday": ["weekend", "weekends", "sunday", "business", "holidays"],
    "sunday": ["weekend", "weekends", "saturday", "business", "holidays"],
    "hours": ["time", "open", "opening", "available", "schedule", "cet"],
    "holiday": ["public", "business", "days"],
}


def tokenize(text: str) -> list[str]:
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s\-\.]", " ", text)
    toks = re.findall(r"[a-z0-9][a-z0-9\-\.]*", text)
    out = []
    for t in toks:
        t = t.strip(".-")
        if len(t) <= 1 or t in STOP:
            continue
        out.append(t)
        if t.endswith("ies") and len(t) > 4:
            out.append(t[:-3] + "y")
        elif t.endswith("s") and len(t) > 3 and not t.endswith("ss"):
            out.append(t[:-1])
        elif t.endswith("ing") and len(t) > 6 and len(t[:-3]) >= 4:
            out.append(t[:-3])
    return out


def expand(tokens: list[str]) -> list[str]:
    out = list(tokens)
    for t in tokens:
        for alt in SYNONYMS.get(t, ()):
            out.append(alt)
    return out


@dataclass
class Chunk:
    doc: str
    section: str
    text: str
    score: float = 0.0
    terms: list[str] = field(default_factory=list)
    title_terms: list[str] = field(default_factory=list)
    lead: str = ""          # first sentence of the section, for context
    doc_terms: list[str] = field(default_factory=list)
    doc_first: bool = False   # first section of its document

    def citation(self) -> str:
        return f"{self.doc} › {self.section}"


class PolicyIndex:
    def __init__(self, policy_dir: str = POLICY_DIR):
        self.chunks: list[Chunk] = []
        self.df: Counter = Counter()
        self.load(policy_dir)

    def load(self, policy_dir: str):
        section_chunks: dict[tuple, list] = {}
        """Index one document per sentence.

        Sentence-level documents keep an answer precise: the retriever returns
        the line that answers the question instead of a whole section that only
        shares a keyword with it.
        """
        for name in sorted(os.listdir(policy_dir)):
            if not name.endswith(".md"):
                continue
            title = name.replace(".md", "").replace("-", " ").title()
            with open(os.path.join(policy_dir, name), encoding="utf-8") as fh:
                text = fh.read()
            parts = re.split(r"\n(?=## )", text)
            for part in parts:
                lines = part.strip().splitlines()
                if not lines:
                    continue
                if lines[0].startswith("## "):
                    section = lines[0][3:].strip()
                    body = "\n".join(lines[1:]).strip()
                else:
                    section = "Overview"
                    body = "\n".join(l for l in lines if not l.startswith("# ")).strip()
                if not body:
                    continue
                for para in re.split(r"\n\s*\n", body):
                    for sent in re.split(r"(?<=[.!?])\s+", para.strip()):
                        sent = sent.strip()
                        if len(sent) < 25:
                            continue
                        toks = tokenize(sent)
                        if not toks:
                            continue
                        c = Chunk(doc=title, section=section, text=sent, terms=toks,
                                  title_terms=tokenize(section + " " + title),
                                  doc_terms=tokenize(title))
                        self.chunks.append(c)
                        section_chunks.setdefault((title, section), []).append(c)
                        for t in set(toks):
                            self.df[t] += 1
        first_section = {}
        for (doc, section), chunks in section_chunks.items():
            first_section.setdefault(doc, section)
        for (doc, section), chunks in section_chunks.items():
            lead = chunks[0].text
            for c in chunks:
                c.lead = lead
                c.doc_first = first_section[doc] == section
        self.N = len(self.chunks)
        self.avg_len = sum(len(c.terms) for c in self.chunks) / max(self.N, 1)
        self.vocab = set(self.df)

    # -- scoring ---------------------------------------------------------
    @staticmethod
    def answer_type_bonus(query: str, text: str) -> float:
        """Cheap expected-answer-type check: a 'which items' question wants an
        enumeration, a 'how long' question wants a duration, a price question a
        currency amount. Rewards sentences shaped like the answer."""
        q = query.lower()
        bonus = 0.0
        if re.search(r"\b(which|what) (items|things|products|countries|regions|methods|"
                     r"ways|options|payment|cards|currencies|brands)\b|\blist\b", q):
            if text.count(",") >= 3 or ":" in text:
                bonus += 2.5
        if re.search(r"\bhow (long|many days|soon|much time|quick|fast)\b|\bwhen\b", q):
            # a delivery-time question wants a sentence that says how long
            # something *takes*, not any sentence that happens to hold a number
            if re.search(r"(arrives?|delivered|delivery|dispatch(ed)?|takes?|ships?|within)"
                         r"\D{0,24}\d+\s*[–-]?\s*(?:\d+\s*[–-]?\s*)?(?:business )?"
                         r"(?:day|week|hour|month|year)s?", text, re.I):
                bonus += 3.0
            elif re.search(r"\d+\s*[–-]?\s*(?:\d+\s*[–-]?\s*)?(?:business )?"
                           r"(?:day|week|hour|month|year)s?", text, re.I):
                bonus += 1.0
        if re.search(r"\bhow much\b|\bcost\b|\bprice\b|\bcharged?\b|\bfree\b|\bpay\b|"
                     r"\bwhat does .{0,30} cost\b", q):
            if re.search(r"\d+\.\d{2}|\d+ USD|\d+\s?USD", text):
                bonus += 1.5
        return bonus

    def idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        if df == 0:
            return 0.0
        return math.log(1 + (self.N - df + 0.5) / (df + 0.5))

    def search(self, query: str, k: int = 4, boost_doc: str | None = None) -> list[Chunk]:
        raw = tokenize(query)
        q = expand(raw)
        q_tokens = raw
        if not q:
            return []
        qset = list(dict.fromkeys(q))
        k1, b = 1.5, 0.75
        scored = []
        for c in self.chunks:
            tf = Counter(c.terms)
            s = 0.0
            for term in qset:
                if term not in tf:
                    continue
                df = self.df.get(term, 0)
                if df == 0:
                    continue
                idf = math.log(1 + (self.N - df + 0.5) / (df + 0.5))
                freq = tf[term]
                s += idf * (freq * (k1 + 1)) / (freq + k1 * (1 - b + b * len(c.terms) / self.avg_len))
            if s > 0:
                # blend with how much of the question this chunk actually covers
                qcover = len({t for t in qset if t in tf}) / len(qset)
                # headings are strong signal: a term in the section title counts extra
                title_hit = sum(self.idf(t) for t in qset if t in set(c.title_terms))
                # a question that names a policy area ("the warranty", "shipping")
                # should stay inside that document
                doc_hit = sum(self.idf(t) for t in qset if t in set(c.doc_terms))
                # exact phrase bonus for adjacent query bigrams
                low = c.text.lower()
                phrase = sum(1.2 for a, b in zip(q_tokens, q_tokens[1:])
                             if f"{a} {b}" in low)
                shape = self.answer_type_bonus(query, c.text)
                # short fragments score well under BM25 but rarely answer alone;
                # give informative sentences a small prior
                informativeness = 0.12 * min(max(0, len(c.terms) - 6), 10)
                score = (s * (0.65 + 0.35 * qcover) + 0.5 * title_hit + 0.9 * doc_hit
                         + phrase + shape + informativeness)
                if boost_doc and c.doc == boost_doc and s > 0:
                    score += 2.5  # the router says this question belongs to this policy area
                if c.doc_first and re.search(r"\bpolicy|rules|how does .{0,20} work", query, re.I):
                    score += 1.5  # "what's your returns policy" wants the opening rule
                scored.append((score, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        out = []
        for s, c in scored[:k]:
            hit = Chunk(doc=c.doc, section=c.section, text=c.text, score=round(s, 3),
                        terms=c.terms, lead=c.lead, doc_terms=c.doc_terms, doc_first=c.doc_first)
            out.append(hit)
        return out

    def coverage(self, query: str, chunks: list[Chunk]) -> float:
        """Share of the question's own terms that the evidence covers.

        The query's *words*, not the synonym expansion: a synonym matching is
        evidence, but not having one is not a gap in the evidence.
        """
        q = [t for t in dict.fromkeys(tokenize(query))]
        if not q:
            return 0.0
        # names, countries and place names are not expected to appear in a policy
        # document; not matching them is not a gap in the evidence
        words = re.findall(r"\b[A-Za-z][\w'-]*\b", query)
        proper = {w.lower() for i, w in enumerate(words)
                  if w[:1].isupper() and i > 0 and w.lower() not in STOP}
        reduced = [t for t in q if t not in proper]
        if reduced:
            q = reduced
        evidence = set()
        for c in chunks:
            evidence.update(c.terms)
        hits = 0
        for t in q:
            if t in evidence or any(x in evidence for x in expand([t])):
                hits += 1
        return hits / len(q)

    def normalize(self, chunks: list[Chunk]) -> float:
        """Map the top BM25 score to 0..1 against a soft saturation curve."""
        if not chunks:
            return 0.0
        return round(min(1.0, chunks[0].score / (chunks[0].score + 6.0)), 3)
