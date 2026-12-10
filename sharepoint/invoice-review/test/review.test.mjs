import assert from 'node:assert/strict';
import test from 'node:test';
import { asDraft, makeDecision, parseMoney, portalUrl, retryVersion } from '../lib/webparts/invoiceReview/model.js';

const site = 'https://example.sharepoint.com/sites/Acceptance';
const version = 'a'.repeat(64);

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
