"""Read invoice evidence and preserve a draft even when validation needs a person."""

from datetime import date
from decimal import Decimal, DecimalException
from hashlib import sha256
from io import BytesIO
from itertools import chain
import re
from xml.etree import ElementTree as ET

from pypdf import PdfReader
from pypdf.errors import PdfReadError

import amazon_layout
from invoice import ReviewRequired, extract, norm, telekom
from portal_review import CONTRACT, INVOICE_FIELDS, LINE_FIELDS, bind, fingerprint, issue, normalize_number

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


def party_name(root, party_path, *name_paths):
    """Require one party and one full name in the most specific available field."""
    parties = root.findall(party_path)
    if len(parties) != 1:
        return None
    for path in name_paths:
        fields = parties[0].findall(path)
        if fields:
            return fields[0].text if len(fields) == 1 and len(fields[0]) == 0 else None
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
        "buyer": party_name(root, "./{*}SupplyChainTradeTransaction/{*}ApplicableHeaderTradeAgreement/{*}BuyerTradeParty",
                            "./{*}Name"),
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
        fees = {norm(text(prop, "./{*}Value") or "") for prop in row.findall(
            "./{*}SpecifiedTradeProduct/{*}ApplicableProductCharacteristic")
            if norm(text(prop, "./{*}Description") or "") in ("gebuehrenbezeichnung", "gebührenbezeichnung")}
        once = norm(invoice.get("vendor") or "") == "telekom deutschland gmbh" and fees == {"einmalig"}
        rows.append({
            "number": str(index), "label": text(row, "./{*}SpecifiedTradeProduct/{*}Name"),
            **({"recurrence": "Einmalig"} if once else {}),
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
        return party_name(root, f"./{{*}}Accounting{kind}Party/{{*}}Party",
                          "./{*}PartyLegalEntity/{*}RegistrationName", "./{*}PartyName/{*}Name")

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


BILLING_LABEL = re.compile(r"^(?:Rechnungsadresse|Rechnungsanschrift|Rechnungsempfänger)\b\s*:?\s*(.*)$", re.I)


def printed_buyer(pages, buyers):
    """Distinguish no billing label from ambiguous/conflicting printed evidence."""
    names = {}
    for page in pages:
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        for index, line in enumerate(lines):
            label = BILLING_LABEL.fullmatch(line)
            if not label:
                continue
            name = label[1]
            if not name:
                index += 1
                if index >= len(lines):
                    return True, None
                name = lines[index]
            if re.match(r"(?:Lieferadresse|Lieferanschrift|Versandadresse|Rechnungs\w+)\b", name, re.I):
                return True, None
            if index + 1 < len(lines) and re.match(r"(?:[&+]|\b(?:und|Co\.?|KG|KGaA|OHG)\b)", lines[index + 1], re.I):
                return True, None
            names[norm(name)] = name
    if not names:
        return False, None
    if len(names) != 1:
        return True, None
    key, name = next(iter(names.items()))
    return True, next((buyer for buyer in buyers if norm(buyer) == key), name)


def visible_header(page_text, buyer):
    inv_no = capture(r"Rechnungsnummer\s*:?\s*([A-Z0-9][A-Z0-9./-]{3,})", page_text)
    inv_day = capture(r"(?:Rechnungsdatum|Datum)\s*:?\s*(\d{2}\.\d{2}\.\d{4}|\d{1,2}\. [A-Za-zä]+ \d{4})", page_text)
    header = {
        "buyer": buyer,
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
            (r"edv service", "Dienstleistung", "Telekom", row.get("recurrence")),
            (r"administrations.service|managed workplace", "Dienstleistung", "Telekom", "Monatlich"),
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


def visible_signature(invoice):
    """Include the buyer, material, order, quantity, dates and amounts, independent of PDF packaging."""
    return fingerprint({k: v for k, v in invoice.items() if k != "source_pages"})


def compare_telekom(pages, invoice, rows):
    """Compare the actual visible invoice with its CII before trusting either service period."""
    try:
        printed = telekom(pages)
    except (ReviewRequired, ValueError, IndexError):
        return None, [issue("invoice", "SOURCE_CONFLICT",
                            "Die sichtbaren Telekom-Positionen lassen sich nicht vollständig mit dem XML abgleichen.")], {}
    if (normalize_number(printed["number"]) != normalize_number(invoice.get("number"))
            or any(norm(printed[k]) != norm(invoice.get(k) or "") for k in ("vendor", "buyer"))
            or any(printed[k] != invoice.get(k) for k in ("date", "currency", "net_cents", "tax_cents", "gross_cents"))
            or len(printed["lines"]) != len(rows)):
        return None, [issue("invoice", "SOURCE_CONFLICT",
                            "Rechnungskopf, Summen oder Anzahl der Positionen weichen zwischen PDF und XML ab.")], {}
    problems, evidence = [], {}
    for index, (shown, row) in enumerate(zip(printed["lines"], rows)):
        path = f"lines.{index}"
        if (norm(shown["label"]) != norm(row.get("label") or "")
                or any(shown[k] != row.get(k) for k in ("unit_cents", "net_cents"))
                or any(not number(row.get(k)) or Decimal(str(shown[k])) != Decimal(str(row[k]))
                       for k in ("quantity", "tax_percent"))):
            problems.append(issue(path + ".label", "SOURCE_CONFLICT",
                                  f"Position {index + 1} weicht bei Leistung, Menge, Preis oder Steuer vom XML ab."))
            continue
        if (shown["start"], shown["end"]) == (row["start"], row["end"]):
            continue
        start, end = row["start"] or "offen", row["end"] or "offen"
        point = shown["start"] == shown["end"] and row.get("recurrence") == "Einmalig"
        period = shown["start"] if point else f"{shown['start']} bis {shown['end']}"
        problems.append(issue(path + ".start", "PERIOD_CONFLICT",
                              f"Position {index + 1} im PDF gilt für {period}. Im XML steht {start} bis {end}. "
                              "Bitte den Leistungszeitraum am Original vergleichen."))
        if point:
            for key in ("start", "end"):
                row[key] = shown[key]
                evidence[path + "." + key] = "Bereitstellung im PDF, im XML als einmalig bezeichnet"
    reliable = all(problem["code"] == "PERIOD_CONFLICT" for problem in problems)
    return visible_signature(printed) if reliable else None, problems, evidence


def read_original(payload, source, allowed_buyers):
    if len(payload) > CONTRACT["limits"]["pdfBytes"]:
        raise ValueError("Source size limit exceeded")
    found, rows, source_issues, rules = {}, [], [], set()
    printed_key, period_evidence = None, {}
    classify = classification
    method, document, original_hash, reference = "partial", "unknown", source["sha256"], "PDF"
    try:
        if payload.startswith(b"%PDF-"):
            documents, pdfs, contents = pdf_evidence(payload)
            visible = "\n".join(pdfs[source["sha256"]])
            # An XML invoice may be attached to a PDF inside the uploaded cover document.
            pages = chain.from_iterable(pdfs.values()) if documents else pdfs[source["sha256"]]
            labelled, recipient = printed_buyer(pages, allowed_buyers)
            found = visible_header(visible, recipient)
            if re.search(r"Zahlungsaufforderung", visible, re.I) and re.search(r"keine Rechnung", visible, re.I) and not documents:
                document = "payment_request"
            elif len(documents) == 1:
                original_hash, (found, rows, document) = next(iter(documents.items()))
                method, reference = "structured", "Eingebettetes Rechnungs-XML"
                if labelled and (not recipient or norm(recipient) != norm(found.get("buyer") or "")):
                    source_issues.append(issue("invoice.buyer", "SOURCE_CONFLICT",
                        "Rechnungsempfänger in PDF und XML nicht eindeutig übereinstimmend. Bitte am Original prüfen."))
                observed_period = date_range(visible)
                if "telekom deutschland gmbh" in norm(visible) or norm(found.get("vendor") or "") == "telekom deutschland gmbh":
                    printed_key, conflicts, period_evidence = compare_telekom(pdfs[source["sha256"]], found, rows)
                    source_issues.extend(conflicts)
                elif observed_period and len(rows) == 1 and (rows[0].get("start"), rows[0].get("end")) != observed_period:
                    source_issues.append(issue("lines.0.start", "PERIOD_CONFLICT",
                        f"Sichtbeleg {observed_period[0]} bis {observed_period[1]}, XML {rows[0].get('start')} bis {rows[0].get('end')}. Zeitraum am Original klären."))
            elif len(documents) <= 1 and len(pdfs) <= 2:
                original_hash = next((h for h in pdfs if h != source["sha256"]), source["sha256"])
                original_text = "\n".join(pdfs[original_hash])
                if original_hash != source["sha256"]:
                    labelled, recipient = printed_buyer(pdfs[original_hash], allowed_buyers)
                reference = "Eingebettetes Original-PDF" if original_hash != source["sha256"] else "PDF"
                found, rows, method = visible_vendor_pdf(contents[original_hash], original_text,
                                                          visible_header(original_text, recipient))
                try:
                    parsed = amazon_layout.parse(pdfs[original_hash], day)
                    if parsed:
                        header, rows = parsed
                        if labelled and (not recipient or norm(recipient) != norm(header["buyer"])):
                            source_issues.append(issue("invoice.buyer", "SOURCE_CONFLICT",
                                "Geschäftsadresse und weitere Rechnungsanschrift unterscheiden sich."))
                        found.update(header)
                        method, classify = "vendor-layout", amazon_layout.classify
                except amazon_layout.LayoutError as error:
                    source_issues.append(issue("invoice", "SOURCE_CONFLICT", str(error)))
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
        category, component, repeat, key = classify(found.get("vendor"), row)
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
    evidence.update(period_evidence)
    return bind({
        **({"printedKey": printed_key} if printed_key else {}),
        "source": source, "originalHash": original_hash, "document": document, "method": method,
        "invoice": {key: value for key, value in found.items() if key in INVOICE_FIELDS},
        "lines": rows, "evidence": evidence, "sourceIssues": source_issues, "issues": [],
        "rules": sorted(rules), "allLinesMapped": all_rows, "manual": False,
    })
