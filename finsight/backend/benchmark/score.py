"""Score one answer by fixed rules. No model is involved.

Only the last line starting "FINAL ANSWER:" is scored. The result is "correct",
"wrong" or "needs_review" (a person decides, without seeing which system wrote it).

A question in qa_v2.json has:
  type      "numerical", "comparative" or "factual"
  value     numerical: {"kind": money|percent|per_share|count, "value": number}
  direction comparative, optional: "increase" or "decrease"
  values    comparative, optional: list of alternatives, each a list of values that
            must all be stated; any one alternative is enough
  also_ok   optional: other correct values an answer may mention
  facts     factual or comparative: list of groups; each group needs one of its phrases
  forbidden optional: phrases that contradict the answer
Money and counts are plain numbers (383285000000), percentages are points (44.1).
"""
import re
from dataclasses import dataclass

MONEY_TOLERANCE = 0.005      # relative, also used for counts
PERCENT_TOLERANCE = 0.1      # percentage points; a whole percent may also be a correct rounding
PER_SHARE_TOLERANCE = 0.005  # dollars, i.e. exact to the cent

SCALES = {"trillion": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9,
          "million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}

MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
NOT_QUANTITIES = [
    r"\[[^\]]*\]",                                                  # [Doc 3]
    rf"\b(?:{MONTHS})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s*\d{{4}})?",  # September 30, 2023
    r"\b\d{1,2}\s+(?:" + MONTHS + r")(?:\s+\d{4})?",
    r"\b(?:fiscal(?:\s+year)?|FY)\s*'?\d{2,4}\b",
    r"\b10-[KQ]\b",
]
NUMBER = re.compile(
    r"(?<![\w.,])(?P<minus>[-\u2212])?(?P<paren>\()?(?P<cur>\$)?\s?(?P<minus2>[-\u2212])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?P<close>\))?"
    r"(?:\s?(?P<scale>trillion|billion|million|thousand|bn|[BMK])(?![A-Za-z]))?"
    r"(?:\s?(?P<pct>%|percent(?:age points?)?(?![A-Za-z])))?"
    r"(?P<after>\s*(?:per\s+(?:diluted\s+)?share|a share|cents?|shares|employees|people|full-time)(?![A-Za-z]))?",
    re.IGNORECASE,
)
# "$10 to $12 million": the first figure takes the unit of the second
SHARED_UNIT = re.compile(
    r"(\$\s?\d[\d,]*(?:\.\d+)?)(\s+(?:to|and)\s+\$\s?\d[\d,]*(?:\.\d+)?\s?(trillion|billion|million|thousand))",
    re.IGNORECASE,
)
INCREASE = r"\b(increase[ds]?|rose|risen|rise|grew|grow(?:n|th)?|up|higher|gained)\b"
DECREASE = r"\b(decrease[ds]?|decline[ds]?|fell|fall(?:en)?|down|lower|dropped|drop|reduced)\b"
REFUSAL = r"(insufficient|cannot|can't|unable to|not (?:available|provided|disclosed|determin)|do(?:es)? not (?:know|contain|include|state)|don't know|no (?:data|information))"


@dataclass
class Quantity:
    kind: str     # money, percent, per_share, count, scaled (money or count), bare
    value: float  # always positive
    negative: bool
    whole: bool   # written without decimals


def final_answer(answer: str) -> str | None:
    lines = re.findall(r"^[\s>*#_-]*FINAL ANSWER\s*[:\-]?\**\s*(.+?)\s*$", answer or "", re.IGNORECASE | re.MULTILINE)
    return lines[-1].strip("* ") if lines else None


def quantities(text: str) -> list[Quantity]:
    for pattern in NOT_QUANTITIES:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    text = SHARED_UNIT.sub(r"\1 \3\2", text)
    found = []
    for m in NUMBER.finditer(text):
        raw = m["num"]
        value = float(raw.replace(",", ""))
        scale = (m["scale"] or "").lower()
        after = (m["after"] or "").strip().lower()
        unitless = not (m["cur"] or scale or m["pct"] or after)
        if unitless and re.fullmatch(r"(19|20)\d\d", raw):
            continue  # a year
        value *= SCALES.get(scale, 1)
        if m["pct"]:
            kind = "percent"
        elif after.startswith("cent"):
            kind, value = "per_share", value / 100
        elif "per" in after or after == "a share":
            kind = "per_share"
        elif after:
            kind = "count"
        elif m["cur"]:
            kind = "money"
        elif scale:
            kind = "scaled"
        else:
            kind = "bare"
        # "(3)%" is accounting notation for -3%; "(3%)" is just a remark in brackets
        negative = bool(m["minus"] or m["minus2"] or (m["paren"] and m["close"] and m["pct"]))
        found.append(Quantity(kind, value, negative, "." not in raw))
    return found


def same_kind(quantity: Quantity, expected: dict) -> bool:
    kind = expected["kind"]
    if kind == "money":
        # "$383,285" with no "million" has no usable unit
        if quantity.kind == "money" and expected["value"] >= 1e6 and quantity.value < 1e6:
            return False
        return quantity.kind in ("money", "scaled")
    if kind == "per_share":
        return quantity.kind == "per_share" or (quantity.kind == "money" and quantity.value < 1000)
    if kind == "count":
        if quantity.kind == "bare":
            return quantity.value >= 1000
        return quantity.kind in ("count", "scaled")
    return quantity.kind == kind


def matches(quantity: Quantity, expected: dict) -> bool:
    if not same_kind(quantity, expected):
        return False
    truth = expected["value"]
    if quantity.negative and truth > 0 and not expected.get("is_change"):
        return False
    target = abs(truth)
    if expected["kind"] == "percent":
        if abs(quantity.value - target) <= PERCENT_TOLERANCE + 1e-9:
            return True
        return quantity.whole and quantity.value == round(target)
    if expected["kind"] == "per_share":
        return abs(quantity.value - target) < PER_SHARE_TOLERANCE
    return abs(quantity.value - target) <= MONEY_TOLERANCE * target


def has_phrase(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase.lower())}(?!\w)", text) is not None


def stated_direction(text: str, found: list[Quantity]) -> str | None:
    """Return "increase", "decrease", "unclear" or None."""
    if re.search(r"\b(not|no|neither)\s+(?:\w+\s+)?(?:" + INCREASE[2:-2] + "|" + DECREASE[2:-2] + r")\b", text):
        return "unclear"
    up = bool(re.search(INCREASE, text))
    down = bool(re.search(DECREASE, text)) or any(q.negative for q in found)
    if up and down:
        return "unclear"
    return "increase" if up else "decrease" if down else None


def score(question: dict, answer: str, error: str | None = None) -> tuple[str, str]:
    """Return (status, reason)."""
    if error:
        return "wrong", "error"
    line = final_answer(answer)
    if line is None:
        return "needs_review", "no FINAL ANSWER line"
    text = " ".join(line.lower().replace("\u2019", "'").split())
    found = quantities(line)
    refused = re.search(REFUSAL, text) is not None

    for phrase in question.get("forbidden", []):
        if has_phrase(text, phrase):
            return "wrong", f"contradiction: {phrase!r}"

    if question["type"] == "numerical":
        expected = question["value"]
        candidates = [q for q in found if same_kind(q, expected)]
        hits = [q for q in candidates if matches(q, expected)]
        others = [
            q for q in candidates
            if q not in hits and not any(matches(q, v) for v in question.get("also_ok", []))
        ]
        if hits and not others:
            return "correct", "value and unit match"
        if hits:
            return "needs_review", "several different values"
        if candidates:
            return "wrong", "value does not match"
        if found and not refused:
            return "needs_review", "no value with the expected unit"
        return "wrong", "value not stated"

    missing = [group for group in question.get("facts", []) if not any(has_phrase(text, p) for p in group)]

    if question["type"] == "comparative":
        wanted = question.get("direction")
        if wanted:
            direction = stated_direction(text, found)
            if direction == "unclear":
                return "needs_review", "direction unclear"
            if direction is None:
                return ("wrong", "no direction or refusal") if refused or not found else ("needs_review", "no direction word")
            if direction != wanted:
                return "wrong", "wrong direction"
        alternatives = question.get("values", [])
        if alternatives:
            satisfied = any(all(any(matches(q, v) for q in found) for v in alt) for alt in alternatives)
            if not satisfied:
                return "wrong", "required values missing or wrong"
            allowed = [v for alt in alternatives for v in alt] + question.get("also_ok", [])
            if any(q.kind != "bare" and not any(matches(q, v) for v in allowed) for q in found):
                return "needs_review", "states an extra value that does not match"

    if missing:
        if refused:
            return "wrong", "refusal"
        return "needs_review", "required wording not found: " + " / ".join(group[0] for group in missing)
    return "correct", "all required facts present"
