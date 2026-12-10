"""Read invoice evidence and preserve a draft even when validation needs a person."""

from datetime import date
from decimal import Decimal, DecimalException
from hashlib import sha256
from io import BytesIO
import re
from xml.etree import ElementTree as ET

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from invoice import ReviewRequired, extract, norm
from portal_review import CONTRACT, INVOICE_FIELDS, LINE_FIELDS, bind, issue

MONTHS = tuple("Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split())
DE_AMOUNT = r"[-−]?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
TAX_LINE = "./{*}SpecifiedLineTradeSettlement/{*}ApplicableTradeTax/{*}RateApplicablePercent"
CURRENCY = CONTRACT["currency"]


def local_name(element):
    return element.tag.rsplit("}", 1)[-1]


def text(element, path):
    return element.findtext(path) if element is not None else None


def number(value):
    try:
        result = Decimal(value)
        if result.is_finite() and abs(result) < 10**10:
            return format(result, "f")
    except (DecimalException, ValueError, TypeError):
        pass
    return None


def amount(value, *, german=False):
    if german and value:
        value = value.replace(".", "").replace(",", ".").replace("−", "-")
    value = number(value)
    if value is not None:
        cents = Decimal(value) * 100
        if cents == cents.to_integral_value():
            return int(cents)
    return None


def day(value):
    if not value:
        return None
    if re.fullmatch(r"\d{8}", value):
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", value):
        d, m, y = value.split(".")
        value = f"{y}-{m.zfill(2)}-{d.zfill(2)}"
    match = re.fullmatch(r"(\d{1,2})\. (" + "|".join(MONTHS) + r") (\d{4})", value, re.I)
    if match:
        d, m, y = match.groups()
        value = f"{y}-{MONTHS.index(m.capitalize()) + 1:02d}-{int(d):02d}"
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def cii(root):
    transaction = root.find("./{*}SupplyChainTradeTransaction")
    if transaction is None:
        raise ValueError("Missing CII transaction")
    agreement = transaction.find("./{*}ApplicableHeaderTradeAgreement")
    settlement = transaction.find("./{*}ApplicableHeaderTradeSettlement")
    totals = "./{*}SpecifiedTradeSettlementHeaderMonetarySummation/"
    invoice = {
        "vendor": text(agreement, "./{*}SellerTradeParty/{*}Name"),
        "buyer": text(agreement, "./{*}BuyerTradeParty/{*}Name"),
        "number": text(root, "./{*}ExchangedDocument/{*}ID"),
        "date": day(text(root, "./{*}ExchangedDocument/{*}IssueDateTime/{*}DateTimeString")),
        "due": day(text(settlement, "./{*}SpecifiedTradePaymentTerms/{*}DueDateDateTime/{*}DateTimeString")),
        "currency": text(settlement, "./{*}InvoiceCurrencyCode"),
        "net_cents": amount(text(settlement, totals + "{*}TaxBasisTotalAmount")),
        "tax_cents": amount(text(settlement, totals + "{*}TaxTotalAmount")),
        "gross_cents": amount(text(settlement, totals + "{*}GrandTotalAmount")),
    }
    rows = []
    line_settlement = "./{*}SpecifiedLineTradeSettlement/"
    for index, row in enumerate(transaction.findall("./{*}IncludedSupplyChainTradeLineItem"), 1):
        period = line_settlement + "{*}BillingSpecifiedPeriod/"
        price = "./{*}SpecifiedLineTradeAgreement/{*}NetPriceProductTradePrice/"
        qty = number(text(row, "./{*}SpecifiedLineTradeDelivery/{*}BilledQuantity"))
        base = number(text(row, price + "{*}BasisQuantity"))
        unit = amount(text(row, price + "{*}ChargeAmount"))
        if base not in (None, "1") and Decimal(base) != 1:
            unit = None  # The editor needs the effective price per invoice unit.
        rows.append({
            "number": str(index), "label": text(row, "./{*}SpecifiedTradeProduct/{*}Name"),
            "quantity": qty, "unit_cents": unit,
            "net_cents": amount(text(row, line_settlement + "{*}SpecifiedTradeSettlementLineMonetarySummation/{*}LineTotalAmount")),
            "tax_percent": number(text(row, TAX_LINE)),
            "start": day(text(row, period + "{*}StartDateTime/{*}DateTimeString")),
            "end": day(text(row, period + "{*}EndDateTime/{*}DateTimeString")),
        })
    kind = "invoice" if text(root, "./{*}ExchangedDocument/{*}TypeCode") == "380" else "unknown"
    return invoice, rows, kind


def ubl(root):
    def party(kind):
        prefix = f"./{{*}}Accounting{kind}Party/{{*}}Party/"
        return text(root, prefix + "{*}PartyLegalEntity/{*}RegistrationName") or text(
            root, prefix + "{*}PartyName/{*}Name"
        )
    totals = "./{*}LegalMonetaryTotal/"
    currency = text(root, "./{*}DocumentCurrencyCode")
    tax = next((element.text for element in root.findall("./{*}TaxTotal/{*}TaxAmount")
                if element.get("currencyID") in (currency, None)), None)
    invoice = {
        "vendor": party("Supplier"), "buyer": party("Customer"), "number": text(root, "./{*}ID"),
        "date": day(text(root, "./{*}IssueDate")), "due": day(text(root, "./{*}DueDate")),
        "currency": currency, "net_cents": amount(text(root, totals + "{*}TaxExclusiveAmount")),
        "tax_cents": amount(tax), "gross_cents": amount(text(root, totals + "{*}TaxInclusiveAmount")),
    }
    rows = []
    for index, row in enumerate(root.findall("./{*}InvoiceLine") or root.findall("./{*}CreditNoteLine"), 1):
        base = number(text(row, "./{*}Price/{*}BaseQuantity"))
        price = amount(text(row, "./{*}Price/{*}PriceAmount"))
        if base is not None and Decimal(base) != 1:
            price = None
        rows.append({
            "number": str(index), "label": text(row, "./{*}Item/{*}Name"),
            "quantity": number(text(row, "./{*}InvoicedQuantity") or text(row, "./{*}CreditedQuantity")),
            "unit_cents": price, "net_cents": amount(text(row, "./{*}LineExtensionAmount")),
            "tax_percent": number(text(row, "./{*}Item/{*}ClassifiedTaxCategory/{*}Percent")),
            "start": day(text(row, "./{*}InvoicePeriod/{*}StartDate")),
            "end": day(text(row, "./{*}InvoicePeriod/{*}EndDate")),
        })
    kind = "invoice" if local_name(root) == "Invoice" and text(root, "./{*}InvoiceTypeCode") == "380" else "unknown"
    return invoice, rows, kind


def structured(payload):
    if len(payload) > CONTRACT["limits"]["xmlBytes"]:
        raise ValueError("Large XML document")
    if b"\x00" in payload:
        payload = payload.decode("utf-16").encode("utf-8")
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", payload, flags=re.I):
        raise ValueError("Unsupported declarations in invoice XML")
    root = ET.fromstring(payload)
    name = local_name(root)
    if name == "CrossIndustryInvoice" and root.tag.startswith("{urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:"):
        return cii(root)
    if name in ("Invoice", "CreditNote") and root.tag.startswith("{urn:oasis:names:specification:ubl:schema:xsd:"):
        return ubl(root)
    return None


def pdf_evidence(payload):
    """Deduplicate structure/associated files, bound recursion, and keep both views."""
    documents, seen, pages, sources = {}, set(), {}, {}
    cumulative_pages = 0

    def visit(data, depth):
        nonlocal cumulative_pages
        h = sha256(data).hexdigest()
        if h in seen:
            return
        if depth > 3 or len(seen) >= 30:
            raise ValueError("Attachment bounds exceeded")
        seen.add(h)
        if not data.startswith(b"%PDF-"):
            if data.lstrip().startswith((b"<", b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
                proof = structured(data)
                if proof:
                    documents[h] = proof
            return
        sources[h] = data
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise ValueError("Encrypted source")
        cumulative_pages += len(reader.pages)
        if cumulative_pages > CONTRACT["limits"]["pages"]:
            raise ValueError("Too many pages")
        pages[h] = [page.extract_text(extraction_mode="layout") or "" for page in reader.pages]
        refs = list(reader.root_object.get("/AF", []))
        for page in reader.pages:
            refs.extend(page.get("/AF", []))
            refs.extend(
                obj["/FS"] for obj in (ref.get_object() for ref in page.get("/Annots", []))
                if obj.get("/Subtype") == "/FileAttachment" and obj.get("/FS")
            )
        for attachment_group in reader.attachment_list:
            visit(attachment_group.content, depth + 1)
        for ref in refs:
            spec = ref.get_object()
            for stream in (spec.get("/EF") or {}).get_object().values() if spec.get("/EF") else ():
                visit(stream.get_object().get_data(), depth + 1)

    visit(payload, 0)
    return documents, pages, sources


def capture(pattern, value):
    match = re.search(pattern, value, re.I | re.M)
    return match.group(1).strip() if match else None


def date_range(page_text):
    raw = re.search(r"(?:Abrechnungszeitraum|Rechnungsperiode)\s*:?\s*(\d{2}\.\d{2}\.\d{4})\s*(?:bis|[-–])\s*(\d{2}\.\d{2}\.\d{4})",
                    page_text, re.I)
    return tuple(map(day, raw.groups())) if raw else None


def month_range(year, month):
    from calendar import monthrange
    return date(year, month, 1).isoformat(), date(year, month, monthrange(year, month)[1]).isoformat()


def visible_header(page_text, buyers):
    inv_no = capture(r"Rechnungsnummer\s*:?\s*([A-Z0-9][A-Z0-9./-]{3,})", page_text)
    inv_day = capture(r"(?:Rechnungsdatum|Datum)\s*:?\s*(\d{2}\.\d{2}\.\d{4}|\d{1,2}\. [A-Za-zä]+ \d{4})", page_text)
    header = {
        "buyer": next((name for name in buyers if norm(name) in norm(page_text)), None),
        "number": inv_no, "date": day(inv_day), "currency": CURRENCY if "€" in page_text or "EUR" in page_text else None,
        "due": day(capture(r"Fällig(?:keitsdatum| am)\s*:?\s*(\d\d\.\d\d\.\d{4})", page_text)),
    }
    for key, names in (
        ("net_cents", "Nettobetrag|USt\\. Gesamt|Summe der oben aufgeführten Beträge"),
        ("tax_cents", "MwSt\\.|Mehrwertsteuer"),
        ("gross_cents", "Gesamtpreis|Rechnungsbetrag|Zahlbetrag"),
    ):
        header[key] = amount(capture(rf"(?:{names})\s*:?\s*({DE_AMOUNT})(?:\s*(?:€|EUR))?", page_text), german=True)
    identity = norm(page_text)
    known = next((v for mark, v in (("rl datix", "RLDatix GmbH"), ("rldatix gmbh", "RLDatix GmbH"),
                                    ("nts apollo gmbh", "NTS APOLLO GmbH"), ("telekom deutschland gmbh", "Telekom Deutschland GmbH"),
                                    ("amazon business eu", "Amazon Business EU S.à r.l., Niederlassung Deutschland"),
                                    ("wendmax.de", "WendMAX")) if mark in identity), None)
    header["vendor"] = known
    return header


def visible_vendor_pdf(payload, page_text, header):
    try:
        found = extract(payload, CONTRACT["limits"]["pages"])
        return ({**header, **{key: found.get(key) for key in INVOICE_FIELDS if found.get(key) is not None}},
                [{key: value for key, value in row.items() if key in LINE_FIELDS} for row in found["lines"]], "vendor-layout")
    except (ReviewRequired, PdfReadError, ValueError, TypeError, OverflowError):
        pass
    if header["vendor"] == "WendMAX" and re.search(r"Funk[- ]Internetzugang", page_text, re.I):
        explicit = re.search(r"^\s*(" + "|".join(MONTHS) + r") (\d{4})\b", page_text, re.I | re.M)
        if explicit and header.get("net_cents") is not None:
            month, year = explicit.groups()
            start, end = month_range(int(year), MONTHS.index(month.capitalize()) + 1)
            rate = capture(r"Funk[- ]Internetzugang\s+(\d{1,2}(?:,\d{1,2})?)\s*%", page_text)
            row = {"number": "1", "label": "WendMAX Funk-Internetzugang", "start": start, "end": end,
                   "quantity": "1", "unit_cents": header["net_cents"], "net_cents": header["net_cents"],
                   "tax_percent": rate.replace(",", ".") if rate else None}
            return header, [row], "vendor-layout"
    if header["vendor"] == "Amazon Business EU S.à r.l., Niederlassung Deutschland":
        retailer = capture(r"Verkauft von\s+([^\n]+)", page_text)
        if retailer and "amazon business eu" not in norm(retailer):
            header["vendor"] = retailer
    return header, [], "partial"


def classification(vendor, row):
    seller = norm(vendor or "")
    description = norm(row.get("label") or "")
    if "telekom deutschland" in seller:
        known = (
            (r"veeam", "Backup und Archivierung", "Backup (Veeam-Lizenzen)", "Mengenabhängig"),
            (r"mail\s*store", "Backup und Archivierung", "Telekom", "Mengenabhängig"),
            (r"dark\s*trace", "IT-Sicherheit", "Darktrace", "Monatlich"),
            (r"trend\s*micro|patchmanagement|schwachstellenanalyse", "IT-Sicherheit", "Telekom", "Monatlich"),
            (r"visio", "Lizenzkosten", "Visio-Lizenzen", "Mengenabhängig"),
            (r"administrations.service|managed workplace|edv service", "Dienstleistung", "Telekom", "Monatlich"),
            (r"managed ip|cloud connect.*lte", "Internet und Telefonie", "Telekom", "Monatlich"),
            (r"microsoft 365|microsoft teams premium", "Lizenzkosten", "M365-Lizenzen", "Mengenabhängig"),
            (r"teamviewer", "Lizenzkosten", "Telekom", "Mengenabhängig"),
            (r"sas storage", "Cloud und Hosting", "Telekom", "Mengenabhängig"),
        )
        for pattern, category, component, recurrence in known:
            if re.search(pattern, description):
                return category, component, recurrence, "TELEKOM-LEISTUNG"
    if "wendmax" in seller and "internetzugang" in description:
        return "Internet und Telefonie", "WendMAX", "Monatlich", "WENDMAX-ZUGANG"
    if "rldatix" in seller and any(key in description for key in ("wartung", "maintenance", "pflege")):
        return "Wartung", "RLDatix", row.get("recurrence"), "RLDATIX-WARTUNG"
    if "nts apollo" in seller:
        if "wartung" in description or "softwarepflege" in description:
            return "Wartung", "NTS Apollo - Wartung", row.get("recurrence"), "NTS-WARTUNG"
        if re.search(r"manntage|dienstleistung|anpassung", description):
            return "Dienstleistung", "NTS Apollo - Dienstleistung", "Einmalig", "NTS-DIENST"
        if re.search(r"lizenz|bi-container", description):
            return "Lizenzkosten", "NTS Apollo - Lizenz", "Einmalig", "NTS-LIZENZ"
    if "amazon business eu" in seller:
        if re.search(r"versand", description):
            return "Verbrauch und Versand", "Amazon", "Einmalig", "AMAZON-HARDWARE"
        if re.search(r"ladestation|schutzhülle|dockingstation|monitor|notebook|tastatur|netzteil|festplatte|\bssd\b", description):
            return "Hardware", "Amazon", "Einmalig", "AMAZON-HARDWARE"
    return None, None, None, None


def read_original(payload, source, allowed_buyers):
    if len(payload) > CONTRACT["limits"]["pdfBytes"]:
        raise ValueError("Source size limit exceeded")
    found, rows, source_issues, rules = {}, [], [], set()
    method, document, original_hash, reference = "partial", "unknown", source["sha256"], "PDF"
    try:
        if payload.startswith(b"%PDF-"):
            documents, pdfs, contents = pdf_evidence(payload)
            visible = "\n".join(pdfs[source["sha256"]])
            found = visible_header(visible, allowed_buyers)
            if re.search(r"Zahlungsaufforderung", visible, re.I) and re.search(r"keine Rechnung", visible, re.I) and not documents:
                document = "payment_request"
            elif len(documents) == 1:
                original_hash, (found, rows, document) = next(iter(documents.items()))
                method, reference = "structured", "Eingebettetes Rechnungs-XML"
                observed_period = date_range(visible)
                if observed_period and len(rows) == 1 and (rows[0].get("start"), rows[0].get("end")) != observed_period:
                    source_issues.append(issue("lines.0.start", "PERIOD_CONFLICT",
                        f"Sichtbeleg {observed_period[0]} bis {observed_period[1]}, XML {rows[0].get('start')} bis {rows[0].get('end')}. Zeitraum am Original klären."))
            elif len(documents) <= 1 and len(pdfs) <= 2:
                original_hash = next((h for h in pdfs if h != source["sha256"]), source["sha256"])
                original_text = "\n".join(pdfs[original_hash])
                reference = "Eingebettetes Original-PDF" if original_hash != source["sha256"] else "PDF"
                found, rows, method = visible_vendor_pdf(contents[original_hash], original_text,
                                                          visible_header(original_text, allowed_buyers))
                document = "invoice" if found.get("number") and re.search(r"\bRechnung", original_text, re.I) else "unknown"
            else:
                source_issues.append(issue("invoice", "DOCUMENT_BOUNDARY", "Die Datei enthält mehrere mögliche Originale. Originale je Rechnung getrennt bereitstellen."))
        else:
            verified = structured(payload)
            if verified:
                found, rows, document = verified
                method, reference = "structured", "Rechnungs-XML"
    except (PdfReadError, ET.ParseError, UnicodeError, ReviewRequired, ValueError, TypeError, KeyError, OverflowError):
        source_issues.append(issue("invoice", "SOURCE_CONFLICT", "Der Beleg oder sein Anhang konnte nicht vollständig gelesen werden. Original prüfen."))

    all_rows = bool(rows)
    for row in rows:
        category, component, repeat, key = classification(found.get("vendor"), row)
        for field, value in (("category", category), ("component", component), ("recurrence", repeat)):
            if not row.get(field):
                row[field] = value
        all_rows &= bool(key)
        if key:
            rules.add(key)
    evidence = {f"invoice.{key}": reference for key, value in found.items() if value is not None}
    for index, row in enumerate(rows):
        evidence.update({f"lines.{index}.{key}": reference for key, value in row.items()
                         if key != "number" and value is not None})
    return bind({
        "source": source, "originalHash": original_hash, "document": document, "method": method,
        "invoice": {key: value for key, value in found.items() if key in INVOICE_FIELDS},
        "lines": rows, "evidence": evidence, "sourceIssues": source_issues, "issues": [],
        "rules": sorted(rules), "allLinesMapped": all_rows, "manual": False,
    })
