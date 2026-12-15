import base64
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from intake import Ledger, checked_intake, digest
from invoice import ReviewRequired, allocation, rl_datix
from proposal_packet import build_proposal


SITE = 'https://example.invalid/sites/cost-dev'
LIBRARY = 'dev-fixtures'


def source(item='1', version='v1'):
    return {'site': SITE, 'library': LIBRARY, 'item': item, 'version': version,
            'url': f'{SITE}/Fixtures/{item}.pdf'}


def proposal(number='TEST-1', amount=100, start='2026-01-01', end='2026-01-31'):
    return {'vendor': 'Demo Vendor', 'buyer': 'Demo Buyer', 'number': number, 'type': 'invoice',
            'date': '2026-02-01', 'due': '2026-02-14', 'currency': 'EUR',
            'net_cents': amount, 'tax_cents': 19, 'gross_cents': amount + 19,
            'lines': [{'number': '1', 'product': 'demo', 'order': 'A1', 'start': start, 'end': end,
                       'quantity': '1', 'unit_cents': amount, 'net_cents': amount, 'tax_percent': 19,
                       'category': 'Wartung', 'component': 'Demo', 'recurrence': 'Halbjährlich'}],
            'source_pages': [1]}


class ProposalPacketTests(unittest.TestCase):
    def setUp(self):
        self.pdf = b'synthetic PDF'
        self.fields = {'item': '8', 'version': '1.0', 'url': f'{SITE}/Invoices/8.pdf',
                       'sha256': digest(self.pdf), 'rule_version': 'test-rules', 'page_limit': 100}

    def test_stable_packet_binds_original_and_version(self):
        with patch('proposal_packet.extract', side_effect=lambda *_: proposal()) as parser:
            first, reason = build_proposal(self.pdf, **self.fields)
            repeated, _ = build_proposal(self.pdf, **self.fields)
            newer, _ = build_proposal(self.pdf, **{**self.fields, 'version': '2.0'})
            mismatched = build_proposal(self.pdf, **{**self.fields, 'sha256': '0' * 64})
        self.assertIsNone(reason)
        self.assertEqual(first, repeated)
        self.assertNotEqual(first['version'], newer['version'])
        self.assertEqual(mismatched, (None, 'UNVERIFIED_SOURCE'))
        self.assertNotIn('buyer', first['proposal'])
        self.assertNotIn('order', first['proposal']['lines'][0])
        self.assertEqual(parser.call_count, 3)

    def test_unclear_or_unsupported_invoice_stays_in_review(self):
        unclear = proposal()
        unclear['lines'][0]['category'] = None
        with patch('proposal_packet.extract', return_value=unclear):
            packet, reason = build_proposal(self.pdf, **self.fields)
        self.assertIsNotNone(packet)
        self.assertEqual(reason, 'UNMAPPED_LINE')
        with patch('proposal_packet.extract', side_effect=ReviewRequired('UNKNOWN_LAYOUT')):
            self.assertEqual(build_proposal(self.pdf, **self.fields), (None, 'UNKNOWN_LAYOUT'))

    def test_rldatix_unit_prices_can_omit_trailing_zeros(self):
        cover = """RLDatix GmbH
Rechnungsadresse                      Rechnungsnummer IN-DE-999999
Demo GmbH                            Datum 10.07.2030
Fälligkeitsdatum 09.08.2030
Ihre Bestellnummer DEMO
Wartungszeitraum 01.07.2030 - 31.12.2030
"TKV/Beispiel                           1   EUR 14,9   EUR 14,90
zweite Zeile"
"ZMS/PPL/ESS Beispiel                  1   EUR 1.005  EUR 1.005,00
zweite Zeile"
Zwischensumme netto EUR 1.019,90
USt. 19% EUR 193,78
Rechnungsbetrag EUR 1.213,68
"""
        audit_page = "Audit-Trail\nRechnungsnummer IN-DE-123456\n"
        parsed = rl_datix([cover, audit_page])
        self.assertEqual((parsed["number"], parsed["source_pages"]), ("IN-DE-999999", [1]))
        self.assertEqual([line["unit_cents"] for line in parsed["lines"]], [1490, 100500])
        with self.assertRaisesRegex(ReviewRequired, "SUM_MISMATCH"):
            rl_datix([cover.replace("EUR 14,9   ", "EUR 15,9   "), audit_page])
        with self.assertRaisesRegex(ReviewRequired, "DOCUMENT_BOUNDARY"):
            rl_datix([cover, audit_page.removeprefix("Audit-Trail\n")])


class IntakeTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.ledger = Ledger(Path(directory) / 'intake.sqlite')

    def stage(self, file, document, item='1', version='v1'):
        with patch('intake.extract', return_value=deepcopy(document)):
            return self.ledger.stage(source(item, version), file)

    def publish(self, result, file, **kwargs):
        return self.ledger.publish_dev(result['id'], result['proposal_hash'], file, 'dev:test', **kwargs)

    def test_exact_file_against_unposted_archive(self):
        self.ledger.register_archive(digest(b'archive'), 'original:1', False)
        with patch('intake.extract', side_effect=AssertionError('hash should short-circuit extraction')):
            result = self.ledger.stage(source(), b'archive')
        self.assertEqual(result['reference'], 'original:1')
        self.assertEqual(result['reasons'], ['SAME_FILE', 'ORIGINAL_NOT_PUBLISHED'])
        self.assertEqual(self.ledger.report_totals(), {'positions': 0, 'net_cents': 0})

    def test_different_bytes_same_invoice_and_revision_in_archive(self):
        self.ledger.register_archive(digest(b'archive'), 'original:2', True, proposal())
        same = self.stage(b'regenerated PDF', proposal())
        revision = self.stage(b'changed PDF', proposal(amount=200), item='2')
        self.assertEqual((same['state'], same['reference']), ('duplicate', 'original:2'))
        self.assertIn('ORIGINAL_PUBLISHED', same['reasons'])
        self.assertEqual((revision['state'], revision['reasons']), ('revision_review', ['INVOICE_REVISION']))
        with self.assertRaisesRegex(ValueError, 'NOT_ELIGIBLE'):
            self.publish(revision, b'changed PDF')

    def test_concurrent_events_and_version_collision(self):
        with patch('intake.extract', return_value=proposal()) as reader, ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.ledger.stage(source(), b'demo'), range(4)))
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(len({r['id'] for r in results}), 1)
        self.assertEqual(sum(r['replay'] for r in results), 3)
        with self.assertRaisesRegex(ValueError, 'SOURCE_VERSION_COLLISION'):
            self.ledger.stage(source(), b'other file')

    def test_overlap_requires_acknowledgment_but_separate_month_does_not(self):
        self.ledger.register_archive(digest(b'archive'), 'original:3', True, proposal())
        same_month = self.stage(b'same month', proposal('TEST-2'))
        next_month = self.stage(b'next month', proposal('TEST-3', start='2026-02-01', end='2026-02-28'), item='2')
        self.assertEqual(same_month['reasons'], ['SERVICE_OVERLAP'])
        self.assertEqual(next_month['state'], 'awaiting_approval')
        with self.assertRaisesRegex(ValueError, 'UNRESOLVED_REVIEW'):
            self.publish(same_month, b'same month')

    def test_publish_is_version_bound_atomic_and_idempotent(self):
        job = self.stage(b'demo', proposal())
        with self.assertRaisesRegex(ValueError, 'STALE_DECISION'):
            self.publish(job, b'changed')

        def interrupt(_):
            raise RuntimeError('simulated partial write')

        with self.assertRaisesRegex(RuntimeError, 'partial write'):
            self.publish(job, b'demo', interrupt=interrupt)
        self.assertEqual(self.ledger.report_totals()['positions'], 0)
        self.assertEqual(self.publish(job, b'demo')['state'], 'published')
        self.assertTrue(self.publish(job, b'demo')['replay'])
        self.assertEqual(self.ledger.report_totals(), {'positions': 1, 'net_cents': 100})

    def test_dev_scope_source_and_unsupported_document_guard(self):
        document = {'source': source(), 'pdf_base64': base64.b64encode(b'not PDF').decode()}
        guarded = checked_intake(self.ledger, document, SITE, LIBRARY)
        self.assertEqual(guarded['reasons'], ['FILE_FORMAT'])
        with self.assertRaisesRegex(ValueError, 'SOURCE_OUTSIDE_DEV'):
            checked_intake(self.ledger, document, SITE, 'wrong-library')
        with self.assertRaisesRegex(ValueError, 'NOT_ELIGIBLE'):
            self.publish(guarded, b'not PDF')

    def test_rendered_wdl_stages_only_with_stable_etag(self):
        flow = json.loads(Path(__file__).with_name('definition.json').read_text())
        self.assertEqual(flow['parameters']['C2Token']['type'], 'SecureString')
        trigger = flow['triggers']['Invoice_Upload_Or_Change']
        self.assertTrue(trigger['inputs']['path'].endswith('/onupdatedfileitems'))
        actions = flow['actions']
        self.assertEqual(actions['Read_Original']['runAfter'], {'Read_Metadata_Before': ['Succeeded']})
        self.assertEqual(actions['Read_Metadata_After']['runAfter'], {'Read_Original': ['Succeeded']})
        stable = actions['Require_Stable_ETag']
        self.assertEqual(stable['runAfter'], {'Read_Metadata_After': ['Succeeded']})
        self.assertIn("equals(body('Read_Metadata_Before')?['ETag'], body('Read_Metadata_After')?['ETag'])",stable['expression'])
        self.assertEqual(list(stable['actions']), ['Stage_Proposal'])
        self.assertNotIn('Stage_Proposal', stable['else']['actions'])
        self.assertEqual(stable['actions']['Stage_Proposal']['inputs']['method'], 'POST')

    def test_cross_year_allocation_keeps_all_cents(self):
        months = allocation('2026-05-01','2027-04-30',349248)
        self.assertEqual(len(months), 12)
        self.assertEqual(sum(months.values()), 349248)
        self.assertEqual(set(months.values()), {29104})

    def test_manual_assignment_requires_assigned_reviewer_and_preserves_other_reasons(self):
        document=proposal()
        document['due']=None
        document['lines'][0]['category']=None
        job=self.stage(b'unmapped product',document)
        self.assertEqual(job['reasons'],['DUE_DATE_MISSING','UNMAPPED_LINE'])
        self.assertEqual(self.ledger.report_totals()['positions'],0)
        self.ledger.assign_review(job['id'],'dev:owner','dev:reviewer','Unclear product')
        self.assertEqual(self.ledger.review_queue()[0]['reviewer'],'dev:reviewer')
        classification={'1':{'category':'Wartung','component':'Maintenance','recurrence':'Halbjährlich'}}
        with self.assertRaisesRegex(ValueError,'REVIEWER_NOT_ASSIGNED'):
            self.ledger.assign_lines(job['id'],job['proposal_hash'],'dev:other',classification,'Evidence')
        edited=self.ledger.assign_lines(job['id'],job['proposal_hash'],'dev:reviewer',classification,'Evidence')
        self.assertEqual(edited['reasons'],['DUE_DATE_MISSING'])
        self.assertEqual(edited['net_cents'],100)
        self.assertNotEqual(edited['proposal_hash'],job['proposal_hash'])
        with self.assertRaisesRegex(ValueError,'STALE_DECISION'):
            self.publish(job,b'unmapped product',acknowledged=job['reasons'])
        accepted=self.ledger.publish_dev(job['id'],edited['proposal_hash'],b'unmapped product',
                                         'dev:reviewer',acknowledged=edited['reasons'])
        self.assertEqual(accepted['state'],'published')


if __name__ == '__main__':
    unittest.main()
