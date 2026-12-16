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
const tick = () => new Promise(resolve => setImmediate(resolve));

function setup(access = true) {
  const { window } = new JSDOM('<main></main>', { url: site });
  const { document } = window;
  const modules = {
    './model': model, './dashboardModel': rules, './dashboard.module.scss': { default: {} },
    '@microsoft/sp-http': { SPHttpClient: { configurations: { v1: {} } } }
  };
  function load(name) {
    const source = readFileSync(new URL('../src/webparts/invoiceReview/' + name + '.ts', import.meta.url), 'utf8');
    const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
    const exports = {};
    runInNewContext(js, { window, document, URL, Error, TypeError, exports, require: key => modules[key] }, { timeout: 1000 });
    return exports;
  }
  const { ReviewClient } = load('reviewClient');
  const { renderDashboard } = load('dashboard');
  const calls = [];
  const data = [
    { Id: 105, Title: 'Shop <img src=x>', IntakeStatus: 'In Prüfung' },
    { Id: 104, Title: '[TEST] Privat', ReviewState: 'Offen' },
    ...Array.from({ length: 98 }, (_, i) => ({ Id: 103 - i, Title: 'Rechnung ' + i, ReleaseStatus: 'Veröffentlicht' }))
  ];
  const older = { Id: 1, Title: 'Älterer Fall', ReviewState: 'Freigabebereit' };
  const http = {
    async get(path) {
      let d;
      if (path.includes('RootFolder')) d = { EffectiveBasePermissions: { Low: access ? '3' : '1' },
        RootFolder: { ServerRelativeUrl: '/sites/Acceptance/Invoices' } };
      else if (path.includes('WorkbookPath')) d = { WorkbookPath: '/sites/Acceptance/Documents/verified.xlsx' };
      else d = { results: path.includes('$filter=') ? [older] : data };
      return { ok: true, json: async () => ({ d }) };
    },
    async post(path, config, options) {
      calls.push({ path, options });
      return calls.length === 1 ? { ok: true } : { ok: false, status: 409 };
    }
  };
  const client = new ReviewClient(http, site, id(1), id(2));
  renderDashboard(document.querySelector('main'), client, site, id(3), id(4));
  return { window, document, client, calls };
}

test('loads older cases, filters without injecting titles and links to the current workbook', async () => {
  const { document, client, calls } = setup(false);
  await tick();
  assert.equal(document.querySelector('button[data-group=open] strong').textContent, '2');
  assert.equal(document.querySelector('button[data-group=posted] strong').textContent, '98');
  assert.equal(document.querySelector('img'), null);
  assert.equal(document.querySelector('input[type=file]'), null);
  assert.ok(document.querySelector('a[href$="verified.xlsx?web=1"]'));
  const search = document.querySelector('input[type=search]');
  search.value = 'älterer';
  search.oninput();
  assert.ok(document.querySelector('a[href$="?fall=1"]'));
  assert.equal(document.querySelector('a[href$="?fall=105"]'), null);
  assert.equal((await client.cases(1)).at(-1).Id, 1);
  assert.equal(calls.length, 0);
});

test('multi-file upload only creates original files and reports conflicts individually', async () => {
  const { window, document, calls } = setup();
  await tick();
  const pdf = new window.File(['%PDF-fake'], "supplier's copy.pdf");
  const xml = new window.File(['<test/>'], 'b.xml');
  const input = document.querySelector('input[type=file]');
  Object.defineProperty(input, 'files', { value: [pdf, xml] });
  input.onchange();
  await tick();
  assert.equal(calls.length, 2);
  assert.equal(calls[0].options.body, pdf);
  assert.equal(calls[1].options.body, xml);
  assert.ok(calls.every(call => call.path.includes('%2FInvoices') && call.path.endsWith('overwrite=false)')));
  assert.match(document.body.textContent, /Eingegangen/);
  assert.match(document.body.textContent, /schon vorhanden/);
  assert.ok(!document.querySelector('button[disabled]'));
});
