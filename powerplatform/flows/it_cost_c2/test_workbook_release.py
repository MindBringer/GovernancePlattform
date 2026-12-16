"""Minimal synthetic OOXML fixture. No tenant identifiers or receipts."""
import base64
from datetime import date
from io import BytesIO
import unittest
from zipfile import ZipFile

from lxml import etree as xml
from workbook_release import NS, CH, SHEETS, TABLES, Template, render_report, extend, InvalidDecision


def fixture(mismatch=False):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        def add(path, node):
            archive.writestr("xl/"+path+".xml", xml.tostring(node))

        book = xml.Element(NS+"workbook")
        sheets = xml.SubElement(book, NS+"sheets")
        xml.SubElement(book, NS+"calcPr")
        for i, name in enumerate(SHEETS, 1):
            xml.SubElement(sheets, NS+"sheet", name=name)
            if i == 4 or i == 8:
                continue
            root = xml.Element(NS+"worksheet")
            xml.SubElement(root, NS+"dimension", ref="A1:S6")
            rows = xml.SubElement(root, NS+"sheetData")
            if i in TABLES:
                table, col = TABLES[i]
                add("tables/table"+str(i-1), xml.Element(NS+"table", name=table, ref="A5:"+col+"6"))
            for r in range(1, 34 if i == 1 else 7):
                row = xml.SubElement(rows, NS+"row", r=str(r))
                for col in "ABCDEFGHIJKLMNOPQRS":
                    address = col+str(r)
                    cell = xml.SubElement(row, NS+"c", r=address)
                    if i == 1 and col == "B" and 9 <= r <= 17:
                        xml.SubElement(cell, NS+"f").text = "SUMIFS(x,y,2026,z)"
                    if i == 1 and col == "I" and 6 <= r <= 17:
                        xml.SubElement(cell, NS+"f").text = f"SUMIFS(x,y,DATE(2026,{r-5},1))"
                    if i == 1 and col == "D" and r >= 29:
                        xml.SubElement(cell, NS+"f").text = f"ROUND(B{r}-C{r},2)"
                    if i == 3 and r == 6 and col in "BCDEFGHIJKLM":
                        xml.SubElement(cell, NS+"f").text = "SUMIFS(x,y,A6)"
                    if (i, address) in ((1, "A12"), (2, "G5"), (3, "H5")):
                        cell.set("t", "str")
                        xml.SubElement(cell, NS+"v").text = "Hardware"
                    else:
                        xml.SubElement(cell, NS+"v").text = "1" if mismatch and (i,address) == (1,"C30") else "0"
            add(f"worksheets/sheet{i}", root)
        add("workbook", book)
        add("sharedStrings", xml.Element(NS+"sst"))
        add("charts/chart1", xml.Element(CH+"chartSpace"))
    return data.getvalue()


def apply(raw, number="0123"):
    line = dict(number="1", start="2026-12-01", end="2027-01-31", category="Hardware",
                unit_cents=1100, net_cents=1100, months={"2026-12":501, "2027-01":599},
                quantity="1", tax_percent=19, recurrence="Einmalig", label="=text")
    packet = dict(source=dict(sha256="0"*64, url="https://example.test/1.pdf"),
                  proposal=dict(lines=[line], number=number, vendor="Test", date="2026-12-10",
                                net_cents=1100, gross_cents=1309))
    return render_report(dict(content=base64.b64encode(raw).decode(), name="IT-Kosten-Freigabe-test123.xlsx"),
                         packet, number+".pdf", date(2026, 12, 16))


class WorkbookTest(unittest.TestCase):
    def test_roundtrip_periods_and_duplicate(self):
        outcome = apply(fixture())
        data = base64.b64decode(outcome["content"])
        book = Template(data)
        self.assertEqual(outcome["checks"]["months"], 2)
        self.assertEqual(len(outcome["checks"]["newPeriods"]), 6)
        self.assertEqual(book.value(5,"E7"), "=text")
        self.assertIsNone(book.cells[5]["E7"].find(NS+"f"))
        self.assertEqual(book.value(1,"B12")*100, 501)
        self.assertEqual(book.value(3,"H7"), 11)
        self.assertEqual(book.value(2,"C10")*100, 599)
        self.assertEqual(book.value(1,"C30"), 11)
        self.assertIn("$J$7",book.cells[7]["F7"].findtext(NS+"f"))
        with self.assertRaisesRegex(InvalidDecision, "bereits"):
            apply(data, "123")

    def test_sharepoint_language_changes_only(self):
        from workbook_release import storage_digest, read_parts, verify_stored
        generated = apply(fixture())
        raw = base64.b64decode(generated["content"])
        request = dict(content=generated["content"], expectedStorageHash=generated["checks"]["storageHash"])
        self.assertEqual(verify_stored(request)["workbookHash"], generated["checks"]["workbookHash"])
        with self.assertRaises(InvalidDecision):
            verify_stored(dict(request, expectedStorageHash="a"*64))
        parts = read_parts(raw)
        parts["customXml/item1.xml"] = (b'<ct:contentTypeSchema ma:contentTypeName="Dokument" ma:versionID="'
                                        + b'0'*32 + b'"/>')
        digest = storage_digest(parts)
        stored = {**parts, "customXml/item1.xml":parts["customXml/item1.xml"].replace(
            b'Dokument', b'Document').replace(b'0'*32, b'1'*32), "[trash]/0010.dat":b"\xff"*4 + b"\0"*52}
        self.assertEqual(storage_digest(stored), digest)
        for key in ["xl/worksheets/sheet5.xml", "xl/workbook.xml", "customXml/item1.xml", "new.txt"]:
            self.assertNotEqual(storage_digest({**stored, key:stored.get(key,b"")+b"!"}), digest)
        with self.assertRaises(InvalidDecision):
            storage_digest({**stored, "[trash]/0010.dat":b"\xff"*4 + b"hidden"})


    def test_fail_closed_and_anchored_ranges(self):
        for raw in (b"not an xlsx", fixture(True)):
            with self.assertRaises(InvalidDecision):
                apply(raw)
        self.assertEqual(extend("SUM(Positionen!J6:J500)+500", "Positionen",500,503),
                         "SUM(Positionen!J6:J503)+500")
