"""Routing: what kind of question is this, and what does it need to be answered."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Handlers. Each is a question class with its own data path and its own
# confidence test. `requires_order` marks the structured paths.
# ---------------------------------------------------------------------------
INTENTS = {
    "order_status": [
        (r"\b(where('| i)?s? (my|the) (order|parcel|package|delivery|stuff))\b", 5),
        (r"\bwhere is my\b", 4),
        (r"\b(has|did) (my|the) (order|parcel|package)\b", 4),
        (r"\b(track|tracking|tracked)\b", 3),
        (r"\b(when (will|does|is) .{0,30}(arrive|delivered|arriving|ship|dispatched))\b", 4),
        (r"\b(eta|estimated delivery|delivery date)\b", 3),
        (r"\b(not arrived|hasn'?t arrived|didn'?t arrive|never arrived|still (not|hasn'?t)|no delivery)\b", 4),
        (r"\b(never|didn'?t|did not|hasn'?t|has not|still (not|hasn'?t)) "
         r"(turned up|shown up|come|arrived|arrive|got (here|delivered))\b", 4),
        (r"\b(turned up|showed up)\b", 2),
        (r"\b(shipped|dispatched|in transit|out for delivery|delivered|delivery status|order status)\b", 2),
        (r"\bwhere('| i)?s? my (stuff|things)\b", 3),
        (r"\bwhere (can|do|should) i (find|see|check|look (at|up)) (my |the )?(order|parcel|package|delivery)\b", 5),
        (r"\b(stuck|hasn'?t moved|no update|no movement|in limbo|sitting (in|at) (a )?(hub|depot))\b", 3),
        (r"\b(package|parcel|order)\b.{0,20}\b(late|overdue|missing)\b", 3),
    ],
    "refund_request": [
        (r"\b(refund|refunded|reimburse|reimbursement|money back)\b", 4),
        (r"\b(want|need|get|give|have|paid|send|like) (the |my |our )?(\d[\d,.]* ?)?"
         r"(money|payment|cash|dollars|euros|pounds|usd|gbp|eur|quid) back\b", 5),
        (r"\b(refund) .{0,25}\b(invoice|bank transfer)\b|\b(invoice|bank transfer)\b.{0,25}\brefund\b", 5),
        (r"\b(cancel (my|the) order|i want to cancel)\b", 3),
        (r"\b(charge(d)? (me )?twice|double charge|overcharged)\b", 3),
    ],
    "return_request": [
        (r"\bhow long (do|does|have|can|will) (i|we|you)? ?(have|get|got|wait)? ?(to |before )?"
         r"(send|return|take|give|post) .{0,25}\bback\b", 5),
        (r"\b(send|take|give|post|ship) (it|them|this|these|something|stuff|the \w+) back\b", 4),
        (r"\bsend (back )?(the|my|a|an|one|two|these|those) [\w-]+", 4),
        (r"\b(different|another|other|bigger|smaller) (size|colour|color|fit)\b", 4),
        (r"\b(exchang(e|ing)|swap(ped|ping)?|replace(ment)?)\b", 3),
        (r"\b(arrived|came|turned up|delivered|received|is) (here )?"
         r"(damaged|broken|faulty|defective|cracked|torn|dented|damaged)\b", 5),
        (r"\b(damaged|faulty|broken|defective) (item|product|on arrival|when it arrived)\b", 4),
        (r"\b(i want to return|i('| a)?d like to return|send (it|them|this|these) back|returning (it|them|this|these))\b", 5),
        (r"\b(how do i return|return policy|return window|can i return|is it returnable|exchang(e|ing))\b", 4),
        (r"\b(return|returns|returned)\b", 2),
    ],
    "product_info": [
        (r"\b(in stock|out of stock|availability|available|restock|back in stock)\b", 4),
        (r"\b(waterproof|breathable|insulat(warm|ed)|down|synthetic|material|fabric|weight)\b", 3),
        (r"\b(size|sizing|fit|runs (small|big|large)|measurements?)\b", 3),
        (r"\b(wash|washing|clean|care|dry(er)?)\b", 2),
        (r"\b(does it|is it|are they|can it|will it)\b", 1),
        (r"\b(price|cost|how much)\b", 2),
        (r"\b(tent|jacket|boots?|pack|backpack|sleeping bag|stove|headlamp|bottle|poles?|socks|fleece|hammock|lantern|chair|dry bag|gloves|cook set|canister|sock)\b", 2.5),
        (r"\b(returnable|refundable|machine washable|waterproof|water repellent)\b", 2),
    ],
    "shipping_policy": [
        (r"\b(charged|charge|cost|costs|price|pay|free|included)\b.{0,30}\b(standard|express|shipping|delivery|postage|dispatch)\b", 4),
        (r"\bfree (shipping|delivery|postage)\b", 5),
        (r"\b(ship|ships|shipping|deliver|delivers|delivery|post|send)\b.{0,30}\b"
         r"(new zealand|australia|canada|japan|switzerland|norway|india|china|brazil|mexico|"
         r"south africa|united states|usa|america|united kingdom|great britain|england|scotland|"
         r"wales|ireland|germany|france|spain|italy|netherlands|belgium|austria|poland|sweden|"
         r"denmark|finland|portugal|greece|turkey|uae|dubai|singapore|hong kong|korea|taiwan)\b", 6),
        (r"\b(shipping (cost|costs|price|fee|options)|postage|delivery (cost|fee))\b", 4),
        (r"\b(how long .{0,20}(shipping|delivery)|delivery time|shipping time)\b", 4),
        (r"\b(international|overseas|abroad|customs|duties|ship to)\b", 4),
        (r"\bhow much .{0,25}(shipping|ship|delivery|postage)\b", 5),
        (r"\b(shipping|delivery) (to|cost|charge)\b", 4),
        (r"\b(change|update|correct) (the |my )?(delivery )?address\b", 4),
        (r"\b(weekend|saturday|sunday|holiday)\b.{0,30}\b(ship|deliver|dispatch)", 3),
        (r"\b(ship|shipping|delivery)\b", 1),
        (r"\b(express|same-day|overnight|courier|how quick|how fast|speed)\b", 4),
    ],
    "payment_policy": [
        (r"\b(payment methods?|pay with|accepted|apple pay|google pay|paypal|invoices?|installments?|pay in \w+)\b", 4),
        (r"\b(declined|payment failed|card (was )?rejected)\b", 4),
        (r"\b(charged|charge|authorisation hold|authorization hold|pending charge)\b", 3),
        (r"\b(second|duplicate|double|two|extra) (charge|charges|payment|payment taken|authorisation|hold)\b", 5),
        (r"\b(statement|bank statement|pending transaction)\b", 4),
        (r"\b(gift card|voucher|discount code|price (drop|adjustment|match))\b", 4),
        (r"\b(dropped in price|price (dropped|went down|goes down)|drop(ped)? in price|"
         r"difference (back|refund)|cheaper (now|than|since)|price adjustment)\b", 6),
        (r"\b(vat|tax|receipt|invoice)\b", 3),
    ],
    "warranty_policy": [
        (r"\b(warranty|guarantee|manufactur(ing|er) (defect|fault))\b", 5),
        (r"\b(zipper broke|broke after|seam (failed|torn)|buckle broke|delaminat)\b", 4),
    ],
    "contact_info": [
        (r"\bhow (fast|quickly|soon) (do|will|can) (you|someone|anyone) (answer|respond|reply|get back)\b", 5),
        (r"\bwhen (is|are) (your )?(human |live )?(support|chat|phone|team) (open|available|staffed)\b", 5),
        (r"\b(opening|support|business) hours\b", 5),
        (r"\b(support hours|opening hours|when are you open|are you open|contact (you|support)|"
         r"phone number|live chat|response time|how (can|do) i (contact|reach))\b", 5),
        (r"\b(hours|open|opening|phone|email)\b", 1.5),
    ],
    "privacy_data": [
        (r"\b(gdpr|delete my (data|account)|export my data|data request|privacy team)\b", 5),
        (r"\b(who can see|is it confidential|share my (details|address)|my data)\b", 4),
        (r"\b(personal (data|information))\b", 4),
    ],
    "complaint": [
        (r"\b(complain|complaint|unacceptable|disappointed|disgusted|appalling|terrible|awful|worst)\b", 4),
        (r"\b(ruined|spoiled|waste of (money|time))\b", 4),
        (r"\b(not good enough|i want compensation|make this right)\b", 4),
    ],
    "handoff_request": [
        (r"\b(speak|talk|chat) (to|with) (a|an|the|your)? ?(human|real person|actual person|"
         r"operator|supervisor|manager|team lead|someone else)\b", 5),
        (r"\b(put me through|transfer me|escalate (me|this)|get me a (human|person|manager)|"
         r"connect me|hand (me|this) (over|to)|i (want|need) a (human|person|supervisor|manager)|"
         r"give me (a )?(human|person))\b", 5),
        (r"\b(human|real person|actual person|operator)\b", 2),
        (r"\bescalat(e|ed|ing) (this|it|me)? ?(to )?(your |the )?(manager|supervisor|team lead|human|person)\b", 5),
        (r"\b(with|to) your (manager|supervisor|team lead)\b", 5),
    ],
    "greeting": [
        (r"\b(h(ello|i|ey)|good (morning|afternoon|evening)|howdy)\b", 3),
        (r"\b(thanks|thank you|cheers)\b", 2),
    ],
    "out_of_scope": [],
}

# words that mean "this is about our store" even when no intent matched
ANCHORS = set("""order orders parcel package delivery deliver shipped shipping ship tracking track
return returns returned refund refunds money back cancel cancelled exchange warranty guarantee repair
support hours open opening contact phone chat response
express same-day overnight courier quick quickly speed fast
product products item items stock price cost buy bought purchase store shop tent jacket boot boots
pack backpack bag sleeping stove headlamp bottle poles socks fleece hammock lantern chair gloves
canister cook set dry map firestarter payment pay paid card invoice receipt vat tax discount gift
voucher voucher address delivery email account data privacy gdpr subscribe membership loyalty
damaged damage faulty broken defect defective cracked torn dented replacement replace repair ripped
exchange exchanges swap different size scrub wash
arrived arrive turn turned posted dispatched receipt
sizing size fit material waterproof weight care wash clean
hn- sku""".split())

ORDER_RE = re.compile(r"\bORD[-\s]*(\d{3,6})\b", re.I)
BARE_ORDER_RE = re.compile(r"\border(?:\s*(?:number|no\.?|id|#))?\s*[:\-]?\s*(\d{4,6})\b", re.I)
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
SKU_RE = re.compile(r"\bHN-[A-Z]{3}-\d{2,3}\b", re.I)
TRACK_RE = re.compile(r"\b(?:PL|SP)\d{7,}[A-Z]{2}\b", re.I)
CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
MONEY_RE = re.compile(r"\$\s?(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s?(?:usd|dollars|bucks)", re.I)


@dataclass
class Route:
    intent: str
    scores: dict
    confidence: float
    anchors: list
    entities: dict = field(default_factory=dict)


def extract_entities(text: str) -> dict:
    orders = []
    for m in ORDER_RE.finditer(text):
        orders.append("ORD-" + m.group(1))
    for m in BARE_ORDER_RE.finditer(text):
        oid = "ORD-" + m.group(1)
        if oid not in orders:
            orders.append(oid)
    emails = list(dict.fromkeys(m.group(0).lower() for m in EMAIL_RE.finditer(text)))
    skus = list(dict.fromkeys(m.group(0).upper() for m in SKU_RE.finditer(text)))
    tracking = list(dict.fromkeys(m.group(0).upper() for m in TRACK_RE.finditer(text)))
    cards = [re.sub(r"[ -]", "", m.group(0)) for m in CARD_RE.finditer(text)]
    money = []
    for m in MONEY_RE.finditer(text):
        money.append(float(m.group(1) or m.group(2)))
    return {"order_ids": orders, "emails": emails, "skus": skus,
            "tracking": tracking, "cards": cards, "money": money}


def route(text: str) -> Route:
    t = " " + text.lower().strip() + " "
    scores: dict[str, float] = {}
    hits: dict[str, list[str]] = {}
    for intent, pats in INTENTS.items():
        s = 0.0
        matched = []
        for pat, w in pats:
            if re.search(pat, t):
                s += w
                matched.append(pat)
        if s:
            scores[intent] = round(s, 2)
            hits[intent] = matched

    anchors = sorted({w for w in ANCHORS if re.search(r"\b" + re.escape(w), t)})
    ent = extract_entities(text)

    best = max(scores.values()) if scores else 0.0
    total = sum(scores.values()) or 1.0
    intent = max(scores, key=scores.get) if scores else ("out_of_scope" if not anchors else "policy_question")
    if scores and best < 2.0:
        intent = "policy_question" if anchors else "out_of_scope"
    if not scores and anchors:
        intent = "policy_question"

    # confidence: how clearly the winner beats the field, scaled by absolute strength
    strength = min(1.0, best / 6.0)
    margin = 1.0
    if len(scores) > 1:
        second = sorted(scores.values())[-2]
        margin = 0.55 + 0.45 * (1 - second / max(best, 0.01))
    conf = round(strength * margin, 3)

    # an order id is a tie-break towards the order path, but must not inflate
    # confidence: the route should still look uncertain when the wording is vague
    if (ent["order_ids"] or ent["tracking"]) and best < 2.0:
        intent = "order_status"

    return Route(intent=intent, scores=scores, confidence=conf, anchors=anchors, entities=ent)
