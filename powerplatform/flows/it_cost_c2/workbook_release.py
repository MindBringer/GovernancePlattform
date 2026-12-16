"""In-memory writer for the eight-sheet IT cost template. Never accesses a drive."""
import base64
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from io import BytesIO
import re
from unicodedata import normalize
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree as xml

from portal_review import CONTRACT, InvalidDecision

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
CH = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
SHEETS = ["Übersicht", "Kostenperioden", "Rechnungsmonate", "Planbasis", "Positionen",
          "Monatszuordnung", "Belegprüfung", "Portal"]
TABLES = {2: ("KostenPerioden", "L"), 3: ("RechnungsMonate", "M"), 5: ("KostenPositionen", "S"),
          6: ("MonatsZuordnung", "J"), 7: ("BelegAbgleich", "M")}
MAX_FILE = CONTRACT["workbookRelease"]["maxWorkbookBytes"]


def require(condition, message="Die Excel-Vorlage oder ihre Kontrollwerte haben sich geändert."):
    if not condition:
        raise InvalidDecision(message)


def serial(day):
    return (date.fromisoformat(day) - date(1899, 12, 30)).days


def identity(value):
    text = " ".join(normalize("NFKC", str(value)).lower().split())
    return re.sub(r"^0+(?=\d)", "", text) if text.isdecimal() else text


def money(value):
    return Decimal(value) / 100


def cents(value):
    return int((Decimal(value) * 100).quantize(1, rounding=ROUND_HALF_UP))


def extend(formula, sheet, old, new):
    # Do not replace constants or references into other tables.
    return re.sub(r"((?:'" + sheet + "'|" + sheet + r")!\$?[A-S]\$?6:\$?[A-S]\$?)" + str(old) + r"\b",
                  lambda match: match[1] + str(new), formula)


def read_parts(raw):
    require(len(raw) <= MAX_FILE)
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        require(len(names) <= 200 and len(set(names)) == len(names))
        require(sum(i.file_size for i in archive.infolist()) <= 32_000_000)
        require(not any(re.search(r"externalLinks/|vbaProject|/embeddings/|\.\.", n, re.I) for n in names))
        return {name: archive.read(name) for name in names}


def storage_digest(parts):
    """Hash every package part, allowing only observed SharePoint locale stamps and zero padding."""
    digest = sha256()
    for path, body in sorted(parts.items()):
        if re.fullmatch(r"\[trash\]/\d{4}\.dat", path):
            require(body.startswith(b"\xff"*4) and not body[4:].strip(b"\0"))
            continue
        if path == "customXml/item1.xml" and b"<ct:contentTypeSchema " in body[:128]:
            for de, en in ((b'contentTypeName="Dokument"', b'contentTypeName="Document"'),
                           (b'contentTypeDescription="Ein neues Dokument erstellen."',
                            b'contentTypeDescription="Create a new document."'),
                           (b'displayName="Inhaltstyp"', b'displayName="Content Type"'),
                           (b'displayName="Titel"', b'displayName="Title"')):
                body = body.replace(b" ma:"+de, b" ma:"+en)
            body = re.sub(rb' ma:(fieldsID|versionID)="[a-f0-9]{32}"', rb' ma:\1="localized"', body)
        elif path == "customXml/itemProps1.xml":
            body = re.sub(rb'(<ds:datastoreItem ds:itemID=")\{[A-F0-9]{8}(?:-[A-F0-9]{4}){3}-[A-F0-9]{12}\}"',
                          rb'\1{generated}"', body)
        key = path.encode("utf-8")
        digest.update(len(key).to_bytes(4, "big") + key + sha256(body).digest())
    return digest.hexdigest()


def verify_stored(request):
    """Compare with the digest supplied by the preceding trusted render action."""
    try:
        raw = base64.b64decode(request["content"], validate=True)
        digest = storage_digest(read_parts(raw))
        require(digest == request["expectedStorageHash"], "Die gespeicherten Excel-Inhalte weichen ab.")
        return {"storageHash": digest, "workbookHash": sha256(raw).hexdigest()}
    except InvalidDecision:
        raise
    except Exception as exc:
        raise InvalidDecision("Die gespeicherte Excel-Datei ist nicht lesbar.") from exc



class Template:
    def parse(self, path):
        part = self.parts[path]
        require(b"<!DOCTYPE" not in part.upper())
        root = xml.fromstring(part, parser=xml.XMLParser(resolve_entities=False, no_network=True))
        self.changed[path] = root
        return root

    def __init__(self, raw):
        self.parts = read_parts(raw)
        self.changed = {}
        book = self.parse("xl/workbook.xml")
        require([node.get("name") for node in book.find(NS+"sheets")] == SHEETS)
        require("xl/calcChain.xml" not in self.parts)
        calc = book.find(NS+"calcPr")
        calc.set("fullCalcOnLoad", "1")
        calc.set("calcMode", "auto")
        strings = self.parse("xl/sharedStrings.xml")
        self.strings = ["".join(t.itertext()) for t in strings]
        self.data, self.cells, self.tables, self.last = {}, {}, {}, {}
        for i in (1, *TABLES):
            sheet = self.parse(f"xl/worksheets/sheet{i}.xml")
            self.data[i] = sheet.find(NS+"sheetData")
            self.cells[i] = {node.get("r"): node for node in self.data[i].iter(NS+"c")}
            if i == 1:
                continue
            table = self.parse(f"xl/tables/table{i-1}.xml")
            name, col = TABLES[i]
            match = re.fullmatch("A5:"+col+r"([1-9]\d{0,4})", table.get("ref", ""))
            require(match and table.get("name") == name)
            self.tables[i], self.last[i] = table, int(match[1])
            require(self.last[i] >= 6 and self.last[i] < 50000)
        self.controls()

    def value(self, sheet, address):
        cell = self.cells[sheet][address]
        value = cell.findtext(NS+"v")
        kind = cell.get("t")
        require(kind != "e")
        if kind == "s":
            return self.strings[int(value)]
        if kind == "inlineStr":
            return "".join(cell.find(NS+"is").itertext())
        if kind == "str":
            return value
        return Decimal(value)

    def set_number(self, sheet, address, amount):
        cell = self.cells[sheet][address]
        require(cell.get("t", "n") == "n")
        cell.find(NS+"v").text = str(amount)

    def add(self, sheet, address, change):
        if change:
            self.set_number(sheet, address, money(cents(self.value(sheet, address)) + change))

    def controls(self):
        for i, col, row in ((7, "H", 29), (7, "I", 30), (5, "P", 31), (6, "G", 32), (7, "G", 33)):
            data = [self.value(i, col+str(r)) for r in range(6, self.last[i]+1)]
            actual = sum(abs(v) > Decimal("0.03") for v in data) if row == 33 else sum(data)
            require(cents(actual) == cents(self.value(1, "B"+str(row))) == cents(self.value(1, "C"+str(row)))
                    and cents(self.value(1, "D"+str(row))) == 0
                    and self.cells[1]["D"+str(row)].findtext(NS+"f") == f"ROUND(B{row}-C{row},2)")
            if row == 33:
                require(actual == 0)

    def append(self, sheet, values):
        row = self.last[sheet] + 1
        table = self.tables[sheet]
        col = TABLES[sheet][1]
        data = self.data[sheet]
        require(len(values) == ord(col)-64)
        node = data.find(f"{NS}row[@r='{row}']")
        if node is None:
            require(int(data[-1].get("r")) < row)
            node = xml.SubElement(data, NS+"row", r=str(row))
            data.getparent().find(NS+"dimension").set("ref", f"A1:{col}{row}")
        else:
            require(all(len(c) == 0 for c in node))
            node.clear()
            node.set("r", str(row))
        for index, value in enumerate(values):
            letter = chr(index+65)
            address = letter+str(row)
            style = self.cells[sheet][letter+str(row-1)].get("s", "0")
            cell = xml.SubElement(node, NS+"c", r=address, s=style)
            self.cells[sheet][address] = cell
            if isinstance(value, tuple):
                formula, value = value
                xml.SubElement(cell, NS+"f").text = formula
                if isinstance(value, str):
                    cell.set("t", "str")
            elif isinstance(value, str):
                cell.set("t", "inlineStr")
                xml.SubElement(xml.SubElement(cell, NS+"is"), NS+"t").text = value
                continue
            xml.SubElement(cell, NS+"v").text = str(value)
        for tag in (table, table.find(NS+"autoFilter")):
            if tag is not None:
                tag.set("ref", f"A5:{col}{row}")
        self.last[sheet] = row

    def serialize(self):
        for path, root in self.changed.items():
            self.parts[path] = xml.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
        buffer = BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as result:
            for name, blob in self.parts.items():
                result.writestr(name, blob)
        return buffer.getvalue()


def append_invoice(book, packet, filename, asof):
    proposal = packet["proposal"]
    num = proposal["number"]
    require(identity(num) and not re.search(r"[~*?]", num+filename), "Dateiname oder Belegnummer ist nicht eindeutig.")
    for i in (5, 7):
        for r in range(6, book.last[i]+1):
            require(identity(book.value(i, "B"+str(r))) != identity(num) and
                    identity(book.value(i, ("C" if i == 5 else "A")+str(r))) != identity(filename),
                    "Der Beleg ist bereits in der Excel-Auswertung enthalten.")
    keyset = {identity(book.value(5, "A"+str(r))) for r in range(6, book.last[5]+1)}
    old = book.last.copy()
    changes = defaultdict(lambda: defaultdict(int))
    vendor, url = proposal["vendor"], packet["source"]["url"]
    month = serial(proposal["date"][:7]+"-01")
    net, gross = money(proposal["net_cents"]), money(proposal["gross_cents"])
    info = "Geprüfter Rechnungsbeleg."
    for line in proposal["lines"]:
        key = num+":"+line["number"].zfill(2)
        require(identity(key) not in keyset)
        keyset.add(identity(key))
        pos = book.last[5]+1
        cat = line["category"]
        price = money(line["net_cents"])
        require(sum(line["months"].values()) == line["net_cents"])
        book.append(5, [key, num, filename, vendor, line["label"], cat, line["recurrence"], Decimal(line["quantity"]),
                        money(line["unit_cents"]), price, line["tax_percent"], serial(line["start"]), serial(line["end"]),
                        serial(proposal["date"]), 1, (f"J{pos}*O{pos}", price), info, url, month])
        for period, amount in line["months"].items():
            y, m = period.split("-")
            q = y+" Q"+str((int(m)-1)//3+1)
            for k in (period, q, y):
                changes[k][cat] += amount
            row = book.last[6]+1
            weight = Decimal(amount)/line["net_cents"] if price else 0
            book.append(6, [key, serial(period+"-01"), weight, (f"Positionen!F{pos}", cat),
                            (f"ROUND(Positionen!J{pos}*C{row},2)", money(amount)), (f"Positionen!O{pos}", 1),
                            (f"E{row}*F{row}", money(amount)), num, int(y), q])
    pos_end = book.last[5]
    r = old[7]+1
    book.append(7, [filename, num, vendor, net, gross,
                    (f"SUMIFS(Positionen!$J$6:$J${pos_end},Positionen!$C$6:$C${pos_end},A{r})", net),
                    (f"ROUND(F{r}-D{r},2)", 0), 1, (f"D{r}*H{r}", net), info, url, month, (f"E{r}*H{r}", gross)])
    for i in (1, 2, 3, 6, 7):
        for cell in book.data[i].iter(NS+"f"):
            if not cell.text or "!" not in cell.text:
                continue
            for source in (5, 6, 7):
                if SHEETS[source-1]+"!" in cell.text or SHEETS[source-1]+"'!" in cell.text:
                    cell.text = extend(cell.text, SHEETS[source-1], old[source], book.last[source])
    added = update_reports(book, changes, month, net, gross, proposal)
    for address in ("A6", "B30", "C30", "B31", "C31", "B32", "C32"):
        book.add(1, address, proposal["net_cents"])
    book.add(1, "B6", proposal["gross_cents"])
    for address in ("B29", "C29"):
        book.add(1, address, 100)
    count = int(book.value(1, "C29"))
    title = book.cells[1]["A3"]
    for child in list(title):
        title.remove(child)
    title.set("t", "inlineStr")
    xml.SubElement(xml.SubElement(title, NS+"is"), NS+"t").text = (
        f"Stand {asof:%d.%m.%Y} · {count} Belegdateien · Auswertung nach Leistungszeitraum · Euro netto")
    return added


def update_reports(book, changes, month, net, gross, proposal):
    end = book.last[6]
    added = []
    for period, delta in changes.items():
        rows = [r for r in range(6, book.last[2]+1) if str(book.value(2, "A"+str(r))) == period]
        require(len(rows) <= 1)
        if not rows:
            added.append(period)
            i = book.last[2]+1
            if len(period) == 4:
                kind, col, selector = "Jahr", "I", period
            elif " Q" in period:
                kind, col, selector = "Quartal", "J", '"'+period+'"'
            else:
                kind, col, selector = "Monat", "B", str(serial(period+"-01"))
            book.append(2, [period, kind, (f"SUM(D{i}:L{i})", 0)] + [
                (f"SUMIFS(Monatszuordnung!$G$6:$G${end},Monatszuordnung!${col}$6:${col}${end},{selector},"
                 f"Monatszuordnung!$D$6:$D${end},{c}$5)", 0) for c in "DEFGHIJKL"])
            rows = [i]
        r = rows[0]
        require(set(delta) <= {book.value(2, c+"5") for c in "DEFGHIJKL"})
        for c in "DEFGHIJKL":
            book.add(2, c+str(r), delta.get(book.value(2, c+"5"), 0))
        book.add(2, "C"+str(r), sum(delta.values()))
        require(cents(book.value(2, "C"+str(r))) == sum(cents(book.value(2, c+str(r))) for c in "DEFGHIJKL"))
    billing = [r for r in range(6, book.last[3]+1) if book.value(3, "A"+str(r)) == month]
    if not billing:
        r = book.last[3]+1
        formulas = [book.cells[3][c+str(r-1)].findtext(NS+"f") for c in "BCDEFGHIJKLM"]
        require(all(f and f"A{r-1}" in f for f in formulas))
        book.append(3, [month]+[(f.replace(f"A{r-1}", f"A{r}"), 0) for f in formulas])
        billing = [r]
    require(len(billing) == 1)
    row = str(billing[0])
    book.add(3, "B"+row, 100)
    book.add(3, "C"+row, cents(net))
    book.add(3, "D"+row, cents(gross))
    for c in "EFGHIJKLM":
        book.add(3, c+row, sum(line["net_cents"] for line in proposal["lines"] if line["category"] == book.value(3, c+"5")))
    for r in range(9, 18):
        formula = book.cells[1]["B"+str(r)].findtext(NS+"f")
        year = re.search(r",(\d{4}),", formula)[1]
        amount = changes.get(year, {}).get(book.value(1, "A"+str(r)), 0)
        book.add(1, "B"+str(r), amount)
        book.add(1, "B18", amount)
    chart = book.parse("xl/charts/chart1.xml")
    for r in range(6, 18):
        address = "I"+str(r)
        match = re.search(r"DATE\((\d{4}),(\d+),1\)", book.cells[1][address].findtext(NS+"f"))
        amount = sum(changes.get(f"{match[1]}-{int(match[2]):02}", {}).values())
        book.add(1, address, amount)
        point = chart.find(f".//{CH}val/{CH}numRef/{CH}numCache/{CH}pt[@idx='{r-6}']/{CH}v")
        if point is not None:
            point.text = str(book.value(1, address))
    return added


def render_report(request, packet, filename, asof):
    try:
        name = request["name"]
        require(re.fullmatch(r"IT-Kosten-Freigabe-[A-Za-z0-9-]{6,80}\.xlsx", name))
        raw = base64.b64decode(request["content"], validate=True)
        book = Template(raw)
        before = book.last.copy()
        added = append_invoice(book, packet, filename, asof)
        output = book.serialize()
        saved = Template(output)
        proposal = packet["proposal"]
        require(saved.last[7] == before[7]+1 and saved.last[5]-before[5] == len(proposal["lines"])
                and saved.last[6]-before[6] == sum(len(row["months"]) for row in proposal["lines"]))
        require(saved.value(7, "B"+str(saved.last[7])) == proposal["number"])
        checks = {"state":"verified", "invoice":proposal["number"], "netCents":proposal["net_cents"],
                  "positions":saved.last[5]-before[5], "months":saved.last[6]-before[6], "newPeriods":added,
                  "sourceHash":packet["source"]["sha256"], "reportName":name,
                  "storageHash":storage_digest(saved.parts),
                  "workbookHash":sha256(output).hexdigest(), "baselineHash":sha256(raw).hexdigest()}
        return {"checks":checks, "content":base64.b64encode(output).decode("ascii")}
    except InvalidDecision:
        raise
    except Exception as exc:
        raise InvalidDecision("Die Excel-Kopie konnte nicht eindeutig geprüft werden.") from exc
