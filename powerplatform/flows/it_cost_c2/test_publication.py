import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from intake import Ledger
from publication import Releases, check_counted_rows
from test_c2 import proposal, source


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        folder=self.enterContext(tempfile.TemporaryDirectory())
        self.ledger=Ledger(Path(folder)/'report.sqlite')
        self.store=Releases(self.ledger)
        with patch('publication.read_report', return_value=(0,None)):
            self.baseline=self.store.baseline(b'prior workbook')

    def ready(self, content=b'invoice', number='TEST-1', item='1'):
        with patch('intake.extract',return_value=proposal(number=number)):
            job=self.ledger.stage(source(item),content)
        self.ledger.publish_dev(job['id'],job['proposal_hash'],content,'dev:it-member')
        return job

    def test_wrong_workbook_and_abort_keep_prior_version(self):
        job=self.ready()
        with patch('publication.inspect_release',side_effect=ValueError('WORKBOOK_RELEASE_TOTAL')):
            with self.assertRaisesRegex(ValueError,'WORKBOOK_RELEASE_TOTAL'):
                self.store.prepare(self.baseline,job['id'],b'incomplete')
        with patch('publication.inspect_release',return_value={'positions':1,'addedNetCents':100}):
            release=self.store.prepare(self.baseline,job['id'],b'next workbook')
        self.assertEqual(self.store.current_workbook(),b'prior workbook')
        with self.ledger.connect() as conn:
            conn.execute("""CREATE TRIGGER reject_switch BEFORE UPDATE ON cost_release_pointer
                            BEGIN SELECT RAISE(ABORT,'test interruption'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError,'test interruption'):
            self.store.activate(release)
        self.assertEqual(self.store.current()['id'],self.baseline)
        self.assertEqual(self.store.current_workbook(),b'prior workbook')
        with self.ledger.connect() as conn:
            conn.execute('DROP TRIGGER reject_switch')
        self.assertTrue(self.store.activate(release))
        self.assertFalse(self.store.activate(release))
        self.assertEqual(self.store.current_workbook(),b'next workbook')

    def test_competing_releases_do_not_overwrite_the_current_version(self):
        first=self.ready()
        second_source=proposal(number='TEST-2',start='2026-02-01',end='2026-02-28')
        with patch('intake.extract',return_value=second_source):
            second=self.ledger.stage(source('2'),b'second file')
        self.ledger.publish_dev(second['id'],second['proposal_hash'],b'second file','dev:it-member')
        with patch('publication.inspect_release',return_value={'positions':1}):
            a=self.store.prepare(self.baseline,first['id'],b'revision A')
            b=self.store.prepare(self.baseline,second['id'],b'revision B')
        self.assertTrue(self.store.activate(a))
        with self.assertRaisesRegex(ValueError,'STALE_RELEASE'):
            self.store.activate(b)
        self.assertEqual(self.store.current_workbook(),b'revision A')
        with patch('publication.inspect_release',return_value={'positions':1}):
            rebuilt=self.store.prepare(a,second['id'],b'report including both revisions')
        self.assertTrue(self.store.activate(rebuilt))
        self.assertEqual(self.store.current_workbook(),b'report including both revisions')
        with self.assertRaisesRegex(ValueError,'RELEASE_ALREADY_PUBLISHED'):
            self.store.prepare(rebuilt,first['id'],b'duplicate approval')

    def test_a_receipt_requires_the_approved_complete_set(self):
        with patch('intake.extract',return_value=proposal()):
            pending=self.ledger.stage(source(),b'pending')
        with self.assertRaisesRegex(ValueError,'RELEASE_NOT_APPROVED'):
            self.store.prepare(self.baseline,pending['id'],b'candidate')
        self.assertEqual(self.store.current_workbook(),b'prior workbook')

    def test_legacy_unincluded_rows_remain_but_two_counted_rows_fail(self):
        check_counted_rows({('row',1):(0,),('row',2):(1,)},0)
        with self.assertRaisesRegex(ValueError,'WORKBOOK_DUPLICATE_COUNTED_ROW'):
            check_counted_rows({('row',1):(1,),('row',2):(1,)},0)
