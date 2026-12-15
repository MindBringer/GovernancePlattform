import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import ts from 'typescript';

const script = new URL('../../../powerplatform/flows/it_cost_c2/Append-CostRelease.osts.ts', import.meta.url);
const source = ts.transpileModule(readFileSync(script, 'utf8'), {
  compilerOptions: { target: ts.ScriptTarget.ES2020 }
}).outputText;
const alreadyRecorded = runInNewContext(source + '\nalreadyRecorded', {}, { timeout: 1000 });

test('workbook blocks padded numbers even if only one business table contains the invoice', () => {
  const positions = [['12345678:000001', 12345678]];
  const invoices = [['older.pdf', '0012345678']];
  assert.equal(alreadyRecorded('0012345678', 'new.pdf', positions, []), true);
  assert.equal(alreadyRecorded('12345678', 'new.pdf', [], invoices), true);
  assert.equal(alreadyRecorded('12345679', 'new.pdf', positions, invoices), false);
  assert.equal(alreadyRecorded('12345679', 'older.pdf', [], invoices), true);
  assert.equal(alreadyRecorded('00012-A', 'new.pdf', [], [['a.pdf', '12-A']]), false);
  assert.equal(alreadyRecorded('123456789012345679', 'new.pdf', [], [['a.pdf', '123456789012345678']]), false);
});
