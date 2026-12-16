import assert from 'node:assert/strict';
import test from 'node:test';
import { asDraft, duplicateReview, failureTag, makeDecision, parseMoney, portalUrl, retryVersion } from '../lib/webparts/invoiceReview/model.js';

const site = 'https://example.sharepoint.com/sites/Acceptance';
const version = 'a'.repeat(64);

test('a confirmed booking links to a same-site invoice and needs just a rejection reason', async () => {
  const url = site + '/Invoices/archived.pdf';
  const draft = asDraft({ Id: 2, Title: 'Invoice', InvoiceDraft: JSON.stringify({
    version, document: 'invoice', invoice: { number: '0012345678' }, lines: [],
    issues: [{ code: 'BOOKED_COPY', field: '', message: 'Im Bestand' }], booking: { number: '12345678', url }
  }) });
  const prior = duplicateReview(site, draft);
  assert.equal(prior.href, url);
  const decision = await makeDecision(2, version, 'reject', { reason: prior.reason });
  assert.equal(decision.Decision, 'reject');
  assert.deepEqual(JSON.parse(decision.Changes), { reason: prior.reason });
  assert.match(prior.reason, /12345678/);
  assert.equal(duplicateReview(site, { ...draft, issues: [] }), undefined);
  assert.equal(duplicateReview(site, { ...draft, booking: { number: '12345678', url: 'https://other.invalid/i.pdf' } }), undefined);
});

test('one click builds a bound, replayable request without accepting an actor', async () => {
  const submitted = await makeDecision(16, version, 'approve', {});
  assert.equal(submitted.ReviewCaseId, 16);
  assert.equal(submitted.ExpectedVersion, version);
  assert.equal(submitted.Decision, 'approve');
  assert.equal('actor' in submitted, false);
  assert.equal(submitted.RequestKey, (await makeDecision(16, version, 'approve', {})).RequestKey);
  assert.notEqual(submitted.RequestKey, (await makeDecision(16, version, 'approve', { invoice: { net_cents: 500 } })).RequestKey);
  await assert.rejects(makeDecision(16, 'stale', 'approve', {}));
});

test('a legacy case can be recovered against its SharePoint version', async () => {
  const etag = '"32"';
  const binding = retryVersion({ Id: 2, Title: 'Invoice', __metadata: { etag } });
  assert.equal(binding, etag);
  const retry = await makeDecision(2, binding, 'retry', {});
  assert.equal(retry.ExpectedVersion, etag);
  await assert.rejects(makeDecision(2, binding, 'approve', {}));
  assert.equal(retryVersion({ Id: 2, Title: 'Invoice', __metadata: { etag: '*' } }), undefined);
});

test('preview stays within the authenticated SharePoint site', () => {
  assert.equal(portalUrl(site, 'javascript:alert(1)'), undefined);
  assert.equal(portalUrl(site, 'https://foreign.example.org/bill.pdf'), undefined);
  assert.equal(portalUrl(site, 'https://example.sharepoint.com/sites/Other/bill.pdf'), undefined);
  assert.equal(portalUrl(site, site + '/Invoices/bill.pdf'), site + '/Invoices/bill.pdf');
  assert.equal(portalUrl(site, site + '/_layouts/15/embed.aspx?UniqueId=bad', true), undefined);
  assert.ok(portalUrl(site, site + '/_layouts/15/embed.aspx?UniqueId=aaaabbbb-cccc-dddd-eeee-123456789000', true));
});

test('editable data keeps cents and leaves technical packet data out of the review model', () => {
  const draft = asDraft({ Id: 2, Title: 'Invoice', InvoiceDraft: JSON.stringify({
    version, document: 'invoice', invoice: { net_cents: 1999, arbitrary: 'unsafe' },
    lines: [{ label: 'Testleistung', net_cents: 1999, months: { '2026-11': 1999 } }],
    issues: [], evidence: { 'invoice.net_cents': 'XML' }
  }) });
  assert.equal(draft.invoice.net_cents, 1999);
  assert.equal(draft.lines[0].months, undefined);
  assert.equal(draft.invoice.arbitrary, undefined);
  assert.equal(parseMoney('19,99'), 1999);
  assert.equal(parseMoney('-0,09'), -9);
  assert.equal(parseMoney(' 0,00 '), 0);
  assert.equal(parseMoney('9,989'), undefined);
});

test('two clicks on one error converge while a subsequent error can restart the same approved job', async () => {
  const item = { Id: 41, ReleaseStatus: 'Übernahmefehler', ReviewState: 'Freigabebereit',
    ProposalVersion: 'b'.repeat(64), __metadata: { etag: '"5"' },
    InvoiceDraft: JSON.stringify({ version, invoice: {}, issues: [], lines: [] }) };
  const again = row => makeDecision(41, version, 'retry', {}, failureTag(row, version));
  const first = await again(item);
  assert.deepEqual(first, await again(item));
  const next = await again({ ...item, __metadata: { etag: '"7"' } });
  assert.notEqual(first.RequestKey, next.RequestKey);
  assert.notEqual(first.RequestKey, (await makeDecision(41, version, 'retry', {})).RequestKey);
  assert.equal(first.ExpectedVersion, next.ExpectedVersion);
  assert.equal(next.Changes, '{}');
  for (const change of [{ ReleaseStatus: 'Vorgemerkt' }, { ReleaseStatus: 'Veröffentlicht' },
    { ReviewState: 'Abgelehnt' }, { InvoiceDraft: '' }, { ActiveRequest: 'busy' },
    { ProposalVersion: '' }, { __metadata: { etag: '*' } }, { __metadata: undefined }]) {
    assert.throws(() => failureTag({ ...item, ...change }, version));
  }
  await assert.rejects(makeDecision(41, version, 'approve', {}, '"5"'));
  await assert.rejects(makeDecision(41, version, 'retry', { reason: 'edit' }, '"5"'));
});
