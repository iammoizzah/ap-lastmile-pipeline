"""
Extraction service: turns a receipt/invoice image into structured fields
(company, date, total) with a confidence score and a stated reason for
each field — not just a black-box number. This is deliberately rule-based
rather than an LLM call: it's boring, cheap, fast, fully explainable, and
gives us a real accuracy baseline to compare an optional LLM path against
later (see extraction_method="llm" on the Invoice model for that hook).

Design note for the case study: routing on confidence, not on "is this
right", is the actual product decision here. A human reviewer should see
*why* something is uncertain (which field, which heuristic failed) rather
than just a float.
"""
import re
from datetime import datetime
from dataclasses import dataclass, field
from typing import Optional

try:
    import pytesseract
    from PIL import Image
except ImportError:
    pytesseract = None
    Image = None


# --- OCR -----------------------------------------------------------------

# Chosen by scripts/ocr_experiment.py on the development set: the untouched image with
# "single uniform block" segmentation beat default Tesseract, and every upscale/threshold
# variant scored lower (SROIE scans are already high enough resolution).
OCR_VARIANT = "raw_psm6"


def run_ocr(image_path: str) -> str:
    """Runs Tesseract OCR on an image file, returns raw text."""
    if pytesseract is None:
        raise RuntimeError(
            "pytesseract/Pillow not installed. Run: python3 -m pip install -r requirements.txt"
        )
    from app.services.ocr import ocr
    return ocr(image_path, OCR_VARIANT)


# --- Field parsers ---------------------------------------------------------

COMPANY_SUFFIXES = re.compile(
    r"\b(SDN\s*BHD|ENTERPRISE|TRADING|SERVICES?|STORE|MARKET|SHOP|SUPPLIES|"
    r"RESTAURANT|CAFE|HARDWARE|INDUSTRIES|CORPORATION|CORP|CO\.?\s*LTD|LLC|INC)\b",
    re.IGNORECASE,
)
NOISE_LINE = re.compile(
    r"^[\W_]*$|COPY|RECEIPT|INVOICE|TAX\s*INVOICE", re.IGNORECASE)


@dataclass
class FieldResult:
    value: Optional[str]
    confidence: float
    reason: str


@dataclass
class ExtractionResult:
    company: FieldResult
    date: FieldResult
    total: FieldResult
    raw_text: str
    anomaly_flags: list = field(default_factory=list)

    @property
    def overall_confidence(self) -> float:
        vals = [self.company.confidence,
                self.date.confidence, self.total.confidence]
        return round(sum(vals) / len(vals), 3)


# --- Total: collect evidence, then vote --------------------------------------
#
# A receipt usually states its total more than once: a TOTAL line, a rounded total,
# the amount paid (when there is no change), and implicitly as cash tendered minus
# change. OCR garbles some of these but rarely all of them the same way. So instead of
# trusting the first keyword line we collect every piece of evidence, let equal amounts
# vote, and set confidence from how much independent evidence agrees. Two sources that
# disagree lower the confidence, which is what sends the invoice to a human.

# OCR often reads the L in TOTAL as I or 1 ("Totai", "TOTA1").
_TOTAL_WORD = r"T[O0]TA[LI1]"
_T_STRONG = re.compile(
    r"GRAND\s*" + _TOTAL_WORD + r"|NETT?\s*" + _TOTAL_WORD + r"|ROUNDED\s*" + _TOTAL_WORD +
    r"|" + _TOTAL_WORD + r"\s*ROUNDED|" + _TOTAL_WORD + r"\s*(?:AMT\s*)?(?:AMOUNT|PAYABLE|DUE|SALES)"
    r"|AMOUNT\s*(?:DUE|PAYABLE)|" + _TOTAL_WORD + r"\W*(?:\(?\s*)INC(?:L|LUSIVE|LUDES?)?\b",
    re.IGNORECASE)
_T_ANY = re.compile(r"(?<![A-Z])" + _TOTAL_WORD + r"(?![A-Z])", re.IGNORECASE)
_T_SUB = re.compile(r"SUB\W*" + _TOTAL_WORD, re.IGNORECASE)
_T_NOT_TOTAL = re.compile(
    r"QTY|QUANTITY|ITEM|SAVING|DISCOUNT|EXCL|\bTAX\b|GST\s*(?:@|AMOUNT|PAYABLE)|"
    + _TOTAL_WORD + r"\s*GST|" + _TOTAL_WORD + r"\s*SR\b|GST\s*SUMMARY|POINTS?|\bSST\b", re.IGNORECASE)
_TAX_RATE = re.compile(r"\d+(?:\.\d+)?\s*%")
_TENDER = re.compile(r"\b(CASH|TENDER(?:ED)?|PAID|PAYMENT|VISA|MASTER|CARD|DEBIT|CREDIT)\b",
                     re.IGNORECASE)
_CHANGE = re.compile(r"\bCHANGE\b|\bBAKI\b", re.IGNORECASE)
_ROUNDING = re.compile(r"ROUND", re.IGNORECASE)

# Money: "1,234.56", "12.50", and the OCR/European variant "18,70" (comma as the decimal point).
_MONEY = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+\.\d{2}|\d+[.,]\d{2})(?![\d])")


def _amounts(line: str) -> list[float]:
    out = []
    for m in _MONEY.findall(line):
        if "," in m and "." in m:
            m = m.replace(",", "")
        else:
            m = m.replace(",", ".")
        try:
            out.append(round(float(m), 2))
        except ValueError:
            pass
    return out


def _signed_last_amount(line: str) -> Optional[float]:
    vals = _amounts(line)
    if not vals:
        return None
    return -vals[-1] if re.search(r"-\s*" + re.escape(f"{vals[-1]:.2f}").replace(r"\.", "[.,]"), line) \
        else vals[-1]


def _line_amount(lines: list[str], i: int) -> Optional[float]:
    """The amount a label line states: the last one on the line, or, if the label stands
    alone, a bare number on the next line (never one from a CASH/CHANGE line)."""
    vals = _amounts(lines[i])
    if vals:
        return vals[-1]
    if i + 1 < len(lines):
        nxt = lines[i + 1]
        if len(re.sub(r"[^A-Za-z]", "", nxt)) <= 2 and not _TENDER.search(nxt):
            nv = _amounts(nxt)
            if nv:
                return nv[-1]
    return None


def extract_total(lines: list[str]) -> FieldResult:
    votes: dict[float, float] = {}
    reasons: dict[float, list[str]] = {}
    kinds: dict[float, set] = {}

    def vote(value, weight, kind, why):
        if value is None or value <= 0:
            return
        votes[value] = votes.get(value, 0) + weight
        reasons.setdefault(value, []).append(why)
        kinds.setdefault(value, set()).add(kind)

    tender = change = rounding = subtotal = None
    last_total = None  # (line index, amount, weight, kind) of the latest TOTAL-line vote
    for i, line in enumerate(lines):
        s = line.strip()
        if _CHANGE.search(s):
            v = _amounts(s)
            if v:
                change = v[-1]
            continue
        if _ROUNDING.search(s) and not _T_ANY.search(s):
            rounding = _signed_last_amount(s)
            # "Total 23.79 / Rounding Adj 0.01": the amount payable is the rounded one,
            # so move the total line's vote onto total + rounding.
            if rounding and last_total and i - last_total[0] <= 3:
                _, amt, w, _ = last_total
                votes[amt] -= w
                if votes[amt] <= 0:
                    votes.pop(amt); reasons.pop(amt); kinds.pop(amt)
                vote(round(amt + rounding, 2), w, "keyword",
                     f"total {amt:.2f} adjusted by rounding line {s!r}")
                last_total = None
            continue
        if _T_SUB.search(s):
            amt = _line_amount(lines, i)
            if amt is not None:
                subtotal = amt
                vote(amt, 0.5, "subtotal", f"subtotal line {s!r}")
            continue
        if _TENDER.search(s) and not _T_ANY.search(s):
            v = _amounts(s)
            if v and tender is None:
                tender = v[-1]
            continue
        if not _T_ANY.search(s):
            continue

        amt = _line_amount(lines, i)
        if amt is None:
            continue
        strong = bool(_T_STRONG.search(s))
        # Judge the label by its last TOTAL word: "Total Saving 0.00 Total 133.70" is a total.
        label = s[list(_T_ANY.finditer(s))[-1].start():]
        if _T_NOT_TOTAL.search(label) and not strong:
            continue  # TOTAL QTY, TOTAL SAVINGS, TOTAL GST ... : not the amount payable
        if _TAX_RATE.search(s):
            # "TOTAL INCLUDES 6% GST 2.20" is often the tax amount; keep it as weak evidence
            w, why = 0.5, f"total line with a tax rate {s!r}"
        elif len(_amounts(s)) >= 2 and not strong:
            # "TOTAL: 25.80 1.55" is a subtotal/tax breakdown row, not the amount payable
            w, why = 0.5, f"multi-amount breakdown row {s!r}"
        else:
            w, why = 2.0, f"total line {s!r}"
        vote(amt, w, "keyword", why)
        last_total = (i, amt, w, "keyword")

    # Arithmetic evidence, independent of how the TOTAL line was read.
    if tender is not None and change is not None and tender - change > 0:
        vote(round(tender - change, 2), 2.0, "arithmetic",
             f"cash tendered {tender:.2f} minus change {change:.2f}")
    elif tender is not None and tender in votes:
        vote(tender, 1.0, "tender", f"amount paid {tender:.2f}")
    if subtotal is not None and rounding is not None:
        vote(round(subtotal + rounding, 2), 0.5, "arithmetic",
             f"subtotal {subtotal:.2f} plus rounding {rounding:+.2f}")

    if votes:
        # On a tie, trust the printed TOTAL line: a misread CASH or CHANGE digit is
        # more common than a TOTAL line that agrees with nothing.
        best = max(votes, key=lambda v: (votes[v], "keyword" in kinds[v]))
        k = kinds[best]
        rivals = [v for v in votes if v != best and votes[v] >= 1.5]
        independent = ("keyword" in k) + bool(k & {"arithmetic", "tender"})
        why = "; ".join(reasons[best][:3])
        if independent >= 2 and not rivals:
            conf = 0.95
        elif rivals:
            conf = 0.6
            why += f"; conflicts with {', '.join(f'{v:.2f}' for v in rivals[:2])}"
        elif k == {"keyword"} and votes[best] >= 1.5:
            conf = 0.9 if votes[best] >= 2 else 0.85
        elif "arithmetic" in k:
            conf = 0.8
        else:
            conf = 0.55
        return FieldResult(f"{best:.2f}", conf, why)

    # Fallback: largest amount that is not cash tendered or change.
    pool = [a for line in lines if not (_TENDER.search(line) or _CHANGE.search(line))
            for a in _amounts(line)]
    if pool:
        return FieldResult(f"{max(pool):.2f}", 0.4,
                           "fallback: largest amount on receipt (no total line found)")
    return FieldResult(None, 0.0, "no money values found")


# Dates: OCR reads 0 as O ("O7/12/2017"), receipts also print 23.03.18, and a receipt can
# carry other dates (card expiry, promotion periods). So collect every candidate, drop the
# ones that are not real calendar dates, and prefer one on a line labelled DATE.
_D = r"[0-9Oo]"
_NUMERIC_DATE = re.compile(
    rf"(?<![\d.])({_D}{{1,2}})\s*([/.\-])\s*({_D}{{1,2}})\s*\2\s*((?:19|20)?{_D}{{2}})(?![\d.])")
_ISO_DATE = re.compile(r"\b((?:19|20)\d{2})-(\d{1,2})-(\d{1,2})\b")
_NAMED_DATE = re.compile(
    r"\b(\d{1,2})\s*(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?\s*((?:19|20)?\d{2})\b",
    re.IGNORECASE)
_DATE_LABEL = re.compile(r"\b(DATE|TARIKH|DT)\b", re.IGNORECASE)
_NOT_INVOICE_DATE = re.compile(r"EXP|VALID|PROMO|UNTIL|PERIOD", re.IGNORECASE)
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}


def _real_date(day: int, month: int, year: int) -> bool:
    year = year + 2000 if year < 100 else year
    if not 2000 <= year <= datetime.now().year + 1:
        return False
    try:
        datetime(year, month, day)
        return True
    except ValueError:
        return False


def extract_date(lines: list[str]) -> FieldResult:
    candidates = []  # (score, line index, text, line)
    for i, line in enumerate(lines):
        if _NOT_INVOICE_DATE.search(line):
            continue
        labelled = bool(_DATE_LABEL.search(line))
        for m in _NUMERIC_DATE.finditer(line):
            d, sep, mo, y = (g.translate(str.maketrans("Oo", "00")) if g not in "/.-" else g
                             for g in m.groups())
            if _real_date(int(d), int(mo), int(y)):
                candidates.append((2 if labelled else 1, i, f"{d}{sep}{mo}{sep}{y}", line))
        for m in _ISO_DATE.finditer(line):
            y, mo, d = map(int, m.groups())
            if _real_date(d, mo, y):
                candidates.append((2 if labelled else 1, i, m.group(0), line))
        for m in _NAMED_DATE.finditer(line):
            d, mon, y = m.groups()
            if _real_date(int(d), _MONTHS[mon[:3].upper()], int(y)):
                candidates.append((2 if labelled else 1, i, f"{d} {mon[:3].upper()} {y}", line))

    if not candidates:
        return FieldResult(None, 0.0, "no valid calendar date found")
    score, _, text, line = max(candidates, key=lambda c: (c[0], -c[1]))
    distinct = {c[2] for c in candidates}
    if len(distinct) > 1 and score == 1:
        return FieldResult(text, 0.6, f"first of several unlabelled dates, from {line.strip()!r}")
    conf = 0.9 if score == 2 else 0.8
    how = "line labelled as a date" if score == 2 else "first valid date"
    return FieldResult(text, conf, f"{how}: {line.strip()!r}")


# [patch v2: company sanity filters]
_C_NOISE = re.compile(
    r"COPY|RECEIPT|INVOICE|CASH\s*SALE|CASH\s*BILL|DUPLICATE|ORIGINAL", re.IGNORECASE)
_C_ADDRESS = re.compile(
    r"\b(JALAN|JLN|LORONG|LOT|TAMAN|BANDAR|KAWASAN|BLOK|BLOCK|LEVEL|FLOOR|TEL|FAX|PHONE|"
    r"GST|ROC|EMAIL|WWW)\b|\bNO\.?\s*\d|@|\b\d{5}\b", re.IGNORECASE)
_C_LEGAL = re.compile(r"\b(SDN\.?\s*BHD\.?|S/B|BHD|LTD|LLC|INC|CORP|CORPORATION|PLC)\b",
                      re.IGNORECASE)
_C_HINT = re.compile(
    r"\b(SDN\.?\s*BHD|S/B|BHD|ENTERPRISES?|TRADING|SERVICES?|STORE|MARKET|MART|SHOP|SUPPLIES|"
    r"RESTAURANT|CAFE|HARDWARE|INDUSTRIES|CORPORATION|CORP|LTD|LLC|INC|PHARMACY|STATIONERY|"
    r"GROCER|KOPITIAM)\b", re.IGNORECASE)


# [patch v3: business names may contain place words]
_C_CONTACT = re.compile(
    r"\b(TEL|FAX|PHONE|GST|ROC|EMAIL|WWW)\b|\bNO\.?\s*\d|@|\b\d{5}\b", re.IGNORECASE)
_C_PLACE = re.compile(
    r"\b(JALAN|JLN|LORONG|LOT|TAMAN|BANDAR|KAWASAN|BLOK|BLOCK|LEVEL|FLOOR)\b", re.IGNORECASE)


def _company_plausible(line: str) -> bool:
    s = line.strip()
    if len(re.sub(r"[^A-Za-z]", "", s)) < 4:
        return False
    if _C_NOISE.search(s) or _C_CONTACT.search(s):
        return False
    # Place words (TAMAN, JALAN, LOT ...) mark an address line, unless the line also looks
    # like a business name: "BOOK TA .K (TAMAN DAYA) SDN BHD" is a company, "NO 12 JALAN BESAR" is not.
    if _C_PLACE.search(s) and not _C_HINT.search(s):
        return False
    return len(re.sub(r"[^A-Za-z]", "", _C_LEGAL.sub(" ", s))) >= 3


def extract_company(lines: list[str]) -> FieldResult:
    candidates = [l for l in lines[:10] if _company_plausible(l)]

    # Pass 1: a plausible line that also looks like a business name
    for line in candidates:
        if _C_HINT.search(line):
            return FieldResult(line.strip(), 0.8, f"matched company-suffix pattern: {line.strip()!r}")

    # Pass 2: fallback, the first plausible all-caps line near the top
    for line in candidates:
        letters = re.sub(r"[^A-Za-z]", "", line)
        if len(letters) >= 5 and letters.isupper():
            return FieldResult(line.strip(), 0.4, "fallback: first substantial uppercase line near top")

    return FieldResult(None, 0.0, "no plausible company line found in top of receipt")


def extract_fields(raw_text: str) -> ExtractionResult:
    lines = [l for l in raw_text.splitlines() if l.strip()]

    company = extract_company(lines)
    date = extract_date(lines)
    total = extract_total(lines)

    anomalies = []
    if company.value is None:
        anomalies.append("no_company_match")
    if date.value is None:
        anomalies.append("no_date_match")
    if total.value is None:
        anomalies.append("no_total_match")

    return ExtractionResult(company=company, date=date, total=total, raw_text=raw_text, anomaly_flags=anomalies)


def extract_from_image(image_path: str) -> ExtractionResult:
    raw_text = run_ocr(image_path)
    return extract_fields(raw_text)
