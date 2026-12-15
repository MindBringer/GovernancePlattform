interface CostLine {
  number: string;
  label: string;
  category: string;
  recurrence: string;
  quantity: string;
  unit_cents: number;
  net_cents: number;
  tax_percent: number;
  start: string;
  end: string;
  months: { [month: string]: number };
}

interface CostRelease {
  proposal: {
    number: string; vendor: string; date: string; currency: string;
    net_cents: number; tax_cents: number; gross_cents: number; lines: CostLine[];
  };
  source: { url: string; sha256: string };
  filename: string;
  asOfDate: string;
}

type Value = string | number | boolean;

function invoiceIdentity(value: Value): string {
  const text = String(value).normalize("NFKC").trim().toLowerCase().replace(/\s+/g, " ");
  return /^\d+$/.test(text) ? text.replace(/^0+(?=\d)/, "") : text;
}

function alreadyRecorded(number: string, filename: string, positions: Value[][], invoices: Value[][]): boolean {
  const id = invoiceIdentity(number);
  return !id || positions.some(row => invoiceIdentity(row[1]) === id) ||
    invoices.some(row => row[0] === filename || invoiceIdentity(row[1]) === id);
}

interface ReportingPeriod {
  key: string;
  level: "Jahr" | "Quartal" | "Monat";
  sourceColumn: "I" | "J" | "B";
  criterion: string;
  increment: number;
}

function monthDate(value: string): number {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) throw new Error("Ungültiges Datum");
  const millis = Date.parse(value + "T00:00:00Z");
  if (!Number.isFinite(millis) || new Date(millis).toISOString().slice(0, 10) !== value) {
    throw new Error("Ungültiges Datum");
  }
  return millis / 86400000 + 25569;
}

function activeEnd(table: ExcelScript.Table): number {
  const range = table.getRange();
  return range.getRowIndex() + range.getRowCount();
}

function checkedTable(sheet: ExcelScript.Worksheet, name: string, columns: number): ExcelScript.Table {
  const table = sheet.getTable(name);
  if (!table || table.getRange().getColumnCount() !== columns || table.getRange().getRowIndex() !== 4) {
    throw new Error("Vorlage stimmt nicht mit Tabelle " + name + " überein");
  }
  return table;
}

function extendLinks(sheet: ExcelScript.Worksheet, bounds: [string, number, number][]): void {
  const area = sheet.getUsedRange(true);
  if (!area) return;
  const formulas = area.getFormulas();
  const firstRow = area.getRowIndex();
  const firstColumn = area.getColumnIndex();
  const lastColumn = formulas[0]?.length ?? 0;
  const replacements = bounds.map(([name, last, end]) => ({
    pattern: new RegExp("((?:'" + name + "'|" + name + ")!\\$?[A-S]\\$?6:\\$?[A-S]\\$?)" + last + "\\b", "g"),
    end,
  }));
  for (let col = 0; col < lastColumn; col++) {
    let first = -1;
    let block: string[][] = [];
    for (let row = 0; row <= formulas.length; row++) {
      const prior = row < formulas.length ? formulas[row][col] : "";
      let next = prior;
      if (typeof prior === "string" && prior.startsWith("=")) {
        for (const { pattern, end } of replacements) {
          next = next.replace(pattern, (_all, prefix: string) => prefix + end);
        }
      }
      if (prior !== next) {
        if (first < 0) first = row;
        block.push([next]);
      } else if (first >= 0) {
        sheet.getRangeByIndexes(firstRow + first, firstColumn + col, block.length, 1).setFormulas(block);
        first = -1;
        block = [];
      }
    }
  }
}

function cents(value: Value): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new Error("Auswertung enthält eine fehlende Summe");
  return Math.round(value * 100);
}

function recordPeriodTotals(expected: Map<string, ReportingPeriod>, month: string, amount: number): void {
  const year = month.slice(0, 4);
  const quarter = year + " Q" + Math.ceil(Number(month.slice(5)) / 3);
  const code: ReportingPeriod[] = [
    { key: year, level: "Jahr", sourceColumn: "I", criterion: year, increment: amount },
    { key: quarter, level: "Quartal", sourceColumn: "J", criterion: '"' + quarter + '"', increment: amount },
    { key: month, level: "Monat", sourceColumn: "B", criterion: String(monthDate(month + "-01")), increment: amount },
  ];
  for (const period of code) {
    const prior = expected.get(period.key);
    if (prior) {
      prior.increment += amount;
    } else {
      expected.set(period.key, period);
    }
  }
}

function periodTotals(table: ExcelScript.Table, affected: Map<string, ReportingPeriod>): Map<string, number> {
  const result = new Map<string, number>();
  for (const row of table.getRangeBetweenHeaderAndTotal().getValues()) {
    const period = affected.get(String(row[0]));
    if (period && row[1] === period.level) {
      if (result.has(period.key)) throw new Error("Kostenperiode ist mehrfach vorhanden: " + period.key);
      result.set(period.key, cents(row[2]));
    }
  }
  return result;
}

function appendPeriods(
  table: ExcelScript.Table, sheet: ExcelScript.Worksheet, missing: ReportingPeriod[], monthEnd: number,
): void {
  if (!missing.length) return;
  const firstRow = activeEnd(table) + 1;
  const lastRow = firstRow + missing.length - 1;
  table.addRows(-1, missing.map(period => [period.key, period.level, "", "", "", "", "", "", "", "", "", ""]));
  sheet.getRange("C" + firstRow + ":L" + lastRow).setFormulas(missing.map((period, index) => {
    const row = firstRow + index;
    const selector = "Monatszuordnung!$" + period.sourceColumn + "$6:$" + period.sourceColumn + "$" + monthEnd;
    const formulas = ["=SUM(D" + row + ":L" + row + ")"];
    for (const category of "DEFGHIJKL") {
      formulas.push("=SUMIFS(Monatszuordnung!$G$6:$G$" + monthEnd + "," + selector + "," + period.criterion +
        ",Monatszuordnung!$D$6:$D$" + monthEnd + "," + category + "$5)");
    }
    return formulas;
  }));
  sheet.getRange("C" + firstRow + ":L" + lastRow).setNumberFormat("#,##0.00");
}

function main(workbook: ExcelScript.Workbook, approvedCase: string): string {
  if (!/^IT-Kosten-Freigabe-.+\.xlsx$/i.test(workbook.getName())) {
    throw new Error("Für die Erstellung ist eine Freigabekopie erforderlich");
  }
  const batch = JSON.parse(approvedCase) as CostRelease;
  const { proposal, source, filename, asOfDate } = batch;
  const amounts = [proposal.net_cents, proposal.tax_cents, proposal.gross_cents];
  if (!filename || !proposal.number || !proposal.vendor || proposal.currency !== "EUR" || !/^https:\/\//.test(source.url)
      || !/^[a-f0-9]{64}$/i.test(source.sha256) || !amounts.every(amount => Number.isSafeInteger(amount))
      || proposal.net_cents + proposal.tax_cents !== proposal.gross_cents || !proposal.lines.length) {
    throw new Error("Unvollständiger Belegvorschlag");
  }
  monthDate(asOfDate);
  const invoiceMonth = monthDate(proposal.date.slice(0, 7) + "-01");
  const positionSheet = workbook.getWorksheet("Positionen");
  const monthSheet = workbook.getWorksheet("Monatszuordnung");
  const invoiceSheet = workbook.getWorksheet("Belegprüfung");
  const billMonthSheet = workbook.getWorksheet("Rechnungsmonate");
  const periodSheet = workbook.getWorksheet("Kostenperioden");
  const summary = workbook.getWorksheet("Übersicht");
  const positions = checkedTable(positionSheet, "KostenPositionen", 19);
  const months = checkedTable(monthSheet, "MonatsZuordnung", 10);
  const invoices = checkedTable(invoiceSheet, "BelegAbgleich", 13);
  const invoiceMonths = checkedTable(billMonthSheet, "RechnungsMonate", 13);
  const periods = checkedTable(periodSheet, "KostenPerioden", 12);
  const posEnd = activeEnd(positions);
  const monEnd = activeEnd(months);
  const invEnd = activeEnd(invoices);
  const keys = new Set<string>();
  const positionsToAdd: Value[][] = [];
  const monthsToAdd: Value[][] = [];
  const affectedPeriods = new Map<string, ReportingPeriod>();
  let total = 0;
  for (const line of proposal.lines) {
    const key = proposal.number + ":" + line.number.padStart(2, "0");
    const monthValues = Object.entries(line.months);
    const firstMonth = line.start.slice(0, 7);
    const lastMonth = line.end.slice(0, 7);
    if (!line.label || !line.category || !line.recurrence || keys.has(key) || !Number.isSafeInteger(line.net_cents)
        || !Number.isSafeInteger(line.unit_cents) || !Number.isFinite(Number(line.quantity)) || !monthValues.length
        || monthDate(line.start) > monthDate(line.end)
        || monthValues.some(([month, amount]) => !/^\d{4}-(0[1-9]|1[0-2])$/.test(month)
          || month < firstMonth || month > lastMonth || !Number.isSafeInteger(amount))
        || monthValues.reduce((sum, entry) => sum + entry[1], 0) !== line.net_cents) {
      throw new Error("Positionsdaten oder Leistungsperioden sind unvollständig");
    }
    keys.add(key);
    total += line.net_cents;
    positionsToAdd.push([key, proposal.number, filename, proposal.vendor, line.label, line.category, line.recurrence,
      Number(line.quantity), line.unit_cents / 100, line.net_cents / 100, line.tax_percent, monthDate(line.start),
      monthDate(line.end), monthDate(proposal.date), 1, "", "Geprüfter Rechnungsbeleg.", source.url, invoiceMonth]);
    for (const [month, amount] of monthValues) {
      const year = Number(month.slice(0, 4));
      const quarter = Math.ceil(Number(month.slice(5)) / 3);
      monthsToAdd.push([key, monthDate(month + "-01"), line.net_cents === 0 ? 0 : amount / line.net_cents,
        "", "", "", "", proposal.number, year, year + " Q" + quarter]);
      recordPeriodTotals(affectedPeriods, month, amount);
    }
  }
  if (total !== proposal.net_cents) throw new Error("Positionssumme weicht vom Beleg ab");
  const existingPositions = positions.getRangeBetweenHeaderAndTotal().getValues();
  if (existingPositions.some(row => keys.has(String(row[0]))) ||
      alreadyRecorded(proposal.number, filename, existingPositions, invoices.getRangeBetweenHeaderAndTotal().getValues())) {
    throw new Error("Beleg oder Positionsschlüssel bereits erfasst");
  }
  if (!summary.getRange("D29:D33").getValues().every(row => cents(row[0]) === 0)) {
    throw new Error("Vorheriger Stand ist nicht abgeglichen");
  }
  const previousCount = summary.getRange("C29").getValue();
  if (typeof previousCount !== "number" || !Number.isSafeInteger(previousCount)) throw new Error("Belegzahl fehlt");
  const expectedTotals = summary.getRange("C30:C32").getValues().map(row => [((cents(row[0]) + total) / 100)]);
  const previousPeriods = periodTotals(periods, affectedPeriods);
  const missingPeriods = Array.from(affectedPeriods.values()).filter(period => !previousPeriods.has(period.key));
  const newPosEnd = posEnd + positionsToAdd.length;
  const newMonEnd = monEnd + monthsToAdd.length;
  const newInvEnd = invEnd + 1;
  const bounds: [string, number, number][] = [["Positionen", posEnd, newPosEnd], ["Monatszuordnung", monEnd, newMonEnd],
    ["Belegprüfung", invEnd, newInvEnd]];
  for (const sheet of [monthSheet, invoiceSheet, billMonthSheet, periodSheet, summary]) extendLinks(sheet, bounds);
  appendPeriods(periods, periodSheet, missingPeriods, newMonEnd);
  positions.addRows(-1, positionsToAdd);
  positionSheet.getRange("L" + (posEnd + 1) + ":N" + newPosEnd).setNumberFormat("dd.mm.yyyy");
  positionSheet.getRange("S" + (posEnd + 1) + ":S" + newPosEnd).setNumberFormat("mmm yyyy");
  positionSheet.getRange("P" + (posEnd + 1) + ":P" + newPosEnd).setFormulas(positionsToAdd.map((_, i) => {
    const row = posEnd + i + 1;
    return ["=J" + row + "*O" + row];
  }));
  months.addRows(-1, monthsToAdd);
  monthSheet.getRange("B" + (monEnd + 1) + ":B" + newMonEnd).setNumberFormat("mmm yyyy");
  monthSheet.getRange("D" + (monEnd + 1) + ":G" + newMonEnd).setFormulas(monthsToAdd.map((_, i) => {
    const row = monEnd + i + 1;
    const match = "MATCH(A" + row + ",Positionen!A$6:A$" + newPosEnd + ",0)";
    return ["=INDEX(Positionen!F$6:F$" + newPosEnd + "," + match + ")",
      "=ROUND(INDEX(Positionen!J$6:J$" + newPosEnd + "," + match + ")*C" + row + ",2)",
      "=INDEX(Positionen!O$6:O$" + newPosEnd + "," + match + ")", "=E" + row + "*F" + row];
  }));
  invoices.addRows(-1, [[filename, proposal.number, proposal.vendor, total / 100, proposal.gross_cents / 100,
    "", "", 1, "", "Geprüfter Rechnungsbeleg.", source.url, invoiceMonth, ""]]);
  invoiceSheet.getRange("L" + newInvEnd).setNumberFormat("mmm yyyy");
  invoiceSheet.getRange("F" + newInvEnd + ":G" + newInvEnd).setFormulas([[
    "=SUMIFS(Positionen!J$6:J$" + newPosEnd + ",Positionen!C$6:C$" + newPosEnd + ",A" + newInvEnd + ")",
    "=ROUND(D" + newInvEnd + "-F" + newInvEnd + ",2)"]]);
  invoiceSheet.getRange("I" + newInvEnd).setFormula("=SUMIFS(Positionen!P$6:P$" + newPosEnd + ",Positionen!C$6:C$" +
    newPosEnd + ",A" + newInvEnd + ")*H" + newInvEnd);
  invoiceSheet.getRange("M" + newInvEnd).setFormula("=IF(I" + newInvEnd + "=D" + newInvEnd + ",E" + newInvEnd + ",ROUND(I" + newInvEnd + "*1.19,2))");
  if (!invoiceMonths.getRangeBetweenHeaderAndTotal().getValues().some(row => row[0] === invoiceMonth)) {
    const prev = activeEnd(invoiceMonths);
    invoiceMonths.addRows(-1, [[invoiceMonth, "", "", "", "", "", "", "", "", "", "", "", ""]]);
    billMonthSheet.getRange("A" + (prev + 1)).setNumberFormat("mmm yyyy");
    billMonthSheet.getRange("B" + (prev + 1) + ":M" + (prev + 1))
      .copyFrom(billMonthSheet.getRange("B" + prev + ":M" + prev), ExcelScript.RangeCopyType.formulas);
  }
  summary.getRange("C29").setValue(previousCount + 1);
  summary.getRange("C30:C32").setValues(expectedTotals);
  const [year, month, day] = asOfDate.split("-");
  summary.getRange("A3").setValue("Stand " + day + "." + month + "." + year + " · " + (previousCount + 1) +
    " Belegdateien · Auswertung nach Leistungszeitraum · Euro netto");
  workbook.getApplication().calculate(ExcelScript.CalculationType.full);
  const updatedPeriods = periodTotals(periods, affectedPeriods);
  if (Array.from(affectedPeriods.values()).some(period =>
    updatedPeriods.get(period.key) !== (previousPeriods.get(period.key) ?? 0) + period.increment)) {
    throw new Error("Monats-, Quartals- oder Jahressumme stimmt nicht mit den freigegebenen Positionen überein");
  }
  if (!summary.getRange("D29:D33").getValues().every(row => cents(row[0]) === 0) ||
      cents(invoiceSheet.getRange("I" + newInvEnd).getValue()) !== total ||
      cents(invoiceSheet.getRange("M" + newInvEnd).getValue()) !== proposal.gross_cents) {
    throw new Error("Freigabekopie hat den Abgleich nicht bestanden");
  }
  return JSON.stringify({ state: "verified", invoice: proposal.number, netCents: total, positions: positionsToAdd.length,
    months: monthsToAdd.length, newPeriods: missingPeriods.map(period => period.key),
    sourceHash: source.sha256, reportName: workbook.getName() });
}
