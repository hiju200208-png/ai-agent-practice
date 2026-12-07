"""OFFLINE deterministic extractive reader (not a language model).

It answers only when a retrieved chunk contains an explicit ``key: value`` statement whose key
is named in the question and every content word of the question appears in that chunk.
Otherwise it abstains. The same rules run for every chunking strategy, so differences in
answer accuracy come from what the chunks preserve (row/header links, chart labels, line
breaks, OCR text), not from the reader. It cannot add, compare or infer values, and it is not
a measure of LLM answer quality (that needs an approved LIVE run).
"""
import re

# Question words only; content words (e.g. colour, phone, manager) must be found in the chunk.
STOPWORDS = {
    "what", "which", "who", "whom", "how", "many", "much", "is", "are", "was", "the", "a", "an", "of", "in", "on",
    "for", "to", "does", "do", "quantity", "number", "value", "s",
    "무엇", "무엇인가", "얼마", "얼마인가", "몇", "건수", "수량", "값", "어떤", "인가", "는가", "나요",
}
PARTICLES = ("에서는", "에서", "으로", "에게", "은", "는", "이", "가", "을", "를", "의", "에", "로", "와", "과", "도")
SEGMENT = re.compile(r"\s*\|\s*|\n|(?<=[^\d\s])\.\s+|;\s*")
PAIR = re.compile(r"^\s*([^:]{1,60}?)\s*:\s*(.+?)\s*$")


def _squash(text):
    return re.sub(r"\s+", "", text.casefold())


def tokens(text):
    out = []
    for token in re.findall(r"[^\W_]+", text.casefold()):
        for particle in PARTICLES:
            if len(token) > len(particle) and token.endswith(particle) and not token.isascii():
                token = token[: -len(particle)]
                break
        out.append(token)
    return out


def pairs(content):
    found = []
    for segment in SEGMENT.split(content):
        match = PAIR.match(segment)
        if match:
            key = re.sub(r"^[\W_]+", "", match[1]).strip()
            value = re.split(r",\s+", match[2])[0].strip().rstrip(".")
            number_note = re.fullmatch(r"(-?\d[\d,.]*\s*[^\s(]*)\s+\(.*\)", value)
            if number_note:  # "2건 (중복 보고)" -> "2건"; text values keep their parentheses
                value = number_note[1]
            if key and value:
                found.append((key, value))
    return found


def _key_in_question(key, question_tokens, question_squashed):
    key_tokens = tokens(key)
    if not key_tokens:
        return False
    if len(_squash(key)) <= 2:  # short codes (A, B, W2): exact token match only
        return all(token in question_tokens for token in key_tokens)
    return _squash(re.sub(r"[\W_]+", "", key)) in question_squashed or all(t in question_tokens for t in key_tokens)


def read(question, hit):
    """Return the answer string from one hit, or None."""
    question_tokens = tokens(question)
    squashed = _squash(question)
    content = hit.get("content", "")
    chunk = _squash(content)
    content_words = [t for t in question_tokens if t not in STOPWORDS]
    if not content_words or any(token not in chunk for token in content_words):
        return None
    candidates = pairs(content)
    if hit.get("content_type") == "table_row" and candidates:
        # The title has no colon, so pairs[0] is the row's first (entity) column; it must be asked for.
        body = candidates
        _, entity = body[0]
        if not _key_in_question(entity, question_tokens, squashed):
            return None
        fields = [(k, v) for k, v in body[1:] if _key_in_question(k, question_tokens, squashed)]
        if not fields and len(body) == 2:
            fields = body[1:]
        return fields[-1][1] if fields else None
    matched = [(k, v) for k, v in candidates if _key_in_question(k, question_tokens, squashed)]
    if not matched:
        return None
    # The asked-for field is usually named last ("corrective action due date", "보고서 미완료 건수");
    # prefer the key that ends latest in the question, then the longer key.
    def position(key):
        compact = _squash(re.sub(r"[\W_]+", "", key))
        found = squashed.rfind(compact)
        if found < 0:
            found = max((squashed.rfind(t) for t in tokens(key)), default=-1)
        return found + len(compact), len(compact)
    return max(matched, key=lambda kv: position(kv[0]))[1]


OCR_TYPES = ("ocr_text", "image")
# OCR segmentation artefacts that make a value unreliable even at high confidence
# (measured: "B -03" 0.889, "20 26-12-1 0" 0.916, "ST OP" 0.948 vs a correct line at 0.906).
DIGIT_SPLIT = re.compile(r"\d\s+\d")
CODE_SPLIT = re.compile(r"[^\W_]\s+[-/]\s*[^\W_]|[^\W_]\s*[-/]\s+[^\W_]")
LATIN = re.compile(r"[A-Za-z]+")


def ocr_policy():
    import os

    value = os.getenv("LAB_OCR_ANSWER_POLICY", "verify").strip().lower()
    if value not in ("verify", "off"):
        raise ValueError("LAB_OCR_ANSWER_POLICY must be verify or off.")
    return value


def ocr_value_issue(value, hit):
    """Why an answer read from OCR text should not be used, or None if it may be used.

    Text-layer evidence is never checked. OCR evidence is withheld when the value shows a
    segmentation artefact or its source line was flagged low-confidence. Confidence alone is
    not used: the measured confidence of wrong OCR lines overlapped with correct ones.
    """
    if hit.get("content_type") not in OCR_TYPES or ocr_policy() == "off":
        return None
    if DIGIT_SPLIT.search(value):
        return "ocr_digit_split"
    if CODE_SPLIT.search(value):
        return "ocr_code_split"
    words = value.split()
    for left, right in zip(words, words[1:]):
        if LATIN.fullmatch(left.strip("()")) and LATIN.fullmatch(right.strip("()")) and \
                min(len(left.strip("()")), len(right.strip("()"))) <= 2:
            return "ocr_word_fragment"
    low = (hit.get("metadata") or {}).get("low_confidence_lines")
    if isinstance(low, list):
        source = [line for line in hit.get("content", "").split("\n") if value in line]
        if source and all(line in low for line in source):
            return "ocr_low_confidence_line"
    return None


def answer(question, hits, review=None):
    """Scan hits in rank order; the first readable, usable hit gives the answer and citation.

    review (optional dict) receives what was withheld: {"withheld": [{rank, document_id,
    page, content_type, value, reason}], "source": content type of the used evidence}.
    """
    withheld = []
    for rank, hit in enumerate(hits, 1):
        value = read(question, hit)
        if value is None:
            continue
        issue = ocr_value_issue(value, hit)
        if issue:
            withheld.append({"rank": rank, "document_id": hit.get("document_id"), "page": hit.get("page"),
                             "content_type": hit.get("content_type"), "value": value, "reason": issue})
            continue
        if review is not None:
            review.update(withheld=withheld, source=hit.get("content_type"),
                          ocr_review_required=bool((hit.get("metadata") or {}).get("review_required"))
                          or hit.get("content_type") in OCR_TYPES)
        return value, hit, rank
    if review is not None:
        review.update(withheld=withheld, source=None, ocr_review_required=False)
    return None, None, None


def matches(predicted, expected):
    """Same rule as evaluate.py: case-insensitive, whitespace runs collapsed, otherwise exact.
    OCR spacing errors such as "S T O P" therefore count as wrong."""
    if predicted is None:
        return False
    return " ".join(predicted.casefold().split()) == " ".join(expected.casefold().split())
