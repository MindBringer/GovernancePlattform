from html import unescape
import json
from pathlib import Path
import re
import unittest
from urllib.parse import parse_qs, urlsplit

from manual_entry_page import chooser_layout, split_entry_canvas
from review_prefill import configure_reader_retries, form, original_column


class ManualEntryPageTest(unittest.TestCase):
    def test_only_the_invoice_reader_retries_transient_failures(self):
        actions = {
            "Read_Invoice": {"type": "OpenApiConnection", "inputs": {"retryPolicy": {"type": "none"}}},
            "One_Readable_Case": {"runAfter": {"Read_Invoice": ["Succeeded"]}},
        }
        configure_reader_retries({"actions": actions})
        self.assertEqual(actions["Read_Invoice"]["inputs"]["retryPolicy"],
                         {"type": "exponential", "count": 3, "interval": "PT30S"})
        self.assertEqual(actions["One_Readable_Case"]["runAfter"], {"Read_Invoice": ["Succeeded"]})

    def test_the_two_pages_embed_the_chooser_and_the_matching_form(self):
        root = Path(__file__).resolve().parents[3]
        contract = json.loads((root / "architecture/it-cost-c2.yaml").read_text())
        forms = contract["manualAssignment"]["sharePointForm"]
        site = "https://example.sharepoint.com/sites/IT"
        view = site + "/Lists/ITKostenRechnungspruefung/Originale%20zur%20Erfassung.aspx"
        for approval, list_key in [(False, "positionList"), (True, "approvalList")]:
            with self.subTest(approval=approval):
                canvas = split_entry_canvas(site, view, approval=approval)
                controls = [json.loads(unescape(value))
                            for value in re.findall(r'data-sp-controldata="([^"]+)"', canvas)]
                self.assertEqual([(item["position"]["sectionIndex"], item["controlType"]) for item in controls],
                                 [(1, 4), (1, 3), (2, 4), (2, 3)])
                parts = [json.loads(unescape(value))
                         for value in re.findall(r'data-sp-webpartdata="([^"]+)"', canvas)]
                sources = [unescape(re.search(r'src="([^"]+)"', part["properties"]["embedCode"])[1])
                           for part in parts]
                self.assertEqual(urlsplit(sources[0]).path, urlsplit(view).path)
                self.assertEqual(urlsplit(sources[1]).path, f"/sites/IT/Lists/{forms[list_key]}/NewForm.aspx")
                self.assertTrue(all(urlsplit(url).netloc == "example.sharepoint.com" for url in sources))
                for url in sources:
                    parameters = parse_qs(urlsplit(url).query)
                    self.assertEqual(parameters.get("env"), ["Embedded"])
                    self.assertNotIn("IsDlg", parameters)

    def test_the_review_uses_the_native_url_field_and_keeps_the_pdf_in_its_pane(self):
        review = form()
        fields = [name for group in review["bodyJSONFormatter"]["sections"] for name in group["fields"]]
        self.assertIn("Originalrechnung", fields)
        self.assertIn("Vorgeschlagene Positionen", fields)
        self.assertNotIn("Positionsvorschlag", fields)
        self.assertNotIn("Importschlüssel", fields)
        self.assertNotIn('[$SourceInvoice]', json.dumps(review["headerJSONFormatter"]))
        self.assertEqual(original_column()["attributes"]["href"], "@currentField")
        children = chooser_layout()["rowFormatter"]["children"]
        pdf_link = next(child for child in children if child.get("txtContent") == "PDF hier anzeigen")
        self.assertEqual(pdf_link["attributes"], {"href": "[$ReviewSourcePreview]", "target": "_self",
                                                  "data-interception": "off"})
