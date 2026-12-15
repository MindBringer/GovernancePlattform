"""Regression tests for explicit manual invoice assignments."""

import copy
import json
from pathlib import Path
import unittest

from manual_proposal import ManualInputError, build_manual_packet


ROOT = Path(__file__).resolve().parents[3]
CONTRACT = json.loads((ROOT / "architecture/it-cost-c2.yaml").read_text())
HOST = "example.sharepoint.com"


def form():
    first = {"id": 30, "caseId": 3, "number": 1, "label": "Wartung", "net": "92.70",
             "quantity": 1, "tax": 19, "start": "2026-01-01", "end": "2026-06-30",
             "category": "Wartung", "recurrence": "Halbjährlich"}
    second = {**first, "id": 31, "number": 2, "label": "Lizenz", "net": "100.00",
              "quantity": 2, "unitNet": 50, "category": "Lizenzkosten"}
    return {
        "caseId": 3,
        "approvalId": 8,
        "source": {"url": f"https://{HOST}/sites/IT/Invoices/example.pdf", "item": 158,
                   "version": "1.0", "sha256": "f" * 64},
        "invoice": {"vendor": "Muster AG", "number": "ABC-42", "date": "2026-03-30",
                    "due": None, "net": "192.70", "tax": "36.61", "gross": "229.31", "count": 2},
        "positions": [second, first],
    }


class ManualProposalTest(unittest.TestCase):
    def build(self, form_data):
        return build_manual_packet(form_data, CONTRACT, allowed_host=HOST)

    def test_version_binds_exact_selection_and_is_independent_of_selection_order(self):
        payload = form()
        packet = self.build(payload)
        self.assertEqual(packet["manualApproval"]["positionIds"], [30, 31])
        self.assertEqual(packet["proposal"]["net_cents"], 19270)
        self.assertEqual(sum(packet["proposal"]["lines"][1]["months"].values()), 10000)
        self.assertEqual(len(packet["proposal"]["lines"][0]["months"]), 6)
        payload["positions"].reverse()
        self.assertEqual(self.build(payload), packet)
        payload["positions"][0]["id"] = 33
        self.assertNotEqual(self.build(payload)["version"], packet["version"])

    def test_rejects_other_case_repeated_line_and_inconsistent_totals(self):
        for change, message in [
            ({"caseId": 4}, "anderen Prüffall"),
            ({"number": 1}, "lückenlos"),
            ({"net": 101, "unitNet": "50.50"}, "Nettosumme"),
            ({"end": "2025-11-01"}, "vor dem Beginn"),
        ]:
            with self.subTest(change=change):
                payload = form()
                payload["positions"][0].update(change)
                with self.assertRaisesRegex(ManualInputError, message):
                    self.build(payload)
        payload = form()
        payload["invoice"]["gross"] = "229.30"
        with self.assertRaisesRegex(ManualInputError, "anderen Bruttobetrag"):
            self.build(payload)

    def test_negative_line_keeps_signed_month_allocations(self):
        payload = copy.deepcopy(form())
        payload["positions"][0].update(net=-100, unitNet=-50)
        payload["invoice"].update(net="-7.30", tax="-1.39", gross="-8.69")
        packet = self.build(payload)
        self.assertEqual(sum(packet["proposal"]["lines"][1]["months"].values()), -10000)
