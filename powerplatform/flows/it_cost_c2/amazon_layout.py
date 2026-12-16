"""Parse the two-page German Amazon Business invoice, preserving the actual seller."""
from decimal import Decimal, ROUND_HALF_UP
import re
from unicodedata import normalize

from invoice import norm

ADDRESS = r"Geschäftsadresse\s{2,}Lieferadresse\s{2,}Verkauft von"
DATE = r"\d{1,2}\.? [A-Za-zäÄ]+ \d{4}"
MONEY = r"-?(?:\d{1,3}(?:\.\d{3}){1,3}|\d{1,12}),\d{2} *€"
RATE = r"\d{1,2}(?:[.,]\d{1,2})?"
PRODUCT = re.compile(rf"(.+?)\s{{2,}}(\d+)\s+({MONEY})\s+({RATE}) *%(?: *\(\d+\))?\s+({MONEY})")
CHARGE = re.compile(rf"(Versandkosten|Aktionsrabatt)\s+(?:({DATE})\s+)?({MONEY})\s+({MONEY})")
AMAZON = "Amazon Business EU S.à r.l., Niederlassung Deutschland"


class LayoutError(ValueError):
    """The visible table is incomplete or inconsistent."""


def require(condition, reason):
    if not condition:
        raise LayoutError(reason)


def one(pattern, text):
    hits = re.findall(pattern, text, re.M)
    require(len(hits) == 1, "Belegkopf oder Summenzeile fehlt oder ist mehrdeutig.")
    return hits[0]


def cents(value):
    return int(value.replace("€", "").strip().replace(".", "").replace(",", ""))


def tax(net, rate):
    return int((Decimal(net) * rate / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def billing_party(header, parse_date):
    lines = [line.strip() for line in header.splitlines() if line.strip()]
    indices = [i for i, line in enumerate(lines) if re.fullmatch(ADDRESS, line)]
    require(len(indices) == 1 and indices[0] + 2 < len(lines), "Geschäftsadresse am Original prüfen.")
    index = indices[0]
    cells = re.split(r" {2,}", lines[index + 1])
    require(len(cells) == 3, "Geschäftsadresse und Lieferadresse sind nicht eindeutig getrennt.")
    buyer, _, seller = cells
    # Compare the first addressee line to the left-hand business address, never the delivery column.
    names = [re.split(r" {2,}", line)[0] for line in lines[:index]
             if re.search(r" {2,}(?:Rechnungsdatum|Leistungszeitpunkt) +\d", line)]
    require(len(names) == 1 and norm(names[0]) == norm(buyer),
            "Adressat im Belegkopf und Geschäftsadresse stimmen nicht eindeutig überein.")
    require(not re.match(r"(?:[&+]|\b(?:und|Co|KG|KGaA|OHG)\b)", lines[index + 2], re.I),
            "Mehrzeiligen Firmennamen prüfen.")
    upper = "\n".join(lines[:index])
    top = one(r"^Verkauft von +(.+)$", upper)
    require(norm(top) == norm(seller), "Verkäufer in Kopf und Adresse stimmen nicht überein.")
    if re.fullmatch(r"Amazon Business EU S\.à\.? *r\.l\.?, Niederlassung", seller, re.I):
        require("Deutschland" in lines[:index] and lines[index + 2].endswith("  Deutschland"),
                "Niederlassung von Amazon am Beleg prüfen.")
        seller = AMAZON
    vat = one(r"^USt-IDNr\. +([A-Z]{2}\d{8,12})$", upper)
    require(re.search(rf"\b{vat}\s*$", "\n".join(lines[index+2:]), re.M), "USt-ID des Verkäufers prüfen.")
    date = parse_date(one(rf"\bRechnungsdatum +({DATE}) *$", upper))
    require(date, "Rechnungsdatum prüfen.")
    return buyer, seller, date, vat


def parse_table(text, parse_date, header_day, rate):
    table = one(r"^ *Rechnungsdetails *\n([\s\S]+?)^ *Zahlbetrag +", text)
    require(all(x in table for x in ("Beschreibung", "Menge", "Stückpreis", "USt.", "Zwischensumme")),
            "Spalten der Amazon-Positionen prüfen.")
    has_order = "Auftragsnummer" in table
    require(("Leistungszeitpunkt" in table.split("Menge", 1)[0]) == (header_day is None),
            "Spalte für den Leistungszeitpunkt prüfen.")
    rows = []
    pending = None
    asin = False
    for raw in table.splitlines():
        line = raw.strip()
        if not line:
            continue
        item = PRODUCT.fullmatch(line)
        extra = CHARGE.fullmatch(line)
        if item or extra:
            require(pending is None or asin, "Artikel ohne eindeutige ASIN prüfen.")
            pending, asin = None, False
            if item:
                prefix, quantity, unit, printed_rate, gross = item.groups()
                require("€" not in prefix, "Weitere Beträge vor der Artikelmenge prüfen.")
                parts = re.split(r" {2,}", prefix)
                if has_order:
                    require(len(parts) >= 2, "Artikel und Auftragsnummer sind nicht trennbar.")
                    parts.pop(0)
                date = parse_date(parts.pop()) if len(parts) == 2 else header_day
                require(len(parts) == 1 and len(quantity) <= 6 and int(quantity) > 0 and cents(unit) > 0,
                        "Artikel, Menge oder Einzelpreis prüfen.")
                label = parts[0]
                require(Decimal(printed_rate.replace(",", ".")) == rate, "Steuersatz je Artikel prüfen.")
            else:
                label, printed_date, unit, gross = extra.groups()
                date = parse_date(printed_date) if printed_date else header_day
                quantity = "1"
                require(cents(unit) <= 0 if label == "Aktionsrabatt" else cents(unit) >= 0,
                        "Vorzeichen von Versand oder Rabatt prüfen.")
            require(date and (not header_day or date == header_day), "Leistungszeitpunkt der Position prüfen.")
            net = int(quantity) * cents(unit)
            require(net + tax(net, rate) == cents(gross), "Bruttobetrag der Position prüfen.")
            row = dict(number=str(len(rows) + 1), label=label, start=date, end=date,
                       quantity=quantity, unit_cents=cents(unit), net_cents=net, tax_percent=format(rate, "f"))
            rows.append(row)
            if item:
                pending = row
        elif re.fullmatch(r"ASIN:?\s+[A-Z0-9]{10}(?:\s+Versand)?", line):
            require(pending is not None and not asin, "ASIN ist keinem eindeutigen Artikel zugeordnet.")
            asin = True
        elif "€" in line or re.search(r"\d+[.,]\d{2}\s*(?:USD|GBP|EUR)\b", line):
            raise LayoutError("Nicht zugeordneter Betrag in den Rechnungsdetails.")
        elif pending and not asin:
            suffix = re.split(r" {2,}", line)[0]
            if suffix not in ("Leistungszeitpunkt:", "Versand"):
                pending["label"] += " " + suffix
        elif rows and not re.fullmatch(r"(?:Versand|Leistungszeitpunkt:|Bestellnummer|Bestelldatum \d{2}\.\d{2}\.\d{4}|"
                                       r"\d{3}-\d{7}-\d{7})(?:\s+(?:Versand|Leistungszeitpunkt:))?", line):
            raise LayoutError("Weitere Textzeile der Position am Beleg prüfen.")
    require(rows and (pending is None or asin) and any(r["label"] not in ("Aktionsrabatt", "Versandkosten") for r in rows),
            "Keine vollständig erfassten Artikel gefunden.")
    return rows


def parse(pages, day):
    """Return None outside this layout. A recognized but unsafe layout must go to IT."""
    if not pages or not re.search(r"\bwww\.amazon\.de/contact-us\b", pages[0], re.I) or "Geschäftsadresse" not in pages[0]:
        return None
    require(len(pages) == 2 and pages[0].count("Geschäftsadresse") == 1, "Seitenzahl und Vollständigkeit des Amazon-Belegs prüfen.")
    first, second = [normalize("NFKC", page).replace("−", "-") for page in pages]
    for i, page in enumerate((first, second), 1):
        require(re.search(rf"^ *Seite {i} von 2 *$", page, re.M) and re.search(r"^ *Rechnung *$", page, re.M),
                "Seitennummer oder Belegart prüfen.")
    require(not re.search(r"\b(?:Gutschrift|Stornorechnung|Zahlungsaufforderung|Proforma|keine Rechnung)\b",
                          first + "\n" + second, re.I), "Belegart der Amazon-Rechnung prüfen.")
    number = one(r"\bRechnungsnummer +([A-Z]{2}[A-Z0-9]{7,20}) *$", first)
    require(one(r"\bRechnungsnummer +(\S+) *$", second) == number, "Rechnungsnummern beider Seiten vergleichen.")
    def parse_date(value):
        return day(re.sub(r"^(\d{1,2}) ", r"\1. ", value))

    buyer, seller, date, vat = billing_party(first, parse_date)
    require((seller != AMAZON or vat.startswith("DE")) and
            (norm(seller) != "getic sia" or vat.startswith("PL")) and number[:2] == vat[:2], "Verkäufer und Rechnungskreis prüfen.")
    gross = cents(one(rf"\bZahlbetrag +({MONEY}) *$", first))
    require(gross == cents(one(rf"^ *Zahlbetrag +({MONEY}) *$", second)), "Zahlbeträge der Seiten vergleichen.")
    net, taxes = (cents(x) for x in one(rf"^ *USt\. Gesamt +({MONEY}) +({MONEY}) *$", second))
    percent, subtotal, vat_amount = one(rf"^ *({RATE}) *% +({MONEY}) +({MONEY}) *$", second)
    rate = Decimal(percent.replace(",", "."))
    require((net, taxes) == (cents(subtotal), cents(vat_amount)) and net + taxes == gross and net > 0
            and tax(net, rate) == taxes, "Nettosumme, Steuergruppe und Zahlbetrag abgleichen.")
    if rate == 0:
        require("Innergemeinschaftliche Lieferung" in second and "Artikel 138" in second,
                "Hinweis zur steuerfreien Lieferung fehlt.")
    require(not re.search(r"\bLeistungszeitpunkt +\d", first) or
            re.search(rf"\bLeistungszeitpunkt +({DATE}) *$", first, re.M), "Leistungszeitpunkt prüfen.")
    times = re.findall(rf"\bLeistungszeitpunkt +({DATE}) *$", first, re.M)
    require(len(times) <= 1 and (not times or parse_date(times[0])), "Leistungszeitpunkt ist mehrdeutig.")
    rows = parse_table(second, parse_date, parse_date(times[0]) if times else None, rate)
    require(sum(line["net_cents"] for line in rows) == net, "Positionssumme mit Rechnungsnetto abgleichen.")
    return dict(number=number, buyer=buyer, vendor=seller, date=date, currency="EUR",
                net_cents=net, tax_cents=taxes, gross_cents=gross), rows

def classify(seller, row):
    """Only proven combinations of seller, tax regime and product may use the hardware rule."""
    rate = Decimal(row["tax_percent"])
    direct = seller == AMAZON and rate == 19
    marketplace = norm(seller) == "getic sia" and rate == 0
    description = norm(row["label"])
    if direct or marketplace:
        if description in ("versandkosten", "aktionsrabatt"):
            return "Verbrauch und Versand", "Amazon", "Einmalig", "AMAZON-HARDWARE"
        if re.search(r"\b(?:hülle|tasche|halterung|gehäuse|folie|adapter|kabel|lizenz|ersatzteil|versicherung)\b", description):
            return None, None, None, None
        if ((direct and re.search(r"\b(?:interne|externe) ssd\b|\bssd (?:sata|nvme|m\.2)\b", description))
                or (marketplace and re.fullmatch(r"ubiquiti uvc-g[3-9]-bullet(?:-[wb])?", description))):
            return "Hardware", "Amazon", "Einmalig", "AMAZON-HARDWARE"
    return None, None, None, None
