"""Synthetic two-page samples. Never include a tenant document in the test fixtures."""
from hashlib import sha256
import unittest
from unittest.mock import patch

from portal_extract import read_original
from portal_review import Inventory, assess


BUYER = "Testbetrieb GmbH"
DIRECT = """Rechnung
Verkauft von Amazon Business EU S.à.r.l, Niederlassung
Deutschland
USt-IDNr. DE123456789
TESTBETRIEB GMBH    Rechnungsdatum   5. März 2026
Rechnungsnummer  DE1111AAAA00
Zahlbetrag   23,80 €
www.amazon.de/contact-us
Geschäftsadresse   Lieferadresse  Verkauft von
Testbetrieb GmbH  Außenlager GmbH  Amazon Business EU S.à.r.l, Niederlassung
Testweg 1  Lager 1   Deutschland
USt-IDNr.  DE123456789
Seite 1 von 2"""
DETAILS = """Rechnung
Rechnungsnummer  DE1111AAAA00
  Rechnungsdetails
Auftragsnummer    Beschreibung    Leistungszeitpunkt   Menge    Stückpreis    USt. %  Zwischensumme
Bestellung   Beispiel interne SSD SATA   27. Februar 2026  2   10,00 €  19.0 %   23,80 €
III 2 TB   Leistungszeitpunkt:
ASIN B000000001   Versand
Bestellnummer
000-0000000-0000000
Bestelldatum 24.02.2026
Versandkosten   27. Februar 2026   2,00 €  2,38 €
Leistungszeitpunkt:
Versand
Aktionsrabatt   27. Februar 2026  -2,00 €  -2,38 €
Bestellnummer   Leistungszeitpunkt:
000-0000000-0000000    Versand
Bestelldatum 24.02.2026
Zahlbetrag    23,80 €
19.0 %   20,00 €   3,80 €
USt. Gesamt   20,00 €   3,80 €
Seite 2 von 2"""
MARKET = """Rechnung
Verkauft von GETIC SIA
USt-IDNr. PL1234567890
Rechnungsdatum   5 März 2026
TESTBETRIEB GMBH    Leistungszeitpunkt   28 Februar 2026
Rechnungsnummer   PL1234567ABCD
Zahlbetrag   100,00 €
www.amazon.de/contact-us
Geschäftsadresse   Lieferadresse   Verkauft von
Testbetrieb GmbH    Außenlager GmbH   GETIC SIA
Testweg 1    Lager 1   Straße 3
USt-IDNr.  PL1234567890
Seite 1 von 2"""
MARKET_DETAILS = """Rechnung
Rechnungsnummer   PL1234567ABCD
Rechnungsdetails
Beschreibung  Menge  Stückpreis(ohne USt.)  USt. %  Zwischensumme(inkl. USt.)
Ubiquiti UVC-G5-BULLET    1  100,00 €    0% (1)   100,00 €
ASIN: B000000002
Versandkosten   1,00 €  1,00 €
Aktionsrabatt   -1,00 €  -1,00 €
Zahlbetrag    100,00 €
0%   100,00 €   0,00 €
USt. Gesamt    100,00 €   0,00 €
(1) Innergemeinschaftliche Lieferung Artikel 138
Seite 2 von 2"""


def read(*pages):
    payload = b"%PDF-test"
    digest = sha256(payload).hexdigest()
    with patch("portal_extract.pdf_evidence", return_value=({}, {digest: pages}, {digest: payload})), \
            patch("portal_extract.extract", side_effect=ValueError):
        return read_original(payload, {"sha256": digest}, [BUYER])


class AmazonTest(unittest.TestCase):
    def test_orders_use_service_day_and_preserve_signed_charges(self):
        draft = read(DIRECT, DETAILS)
        state, issues, packet = assess(draft, Inventory(True), [BUYER])
        self.assertEqual((state, issues), ("Freigabebereit", []))
        self.assertEqual(packet["date"], "2026-03-05")
        self.assertEqual(packet["buyer"], BUYER)
        self.assertEqual(packet["lines"][0]["label"], "Beispiel interne SSD SATA III 2 TB")
        self.assertEqual(packet["lines"][0]["quantity"], "2")
        self.assertEqual([x["months"] for x in packet["lines"]], [{"2026-02": n} for n in (2000, 200, -200)])
        self.assertEqual([x["category"] for x in packet["lines"]], ["Hardware"] + ["Verbrauch und Versand"] * 2)

    def test_marketplace_uses_actual_seller_zero_rate_and_header_date(self):
        draft = read(MARKET, MARKET_DETAILS)
        state, issues, packet = assess(draft, Inventory(True), [BUYER])
        self.assertEqual((state, issues), ("Freigabebereit", []))
        self.assertEqual(packet["vendor"], "GETIC SIA")
        self.assertEqual(packet["tax_cents"], 0)
        self.assertTrue(all(row["start"] == row["end"] == "2026-02-28" for row in packet["lines"]))
        self.assertEqual([row["net_cents"] for row in packet["lines"]], [10000, 100, -100])

    def test_incomplete_or_contradictory_evidence_is_never_released(self):
        for first, last in (
            (DIRECT.replace("TESTBETRIEB", "ANDERE"), DETAILS),
            (DIRECT + "\nRechnungsempfänger: Andere GmbH", DETAILS),
            (DIRECT.replace("23,80", "23,81"), DETAILS),
            (DIRECT, DETAILS.replace("DE1111", "DE2222")),
            (DIRECT, DETAILS.replace("ASIN B000000001", "")),
            (DIRECT, DETAILS.replace("2,38 €", "2,39 €")),
            (DIRECT, DETAILS.replace("-2,00", "-3,00")),
            (DIRECT, DETAILS.replace("Zahlbetrag", "Handling 5,00 €\nZahlbetrag")),
            (DIRECT, DETAILS.replace("27. Februar 2026", "")),
            (DIRECT, DETAILS.replace("19.0 %", "7.0 %", 1)),
            (DIRECT, DETAILS.replace("III 2 TB", "Gehäuse")),
            (DIRECT, DETAILS.replace("Seite 2", "Seite 3")),
            (MARKET.replace("PL", "DE"), MARKET_DETAILS.replace("PL", "DE")),
            (MARKET.replace("GETIC SIA", "Anderer Händler"), MARKET_DETAILS),
            (MARKET.replace("GETIC SIA", "Anderer Händler", 1), MARKET_DETAILS),
            (MARKET, MARKET_DETAILS.replace("Ubiquiti UVC-G5-BULLET", "Sonstiger Artikel")),
            (MARKET, MARKET_DETAILS.replace("Artikel 138", "")),
            (MARKET, MARKET_DETAILS.replace("100,00 €   0,00 €", "101,00 €   0,00 €")),
            (MARKET, MARKET_DETAILS + "\nGutschrift"),
        ):
            with self.subTest(first=first, last=last):
                state, issues, packet = assess(read(first, last), Inventory(True), [BUYER])
                self.assertEqual(state, "In Prüfung")
                self.assertTrue(issues)
                self.assertIsNone(packet)

    def test_no_bypass_for_missing_site_configuration_or_previous_invoice(self):
        draft = read(DIRECT, DETAILS)
        for inventory, buyers, code in (
            (Inventory(True), ["Außenlager GmbH"], "ACCOUNT"),
            (Inventory(False), [BUYER], "INVENTORY"),
            (Inventory(True, exact_original=True), [BUYER], "SAME_ORIGINAL"),
            (Inventory(True, possible_existing=True), [BUYER], "INVOICE_REVISION"),
        ):
            state, issues, packet = assess(draft, inventory, buyers)
            self.assertIsNone(packet)
            self.assertIn(code, {i["code"] for i in issues})

    def test_unrelated_business_address_is_not_enough(self):
        draft = read(DIRECT.replace("www.amazon.de/contact-us", "example.invalid"), DETAILS)
        self.assertIsNone(draft["invoice"]["buyer"])
        self.assertFalse(draft["lines"])
