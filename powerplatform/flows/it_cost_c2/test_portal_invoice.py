"""Exercise the invoice rules and the native workflow boundary with synthetic sources."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile
import unittest
from zipfile import ZipFile

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from build_portal_flows import Bindings, build_portal_flows
from package_portal_service import package
from portal_extract import read_original
from portal_review import Inventory, InvalidDecision, apply_decision, assess, bind, publication_packet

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
    def test_embedded_original_once_and_cent_exact_automatic_release(self):
        draft, status, proposal = approved_example()
        self.assertEqual(status,"Freigabebereit")
        self.assertEqual(draft["originalHash"],sha256(CII).hexdigest())
        self.assertEqual(len(proposal["lines"]),1)
        self.assertEqual(proposal["lines"][0]["months"],{"2026-11":10000})
        self.assertEqual(proposal["lines"][0]["component"],"WendMAX")
        self.assertEqual(publication_packet(draft,proposal)["proposal"]["gross_cents"],11900)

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
                self.assertIn("function_app.py",files)
                self.assertIn("architecture/it-cost-review.yaml",files)
                self.assertIn("powerplatform/flows/it_cost_c2/portal_function.py",files)
                self.assertFalse(any("settings" in name.lower() or "env" in name.lower() for name in files))


def config():
    keys=("review","decisions","releases","pointer","invoices","positions")
    return {
        "site":SITE,"api":"https://synthetic.azurewebsites.net/api/it-kosten",
        "lists":{x:f"00000000-0000-0000-0001-{i:012}" for i,x in enumerate(keys,1)},
        "entities":{x:"SP.Data.Sample"+x.title()+"ListItem" for x in keys},
        "connections":{k:{"api":{"name":v},"connection":{"connectionReferenceLogicalName":f"test_{k}"},"connectionName":f"test_{k}"}
                       for k,v in (("sharepoint","shared_sharepointonline"),("excel","shared_excelonlinebusiness"),
                                   ("directory_users","shared_office365users"))},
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
        self.assertIn("Inspect_Publication_Failure",review["actions"])

    def test_human_requests_cannot_set_their_actor_and_recovery_is_a_separate_event(self):
        decision = json.dumps(self.flows["invoice-decision"]["definition"],ensure_ascii=False)
        self.assertIn("Author/EMail",decision)
        self.assertIn("Resolve_Author",decision)
        self.assertIn("equals(body('Read_Request')?['d']?['AuthorId'],body('Read_Request')?['d']?['EditorId'])",decision)
        self.assertNotIn("triggerBody()?['actor']",decision)
        self.assertIn("GetOnUpdatedItems",json.dumps(self.flows["invoice-publication"]))
        self.assertIn("Restore_Release_Queue",json.dumps(self.flows["invoice-recovery"]))
        self.assertIn("Verify_Recovery_Job",json.dumps(self.flows["invoice-recovery"]))

    def test_binding_targets_must_be_distinct(self):
        invalid = deepcopy(config())
        invalid["lists"]["review"] = invalid["lists"]["decisions"]
        with self.assertRaises(ValueError):
            Bindings.load(invalid)


if __name__ == "__main__":
    unittest.main()
