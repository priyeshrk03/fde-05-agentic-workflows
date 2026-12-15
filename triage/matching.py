"""Small deterministic customer matcher (normalised email/phone + fuzzy name)."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

WEIGHTS = {"email": 0.9, "phone": 0.7, "name": 0.5}
REVIEW_THRESHOLD = 0.5
AMBIGUITY_MARGIN = 0.15


def normalize_email(v: str | None) -> str | None:
    if not v or "@" not in v:
        return None
    local, _, domain = v.strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    return f"{local}@{domain}" if local and domain else None


def normalize_phone(v: str | None) -> str | None:
    digits = re.sub(r"\D", "", v or "")
    return digits[-10:] if len(digits) >= 7 else None


def normalize_contact(v: str | None) -> str | None:
    return normalize_email(v) if v and "@" in v else normalize_phone(v)


def name_similarity(a: str | None, b: str | None) -> float:
    def norm(x: str) -> str:
        return " ".join(sorted(re.findall(r"[a-z0-9]+", x.lower())))

    if not a or not b:
        return 0.0
    return round(SequenceMatcher(None, norm(a), norm(b)).ratio(), 4)


def score(identity: dict, customer: dict) -> tuple[float, dict]:
    signals: dict[str, float] = {}
    e = normalize_email(identity.get("email"))
    if e and e == normalize_email(customer.get("email")):
        signals["email"] = WEIGHTS["email"]
    p = normalize_phone(identity.get("phone"))
    if p and p == normalize_phone(customer.get("phone")):
        signals["phone"] = WEIGHTS["phone"]
    sim = name_similarity(identity.get("name"), customer.get("name"))
    if sim >= 0.6:
        signals["name"] = round(WEIGHTS["name"] * sim, 4)
    miss = 1.0
    for w in signals.values():
        miss *= 1 - w
    s = 1 - miss
    if set(signals) == {"name"}:
        s = min(s, 0.3)  # a name alone never identifies a customer
    return round(s, 4), signals


def match(identity: dict, customers: dict[str, dict]) -> dict:
    cands = []
    for cid, cust in customers.items():
        s, sig = score(identity, cust)
        if s > 0:
            cands.append({"customer_id": cid, "score": s, "signals": sig})
    cands.sort(key=lambda c: (-c["score"], c["customer_id"]))
    best = cands[0] if cands and cands[0]["score"] >= REVIEW_THRESHOLD else None
    ambiguous = bool(
        best
        and len(cands) > 1
        and cands[1]["score"] >= REVIEW_THRESHOLD
        and best["score"] - cands[1]["score"] < AMBIGUITY_MARGIN
    )
    return {
        "best_customer_id": None if ambiguous or not best else best["customer_id"],
        "confidence": 0.0
        if not best
        else (round(best["score"] - 0.3, 4) if ambiguous else best["score"]),
        "ambiguous": ambiguous,
        "candidates": cands[:5],
    }
