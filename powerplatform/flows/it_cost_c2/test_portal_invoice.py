"""Exercise the invoice rules and the native workflow boundary with synthetic sources."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import re
import tempfile
import unittest
from zipfile import ZipFile

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from build_portal_flows import Bindings, build_portal_flows, connector
from graph_read import ReadDenied, ReadFailed
from package_portal_service import package
from portal_extract import read_original
from portal_function import decision_result, intake_result, recover_intake, response, verify_publication
from portal_inventory import Scope, collect
from portal_review import Inventory, InvalidDecision, apply_decision, assess, bind, normalize_number, publication_packet

SITE = "https://example.sharepoint.com/sites/Acceptance"
BUYERS = ("Beispiel GmbH",)
CII = b"""<?xml version="1.0"?>
<r:CrossIndustryInvoice xmlns:r="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100">
<ExchangedDocument><ID>INV-104</ID><TypeCode>380</TypeCode><IssueDateTime><DateTimeString>20261207</DateTimeString></IssueDateTime></ExchangedDocument>
<SupplyChainTradeTransaction>
 <IncludedSupplyChainTradeLineItem>
  <SpecifiedTradeProduct><Name>Funk-Internetzugang November</Name></SpecifiedTradeProduct>
  <SpecifiedLineTradeAgreement><NetPriceProductTradePrice><ChargeAmount>100.00</ChargeAmount><BasisQuantity>1.000</BasisQuantity></NetPriceProductTradePrice></SpecifiedLineTradeAgreement>
  <SpecifiedLineTradeDelivery><BilledQuantity>1</BilledQuantity></SpecifiedLineTradeDelivery>
  <SpecifiedLineTradeSettlement><BillingSpecifiedPeriod><StartDateTime><DateTimeString>20261101</DateTimeString></StartDateTime><EndDateTime><DateTimeString>20261130</DateTimeString></EndDateTime></BillingSpecifiedPeriod>
   <ApplicableTradeTax><RateApplicablePercent>19</RateApplicablePercent></ApplicableTradeTax>
   <SpecifiedTradeSettlementLineMonetarySummation><LineTotalAmount>100.00</LineTotalAmount></SpecifiedTradeSettlementLineMonetarySummation>
  </SpecifiedLineTradeSettlement>
 </IncludedSupplyChainTradeLineItem>
 <ApplicableHeaderTradeAgreement><SellerTradeParty><Name>WendMAX</Name></SellerTradeParty><BuyerTradeParty><Name>Beispiel GmbH</Name></BuyerTradeParty></ApplicableHeaderTradeAgreement>
 <ApplicableHeaderTradeSettlement><InvoiceCurrencyCode>EUR</InvoiceCurrencyCode>
  <SpecifiedTradeSettlementHeaderMonetarySummation><TaxBasisTotalAmount>100.00</TaxBasisTotalAmount><TaxTotalAmount>19.00</TaxTotalAmount><GrandTotalAmount>119.00</GrandTotalAmount></SpecifiedTradeSettlementHeaderMonetarySummation>
 </ApplicableHeaderTradeSettlement>
</SupplyChainTradeTransaction></r:CrossIndustryInvoice>"""


def source(payload, name="invoice.pdf"):
    return {"item": 17, "version": "1.0", "sha256": sha256(payload).hexdigest(),
            "url": SITE + "/Invoices/" + name}


def pdf_with_text(value, attachments=()):
    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):DictionaryObject({NameObject("/F1"):font})})
    contents = DecodedStreamObject()
    parts = ["BT /F1 11 Tf 45 745 Td"]
    for row in value.split("\n"):
        escaped = row.replace("(", r"\(").replace(")", r"\)")
        parts.extend((f"({escaped}) Tj", "0 -15 Td"))
    parts.append("ET")
    contents.set_data("\n".join(parts).encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(contents)
    for name,payload in attachments:
        writer.add_attachment(name,payload)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def approved_example():
    content = pdf_with_text("Rechnung", (("original.xml", CII),("copy.xml", CII)))
    draft = read_original(content, source(content), BUYERS)
    status, messages, proposal = assess(draft, Inventory(True), BUYERS)
    return bind({**draft,"issues":messages}), status, proposal


class PortalReviewTest(unittest.TestCase):
    def test_only_the_billing_field_can_authorize_an_unstructured_pdf(self):
        for address, expected in (
            ("Rechnungsadresse: Beispiel GmbH", True),
            ("Rechnungsempfänger\nBEISPIEL   GmbH\nLieferadresse: Andere GmbH", True),
            ("Rechnungsanschrift: Beispiel GmbH\nRechnungsadresse: Beispiel GmbH", True),
            ("Rechnungsadresse: Andere GmbH\nLieferadresse: Beispiel GmbH", False),
            ("Rechnungsadresse: Beispiel GmbH & Co. KG", False),
            ("Rechnungsadresse: Beispiel GmbH\n& Co. KG", False),
            ("Lieferadresse: Beispiel GmbH", False),
            ("Beispiel GmbH", False),
            ("Rechnungsadresse: Beispiel GmbH\nRechnungsempfänger: Andere GmbH", False),
            ("Rechnungsadresse:\nLieferadresse: Beispiel GmbH", False),
        ):
            with self.subTest(address=address):
                payload = pdf_with_text(
                    "wendmax.de\nRechnung\n" + address + "\nRechnungsnummer 260010\nDatum 01.12.2026\n"
                    "Dezember 2026\nFunk-Internetzugang 19 %\nNettobetrag 100,00 EUR\n"
                    "Mehrwertsteuer 19,00 EUR\nGesamtpreis 119,00 EUR"
                )
                draft = read_original(payload, source(payload), BUYERS)
                status, messages, proposal = assess(draft, Inventory(True), BUYERS)
                self.assertEqual(len(draft["lines"]), 1)
                self.assertEqual(status, "Freigabebereit" if expected else "In Prüfung")
                self.assertEqual(proposal is not None, expected)
                if expected:
                    self.assertEqual(draft["invoice"]["buyer"], BUYERS[0])
                else:
                    self.assertIn("ACCOUNT", {problem["code"] for problem in messages})

    def test_embedded_xml_cannot_overrule_a_conflicting_printed_recipient(self):
        for printed, expected in (
            ("Lieferadresse: Andere GmbH", True),
            ("Rechnungsadresse: Beispiel GmbH", True),
            ("Rechnungsadresse: Andere GmbH", False),
            ("Rechnungsadresse: Beispiel GmbH\nRechnungsempfänger: Andere GmbH", False),
        ):
            with self.subTest(printed=printed):
                payload = pdf_with_text("Rechnung\n" + printed, (("invoice.xml", CII),))
                draft = read_original(payload, source(payload), BUYERS)
                status, messages, proposal = assess(draft, Inventory(True), BUYERS)
                self.assertEqual(status, "Freigabebereit" if expected else "In Prüfung")
                self.assertEqual(proposal is not None, expected)
                if not expected:
                    self.assertIn(("invoice.buyer", "SOURCE_CONFLICT"),
                                  {(problem["field"], problem["code"]) for problem in messages})

    def test_conflicting_xml_buyers_require_it_review_and_keep_the_lines(self):
        for extra in (b"<Name>Andere GmbH</Name>",
                      b"</BuyerTradeParty><BuyerTradeParty><Name>Andere GmbH</Name>"):
            with self.subTest(extra=extra):
                data = CII.replace(b"</BuyerTradeParty>", extra + b"</BuyerTradeParty>")
                draft = read_original(data, source(data, "invoice.xml"), BUYERS)
                status, messages, proposal = assess(draft, Inventory(True), BUYERS)
                self.assertEqual(status, "In Prüfung")
                self.assertIsNone(proposal)
                self.assertEqual(len(draft["lines"]), 1)
                self.assertIsNone(draft["invoice"]["buyer"])
                self.assertIn("ACCOUNT", {problem["code"] for problem in messages})

    def test_ubl_uses_one_legal_recipient_even_when_a_trade_name_exists(self):
        party = ("<AccountingCustomerParty><Party><PartyName><Name>Handelsname</Name></PartyName>"
                 "<PartyLegalEntity><RegistrationName>Beispiel GmbH</RegistrationName></PartyLegalEntity>"
                 "</Party></AccountingCustomerParty>")
        for parties, expected in ((party, BUYERS[0]), (party + party.replace("Beispiel", "Andere"), None)):
            with self.subTest(parties=parties):
                data = ('<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">'
                        + parties + '</Invoice>').encode()
                draft = read_original(data, source(data, "invoice.xml"), BUYERS)
                self.assertEqual(draft["invoice"]["buyer"], expected)

    def test_nested_pdf_billing_conflict_is_checked_against_the_xml(self):
        for name, automatic in ((BUYERS[0], True), ("Andere GmbH", False)):
            with self.subTest(name=name):
                inner = pdf_with_text("Rechnungsadresse: " + name, (("invoice.xml", CII),))
                wrapper = pdf_with_text("Anhang", (("original.pdf", inner),))
                draft = read_original(wrapper, source(wrapper), BUYERS)
                status, messages, proposal = assess(draft, Inventory(True), BUYERS)
                self.assertEqual(proposal is not None, automatic)
                if not automatic:
                    self.assertEqual(status, "In Prüfung")
                    self.assertIn("SOURCE_CONFLICT", {problem["code"] for problem in messages})

    def test_embedded_original_once_and_cent_exact_automatic_release(self):
        draft, status, proposal = approved_example()
        self.assertEqual(status,"Freigabebereit")
        self.assertEqual(draft["originalHash"],sha256(CII).hexdigest())
        self.assertEqual(len(proposal["lines"]),1)
        self.assertEqual(proposal["lines"][0]["months"],{"2026-11":10000})
        self.assertEqual(proposal["lines"][0]["component"],"WendMAX")
        self.assertEqual(publication_packet(draft,proposal)["proposal"]["gross_cents"],11900)

    def test_linked_old_case_is_loaded_as_a_draft_from_the_protected_original(self):
        registered = source(CII, "bill.xml")
        draft, _, _ = approved_example()
        with patch("portal_function.collect",return_value=SimpleNamespace(
            source=registered,draft=draft,match=lambda _:Inventory(True))) as collect_call:
            graph = SimpleNamespace(library_id=lambda *_:"drive", drive_files=lambda _:({
                "file":{"file":{},"webUrl":registered["url"],"sharepointIds":{"listItemId":"17"}},
            },"cursor"))
            scope = SimpleNamespace(site_url=SITE,site_id="site",invoices_id="invoices",buyers=BUYERS)
            result = recover_intake({"sourceUrl":registered["url"] + "?web=1"},graph,scope)
            self.assertTrue(result["draft"]["manual"])
            self.assertIsNone(result["packet"])
            collect_call.assert_called_once_with(graph,scope,17)
            with self.assertRaises(InvalidDecision):
                recover_intake({"sourceUrl":"https://other.invalid/bill.xml"},graph,scope)

    def test_optional_connector_objects_are_omitted_until_available(self):
        result = response({"status":"In Prüfung","draft":{"version":"sample"},"packet":None})
        self.assertEqual(json.loads(result.get_body()),{"status":"In Prüfung","draft":{"version":"sample"}})

    def test_partial_archive_goes_to_it_and_exact_duplicate_is_still_classified(self):
        draft, _, _ = approved_example()
        state, issues, automatic = assess(draft,Inventory(False),BUYERS)
        self.assertEqual(state,"In Prüfung")
        self.assertIsNone(automatic)
        self.assertEqual([row["code"] for row in issues],["INVENTORY"])
        self.assertEqual(assess(draft,Inventory(False,exact_original=True),BUYERS)[0],"Dublette")
        result = apply_decision(draft,{"action":"approve","expectedVersion":draft["version"],
                                      "changes":{"addressed":["INVENTORY"],"reason":"Belegnummer im Bestand abgeglichen."}},
                                actor_is_member=True,inventory=Inventory(False),observed_source=draft["source"],
                                allowed_buyers=BUYERS)
        self.assertEqual(result[0],"approved")

    def test_source_disagreement_prefills_and_requires_explained_it_decision(self):
        payload = pdf_with_text("Rechnung\nAbrechnungszeitraum 01.08.2026 bis 31.08.2026",(("invoice.xml",CII),))
        draft = read_original(payload,source(payload),BUYERS)
        state, issues, automatic = assess(draft, Inventory(True), BUYERS)
        self.assertEqual(state,"In Prüfung")
        self.assertIsNone(automatic)
        self.assertEqual([x["code"] for x in issues],["PERIOD_CONFLICT"])
        self.assertEqual(draft["invoice"]["net_cents"],10000)
        self.assertEqual(draft["lines"][0]["start"],"2026-11-01")
        draft = bind({**draft, "issues":issues})
        changes = {"lines":[{**draft["lines"][0],"start":"2026-08-01","end":"2026-08-31"}],
                   "addressed":["PERIOD_CONFLICT"],"reason":"Der eindeutig ausgewiesene Leistungsmonat wurde geprüft."}
        request = {"action":"approve","expectedVersion":draft["version"],"changes":changes}
        outcome, edited, packet = apply_decision(draft,request,actor_is_member=True,inventory=Inventory(True),
                                                observed_source=source(payload),allowed_buyers=BUYERS)
        self.assertEqual(outcome,"approved")
        self.assertNotEqual(draft["version"],edited["version"])
        self.assertEqual(packet["proposal"]["lines"][0]["months"],{"2026-08":10000})
        self.assertEqual(packet["source"]["sha256"],source(payload)["sha256"])
        with self.assertRaisesRegex(InvalidDecision,"geändert"):
            apply_decision(edited,request,actor_is_member=True,inventory=Inventory(True),
                           observed_source=source(payload),allowed_buyers=BUYERS)

    def test_payment_request_and_duplicate_stay_out_of_costs(self):
        p = pdf_with_text("Zahlungsaufforderung\nDies ist keine Rechnung")
        payment = read_original(p, source(p), BUYERS)
        self.assertEqual(assess(payment,Inventory(True),BUYERS)[0],"Kein Rechnungsbeleg")
        draft, _, _ = approved_example()
        self.assertEqual(assess(draft,Inventory(True,exact_original=True),BUYERS)[0],"Dublette")
        self.assertIsNone(assess(draft,Inventory(True,possible_overlap=True),BUYERS)[2])
        self.assertIsNone(assess(draft,Inventory(False),BUYERS)[2])

    def test_nonmember_and_source_edit_are_both_rejected(self):
        draft, _, _ = approved_example()
        request={"action":"approve","expectedVersion":draft["version"]}
        with self.assertRaisesRegex(InvalidDecision,"IT-Gruppe"):
            apply_decision(draft,request,actor_is_member=False,inventory=Inventory(True),
                           observed_source=draft["source"],allowed_buyers=BUYERS)
        changed={**draft["source"],"sha256":"7"*64}
        with self.assertRaisesRegex(InvalidDecision,"Original"):
            apply_decision(draft,request,actor_is_member=True,inventory=Inventory(True),
                           observed_source=changed,allowed_buyers=BUYERS)

    def test_manual_edit_uses_actual_invoice_total_and_validates_tax(self):
        draft, _, _ = approved_example()
        request={"action":"approve","expectedVersion":draft["version"],
                 "changes":{"invoice":{"tax_cents":2000,"gross_cents":12000}}}
        state, retained, packet = apply_decision(draft,request,actor_is_member=True,inventory=Inventory(True),
                                                observed_source=draft["source"],allowed_buyers=BUYERS)
        self.assertEqual(state,"draft")
        self.assertIsNone(packet)
        self.assertTrue(any(x["field"]=="invoice.tax_cents" for x in retained["issues"]))

    def test_packaged_analyzer_has_no_environment_or_bidirectional_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"function.zip"
            package(path)
            with ZipFile(path) as archive:
                files=set(archive.namelist())
                for entry in files:
                    self.assertEqual(archive.getinfo(entry).external_attr >> 16, 0o100644)
                self.assertTrue({"function_app.py","host.json","requirements.txt","powerplatform/flows/it_cost_c2/workbook_release.py"} <= files)
                self.assertIn("architecture/it-cost-review.yaml",files)
                self.assertIn("powerplatform/flows/it_cost_c2/portal_function.py",files)
                self.assertFalse(any("settings" in name.lower() or "env" in name.lower() for name in files))


PRINTED = """Telekom Deutschland GmbH      Datum 07.11.2026
Rechnungsnummer 12345678
Beispiel GmbH          Ihr Ansprechpartner
000001    Mat.-Nr. 100-100   EDV Service Juli
KD-Auftrag: 001/01
Bereitstellung: 01.07.2026  4,75LE   10,00   47,50  AD
Summe der oben aufgeführten Beträge  47,50
Umsatzsteuer 19,00 % (AD) auf 47,50   9,03
Rechnungsbetrag 56,53"""


def service_xml():
    return (CII.replace(b"INV-104", b"0012345678").replace(b"20261207", b"20261107")
            .replace(b"WendMAX", b"Telekom Deutschland GmbH")
            .replace(b"Funk-Internetzugang November", b"EDV Service Juli")
            .replace(b"</SpecifiedTradeProduct>",
                     b"<ApplicableProductCharacteristic><Description>Gebuehrenbezeichnung</Description>"
                     b"<Value>Einmalig</Value></ApplicableProductCharacteristic></SpecifiedTradeProduct>")
            .replace(b">1</BilledQuantity>", b">4.750</BilledQuantity>")
            .replace(b">100.00</ChargeAmount>", b">10.0000</ChargeAmount>")
            .replace(b">100.00<", b">47.50<").replace(b">19.00<", b">9.03<").replace(b">119.00<", b">56.53<")
            .replace(b"20261101", b"20260701").replace(b"20261130", b"20260701"))


class FixtureInventory:
    def __init__(self):
        self.scope = Scope(SITE, "site", "invoices", "costs", "/sites/Acceptance/Invoices", BUYERS)
        self.files = {1: pdf_with_text(PRINTED)}
        self.old = SITE + "/Invoices/previous%20(1).pdf"
        self.new = SITE + "/Invoices/new.pdf"
        self.invoices = {"1": {"fields": {"FileLeafRef": "previous (1).pdf", "Title": "Rechnung 12345678",
                                          "VendorName": "Telekom Deutschland GmbH", "AmountDue": 56.53,
                                          "InvoiceDate": "2026-11-06T23:00:00Z", "_UIVersionString": "2.0"}},
                         "2": {"fields": {"FileLeafRef": "new.pdf", "_UIVersionString": "1.0"}}}
        self.costs = {"7": {"fields": {
            "field_2": "Telekom Deutschland GmbH", "field_7": 47.50, "field_8": 4.75, "field_9": 10,
            "field_10": 19, "field_11": "2026-06-30T22:00:00Z", "field_12": "2026-06-30T22:00:00Z",
            "field_13": "2026-11-06T23:00:00Z", "field_14": "12345678",
            "field_15": {"Url": self.old.replace("(1)", "%281%29")}}}}

    def library_id(self, site, library):
        return "drive"

    def list_rows(self, site, target, fields):
        rows = self.invoices if target == "invoices" else self.costs
        return {key: {"fields": {k: v for k, v in row["fields"].items() if k in fields}}
                for key, row in rows.items()}, 1

    def drive_files(self, drive, cursor=None):
        if cursor:
            return {}, cursor
        return {str(i): {"file": {}, "name": self.invoices[str(i)]["fields"]["FileLeafRef"],
                         "sharepointIds": {"listItemId": str(i)}, "webUrl": url}
                for i, url in ((1, self.old), (2, self.new))}, "delta"

    def read_file(self, drive, entry, keep_bytes):
        data = self.files[int(entry["sharepointIds"]["listItemId"])]
        return sha256(data).hexdigest(), data if keep_bytes else None

    def analyze(self, xml, visible=PRINTED):
        self.files[2] = pdf_with_text(visible, (("invoice.xml", xml),))
        return intake_result(collect(self, self.scope, 2), BUYERS)


class PostedInvoiceTest(unittest.TestCase):
    def test_denied_lists_are_identified_before_document_access_and_transient_errors_still_retry(self):
        graph = FixtureInventory()
        with patch.object(graph, "list_rows", side_effect=ReadDenied()), patch.object(graph, "read_file") as read:
            with self.assertRaisesRegex(InvalidDecision, "Rechnungsbibliothek und Kostenpositionen .*403"):
                collect(graph, graph.scope, 2)
            read.assert_not_called()
        with patch.object(graph, "list_rows", side_effect=ReadFailed()):
            with self.assertRaises(ReadFailed):
                collect(graph, graph.scope, 2)

    def test_normalized_number_only_drops_numeric_padding(self):
        self.assertEqual(normalize_number("0012345678"), normalize_number(12345678))
        self.assertNotEqual(normalize_number("0012-A"), normalize_number("12-A"))

    def test_printed_duplicate_needs_complete_verified_posting(self):
        graph = FixtureInventory()
        result = graph.analyze(service_xml())
        self.assertEqual(result["status"], "Dublette")
        self.assertIsNone(result["packet"])
        self.assertEqual(result["draft"]["booking"]["url"], graph.old)
        for field, value in (("field_7", 47.49), ("field_11", "2026-07-02"),
                             ("field_15", {"Url": SITE + "/Invoices/missing.pdf"})):
            other = FixtureInventory()
            other.costs["7"]["fields"][field] = value
            result = other.analyze(service_xml())
            self.assertEqual(result["status"], "In Prüfung")
            self.assertNotIn("booking", result["draft"])
            self.assertIsNone(result["packet"])
        graph.files[1] = pdf_with_text(PRINTED.replace("001/01", "002/01"))
        self.assertEqual(graph.analyze(service_xml())["status"], "In Prüfung")

    @patch("portal_function.member", return_value=True)
    def test_different_containers_conflicting_period_one_click_rejection_only(self, _member):
        graph = FixtureInventory()
        xml = service_xml().replace(b"20260701", b"20250701", 1)
        result = graph.analyze(xml)
        draft = result["draft"]
        self.assertEqual(result["status"], "Dublette prüfen")
        self.assertIsNone(result["packet"])
        self.assertEqual([x["code"] for x in draft["issues"]], ["BOOKED_COPY", "PERIOD_CONFLICT"])
        self.assertEqual(draft["lines"][0]["recurrence"], "Einmalig")
        self.assertEqual(draft["lines"][0]["start"], "2026-07-01")
        request = {"draft": draft, "decision": {"expectedVersion": draft["version"], "action": "approve",
                   "changes": {"invoice": {"number": "99999999"}, "reason": "Verglichen",
                               "addressed": ["PERIOD_CONFLICT", "INVOICE_REVISION"]}}}
        with self.assertRaisesRegex(InvalidDecision, "bereits erfasst"):
            decision_result(request, graph, graph.scope, "example.sharepoint.com")
        request["decision"].update(action="reject", changes={"reason": "Im Bestand bestätigt."})
        rejected = decision_result(request, graph, graph.scope, "example.sharepoint.com")
        self.assertEqual(rejected["status"], "rejected")
        self.assertIsNone(rejected["packet"])
        graph.costs.clear()
        with self.assertRaisesRegex(InvalidDecision, "erneut abgleichen"):
            decision_result(request, graph, graph.scope, "example.sharepoint.com")

    def test_equal_amount_distinct_invoice_and_unresolved_period(self):
        graph = FixtureInventory()
        visible = PRINTED.replace("12345678", "12345679")
        xml = service_xml().replace(b"12345678", b"12345679")
        result = graph.analyze(xml, visible)
        self.assertEqual(result["packet"]["proposal"]["lines"][0]["months"], {"2026-07": 4750})
        result = graph.analyze(xml.replace(b"20260701", b"20250701", 1), visible)
        self.assertEqual([i["code"] for i in result["draft"]["issues"]], ["PERIOD_CONFLICT"])
        self.assertIsNone(result["packet"])
        result = graph.analyze(xml.replace(b"EDV Service Juli", b"EDV Service Mai"), visible)
        self.assertIn("SOURCE_CONFLICT", [i["code"] for i in result["draft"]["issues"]])
        self.assertIsNone(result["packet"])

    @patch("portal_function.member", return_value=True)
    def test_late_collision_blocks_both_routes_and_retry_except_own_partial_write(self, _member):
        graph = FixtureInventory()
        result = graph.analyze(service_xml().replace(b"12345678", b"12345679"), PRINTED.replace("12345678", "12345679"))
        row = graph.costs["7"]["fields"]
        row["field_14"] = "12345679"
        for authority in ("rules", "it"):
            for resume in (True, False):
                with self.assertRaisesRegex(InvalidDecision, "inzwischen"):
                    verify_publication({**result, "authority": authority, "resume": resume},
                                       graph, graph.scope, "example.sharepoint.com")
        row["field_14"] = "0012345679"
        row["field_15"] = {"Url": graph.new}
        self.assertEqual(verify_publication({**result, "authority": "rules", "resume": True},
                                           graph, graph.scope, "example.sharepoint.com")["status"], "verified")


def config():
    keys=("review","decisions","releases","pointer","invoices","positions")
    return {
        "site":SITE,"api":"https://synthetic.azurewebsites.net/api/it-kosten",
        "lists":{x:f"00000000-0000-0000-0001-{i:012}" for i,x in enumerate(keys,1)},
        "entities":{x:"SP.Data.Sample"+x.title()+"ListItem" for x in keys},
        "connections":{k:{"api":{"name":v},"connection":{"connectionReferenceLogicalName":f"test_{k}"},"connectionName":f"test_{k}"}
                       for k,v in (("sharepoint","shared_sharepointonline"),("excel","shared_excelonlinebusiness"),
                                   ("directory_users","shared_office365users"),("invoice_service","shared_invoicefixture"))},
        "pointer_id":1,"draft_folder":"/abnahme/working","release_folder":"/abnahme/results",
        "workbook":{"source":"sample","drive":"sample","scriptSource":"sample","scriptDrive":"sample","scriptId":"sample"},
    }


def all_actions(nodes):
    stack = list(nodes.items())
    while stack:
        name, node = stack.pop(0)
        yield name, node
        stack[0:0] = [*node.get("actions",{}).items(),*node.get("else",{}).get("actions",{}).items()]


class NativeWorkflowContractTest(unittest.TestCase):
    def setUp(self):
        self.flows = build_portal_flows(Bindings.load(config()))

    def test_action_graphs_use_real_names_and_local_dependencies(self):
        for flow_name, flow in self.flows.items():
            with self.subTest(flow=flow_name):
                actions = flow["definition"]["actions"]
                names = [name for name, _ in all_actions(actions)]
                self.assertEqual(len(names),len(set(names)))
                def inspect(branch, ancestors=()):
                    for name,node in branch.items():
                        self.assertTrue(set(node.get("runAfter",{})).issubset(branch),(name,node.get("runAfter")))
                        for child in (node.get("actions",{}),node.get("else",{}).get("actions",{})):
                            inspect(child,(*ancestors,name))
                inspect(actions)
                full = json.dumps(actions)
                refs = set(re.findall(r"(?:body|outputs|actions)\('([A-Za-z0-9_]+)'\)",full))
                self.assertLessEqual(refs,set(names))

    def test_book_writer_is_serial_and_switches_only_on_sharepoint_readback(self):
        review = self.flows["invoice-publication"]["definition"]
        self.assertEqual(review["triggers"]["Invoice_Event"]["runtimeConfiguration"]["concurrency"]["runs"],1)
        nodes = review["actions"]["Publish_Invoice"]["actions"]
        self.assertEqual(nodes["Switch_Active_Pointer"]["runAfter"],{"Verify_SharePoint_Readback":["Succeeded"]})
        self.assertIn("IF-MATCH",nodes["Switch_Active_Pointer"]["inputs"]["parameters"]["parameters/headers"])
        self.assertEqual(nodes["Build_Release_Manifest"]["runAfter"],{"Verify_Review_Before_Commit":["Succeeded"]})
        self.assertIn("Read_Enqueued_Job",dict(all_actions(self.flows["invoice-intake"]["definition"]["actions"])))
        repair = review["actions"]["Inspect_Publication_Failure"]["actions"]["Pointer_Was_Already_Committed"]["else"]["actions"]
        self.assertIn("GP-COST-SYNC:",repair["Clear_Our_Failed_Reservation"]["expression"])
        self.assertEqual(repair["Failed_Release_Job"]["runAfter"],
                         {"Clear_Our_Failed_Reservation":["Succeeded","Failed","TimedOut"]})
        self.assertTrue(nodes["Read_Active_Pointer"]["inputs"]["parameters"]["parameters/uri"].endswith(
            "/items(1)?$select=Id,Title,ReleaseId,WorkbookPath,Manifest,Excel_x002d__x00dc_bersicht"))

    def test_excel_render_and_readback_must_complete_before_business_write(self):
        actions = self.flows["invoice-publication"]["definition"]["actions"]["Publish_Invoice"]["actions"]
        writer = actions["Update_Protected_Workbook"]
        self.assertEqual(writer["inputs"]["parameters"]["operation"], "publication")
        self.assertIs(writer["inputs"]["parameters"]["body/beforeWorkbook"], True)
        self.assertIn("base64(body('Read_Current_Workbook'))", writer["inputs"]["parameters"]["body/existing"])
        self.assertEqual(writer["runtimeConfiguration"]["secureData"]["properties"], ["inputs","outputs"])
        self.assertEqual(actions["Create_Protected_Workbook"]["runAfter"], {"Verify_Checked_Workbook":["Succeeded"]})
        stored = actions["Inspect_Stored_Workbook"]
        self.assertEqual(stored["runAfter"], {"Read_Checked_Workbook":["Succeeded"]})
        self.assertEqual(stored["runtimeConfiguration"]["secureData"]["properties"], ["inputs","outputs"])
        self.assertIn("base64(body('Read_Checked_Workbook'))", stored["inputs"]["parameters"]["body/existing"])
        self.assertIn("expectedStorageHash", stored["inputs"]["parameters"]["body/existing"])
        self.assertIn("['storageHash']", actions["Verify_Checked_Workbook"]["expression"])
        self.assertEqual(actions["Verify_Protected_Bytes"]["runAfter"], {"Inspect_Stored_Workbook":["Succeeded"]})
        self.assertIn("['storageHash']", actions["Verify_Protected_Bytes"]["expression"])
        self.assertIn("equals(base64(body('Read_Immutable_Release')),base64(body('Read_Checked_Workbook')))",
                      actions["Verify_Immutable_Bytes"]["expression"])
        self.assertEqual(actions["Save_Immutable_Release"]["runAfter"], {"Verify_Protected_Bytes":["Succeeded"]})
        self.assertEqual(actions["Recheck_Original"]["runAfter"], {"Verify_Immutable_Bytes":["Succeeded"]})
        self.assertNotIn("RunScriptProd", json.dumps(actions))

    def test_human_requests_cannot_set_their_actor_and_recovery_is_a_separate_event(self):
        decision = json.dumps(self.flows["invoice-decision"]["definition"],ensure_ascii=False)
        self.assertIn("Author/EMail",decision)
        self.assertIn("Resolve_Author",decision)
        self.assertIn("equals(body('Read_Request')?['d']?['AuthorId'],body('Read_Request')?['d']?['EditorId'])",decision)
        self.assertNotIn("triggerBody()?['actor']",decision)
        self.assertIn("GetOnUpdatedItems",json.dumps(self.flows["invoice-publication"]))
        self.assertIn("Restore_Release_Queue",json.dumps(self.flows["invoice-recovery"]))
        self.assertIn("Verify_Recovery_Job",json.dumps(self.flows["invoice-recovery"]))

    def test_authenticated_invoice_connector_has_no_secret_in_the_flows(self):
        declared = connector(Bindings.load(config()))
        self.assertEqual(declared["securityDefinitions"]["invoice_key"],
                         {"type":"apiKey","in":"header","name":"x-functions-key"})
        operation = declared["paths"]["/{operation}"]["post"]
        for flow in self.flows.values():
            self.assertIn("invoice_service",flow["connections"])
            self.assertNotIn("PortalKey",json.dumps(flow))
            for _, node in all_actions(flow["definition"]["actions"]):
                payload = node.get("inputs")
                if node["type"] == "Terminate" and "runError" in payload:
                    self.assertEqual(payload["runStatus"],"Failed")
                if isinstance(payload,dict) and payload.get("host",{}).get("connectionName") == "invoice_service":
                    self.assertEqual(payload["host"]["operationId"],operation["operationId"])
                    args = payload["parameters"]
                    self.assertIn(args["operation"],operation["parameters"][0]["enum"])
                    paths = set(args) - {"operation"}
                    self.assertTrue(paths)
                    self.assertTrue(all(path.startswith("body/") and path.count("/") == 1 and not isinstance(args[path], dict)
                                        for path in paths))
                    fields = {path.split("/")[1] for path in paths}
                    self.assertLessEqual(fields, operation["parameters"][1]["schema"]["properties"].keys())

    def test_connector_parameters_match_the_copilot_studio_input_paths(self):
        calls = {}
        for flow in self.flows.values():
            for name, node in all_actions(flow["definition"]["actions"]):
                payload = node.get("inputs")
                if isinstance(payload, dict) and payload.get("host", {}).get("connectionName") == "invoice_service":
                    calls[name] = payload["parameters"]
        release = {"draft", "packet", "authority", "actor", "resume"}
        expected = {
            "Analyse_Invoice": {"item"},
            "Validate_Decision": {"draft", "actor", "decision"},
            "Authorize_Recovery": {"actor"},
            "Read_Recovery_Draft": {"item", "sourceUrl", "legacy", "existing"},
            "Verify_Current_Original": release | {"beforeWorkbook"},
            "Update_Protected_Workbook": release | {"beforeWorkbook", "existing"},
            "Inspect_Stored_Workbook": release | {"existing"},
            "Recheck_Original": release,
        }
        self.assertEqual(set(calls), set(expected))
        for name, paths in expected.items():
            with self.subTest(action=name):
                self.assertEqual(set(calls[name]), {"operation"} | {"body/" + key for key in paths})
        self.assertEqual(calls["Analyse_Invoice"]["body/item"], "@int(triggerBody()?['ID'])")
        decision = calls["Validate_Decision"]["body/decision"]
        self.assertTrue(decision.startswith("@setProperty("))
        for field in ("['ExpectedVersion']", "['Decision']", "json(if(empty(", "['Changes']"):
            self.assertIn(field, decision)
        self.assertTrue(calls["Validate_Decision"]["body/draft"].startswith("@json("))
        self.assertIs(calls["Verify_Current_Original"]["body/beforeWorkbook"], True)

    def test_binding_targets_must_be_distinct(self):
        invalid = deepcopy(config())
        invalid["lists"]["review"] = invalid["lists"]["decisions"]
        with self.assertRaises(ValueError):
            Bindings.load(invalid)


if __name__ == "__main__":
    unittest.main()
