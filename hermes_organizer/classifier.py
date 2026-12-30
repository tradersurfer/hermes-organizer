"""Taxonomy classifier for Hermes Organizer v0.2.

Scores each subcategory by weighted keyword hits in the OCR text plus
filename signals. No LLM, no invented evidence: every point comes from a
matched keyword or filename pattern, and the matched signals are returned
with the result so the call is auditable.

Confidence = best subcategory score / (best score + 3.0), i.e. a single
weak hit scores low, several strong hits score high. Under 0.60 the file
goes to Requires_Human_Review, but the top-scoring subcategory is still
recorded as best_guess so a human sees the closest call.

Matching (v0.2, boundary-aware — one matcher shared by scoring and the
signals list, so signals never lie about what matched):
- phrase keywords (contain a space, e.g. "credit score") -> plain substring.
- short single words (len <= 6, e.g. "tax", "paid", "irs") -> word-boundary
  regex `(?<!\\w)keyword(s)?(?!\\w)` so "tax" never matches "taxi",
  "paid" never matches "unpaid", "irs" never matches "first".
- long single words (len > 6, e.g. "agreement") -> plain substring, because
  OCR often jams words together ("SERVICEAGREEMENT" must still match).
Regexes are pre-compiled once at import; filename signals stay substring,
except the few that hide inside ordinary words (_WHOLE_WORD_SIGNALS).

Crypto Transaction needs one thing more: details of a real transaction
(see shows_transaction). News, charts and memes use the same words, and
the owner chose on 2026-12-30 that those go to a person.
"""
from __future__ import annotations

import re

from .schemas import VisualClassification
from .taxonomy import CONFIDENCE_THRESHOLD, FILENAME_SIGNALS, RULES

_CAMEL_SPLIT = re.compile(r"(?<=[a-z])(?=[A-Z])")


def _build_matcher(keyword: str) -> tuple[str, str, re.Pattern | None]:
    """Return (kind, lowered keyword, compiled regex or None)."""
    kw = keyword.lower()
    if " " in kw:
        return ("substring", kw, None)
    if len(kw) <= 6:
        return ("regex", kw, re.compile(r"(?<!\w)" + re.escape(kw) + r"(s)?(?!\w)"))
    return ("substring", kw, None)


# Pre-compiled once at import: subcategory -> keyword -> matcher.
_MATCHERS: dict[str, dict[str, tuple[str, str, re.Pattern | None]]] = {
    sub: {kw: _build_matcher(kw) for kw in rule["keywords"]}
    for sub, rule in RULES.items()
}


def _keyword_matches(keyword: str, sub: str, lowered_texts: list[str]) -> bool:
    """True if the keyword matches ANY variant. v0.2 fix: the CamelCase split
    must only ADD signal, never remove it — "TransUnion" matches "transunion"
    on the raw text, while "YourCreditScores" matches "credit score" on the
    split text. Both variants are boundary-checked the same way."""
    kind, kw, pattern = _MATCHERS[sub][keyword]
    for lowered_text in lowered_texts:
        if kind == "regex":
            if pattern.search(lowered_text) is not None:  # type: ignore[union-attr]
                return True
        elif kw in lowered_text:
            return True
    return False


def _score_text(lowered_texts: list[str]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for sub, rule in RULES.items():
        total = 0.0
        for keyword, weight in rule["keywords"].items():
            if _keyword_matches(keyword, sub, lowered_texts):
                total += weight
        if total:
            scores[sub] = total
    return scores


# Filename signals that also sit inside ordinary words: "nda" in Monday,
# standard and calendar, "w2" in new2, "deed" in indeed. These count only as
# a word of their own.
_WHOLE_WORD_SIGNALS = {
    p: re.compile(r"(?<![a-z0-9])" + p + r"s?(?![a-z0-9])")
    for p in ("nda", "w2", "deed")
}


def _filename_has(pattern: str, name: str) -> bool:
    """One check for scoring and for the signals list."""
    whole = _WHOLE_WORD_SIGNALS.get(pattern)
    if whole is None:
        return pattern in name.lower()
    # "MutualNDA.pdf" -> "Mutual NDA.pdf"
    return whole.search(_CAMEL_SPLIT.sub(" ", name).lower()) is not None


def _score_filename(name: str) -> dict[str, float]:
    scores: dict[str, float] = {}
    for pattern, sub, weight in FILENAME_SIGNALS:
        if _filename_has(pattern, name):
            scores[sub] = scores.get(sub, 0.0) + weight
    return scores


# ---------------------------------------------------------- transactions
#
# What tells a transaction from a picture about crypto. OCR drops spaces, so
# they are optional between words.
_AMOUNT = (r"(?:[$€£₿]\s?\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s?"
           r"(?:btc|eth|sats?|usdt|usdc|bitcoin|sol|xrp|ltc|doge)\b)")

# One of these is enough.
_ORDER_DONE = re.compile(
    r"(?<!executive)(?<!executive )order\s*(?:(?:has\s*been|was|is)\s*)?(?:filled|executed|completed?\b)")
_YOUR_ORDER = re.compile(
    r"your\s*(?:[a-z]+\s+){0,2}?(?:order|purchase|trade|withdrawal|deposit|"
    r"transfer|payment|transaction).{0,80}?"
    r"(?:filled|completed?\b|confirmed|successful|processed)")
_REFERENCE = re.compile(
    r"(?:transaction|txn?|order|trade|transfer|payment|confirmation|reference)"
    r"\s*(?:id|hash|number|no\.?|code)\s*[:#]?\s*"
    r"(?=[a-z\-]*\d)[0-9a-z][0-9a-z\-]{5,}")
_YOU_DID = re.compile(
    r"\byou(?:\s*have|'ve)?\s*(?:just\s*)?(?:bought|sold|sent|received|"
    r"purchased|converted|withdrew|deposited)\s*.{0,12}?" + _AMOUNT)
# "If you bought $100 of bitcoin in 2010" is a story, not a receipt.
_STORY_BEFORE = re.compile(
    r"\b(?:if|when|had|imagine|wish|once|before|after|until|unless|could|"
    r"should|would|have|did)\b[^.!?\n]{0,25}$")
_STORY_AFTER = re.compile(r"^[^.!?]{0,40}\b(?:in|since|back)\s+(?:19|20)\d\d\b")

# Labels a receipt has. News can hold one of them, so it takes two.
_RECEIPT_LABELS = [re.compile(p) for p in (
    r"\bfee\s*[:\-]?\s*" + _AMOUNT,
    r"\bstatus\s*[:\-]?\s*(?:completed?|confirmed|filled|settled|success|pending)",
    r"\b\d+\s*(?:/\s*\d+\s*)?confirmations?\b",
    r"\border\s*type\b|\b(?:limit|market)\s*(?:buy|sell(?!\s*-?\s*off))\b",
    r"\b(?:exchange\s*rate|average\s*price|price\s*per\s*(?:coin|btc|bitcoin))"
    r"\s*[:\-]?\s*(?:of\s*)?" + _AMOUNT,
    r"\bpayment\s*method\b",
    r"\b(?:bc1[a-z0-9]{8,}|0x[0-9a-f]{8,})",
    r"(?:^|\s)[+\-−]\s?\d+\.\d{3,}\s?(?:btc|eth|sol|xrp|ltc|doge)\b",
)]


def shows_transaction(lowered_texts: list[str]) -> bool:
    """Does the text hold details of one real crypto transaction?

    An order that was filled, a reference number, "you sent 0.01 BTC", or
    two labels from a receipt (a fee, a status, confirmations...). Words
    about bitcoin, a price, or news of someone else's purchase do not count.
    """
    for text in lowered_texts:
        if _ORDER_DONE.search(text) or _REFERENCE.search(text):
            return True
        for m in _YOUR_ORDER.finditer(text):
            if re.search(_AMOUNT, text[m.start():m.end() + 60]):
                return True
        for m in _YOU_DID.finditer(text):
            if not (_STORY_BEFORE.search(text[:m.start()])
                    or _STORY_AFTER.search(text[m.end():])):
                return True
        if sum(1 for label in _RECEIPT_LABELS if label.search(text)) >= 2:
            return True
    return False


# The most that words about crypto count for without a transaction: a hint
# for the person who looks at it, never enough to file it.
_TOPIC_ONLY_SCORE = 4.0
NO_TRANSACTION = "It is about crypto, but shows no actual transaction"


def classify(original_name: str, extracted_text: str) -> VisualClassification:
    cleaned = clean_text(extracted_text)
    # Match against BOTH the raw text and the CamelCase-split text: the split
    # only ever adds matches (see _keyword_matches). Signals stay honest —
    # they use the exact same union check as scoring.
    raw_lowered = re.sub(r"\s+", " ", extracted_text).strip().lower()[:2000]
    lowered_texts = [raw_lowered, cleaned.lower()]
    text_scores = _score_text(lowered_texts)
    name_scores = _score_filename(original_name)

    combined: dict[str, float] = {}
    for sub, score in list(text_scores.items()) + list(name_scores.items()):
        combined[sub] = combined.get(sub, 0.0) + score

    signals: list[str] = []
    for sub, rule in RULES.items():
        for keyword in rule["keywords"]:
            if _keyword_matches(keyword, sub, lowered_texts):
                signals.append(f"text:{keyword}")
    for pattern, sub, _ in FILENAME_SIGNALS:
        if _filename_has(pattern, original_name):
            signals.append(f"filename:{pattern}")

    if not combined:
        return VisualClassification(
            category="Unsorted",
            subcategory="Requires_Human_Review",
            confidence=0.0,
            signals=signals,
            best_guess=None,
        )

    best_sub = max(combined, key=lambda s: combined[s])
    best_score = combined[best_sub]
    held_back = None
    if (best_sub == "Crypto Transaction" and best_score > _TOPIC_ONLY_SCORE
            and not shows_transaction(lowered_texts)):
        best_score, held_back = _TOPIC_ONLY_SCORE, NO_TRANSACTION
    # Diminishing-returns curve: 3 pts -> 0.50, 6 pts -> 0.67, 9 pts -> 0.75,
    # 12 pts -> 0.80. A bare filename hint alone stays under threshold.
    confidence = round(best_score / (best_score + 3.0), 3)
    category = RULES[best_sub]["category"]

    if confidence < CONFIDENCE_THRESHOLD:
        return VisualClassification(
            category="Unsorted",
            subcategory="Requires_Human_Review",
            confidence=confidence,
            signals=signals,
            best_guess=best_sub,
            held_back=held_back,
        )
    return VisualClassification(
        category=category,
        subcategory=best_sub,
        confidence=confidence,
        signals=signals,
        best_guess=None,
    )


def is_unorganized(name: str, parent_names: list[str] | None = None) -> bool:
    """Handoff filter: IMG_*, screenshots, scans, root parents, #unorganized."""
    lowered = name.lower()
    if any(p in lowered for p in ("img_", "screenshot", "scan_", "dsc_", "pxl_")):
        return True
    if parent_names and any(p.lower() in ("root", "my drive") for p in parent_names):
        return True
    if "#unorganized" in lowered:
        return True
    return False


def clean_text(text: str, limit: int = 2000) -> str:
    # Split CamelCase first ("YourCreditScores" -> "Your Credit Scores",
    # "ValueError" -> "Value Error") so jammed OCR words match phrases and
    # word-boundary keywords. Every consumer (scoring, signals, naming)
    # benefits because classify() and watcher both go through here.
    text = _CAMEL_SPLIT.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]
