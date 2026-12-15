from copy import deepcopy
from unittest import TestCase

from business_sync_flow import SharePointTargets, extend


class SharePointSynchronizationTest(TestCase):
    def setUp(self):
        http = {
            "type": "OpenApiConnection",
            "metadata": {"nodeId": "fixture"},
            "inputs": {"parameters": {"dataset": "https://example.sharepoint.com/sites/IT",
                                      "parameters/uri": "_api/web/lists/getbytitle('Pointer')/items(1)"}},
        }
        switch = deepcopy(http)
        switch["inputs"]["parameters"]["parameters/headers"] = "outputs('Read_Active_Pointer')?['headers']?['ETag']"
        switch["runAfter"] = {"Build_Release_Manifest": ["Succeeded"]}
        self.definition = {"definition": {"actions": {
            "Build_Release_Manifest": {"type": "Compose"},
            "Read_Active_Pointer": http, "Switch_Active_Pointer": switch,
            "Confirm_Active_Pointer": {"type": "OpenApiConnection", "runAfter": {"Switch_Active_Pointer": ["Succeeded", "Failed"]}},
            "Verify_Live_Pointer": {"type": "If", "runAfter": {"Confirm_Active_Pointer": ["Succeeded"]}},
        }}}
        self.targets = SharePointTargets("source-guid", "SourceEntity", "positions-guid", "PositionEntity",
                                         ("RLDatix",), ("Wartung",), ("Einmalig", "Monatlich"))

    def test_both_approval_paths_hold_the_pointer_until_verified(self):
        for manual in (False, True):
            with self.subTest(manual=manual):
                actions = extend(self.definition, self.targets, manual=manual)["definition"]["actions"]
                self.assertEqual(actions["Synchronize_SharePoint"]["runAfter"], {"Verify_Reserved_Pointer": ["Succeeded"]})
                self.assertEqual(actions["Switch_Active_Pointer"]["runAfter"], {"Verify_SharePoint_Readback": ["Succeeded"]})
                self.assertIn("Read_Reserved_Pointer", actions["Switch_Active_Pointer"]["inputs"]["parameters"]["parameters/headers"])
                self.assertEqual(actions["Verify_Live_Pointer"]["runAfter"], {"Release_Abandoned_Reservation": ["Succeeded"]})
                self.assertEqual(actions["Prepare_SharePoint_Packet"]["inputs"],
                                 "@body('Validate_Manual_Proposal')?['packet']" if manual else
                                 "@json(body('Read_Review_Case')?['d']?['ProposalData'])")
        self.assertEqual(self.definition["definition"]["actions"]["Switch_Active_Pointer"]["runAfter"],
                         {"Build_Release_Manifest": ["Succeeded"]})

    def test_batch_skips_existing_keys_and_invoice_needs_exact_line_readback(self):
        actions = extend(self.definition, self.targets, manual=False)["definition"]["actions"]
        scope = actions["Synchronize_SharePoint"]["actions"]
        self.assertIn("intersection", scope["Verify_SharePoint_Preconditions"]["expression"])
        guarded = scope["Verify_SharePoint_Preconditions"]["actions"]
        self.assertIn("Read_Existing_SharePoint_Position_Keys", guarded["Find_Missing_SharePoint_Positions"]["inputs"]["where"])
        batch = guarded["SharePoint_Positions_Are_Missing"]["actions"]["Create_SharePoint_Position_Batch"]
        self.assertEqual(batch["inputs"]["retryPolicy"], {"type": "none"})
        self.assertIn("positions-guid", guarded["Encode_SharePoint_Change_Set"]["inputs"]["select"])
        self.assertIn("intersection", guarded["Verify_SharePoint_Positions"]["expression"])
        self.assertIn("Restore_Release_Pointer", actions["Verify_SharePoint_Readback"]["else"]["actions"])
