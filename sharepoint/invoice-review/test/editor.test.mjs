import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { JSDOM } from 'jsdom';
import ts from 'typescript';
import * as model from '../lib/webparts/invoiceReview/model.js';
import * as rules from '../lib/webparts/invoiceReview/dashboardModel.js';

const site = 'https://example.sharepoint.com/sites/Acceptance';
const id = n => '00000000-0000-0000-0000-' + String(n).padStart(12, '0');
const files = file => readFileSync(new URL('../src/webparts/invoiceReview/' + file, import.meta.url), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
async function until(condition, message) {
  const end = performance.now() + 3000;
  while (!condition()) {
    if (performance.now() >= end) assert.fail(message);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
}
const version = 'b'.repeat(64);
const tag = '"' + id(7) + ',2"';

function setup(allowed = true, stale = false) {
  const { window } = new JSDOM('<main></main>', { url: site });
  const { document, HTMLDialogElement } = window;
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  const modules = {
    './model': model, './dashboardModel': rules, './dashboard.module.scss': { default: {} },
    './InvoiceReviewWebPart.module.scss': { default: {} },
    './costChoices.json': { default: JSON.parse(files('costChoices.json')) },
    '@microsoft/sp-http': { SPHttpClient: { configurations: { v1: {} } } },
    '@microsoft/sp-webpart-base': { BaseClientSideWebPart: class {} }, '@microsoft/sp-property-pane': {}
  };
  function load(name) {
    const js = ts.transpileModule(files(name + '.ts'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
    const exports = {};
    runInNewContext(js, {
      window, document, URL, URLSearchParams, Error, TypeError, exports, require: key => modules[key],
      setTimeout, clearTimeout, HTMLInputElement: window.HTMLInputElement, HTMLSelectElement: window.HTMLSelectElement, Option: window.Option
    }, { timeout: 1000 });
    return exports;
  }
  modules['./reviewClient'] = load('reviewClient');
  modules['./dashboard'] = load('dashboard');
  const app = new (load('InvoiceReviewWebPart').default)();
  const calls = [];
  const row = { Id: 41, Title: 'Eingang', ReviewState: 'Offen', __metadata: { etag: '"2"' },
    SourceInvoice: { Url: site + '/Invoices/Example.pdf' } };
  const http = {
    async get(path) {
      let d;
      if (path.includes('/items(41)?')) d = stale ? { ...row, __metadata: { etag: '"3"' } } : row;
      else if (path.includes('ListItemEntityTypeFullName')) d = { ListItemEntityTypeFullName: 'SP.Data.RequestsListItem' };
      else if (path.includes('RootFolder')) d = {};
      else if (path.includes('EffectiveBasePermissions')) d = { EffectiveBasePermissions: { Low: allowed ? '3' : '1' } };
      else if (path.includes('WorkbookPath')) d = {};
      else if (path.includes('ResultMessage')) d = { results: [{ Id: calls.length, ResultState: 'Gespeichert' }] };
      else d = { results: [row] };
      return { ok: true, headers: new Headers({ ETag: tag }), json: async () => ({ d }) };
    },
    async post(path, config, options) {
      assert.ok(path.includes(id(2)));
      const entry = JSON.parse(options.body);
      calls.push(entry);
      if (entry.Decision === 'retry') row.InvoiceDraft = JSON.stringify({ version, invoice: { net_cents: 1500 }, lines: [{ label: 'Test' }],
        issues: [{ field: 'invoice.vendor', message: 'Lieferant fehlt', code: 'MISSING_FIELD' }] });
      return { ok: true, json: async () => ({ d: { Id: calls.length } }) };
    }
  };
  app.domElement = document.querySelector('main');
  app.context = { spHttpClient: http, pageContext: { web: { absoluteUrl: site } } };
  app.properties = { dashboard: true, reviewListId: id(1), decisionListId: id(2), invoiceListId: id(3), pointerListId: id(4) };
  app.render();
  const find = name => [...document.querySelectorAll('button')].find(el => el.textContent === name);
  return { window, document, calls, find };
}
test('legacy draft opens inside the dashboard, uses the single-item HTTP tag and accepts an explicit correction + approval', async () => {
  const { window, document, calls, find } = setup();
  await tick();
  find('Zur Bearbeitung').click();
  await tick();
  assert.ok(document.querySelector('dialog[open] iframe'));
  assert.ok(!find('Freigeben'));
  find('Vorschlag aufbereiten').click();
  await until(() => calls.length > 0 && find('Freigeben'), 'The prepared draft did not open');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].ExpectedVersion, tag);
  assert.equal(calls[0].Decision, 'retry');
  const input = document.querySelector('dialog input[aria-invalid]');
  assert.equal(input.disabled, false);
  assert.ok([...document.querySelectorAll('dialog input')].some(item => item.value === '15,00'));
  input.value = 'Beispiel GmbH';
  input.dispatchEvent(new window.Event('input'));
  find('Speichern und freigeben').click();
  await until(() => calls.length >= 2, 'The approval was not submitted');
  assert.equal(calls.length, 2);
  assert.equal(calls[1].Decision, 'approve');
  assert.equal(calls[1].ExpectedVersion, version);
  assert.equal(JSON.parse(calls[1].Changes).invoice.vendor,'Beispiel GmbH');
  find('Zurück zum Dashboard').click();
  assert.equal(document.querySelector('dialog'), null);
});
test('no write for stale or read-only legacy cases', async () => {
  for (const allowed of [true, false]) {
    const { document, calls, find } = setup(allowed,true);
    await tick();
    find('Zur Bearbeitung').click();
    await tick();
    if (allowed) {
      find('Vorschlag aufbereiten').click();
      await tick();
      assert.match(document.body.textContent, /inzwischen geändert/);
    } else assert.equal(find('Vorschlag aufbereiten'),undefined);
    assert.equal(calls.length,0);
  }
});
