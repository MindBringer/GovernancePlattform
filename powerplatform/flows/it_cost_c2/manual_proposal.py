"""Validate a SharePoint manual approval and build the versioned Excel proposal."""

import re
from datetime import date
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP
from urllib.parse import urlsplit

from invoice import ReviewRequired, allocation
from proposal_packet import seal_packet


class ManualInputError(ValueError):
    """A correction that can be presented to the reviewer."""


def clean_text(value, label, limit=200):
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > limit or text[0] in "=+-@" or any(ord(c) < 32 for c in text):
        raise ManualInputError(f"{label} fehlt oder enthält ungültige Zeichen.")
    return text


def integer(value, label, maximum=10_000_000_000):
    number = str(value).partition(".")[0]
    if not re.fullmatch(r"[1-9][0-9]{0,10}(?:\.0+)?", str(value)) or int(number) > maximum:
        raise ManualInputError(f"{label} muss eine gültige ganze Zahl sein.")
    return int(number)


def decimal(value, label, scale=2):
    try:
        data = Decimal(str(value))
        if not data.is_finite() or abs(data) >= 100_000_000 or data * 10**scale % 1:
            raise InvalidOperation
    except (DecimalException, ValueError):
        raise ManualInputError(f"{label} ist leer oder hat ungültige Nachkommastellen.") from None
    return data


def amount(value, label):
    return int(decimal(value, label) * 100)


def day(value, label):
    try:
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ManualInputError(f"{label} muss ein gültiges Datum sein.") from None


def normalized_line(row, case_id, rules):
    ordinal = integer(row.get("number"), "Positionsnummer", rules["sharePointForm"]["maxPositions"])
    label = f"Position {ordinal}"
    if integer(row.get("caseId"), "Prüffall-ID der Position") != case_id:
        raise ManualInputError(f"{label} gehört zu einem anderen Prüffall.")
    description = clean_text(row.get("label"), f"{label} · Leistung")
    start = day(row.get("start"), f"{label} · Leistungsbeginn")
    end = day(row.get("end"), f"{label} · Leistungsende")
    if end < start:
        raise ManualInputError(f"{label} · Das Leistungsende liegt vor dem Beginn.")
    if row.get("category") not in rules["categories"] or row.get("recurrence") not in rules["repeat"]:
        raise ManualInputError(f"{label} · Bitte Kostenart und Wiederholung auswählen.")
    net = amount(row.get("net"), f"{label} · Netto")
    quantity = decimal(row.get("quantity", 1), f"{label} · Menge", 3)
    if quantity <= 0:
        raise ManualInputError(f"{label} · Die Menge muss größer als null sein.")
    unit = row.get("unitNet")
    unit_cents = net if unit is None and quantity == 1 else amount(unit, f"{label} · Einzelpreis netto")
    if (quantity * unit_cents).quantize(Decimal("1"), rounding=ROUND_HALF_UP) != net:
        raise ManualInputError(f"{label} · Menge mal Einzelpreis ergibt einen anderen Nettobetrag.")
    tax = decimal(row.get("tax"), f"{label} · Umsatzsteuersatz")
    if not 0 <= tax <= 100:
        raise ManualInputError(f"{label} · Der Umsatzsteuersatz liegt außerhalb von 0 bis 100 Prozent.")
    try:
        months = allocation(start, end, abs(net))
    except ReviewRequired:
        raise ManualInputError(f"{label} · Der Leistungszeitraum kann nicht aufgeteilt werden.") from None
    if net < 0:
        months = {month: -value for month, value in months.items()}
    return {
        "id": integer(row.get("id"), f"{label} · Auswahl"),
        "line": {
            "number": str(ordinal), "label": description, "start": start, "end": end,
            "quantity": str(quantity.normalize()), "unit_cents": unit_cents, "net_cents": net,
            "tax_percent": float(tax), "category": row["category"], "recurrence": row["recurrence"],
            "months": months,
        },
    }


def build_manual_packet(payload, contract, *, allowed_host=None):
    """Accept immutable position selections supplied by the authorized release flow."""
    header = payload.get("invoice")
    rows = payload.get("positions")
    source = payload.get("source")
    if not isinstance(header, dict) or not isinstance(rows, list) or not isinstance(source, dict):
        raise ManualInputError("Der Belegkopf, die Positionen oder der Originalbeleg fehlen.")
    case_id = integer(payload.get("caseId"), "Prüffall-ID")
    approval_id = integer(payload.get("approvalId"), "Freigabenummer")
    rules = contract["manualAssignment"]
    count = integer(header.get("count"), "Anzahl der Positionen", rules["sharePointForm"]["maxPositions"])
    if len(rows) != count or any(not isinstance(row, dict) for row in rows):
        raise ManualInputError("Die Zahl der ausgewählten Positionen stimmt nicht mit dem Beleg überein.")
    original_url = source.get("url") if isinstance(source.get("url"), str) else ""
    parts = urlsplit(original_url)
    if parts.scheme != "https" or not parts.hostname or parts.username or (allowed_host and parts.hostname != allowed_host) or not re.fullmatch(
        r"[0-9a-f]{64}", str(source.get("sha256") or "")
    ):
        raise ManualInputError("Der Originalbeleg konnte nicht eindeutig bestätigt werden.")
    original = {
        "item": str(integer(source.get("item"), "Originalbeleg-ID")),
        "version": clean_text(source.get("version"), "Originalbelegversion", 64),
        "url": original_url, "sha256": source["sha256"],
    }
    position_records = sorted((normalized_line(row, case_id, rules) for row in rows), key=lambda r: int(r["line"]["number"]))
    position_ids = [record["id"] for record in position_records]
    lines = [record["line"] for record in position_records]
    if len(set(position_ids)) != count or [int(line["number"]) for line in lines] != list(range(1, count + 1)):
        raise ManualInputError("Die ausgewählten Positionsnummern müssen lückenlos und jeweils einmal vorhanden sein.")
    net = amount(header.get("net"), "Rechnungsnetto")
    tax = amount(header.get("tax"), "Umsatzsteuerbetrag")
    gross = amount(header.get("gross"), "Rechnungsbrutto")
    if net != sum(line["net_cents"] for line in lines):
        raise ManualInputError("Die Nettosumme der gewählten Positionen stimmt nicht mit dem Rechnungsnetto überein.")
    if net + tax != gross:
        raise ManualInputError("Rechnungsnetto plus Umsatzsteuer ergibt einen anderen Bruttobetrag.")
    invoice_date = day(header.get("date"), "Rechnungsdatum")
    due = day(header["due"], "Fälligkeitsdatum") if header.get("due") else None
    packet = {
        "document": "invoice",
        "ruleVersion": contract["ruleVersion"],
        "source": original,
        "manualApproval": {"caseId": case_id, "approvalId": approval_id, "positionIds": position_ids},
        "proposal": {
            "number": clean_text(header.get("number"), "Rechnungsnummer", 80),
            "vendor": clean_text(header.get("vendor"), "Lieferant", 160),
            "currency": "EUR", "type": "invoice", "date": invoice_date, "due": due,
            "net_cents": net, "tax_cents": tax, "gross_cents": gross, "lines": lines,
        },
    }
    try:
        return seal_packet(packet)
    except ReviewRequired:
        raise ManualInputError("Die gewählten Positionen überschreiten die Größe eines Veröffentlichungsvorschlags.") from None
