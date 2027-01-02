"""Proposed filename + target folder builder (proposals only, v0.1).

A file that already has a clear name keeps it (has_clear_name) and gets
only a folder. Every other file gets a new name:

Format: YYYY-MM-DD_<Subcategory>_<Topic>.<ext>
- Date: first document date found in OCR text (MM/DD/YYYY, YYYY-MM-DD,
  "Oct 12, 2026"), skipping birth and expiry dates, else the file's
  modified time.
- Topic: the strongest matched keyword, else the first meaningful OCR words,
  sanitized to [A-Za-z0-9_-], max 24 chars. Never invents a vendor name.
  v0.6.1: descriptive words (garment / print / colour / material) are
  preferred over generic verbs ("The image presents..."), and
  deduplicate_filenames() guarantees no scan emits the same
  (filename, folder) twice — repeats get a _2, _3, ... suffix.
  v0.7.1: deduplicate_filenames() also takes the filenames already
  present in the target folders (``existing``), read at scan time —
  so a proposal colliding with a file that is already there gets its
  suffix at proposal time instead of being refused at execute time.
- Target folder: taxonomy folder template with {year} filled in.
"""
from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime

from .taxonomy import REVIEW_FOLDER, RULES

_DATE_PATTERNS = [
    re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})"),  # 2026-10-12
    re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"),  # 10/12/2026
    re.compile(
        r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2}),?\s+(\d{4})",
        re.IGNORECASE,
    ),
    # "October 2026" / "Oct 2026": the first of that month, when no day is given.
    re.compile(
        r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{4})\b",
        re.IGNORECASE,
    ),
]
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
)}

_STOPWORDS = {
    "the", "and", "for", "with", "your", "you", "this", "that", "from",
    "total", "amount", "date", "invoice", "receipt", "payment", "paid",
    "thank", "thanks", "please", "account", "number", "balance", "due",
    "terms", "net", "between",
}


# Short all-caps acronyms that carry meaning as a filename topic
# (kept by _topic_from_text; other short all-caps tokens are OCR noise).
_ACRONYMS = {"BTC", "ETH", "USD", "EUR", "IRS", "EIN", "NDA", "API", "LLC", "INC", "SSN"}


# Birth and expiry labels: a date carrying one of these is not the
# document's date. Compared with spaces and punctuation removed and OCR
# look-alikes folded ("DATE OF B1RTH", "DATEOFBIRTH" and "Date of birth"
# are one label), so every label here must be long enough to be
# unmistakable once squeezed.
_SKIP_LABELS = (
    # English
    "date of birth", "birth date", "expires", "expiration", "expiry",
    "valid thru", "valid through", "valid until", "valid to", "good thru",
    "good through", "best before",
    # Spanish, Portuguese
    "fecha de nacimiento", "nacimiento", "vencimiento", "caducidad",
    "valido hasta", "valida hasta", "data de nascimento", "nascimento",
    "validade", "valido ate",
    # French, Italian
    "date de naissance", "naissance", "date d expiration",
    "valable jusqu", "data di nascita", "scadenza", "valido fino",
    # German, Dutch
    "geburtsdatum", "geburtstag", "gultig bis", "gueltig bis",
    "ablaufdatum", "geboortedatum", "geldig tot",
)
# Short labels are ordinary fragments of other words ("newborn",
# "expense"), so they count only as whole words.
_SKIP_SHORT_LABELS = re.compile(
    r"(?<!\w)(?:d[\s./]?[o0][\s./]?b|born|exp|vence|geboren)(?!\w)", re.I
)
_LABEL_WINDOW = 30
_OCR_FOLD = str.maketrans({
    "0": "o", "1": "i", "|": "i", "!": "i", "5": "s", "l": "i",
    "á": "a", "à": "a", "â": "a", "ã": "a", "é": "e", "è": "e",
    "ê": "e", "í": "i", "ì": "i", "ó": "o", "ò": "o", "õ": "o",
    "ú": "u", "ü": "u", "ù": "u", "ç": "c",
})


def _squeeze(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower().translate(_OCR_FOLD))


_SQUEEZED_LABELS = tuple(_squeeze(label) for label in _SKIP_LABELS)


def _has_skip_label(text: str) -> bool:
    squeezed = _squeeze(text)
    return (any(label in squeezed for label in _SQUEEZED_LABELS)
            or _SKIP_SHORT_LABELS.search(text) is not None)


def _to_date(pattern: int, m: re.Match) -> datetime | None:
    """A match as a date; None when it is not a real or plausible one."""
    try:
        if pattern == 0:  # YYYY-MM-DD
            found = datetime(int(m[1]), int(m[2]), int(m[3]))
        elif pattern == 1:  # MM/DD/YYYY, or DD/MM/YYYY when it must be
            first, second, year = int(m[1]), int(m[2]), int(m[3])
            month, day = (second, first) if first > 12 else (first, second)
            found = datetime(year, month, day)
        elif pattern == 2:  # "Oct 12, 2026"
            month = _MONTHS[m[1].lower()[:3]]
            found = datetime(int(m[3]), month, int(m[2]))
        else:  # "October 2026"
            month = _MONTHS[m[1].lower()[:3]]
            found = datetime(int(m[2]), month, 1)
    except ValueError:
        return None
    # A misread digit gives years like 1026 or 9026. A document is not
    # dated before 1900 or more than a year ahead.
    return found if 1900 <= found.year <= datetime.now().year + 1 else None


def extract_date(text: str, fallback: datetime | None = None) -> datetime:
    """The document's own date, else ``fallback`` (the file's modified
    time), else today."""
    return document_date(text) or fallback or datetime.now()


def document_date(text: str) -> datetime | None:
    """The first date in the text not labelled as a birth or expiry date,
    or None.

    A label belongs to the date it introduces: "DOB 01/15/1990 Issued
    03/02/2026" is dated 2026. A label right after a date counts too,
    unless another date follows it (then it introduces that one).
    """
    found: list[tuple[int, int, int, re.Match]] = []
    for idx, pattern in enumerate(_DATE_PATTERNS):
        for m in pattern.finditer(text):
            found.append((m.start(), m.end(), idx, m))
    found.sort(key=lambda c: (c[0], c[2]))
    # "October 12, 2026" also matches "October 2026" a few characters later
    # if we are not careful; drop a month-year hit that sits inside a
    # fuller date already found.
    kept: list[tuple[int, int, int, re.Match]] = []
    for item in found:
        start, end, idx, _m = item
        if idx == 3 and any(
                other[2] < 3 and other[0] <= start < other[1]
                for other in found):
            continue
        kept.append(item)
    found = kept
    spent = 0  # text up to here belongs to an earlier date
    for i, (start, end, idx, m) in enumerate(found):
        before = text[max(spent, start - _LABEL_WINDOW, 0):start]
        spent = end
        # "EXP 12/2029 paid 03/02/2026": the label is spent on 12/2029.
        before = re.split(r"\d{1,2}[/-]\d{2,4}", before)[-1]
        if _has_skip_label(before):
            continue
        next_start = found[i + 1][0] if i + 1 < len(found) else None
        if (next_start is None or next_start > end + 2 * _LABEL_WINDOW
                or "\n" in text[end:next_start]):
            # Only text on the same line can be a trailing label, and one
            # ending in a colon introduces what comes after it.
            after = re.match(r"([^\n;:]*)(:?)", text[end:end + _LABEL_WINDOW])
            if not after[2] and _has_skip_label(after[1]):
                spent = end + after.end(1)
                continue
        date = _to_date(idx, m)
        if date is not None:
            return date
    return None


# Words that describe what a file *shows* — garment, print, colour,
# material. The topic picker prefers these (v0.6.1 fix: vision texts all
# start "The image presents/depicts..." so the old first-two-words rule
# collapsed 18 apparel files to 7 names). Matching is exact on the
# lowercased word; plurals are listed explicitly.
_TOPIC_GARMENT = {
    "tshirt", "shirt", "shirts", "legging", "leggings", "bra", "bras",
    "top", "tops", "dress", "dresses", "pants", "shorts", "hoodie",
    "hoodies", "jacket", "jackets", "sweater", "sweaters", "skirt",
    "skirts", "blouse", "tank", "jeans", "sleeve", "sleeves", "waistband",
    "neck", "collar", "hem", "crop", "cropped", "sleeved", "sleeveless",
    "sports", "high", "waisted", "waist", "crew",
}
_TOPIC_PRINT = {
    "leopard", "camouflage", "camo", "tiger", "psychedelic", "abstract",
    "floral", "striped", "stripes", "stripe", "checkered", "plaid",
    "graphic", "graphics", "tribal", "holographic", "glitch", "geometric",
    "dotted", "polka", "paisley", "print", "prints", "pattern", "patterns",
    "patterned", "spotted", "spots", "spot", "swirl", "swirls", "face",
    "faces", "animal", "marble", "galaxy", "neon",
}
_TOPIC_COLOR = {
    "orange", "green", "black", "white", "red", "pink", "purple",
    "magenta", "teal", "blue", "yellow", "brown", "charcoal", "gray",
    "grey", "beige", "navy", "maroon", "coral", "turquoise", "lavender",
    "gold", "silver", "multicolor", "colorful", "vibrant", "pastel",
    "mustard", "sage", "blush", "tan",
}
_TOPIC_MATERIAL = {
    "cotton", "polyester", "spandex", "denim", "silk", "wool", "linen",
    "leather", "nylon", "rayon", "velvet", "faux", "fur",
}
_TOPIC_DESCRIPTIVE = (
    _TOPIC_GARMENT | _TOPIC_PRINT | _TOPIC_COLOR | _TOPIC_MATERIAL
)

# Generic nouns: true of almost any file of the type, so they only ever
# fill a topic slot when nothing descriptive exists ("product_mockup"
# beats "Document", but "leggings_leopard" beats both).
_TOPIC_GENERIC = {
    "product", "mockup", "item", "items", "clothing", "apparel", "wear",
    "shot", "studio", "background", "setting", "set", "pair", "piece",
    "pieces", "view", "views", "front", "back", "side", "left", "right",
    "overall", "effect",
}

# Whole words that only ever come from the vision prompt itself
# ("Transcribe ALL visible text faithfully, line by line") or from a
# URL in the transcription ("www.quicksilver.com") — never a topic.
_SKIP_WORDS = {"line", "write", "www", "com", "http", "https"}


def _topic_from_text(text: str, subcategory: str) -> str:
    # Doc-type words: skip any candidate containing one of these substrings,
    # so the topic is the *subject* of the file, not its own document type.
    skip_substrings = (
        "receipt", "invoice", "contract", "agreement", "service",
        "whiteboard", "brainstorm", "screenshot", "terminal", "code",
        "statement", "tax", "billto", "bill", "due",
        # v0.4: doc-type words for the new subcategories, so the topic is
        # the subject of the file, not its own document type.
        "crypto", "bitcoin", "order", "filled", "average", "price",
        "worth", "domain", "logo", "brand", "search", "result",
        "replit", "editor", "design", "cart", "retail", "add",
        # Vision section labels are not topics.
        "transcription", "description",
        # v0.5: the vision prompt's own labels leak into the text
        # ("TRANSCRIPTION: No readable text. DESCRIPTION: ...",
        # "TRANSCRIPTION: VISION DESCRIPTION: ..."). Without these skips
        # the beyond-vision files got the junk topic "readable_text" /
        # "VISION_image". Product words (product, mockup, leggings,
        # garment, apparel) are deliberately NOT skipped — they are the
        # topic for a Product Photo file.
        "readable", "text", "vision",
        # v0.6.1: generic vision verbs — every description opens "The
        # image presents/depicts/appears...", so these can never be the
        # topic or 18 files collapse to a handful of names. Also the
        # prompt echo ("Transcribe ALL visible text faithfully") and
        # "digital rendering", which says nothing about the subject.
        "image", "present", "depict", "appear", "show", "display",
        "featur", "showcas", "seem", "look", "illustrat", "captur",
        "portray", "photo", "picture", "photograph", "digital",
        "render", "transcrib", "visible", "faithful",
    )
    words = re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", text)
    # Candidates: (position, word, score). Descriptive words score 2,
    # generic nouns 0 (fallback only), everything else 1.
    candidates: list[tuple[int, str, int]] = []
    for pos, w in enumerate(words):
        lw = w.lower()
        if lw in _STOPWORDS or lw == subcategory.lower():
            continue
        if lw in _SKIP_WORDS:
            continue
        if any(s in lw for s in skip_substrings):
            continue
        # Short all-caps tokens are usually OCR noise from screenshots
        # ("OCL", "INOV"); real acronyms that carry meaning are kept.
        if w.isupper() and len(w) <= 4 and w not in _ACRONYMS:
            continue
        score = 2 if lw in _TOPIC_DESCRIPTIVE else (0 if lw in _TOPIC_GENERIC else 1)
        candidates.append((pos, w, score))
    if not candidates:
        return "Document"
    # Pick order: first garment word, then first print word, then first
    # colour, then the best remaining descriptive/other words — so the
    # topic reads like the item ("shirt_camouflage", "leggings_leopard")
    # instead of the sentence starter. Each word is used at most once.
    used: set[str] = set()
    picks: list[tuple[int, str]] = []

    def _first_in(vocab: set[str]) -> tuple[int, str] | None:
        for pos, w, _score in candidates:
            if w.lower() in vocab and w.lower() not in used:
                used.add(w.lower())
                return (pos, w)
        return None

    for vocab in (_TOPIC_GARMENT, _TOPIC_PRINT, _TOPIC_COLOR):
        pick = _first_in(vocab)
        if pick is not None:
            picks.append(pick)
        if len(picks) >= 2:
            break
    if len(picks) < 2:
        for pos, w, score in sorted(candidates, key=lambda c: (-c[2], c[0])):
            if w.lower() in used:
                continue
            used.add(w.lower())
            picks.append((pos, w))
            if len(picks) >= 2:
                break
    picks.sort(key=lambda p: p[0])  # topic reads in text order
    # Join whole words only — never cut a word mid-way at the 24-char cap.
    topic = ""
    for _pos, w in picks:
        candidate = f"{topic}_{w}" if topic else w
        if len(candidate) > 24:
            break
        topic = candidate
    return topic or picks[0][1][:24]


def propose_filename(
    original_name: str,
    subcategory: str,
    extracted_text: str,
    modified_time: datetime | None = None,
) -> tuple[str, str]:
    """Returns (proposed_filename, target_folder_path)."""
    ext = os.path.splitext(original_name)[1].lower() or ".png"
    date = extract_date(extracted_text, fallback=modified_time)
    topic = _topic_from_text(extracted_text, subcategory)
    safe_sub = re.sub(r"[^A-Za-z0-9]", "", subcategory)
    filename = f"{date.strftime('%Y-%m-%d')}_{safe_sub}_{topic}{ext}"
    folder = RULES[subcategory]["folder"].format(year=date.strftime("%Y"))
    return filename, folder


# Words in names that cameras, phones, browsers and apps give by themselves,
# and words that say nothing about what a file is.
_AUTO_WORDS = {
    "img", "image", "images", "imagen", "dsc", "dscn", "dscf", "pxl",
    "mvimg", "vid", "video", "photo", "photos", "pic", "pics", "picture",
    "pictures", "camera", "burst", "screenshot", "screenshots", "screen",
    "shot", "capture", "snip", "snipping", "scan", "scans", "scanned",
    "scanner", "camscanner", "adobe", "genius", "whatsapp", "telegram",
    "signal", "snapchat", "facebook", "messenger", "instagram", "received",
    "chatgpt", "openai", "dall", "gemini", "midjourney", "generated",
    "download", "downloads", "downloaded", "attachment", "attachments",
    "unnamed", "untitled", "unknown", "unorganized", "file", "files",
    "document", "doc", "docs", "page", "new", "copy", "edited", "edit",
    "final", "temp", "tmp", "test", "default", "original", "clipboard",
    "pasted", "paste", "maxresdefault", "hqdefault", "thumbnail", "thumb",
    "snipaste", "annotation", "recording", "captura", "pantalla", "bild",
    "bildschirmfoto", "dji", "gopr", "gopro", "microsoftteams", "teams",
    "mceclip", "slide", "stock", "adobestock", "istockphoto", "pexels",
    "unsplash", "shutterstock", "gettyimages",
    "the", "and", "for", "with", "from", "this", "that", "jpg", "jpeg",
    "png", "webp", "pdf", "heic", "january", "february", "march", "april",
    "may", "june", "july", "august", "september", "october", "november",
    "december", "sept", *_MONTHS,
}
# A camera or an app wrote the start of the name.
_CAPTURE_NAME = re.compile(
    r"\s*(?:copy of )?(?:img|dsc[nf]?|pxl|mvimg|scan(?:ned)?|camscanner|"
    r"screen[ _-]?shots?|capture|fb_img|whatsapp|received|photo|image)"
    r"(?![a-z])", re.I)
# What kind of document it is, but not which one ("receipt", "tax").
_KIND_WORDS = {
    word for sub in RULES for word in re.findall(r"[a-z]+", sub.lower())
} | {"receipts", "invoices", "bill", "contracts", "codes"}
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def _name_words(stem: str) -> list[str]:
    """The real words in a file name, lowercased. Pieces that look like an
    ID ("a8f3c9d2", "GqXy1ZrXk") are not words."""
    words: list[str] = []
    for chunk in re.split(r"[\s_\-,()\[\]+&#@~=;]+", _UUID.sub(" ", stem)):
        # Dots join package names: "com.example.android" is one piece.
        if re.fullmatch(r"[a-z]\w*(?:\.\w+){2,}", chunk):
            continue
        for piece in chunk.replace(".", " ").split():
            if re.fullmatch(r"[0-9a-fA-F]{8,}", piece):
                continue
            match = re.fullmatch(r"([^\W\d_]+)\d{0,4}", piece)
            if match is None:
                continue
            letters = match[1]
            if not letters.isascii():
                if len(letters) >= 2:
                    words.append(letters.lower())
                continue
            if letters.lower() in _AUTO_WORDS:  # "WhatsApp", "ChatGPT"
                continue
            parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", letters)
            real = [p for p in parts if len(p) >= 3 and (
                len(p) <= 5 or re.search(r"[aeiouy]", p, re.I))]
            if sum(map(len, real)) * 2 > len(letters):
                words.extend(p.lower() for p in real)
    return words


def has_clear_name(name: str) -> bool:
    """Does this name already say what the file is?

    True for a name a person gave ("kitchen remodel quote.pdf"). False for
    one a camera, phone or app gave (IMG_0042, Screenshot 2026-11-11,
    image (3), a random ID), and for one that only says what kind of
    document it is ("receipt.png").
    """
    stem = os.path.splitext(name)[0]
    words = _name_words(stem)
    said = {w for w in words if w not in _AUTO_WORDS}
    about = said - _KIND_WORDS
    if _CAPTURE_NAME.match(stem):
        # "Screenshot_20261111-113832_Chrome": the app added that word.
        return bool(about) and sum(c.isdigit() for c in stem) < 8
    if about:
        return True
    if not said:
        return False
    # "invoice 1042" and "property tax" say which one; "invoice (12)" does not.
    numbered = re.search(r"\d{2,}", re.sub(r"\(\d+\)", " ", stem))
    return len(said) >= 2 or numbered is not None


def deduplicate_filenames(
    pairs: list[tuple[str | None, str]],
    existing: list[tuple[str | None, str]] | None = None,
) -> list[tuple[str | None, str]]:
    """Make (filename, folder) pairs unique within one scan.

    When a pair would repeat, append _2, _3, ... before the extension
    ("shirt_abstract.jpg" -> "shirt_abstract_2.jpg"), counting up until
    the pair is free — so a scan can never emit two identical
    destinations and executing the renames can never overwrite a file.
    Same filename in *different* folders is fine and left alone.
    Review results (filename None — no rename happens) pass through
    untouched.

    ``existing`` seeds the check with (filename, folder) pairs that
    already live in the target folders (read at scan time — see
    watcher._existing_target_names). A proposal colliding with an
    existing file gets its _2/_3/... suffix at proposal time, so the
    executor's target-name-free check never has to refuse it. Without
    ``existing`` only collisions *within* the scan are deduped.
    """
    def key(folder: str, filename: str) -> tuple[str, str]:
        # Same key the local executor uses: A.png and a.png are one name
        # on Windows and macOS, so a case-only clash gets _2 at scan time
        # instead of freezing the whole run.
        return (folder, unicodedata.normalize("NFC", filename).casefold())

    seen: set[tuple[str, str]] = set()
    for filename, folder in existing or []:
        if filename is not None:
            seen.add(key(folder, filename))
    out: list[tuple[str | None, str]] = []
    for filename, folder in pairs:
        if filename is None:
            out.append((filename, folder))
            continue
        stem, dot, ext = filename.rpartition(".")
        candidate = filename
        n = 2
        while key(folder, candidate) in seen:
            candidate = f"{stem}_{n}.{ext}" if dot else f"{filename}_{n}"
            n += 1
        seen.add(key(folder, candidate))
        out.append((candidate, folder))
    return out


def review_proposal(original_name: str) -> tuple[None, str]:
    """Low-confidence files: no rename, review folder only."""
    return None, REVIEW_FOLDER
