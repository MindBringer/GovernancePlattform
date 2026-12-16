import assert from 'node:assert/strict';
import test from 'node:test';
import { bucket, requestedCase, status, uploadPath, workbookLink } from '../lib/webparts/invoiceReview/dashboardModel.js';

const site = 'https://example.sharepoint.com/sites/Acceptance';

test('publication takes priority, older open cases stay actionable and a confirmed copy is closed', () => {
  for (const [state, expected] of [['Abgelehnt','closed'], ['Dublette','closed'], ['Kein Rechnungsbeleg','closed'],
    ['Dublette prüfen','open'], ['Freigabebereit','open'], ['Offen','open'], ['Wird übernommen','pending'],
    ['Vorgemerkt','pending'], ['Übernahmefehler','failed'], ['Veröffentlicht','posted']]) {
    const row = { ReviewState: 'Offen', IntakeStatus: 'In Prüfung', ReleaseStatus: state };
    assert.equal(bucket(row), expected);
    assert.equal(status(row), state);
    assert.equal(bucket({ ReviewState: state }), expected);
  }
  assert.equal(bucket({}), 'open');
});

test('direct navigation never silently substitutes a different case', () => {
  assert.equal(requestedCase('?fall=501'), 501);
  assert.equal(requestedCase('?web=1'), undefined);
  for (const key of ['0', 'x', '-1', '1234567890123', '1%20or%202', '']) {
    assert.throws(() => requestedCase('?fall=' + key));
  }
});

test('the verified pointer only opens a workbook on this site', () => {
  const valid = '/sites/Acceptance/Dokumente/Übersicht 2.xlsx';
  assert.equal(workbookLink(site, valid), site + '/Dokumente/%C3%9Cbersicht%202.xlsx?web=1');
  for (const path of ['//example.org/file.xlsx', '/sites/Acceptance2/a.xlsx', '/sites/Acceptance/../a.xlsx',
    '/sites/Acceptance/%2e%2e/a.xlsx', '/sites/Acceptance/a.pdf', '/sites/Acceptance/x.xlsx?redirect=1', undefined]) {
    assert.equal(workbookLink(site, path), undefined);
  }
});

test('PDF and XML uploads use the site library, escape names and never replace files', () => {
  const path = uploadPath(site, "O'Neil #1.PDF", 33554432);
  assert.ok(path.startsWith(site + '/_api/web/'));
  assert.ok(path.includes('%2Fsites%2FAcceptance%2FInvoices'));
  assert.ok(path.includes("decodedUrl='O%27%27Neil%20%231.PDF',overwrite=false"));
  assert.ok(uploadPath(site, 'rechnung.xml', 2097152).endsWith('overwrite=false)'));
  for (const [name, size] of [['.pdf',1], ['a.pdf',0], ['a.pdf',33554433], ['b.xml',2097153],
    ['../a.pdf',1], ['a%2f.pdf',1], ['a\nb.pdf',1], ['a.pdf.exe',1], ['a\\b.xml',1], ['a.doc',1]]) {
    assert.throws(() => uploadPath(site, name, size));
  }
});
