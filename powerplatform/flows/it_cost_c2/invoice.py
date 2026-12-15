"""Deterministic C2 extraction for supported invoice layouts."""

from __future__ import annotations

import calendar
import io
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction

from pypdf import PdfReader


class ReviewRequired(ValueError):
    pass


DAY = r"\d{2}\.\d{2}\.\d{4}"
MONEY = r"(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
RL_DATIX_UNIT_PRICE = r"(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{1,2})?"
TELEKOM_LINE = re.compile(r"^[ \t]*(\d{6})[ \t]+Mat\.-Nr\.[ \t]*([\d-]+)[ \t]+(.+?)\s*$", re.M)
TELEKOM_TERMS = re.compile(rf"^[ \t]*(?:Bereitstellung:[ \t]*)?({DAY})(?:[ \t]*-[ \t]*({DAY}))?[ \t]+({MONEY})[ \t]*(MON|ST|LE)[ \t]+({MONEY})[ \t]+({MONEY})[ \t]+AD\b", re.M)


def norm(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def capture(pattern: str, text: str, reason: str = "MISSING_FIELD") -> str:
    match = re.search(pattern, text, re.M)
    if not match:
        raise ReviewRequired(reason)
    return match[1].strip()


def decimal(value: str) -> Decimal:
    return Decimal(value.replace(".", "").replace(",", "."))


def cents(value: str) -> int:
    return int(decimal(value) * 100)


def iso(value: str) -> str:
    return datetime.strptime(value, "%d.%m.%Y").date().isoformat()


def allocation(start: str, end: str, amount: int) -> dict[str, int]:
    """Weight partial months by calendar days. Break cent ties chronologically."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    span = (last.year-first.year)*12 + last.month-first.month
    if first > last or span > 120:
        raise ReviewRequired("PERIOD_CONFLICT")
    weights = {}
    for i in range(span+1):
        year, month = divmod(first.year*12 + first.month-1+i, 12)
        month += 1
        days = calendar.monthrange(year, month)[1]
        start_day = first.day if i == 0 else 1
        end_day = last.day if i == span else days
        weights[f"{year:04}-{month:02}"] = Fraction(end_day-start_day+1, days)
    exact = {m: amount * w / sum(weights.values()) for m,w in weights.items()}
    values = {m: int(q) for m,q in exact.items()}
    for m in sorted(exact, key=lambda m: (values[m]-exact[m], m))[:amount-sum(values.values())]:
        values[m] += 1
    return values


def position(number, product, label, order, start, end, qty, unit_price, net, category, component, recurrence, page):
    qty, rate, amount = decimal(qty), cents(unit_price), cents(net)
    if int((qty * rate).quantize(Decimal(1), rounding=ROUND_HALF_UP)) != amount:
        raise ReviewRequired("SUM_MISMATCH")
    start = iso(start)
    end = iso(end) if end else start
    return {"number": number, "product": product, "label": label, "order": order,
            "start": start, "end": end, "quantity": str(qty), "unit_cents": rate, "net_cents": amount,
            "tax_percent": 19, "category": category, "component": component, "recurrence": recurrence,
            "page": page, "months": allocation(start, end, amount)}


def totals(net: str, tax: str, gross: str, lines: list[dict]) -> dict:
    net, tax, gross = map(cents, (net,tax,gross))
    expected_tax = int((Decimal(net)*Decimal(".19")).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if sum(l['net_cents'] for l in lines) != net or net+tax != gross or abs(expected_tax-tax) > 3:
        raise ReviewRequired('SUM_MISMATCH')
    return {'currency': 'EUR', 'type': 'invoice', 'net_cents':net, 'tax_cents':tax,'gross_cents':gross}


def rl_datix(pages):
    # Invoice content precedes the appended workflow log, including a divider on some first pages.
    sections = [re.split(r"^\s*Audit-Trail\b", page, maxsplit=1, flags=re.M)[0] for page in pages]
    text = "\n".join(sections)
    numbers = set(re.findall(r"\bRechnungsnummer[ \t]+(IN-DE-\d+)\b", text))
    if len(numbers) != 1:
        raise ReviewRequired("DOCUMENT_BOUNDARY")
    start, end = re.findall(DAY, capture(rf"Wartungszeitraum[ \t]+({DAY}[ \t]+-[ \t]+{DAY})", text,"PERIOD_MISSING"))
    order = capture(r"Ihre Bestellnummer[ \t]+([\w-]+)",text)
    # Unit prices can omit trailing zeros. The line total always carries cents and is reconciled.
    entries = re.compile(
        rf'^[ \t]*"?(.*?)[ \t]{{2,}}(\d+(?:,\d{{1,3}})?)[ \t]+EUR[ \t]+({RL_DATIX_UNIT_PRICE})'
        rf'[ \t]+EUR[ \t]+({MONEY})[ \t]*$', re.M
    )
    lines = []
    for page, section in enumerate(sections,1):
        for label, qty, unit, amount in entries.findall(section):
            item_type = norm(label)
            if item_type.startswith('tkv/'):
                product, label = 'terminal', 'TKV / Terminalkanalverwaltung'
            elif item_type.startswith('zms/ppl/ess'):
                product, label = 'zms/ppl/ess', 'ZMS/PPL/ESS für bis zu 120 Mitarbeiter'
            else:
                raise ReviewRequired('UNMAPPED_LINE')
            lines.append(position(str(len(lines)+1),product,label,order,start,end,qty,unit,amount,
                                  'Wartung','RLDatix','Halbjährlich',page))
    if len(lines) != 2 or {l['product'] for l in lines} != {'terminal','zms/ppl/ess'}:
        raise ReviewRequired('DOCUMENT_BOUNDARY')
    result = totals(capture(rf"Zwischensumme netto[ \t]+EUR[ \t]+({MONEY})",text),
                    capture(rf"USt\.[ \t]+19%[ \t]+EUR[ \t]+({MONEY})",text),
                    capture(rf"Rechnungsbetrag[ \t]+EUR[ \t]+({MONEY})",text),lines)
    return {**result, 'vendor':'RLDatix GmbH',
            'buyer':capture(r"Rechnungsadresse[^\n]*\n\s*(.+?)[ \t]{2,}Datum\b",text),
            'number':numbers.pop(),
            'date':iso(capture(rf"\bDatum[ \t]+({DAY})",text)),
            'due':iso(capture(rf"Fälligkeitsdatum[ \t]+({DAY})",text)),
            'lines':lines, 'source_pages':[i for i,s in enumerate(sections,1) if s.strip()]}


TELEKOM_CATEGORIES = (
    ('veeam', 'Backup und Archivierung', 'Backup (Veeam-Lizenzen)', 'Mengenabhängig'),
    ('mailstore', 'Backup und Archivierung', 'Telekom', 'Mengenabhängig'),
    ('trendmicro', 'IT-Sicherheit', 'Telekom', 'Monatlich'),
    ('patchmanagement', 'IT-Sicherheit', 'Telekom', 'Monatlich'),
    ('managed workplace', 'Dienstleistung', 'Telekom', 'Monatlich'),
    ('managed ip', 'Internet und Telefonie', 'Telekom', 'Monatlich'),
    ('microsoft 365', 'Lizenzkosten', 'M365-Lizenzen', 'Mengenabhängig'),
    ('microsoft teams premium', 'Lizenzkosten', 'M365-Lizenzen', 'Mengenabhängig'),
    ('visio', 'Lizenzkosten', 'Visio-Lizenzen', 'Mengenabhängig'),
    ('teamviewer', 'Lizenzkosten', 'Telekom', 'Mengenabhängig'),
    ('vmware', 'Lizenzkosten', 'Telekom', 'Jährlich'),
)


def telekom(pages):
    text = '\n'.join(pages)
    identifiers = set(re.findall(r"\bRechnungsnummer[ \t]+(\d{8})\b",text))
    if len(identifiers)!=1:
        raise ReviewRequired('DOCUMENT_BOUNDARY')
    buyer = capture(r"\bRechnungsnummer[ \t]+\d{8}[^\n]*\n[ \t]*(.+?)[ \t]{2,}Ihr Ansprechpartner",pages[0])
    if re.search(r"^\s*GmbH\b",pages[0],re.M) and not norm(buyer).endswith('gmbh'):
        buyer += ' GmbH'
    lines=[]
    for page, section in enumerate(pages,1):
        headings=list(TELEKOM_LINE.finditer(section))
        for i, header in enumerate(headings):
            number, sku, label=header.groups()
            block=section[header.end():headings[i+1].start() if i+1<len(headings) else len(section)]
            terms=list(TELEKOM_TERMS.finditer(block))
            if len(terms)!=1:
                raise ReviewRequired('DOCUMENT_BOUNDARY')
            start,end,qty,_,rate,net=terms[0].groups()
            order=capture(r"KD-Auftrag:[ \t]*([\d/]+)",block)
            normalized=norm(label)
            metadata=next(((cat, group, interval) for word,cat,group,interval in TELEKOM_CATEGORIES if word in normalized),
                          (None,None,None))
            # Some material numbers describe several different services. Keep the product label too.
            product=f'{sku}/{normalized}'
            lines.append(position(number,product,label,order,start,end,qty,rate,net,*metadata,page))
    if not lines or [int(l['number']) for l in lines] != list(range(1,len(lines)+1)):
        raise ReviewRequired('DOCUMENT_BOUNDARY')
    result=totals(capture(rf"Summe der oben aufgeführten Beträge[ \t]+({MONEY})",text),
                  capture(rf"Umsatzsteuer 19,00 % \(AD\) auf[ \t]+{MONEY}[ \t]+({MONEY})",text),
                  capture(rf"Rechnungsbetrag[ \t]+({MONEY})",text),lines)
    return {**result,'vendor':'Telekom Deutschland GmbH','buyer':buyer,'number':identifiers.pop(),
            'date':iso(capture(rf"\bDatum[ \t]+({DAY})",pages[0])),
            'due':None,'lines':lines,'source_pages':list(range(1,len(pages)+1))}


def extract(pdf: bytes, page_limit: int = 100) -> dict:
    if not pdf.startswith(b'%PDF-'):
        raise ReviewRequired('FILE_FORMAT')
    reader = PdfReader(io.BytesIO(pdf))
    if reader.is_encrypted or len(reader.pages)>page_limit:
        raise ReviewRequired('PAGE_LIMIT_OR_ENCRYPTED')
    if reader.attachments or reader.root_object.get('/AF') or any(p.get('/AF') for p in reader.pages):
        # Embedded originals continue to be handled by the existing read pilot until an adapter is bound here.
        raise ReviewRequired('EMBEDDED_ORIGINAL_REVIEW')
    if any(ref.get_object().get('/Subtype')=='/FileAttachment' for p in reader.pages for ref in p.get('/Annots',[])):
        raise ReviewRequired('EMBEDDED_ORIGINAL_REVIEW')
    pages=[page.extract_text(extraction_mode='layout') or '' for page in reader.pages]
    if not pages or not all(p.strip() for p in pages):
        raise ReviewRequired('NO_EXTRACTABLE_TEXT')
    if 'RLDatix GmbH' in pages[0]:
        return rl_datix(pages)
    if 'Telekom Deutschland GmbH' in pages[0]:
        return telekom(pages)
    raise ReviewRequired('UNKNOWN_LAYOUT')
