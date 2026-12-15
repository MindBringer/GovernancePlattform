"""Validate the one-click invoice contract independently of the SharePoint form."""

from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, DecimalException, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from invoice import ReviewRequired, allocation, norm
from proposal_packet import seal_packet

ROOT = Path(__file__).resolve().parents[3]
CONTRACT = json.loads((ROOT / "architecture/it-cost-review.yaml").read_text(encoding="utf-8"))
C2 = json.loads((ROOT / "architecture/it-cost-c2.yaml").read_text(encoding="utf-8"))
INVOICE_FIELDS = frozenset(("vendor", "buyer", "number", "date", "due", "currency",
                            "net_cents", "tax_cents", "gross_cents"))
LINE_FIELDS = frozenset(("number", "label", "quantity", "unit_cents", "net_cents", "tax_percent",
                         "start", "end", "category", "component", "recurrence"))
COMPONENTS = frozenset(CONTRACT["components"])
CATEGORIES = frozenset(C2["manualAssignment"]["categories"])
RECURRENCES = frozenset((*C2["manualAssignment"]["repeat"], "Variabel", "Wiederkehrend"))
RESOLVABLE = frozenset(("PERIOD_CONFLICT", "POSSIBLE_OVERLAP", "DOCUMENT_TYPE", "LOW_CONFIDENCE",
                        "SOURCE_CONFLICT", "INVENTORY"))
HEX = re.compile(r"[0-9a-f]{64}")


class InvalidDecision(ValueError):
    """The request could not advance the case."""


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def fingerprint(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def issue(path, code, message):
    return {"field": path, "code": code, "message": message}


def normalize_number(value):
    text = norm(str(value) if value is not None else "")
    return text.lstrip("0") or "0" if text.isdecimal() else text


def invoice_key(invoice, document="invoice"):
    fields = [norm(invoice.get(name) or "") for name in ("vendor", "buyer", "currency")]
    number = normalize_number(invoice.get("number"))
    return fingerprint([*fields, number, document]) if all(fields) and number else None


def source_identity(source, site, library_path):
    if not isinstance(source, dict):
        raise InvalidDecision("Das Original fehlt.")
    if type(source.get("item")) is not int or source["item"] < 1:
        raise InvalidDecision("Der Beleg konnte keiner Datei zugeordnet werden.")
    href = urlsplit(source.get("url") or "")
    base = urlsplit(site)
    path = unquote(href.path)
    if (href.scheme != "https" or href.netloc != base.netloc or href.query or href.fragment
            or not path.startswith(library_path.rstrip("/") + "/")
            or any(part in (".", "..") for part in path.split("/"))
            or not HEX.fullmatch(str(source.get("sha256") or ""))
            or not isinstance(source.get("version"), str) or not source["version"]):
        raise InvalidDecision("Der Originalbeleg konnte nicht sicher gelesen werden.")
    return {name: source[name] for name in ("item", "url", "version", "sha256")}


def is_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def is_amount(value):
    return type(value) is int and abs(value) < 10**10


def is_text(value, limit):
    return (isinstance(value, str) and 0 < len(value.strip()) <= limit
            and not value.strip().startswith(("=", "+", "-", "@"))
            and not any(ord(ch) < 32 for ch in value))


def decimal_value(value, scale):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > 10**7 or number * 10**scale % 1:
            return None
        return number
    except (DecimalException, ValueError):
        return None


def validate(invoice, rows):
    """Return all actionable field issues and a publication-ready proposal."""
    issues = []
    for key, label, limit in (("vendor", "Lieferant", 160), ("buyer", "Rechnungsempfänger", 160), ("number", "Rechnungsnummer", 80)):
        if not is_text(invoice.get(key), limit):
            issues.append(issue("invoice." + key, "MISSING_FIELD", f"{label} aus dem Beleg eingeben."))
    for key, label in (("date", "Rechnungsdatum"), ("due", "Fälligkeit")):
        if (key == "date" or invoice.get(key)) and not is_day(invoice.get(key)):
            issues.append(issue("invoice." + key, "INVALID_DATE", f"Gültiges Datum für {label} eingeben."))
    if invoice.get("currency") != CONTRACT["currency"]:
        issues.append(issue("invoice.currency", "CURRENCY", "Die Kostenübersicht verarbeitet Belege in EUR."))
    net, tax, gross = (invoice.get(k) for k in ("net_cents", "tax_cents", "gross_cents"))
    for key, label in (("net_cents", "Netto"), ("tax_cents", "Umsatzsteuer"), ("gross_cents", "Brutto")):
        if not is_amount(invoice.get(key)):
            issues.append(issue("invoice." + key, "MISSING_AMOUNT", f"{label} in Euro eingeben."))
    if all(is_amount(v) for v in (net, tax, gross)) and net + tax != gross:
        issues.append(issue("invoice.gross_cents", "SUM_MISMATCH", "Netto und Umsatzsteuer ergeben zusammen einen anderen Bruttobetrag."))
    if not 1 <= len(rows) <= CONTRACT["limits"]["lines"]:
        issues.append(issue("lines", "LINE_COUNT", "Mindestens eine und höchstens 100 Positionen erfassen."))

    output, taxes = [], {}
    for index, row in enumerate(rows[:CONTRACT["limits"]["lines"]]):
        path = f"lines.{index}"
        previous = len(issues)
        if not is_text(row.get("label"), 200):
            issues.append(issue(path + ".label", "MISSING_FIELD", "Die berechnete Leistung eingeben."))
        for key, choices, message in (
            ("category", CATEGORIES, "Kostenkategorie auswählen."),
            ("recurrence", RECURRENCES, "Einmalig oder den belegten Wiederholungsrhythmus auswählen."),
        ):
            if not isinstance(row.get(key), str) or row.get(key) not in choices:
                issues.append(issue(path + "." + key, "UNMAPPED_LINE", message))
        if row.get("component") and (not isinstance(row["component"], str) or row["component"] not in COMPONENTS):
            issues.append(issue(path + ".component", "UNMAPPED_LINE", "Kostenbaustein aus der Liste auswählen."))
        start, end = row.get("start"), row.get("end")
        if not is_day(start):
            issues.append(issue(path + ".start", "PERIOD_MISSING", "Beginn der berechneten Leistung angeben."))
        if not is_day(end) or (is_day(start) and end < start):
            issues.append(issue(path + ".end", "PERIOD_MISSING", "Ende der Leistung angeben. Bei einer Punktleistung gilt derselbe Tag."))
        qty = decimal_value(row.get("quantity"), 3)
        if qty is None or qty <= 0:
            issues.append(issue(path + ".quantity", "MISSING_AMOUNT", "Eine positive Menge mit bis zu drei Nachkommastellen angeben."))
        amount = row.get("net_cents")
        unit = row.get("unit_cents")
        if unit is None and qty == 1:
            unit = amount
        if not is_amount(amount) or not is_amount(unit):
            issues.append(issue(path + ".net_cents", "MISSING_AMOUNT", "Einzelpreis und Netto der Position prüfen."))
        if qty is not None and is_amount(amount) and is_amount(unit):
            if (qty * unit).quantize(Decimal(1), rounding=ROUND_HALF_UP) != amount:
                issues.append(issue(path + ".unit_cents", "SUM_MISMATCH", "Menge × Einzelpreis ergibt einen anderen Nettobetrag."))
        rate = decimal_value(row.get("tax_percent"), 2)
        if rate is None or not 0 <= rate <= 100:
            issues.append(issue(path + ".tax_percent", "MISSING_TAX", "Umsatzsteuersatz aus der Position auswählen."))
        if len(issues) != previous:
            continue
        try:
            by_month = allocation(start, end, abs(amount))
        except ReviewRequired:
            issues.append(issue(path + ".end", "PERIOD_CONFLICT", "Der Leistungszeitraum kann nicht aufgeteilt werden."))
            continue
        if amount < 0:
            by_month = {month: -value for month, value in by_month.items()}
        output.append({
            "number": str(index + 1), "label": row["label"].strip(), "quantity": format(qty, "f"),
            "unit_cents": unit, "net_cents": amount, "tax_percent": float(rate), "start": start, "end": end,
            "category": row["category"], "component": row.get("component"), "recurrence": row["recurrence"],
            "months": by_month,
        })
        taxes[rate] = taxes.get(rate, 0) + amount
    if len(output) == len(rows) and rows:
        if net != sum(row["net_cents"] for row in output):
            issues.append(issue("invoice.net_cents", "SUM_MISMATCH", "Die Positionssumme entspricht nicht dem Rechnungsnetto."))
        total_tax = sum(int((Decimal(net_amount) * rate / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
                        for rate, net_amount in taxes.items())
        if is_amount(tax) and tax != total_tax:
            issues.append(issue("invoice.tax_cents", "SUM_MISMATCH", "Die Steuergruppen ergeben einen anderen Steuerbetrag."))
    if issues:
        return issues, None
    proposal = {key: invoice.get(key) for key in sorted(INVOICE_FIELDS)}
    return [], {**proposal, "type": "invoice", "lines": output}


@dataclass(frozen=True)
class Inventory:
    complete: bool
    exact_original: bool = False
    possible_existing: bool = False
    possible_overlap: bool = False
    booking: dict | None = None


def bind(draft):
    data = {key: value for key, value in draft.items() if key != "version"}
    if len(canonical(data)) > CONTRACT["limits"]["draftBytes"]:
        raise InvalidDecision("Der Vorschlag ist für eine einzelne Prüfung zu umfangreich.")
    return {**data, "version": fingerprint(data)}


def assess(draft, inventory, allowed_buyers):
    if draft.get("document") == "payment_request":
        return "Kein Rechnungsbeleg", [issue("", "PAYMENT_REQUEST", "Für die Kostenübersicht wird die Händlerrechnung benötigt.")], None
    if inventory.exact_original:
        return "Dublette", [issue("", "SAME_ORIGINAL", "Dieses Original ist bereits vorhanden.")], None

    if inventory.booking:
        message = (f"Rechnung {inventory.booking['number']} ist bereits erfasst. "
                   "Die sichtbaren Positionen stimmen mit dem früheren Beleg und den gebuchten Beträgen und "
                   "Leistungsdaten überein. Es werden keine weiteren Kosten übernommen.")
        reasons = [issue("", "BOOKED_COPY", message), *draft.get("sourceIssues", [])]
        if not inventory.complete:
            reasons.append(issue("", "INVENTORY", "Der übrige Bestand konnte nicht vollständig geprüft werden."))
        return "Dublette prüfen" if len(reasons) > 1 else "Dublette", reasons, None

    invoice = draft["invoice"]
    issues, proposal = validate(invoice, draft["lines"])
    if draft.get("document") != "invoice":
        issues.append(issue("invoice", "DOCUMENT_TYPE", "Bitte Belegart am Original bestätigen."))
    if not inventory.complete:
        issues.append(issue("", "INVENTORY", "Mindestens ein älteres Original ließ sich nicht vollständig prüfen. Bitte im Bestand abgleichen."))
    if inventory.possible_existing:
        issues.append(issue("invoice.number", "INVOICE_REVISION", "Eine Rechnung mit dieser Nummer ist bereits erfasst."))
    if inventory.possible_overlap:
        issues.append(issue("lines", "POSSIBLE_OVERLAP", "Leistungszeitraum gegen bereits erfasste Positionen prüfen."))
    issues.extend(draft.get("sourceIssues", []))
    keys = {(item["field"], item["code"]): item for item in issues}
    issues = list(keys.values())

    rules = set(draft.get("rules", []))
    correct_buyer = bool(norm(invoice.get("buyer") or "") in {norm(name) for name in allowed_buyers})
    automatic = (not issues and bool(rules) and rules <= set(CONTRACT["automatic"]["rules"]) and
                 draft.get("method") in CONTRACT["automatic"]["methods"] and bool(draft.get("allLinesMapped"))
                 and correct_buyer and not draft.get("manual"))
    if not correct_buyer:
        issues.append(issue("invoice.buyer", "ACCOUNT", "Dieser Rechnungsempfänger ist noch nicht für die automatische Übernahme hinterlegt."))
    return ("Freigabebereit" if not issues else "In Prüfung"), issues, proposal if automatic else None


def apply_decision(saved, request, *, actor_is_member, inventory, observed_source, allowed_buyers):
    """Use only the server-read actor, draft and original. Browser fields cannot grant authority."""
    if not actor_is_member:
        raise InvalidDecision("Die Freigabe erfordert die Mitgliedschaft in der IT-Gruppe.")
    if request.get("expectedVersion") != saved.get("version") or saved.get("version") != bind(saved)["version"]:
        raise InvalidDecision("Der Vorschlag wurde geändert. Bitte neu laden und erneut prüfen.")
    if observed_source != saved["source"]:
        raise InvalidDecision("Das Original hat sich geändert. Bitte den neuen Upload prüfen.")
    action = request.get("action")
    if action not in CONTRACT["decisions"]:
        raise InvalidDecision("Unbekannte Aktion.")
    if saved.get("document") == "payment_request" or inventory.exact_original:
        raise InvalidDecision("Dieser Beleg erzeugt keine neue Kostenposition.")
    changes = request.get("changes") or {}
    if not isinstance(changes, dict) or set(changes) - {"invoice", "lines", "addressed", "reason"}:
        raise InvalidDecision("Die Änderungsdaten sind ungültig.")
    reason = changes.get("reason", "")
    if reason and not is_text(reason, 500):
        raise InvalidDecision("Bitte einen kurzen Prüfhinweis eingeben.")
    if action == "retry":
        if changes:
            raise InvalidDecision("Bitte den Fall vor dem Wiederanlauf neu laden.")
        return "retry", saved, None
    if action == "reject":
        if not reason:
            raise InvalidDecision("Bitte die Ablehnung begründen.")
        return "rejected", saved, None
    if inventory.booking or saved.get("booking"):
        raise InvalidDecision("Die Rechnung ist bereits erfasst. Den vorhandenen Beleg prüfen und die Dublette ablehnen.")
    edited = deepcopy(saved)
    edited["manual"] = True
    header = changes.get("invoice", {})
    lines = changes.get("lines", edited["lines"])
    if not isinstance(header, dict) or set(header) - INVOICE_FIELDS or not isinstance(lines, list):
        raise InvalidDecision("Belegfelder oder Positionen sind ungültig.")
    if len(lines) > CONTRACT["limits"]["lines"] or any(
        not isinstance(line, dict) or set(line) - LINE_FIELDS for line in lines
    ):
        raise InvalidDecision("Die Positionsdaten sind ungültig.")
    edited["invoice"].update(header)
    edited["lines"] = lines
    issues, proposal = validate(edited["invoice"], lines)
    if inventory.possible_existing:
        issues.append(issue("invoice.number", "INVOICE_REVISION", "Rechnung ist vorhanden. Revision getrennt klären."))
    addressed = changes.get("addressed", [])
    if not isinstance(addressed, list) or not all(isinstance(value, str) for value in addressed):
        raise InvalidDecision("Die Bestätigungen sind ungültig.")
    acknowledged = set(addressed) if reason else set()
    original_issues = list(saved.get("sourceIssues", []))
    if not inventory.complete:
        original_issues.append(issue("", "INVENTORY", "Mindestens ein älteres Original ließ sich nicht vollständig prüfen. Bitte im Bestand abgleichen."))
    if inventory.possible_overlap:
        original_issues.append(issue("lines", "POSSIBLE_OVERLAP", "Überschneidung mit bereits erfasster Leistung prüfen."))
    if saved.get("document") != "invoice":
        original_issues.append(issue("invoice", "DOCUMENT_TYPE", "Bitte bestätigen, dass das Original eine Rechnung ist."))
    edited["sourceIssues"] = [row for row in original_issues
                              if row["code"] not in (acknowledged & RESOLVABLE)]
    if "DOCUMENT_TYPE" in acknowledged and saved.get("document") == "unknown":
        edited["document"] = "invoice"
    issues += edited["sourceIssues"]
    edited["issues"] = issues
    edited["reviewNote"] = reason
    updated = bind(edited)
    if action == "save" or issues:
        return "draft", updated, None
    return "approved", updated, publication_packet(updated, proposal)


def publication_packet(draft, proposal):
    packet = {"document": "invoice", "ruleVersion": CONTRACT["ruleVersion"],
              "source": {**draft["source"], "item": str(draft["source"]["item"])},
              "proposal": proposal}
    try:
        return seal_packet(packet)
    except ReviewRequired as error:
        raise InvalidDecision("Der Vorschlag muss in getrennten Prüffällen übernommen werden.") from error
