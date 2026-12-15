"""Bound the invoice proposal to a stable, read-only SharePoint inventory."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import hashlib
from io import BytesIO
import re
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import ParseError

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from graph_read import ReadDenied, ReadFailed
from invoice import norm, telekom
from portal_extract import read_original, structured, visible_signature
from portal_review import Inventory, InvalidDecision, bind, decimal_value, normalize_number, source_identity

INVOICE_FIELDS = ("FileLeafRef", "Title", "VendorName", "InvoiceDate", "OrderDetails", "DueDate", "AmountDue", "_UIVersionString", "ContentType")
COST_FIELDS = ("Title", "field_2", "field_3", "field_4", "field_7", "field_8", "field_9", "field_10",
               "field_11", "field_12", "field_13", "field_14", "field_15")
INVOICE_SUFFIXES = (".pdf", ".xml")


@dataclass(frozen=True)
class Scope:
    site_url: str
    site_id: str
    invoices_id: str
    costs_id: str
    library_path: str
    buyers: tuple[str, ...]

    def validate(self):
        site = urlsplit(self.site_url)
        if (site.scheme != "https" or site.hostname != site.netloc or not site.hostname.endswith(".sharepoint.com")
                or not self.library_path.startswith(site.path.rstrip("/") + "/")
                or not self.buyers or any(not isinstance(value,str) or len(value.strip()) < 4 for value in self.buyers)):
            raise ValueError("Invalid invoice site configuration")


def get_item_id(file):
    value = file.get("sharepointIds", {}).get("listItemId")
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d*", value):
        raise ReadFailed("Drive record missing its list item identity")
    return int(value)


def version_rows(items):
    return {item: (row.get("eTag"), row["fields"].get("_UIVersionString"), row.get("lastModifiedDateTime"))
            for item, row in items.items()}


def original_fingerprints(content, depth=0, keys=None):
    """Read attachment fingerprints without producing text or collecting financial data."""
    if keys is None:
        keys = set()
    h = hashlib.sha256(content).hexdigest()
    if h in keys:
        return keys
    if depth > 3 or len(keys) >= 30:
        raise ValueError("Archive attachment limit exceeded")
    if not content.startswith(b"%PDF-"):
        if content.lstrip().startswith((b"<", b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
            if structured(content):
                keys.add(h)
        return keys
    keys.add(h)
    reader = PdfReader(BytesIO(content), strict=False)
    if reader.is_encrypted or len(reader.pages) > 100:
        raise ValueError("Archive cannot be inspected completely")
    attachments = list(reader.root_object.get("/AF", []))
    for page in reader.pages:
        attachments.extend(page.get("/AF", []))
        for ref in page.get("/Annots", []):
            annot = ref.get_object()
            if annot.get("/Subtype") == "/FileAttachment" and annot.get("/FS"):
                attachments.append(annot["/FS"])
    for spec in (ref.get_object() for ref in attachments):
        streams = spec.get("/EF")
        if streams:
            for entry in streams.get_object().values():
                original_fingerprints(entry.get_object().get_data(), depth + 1, keys)
    for attachment in reader.attachment_list:
        original_fingerprints(attachment.content, depth + 1, keys)
    return keys


def vendor_match(left, right):
    left, right = norm(left or ""), norm(right or "")
    if not left or not right:
        return False
    if any(key in left and key in right for key in ("wendmax", "telekom deutschland", "nts apollo", "amazon business")):
        return True
    return left == right


def day_from_column(value):
    if not isinstance(value, str):
        return ""
    try:
        from zoneinfo import ZoneInfo
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo:
            parsed = parsed.astimezone(ZoneInfo("Europe/Berlin"))
        return parsed.date().isoformat()
    except ValueError:
        return ""


def number_matches(invoice, costs):
    number = normalize_number(invoice.get("number"))
    if not number:
        return []
    return [row["fields"] for row in costs.values() if
            number == normalize_number(row["fields"].get("field_14"))
            and (not row["fields"].get("field_2") or vendor_match(invoice.get("vendor"), row["fields"]["field_2"]))]


def original_link(fields):
    link = fields.get("field_15")
    return unquote(link.get("Url") or "") if isinstance(link, dict) else ""


def linked_booking(draft, invoices, costs, files):
    """Require one older, linked source and the complete multiset of posted amounts and service dates."""
    if not draft.get("printedKey") or draft.get("document") != "invoice":
        return None
    invoice = draft["invoice"]
    rows = number_matches(invoice, costs)
    if not rows or len(rows) != len(draft["lines"]):
        return None
    links = {original_link(row) for row in rows}
    if len(links) != 1 or "" in links:
        return None
    candidates = [i for i, file in files.items() if i < draft["source"]["item"]
                  and unquote(file.get("webUrl") or "") in links]
    if len(candidates) != 1:
        return None
    item = candidates[0]
    original = invoices[str(item)]["fields"]
    if (norm(original.get("VendorName") or "") != norm(invoice["vendor"])
            or day_from_column(original.get("InvoiceDate")) != invoice["date"]
            or decimal_value(original.get("AmountDue"), 2) != Decimal(invoice["gross_cents"]) / 100
            or any(norm(row.get("field_2") or "") != norm(invoice["vendor"])
                   or day_from_column(row.get("field_13")) != invoice["date"] for row in rows)):
        return None
    actual = Counter((day_from_column(row.get("field_11")), day_from_column(row.get("field_12")),
                      decimal_value(row.get("field_7"), 2), decimal_value(row.get("field_8"), 3),
                      decimal_value(row.get("field_9"), 2), decimal_value(row.get("field_10"), 2)) for row in rows)
    expected = Counter((row["start"], row["end"], Decimal(row["net_cents"]) / 100,
                        decimal_value(row["quantity"], 3), Decimal(row["unit_cents"]) / 100,
                        decimal_value(row["tax_percent"], 2)) for row in draft["lines"])
    if actual != expected or any(None in values for values in expected):
        return None
    return item


@dataclass(frozen=True)
class Snapshot:
    source: dict
    draft: dict
    invoice_rows: dict
    cost_rows: dict
    earlier_originals: frozenset
    complete: bool

    def match(self, current):
        invoice = current["invoice"]
        number = normalize_number(invoice.get("number"))
        vendor = invoice.get("vendor")
        possible_number = bool(number_matches(invoice, self.cost_rows))
        if number and not possible_number:
            # Show identity collisions already present in Invoices, even if the workbook row is missing.
            for item_id, row in self.invoice_rows.items():
                f = row["fields"]
                if int(item_id) == self.source["item"] or not vendor_match(vendor, f.get("VendorName")):
                    continue
                tokens = re.findall(r"[A-Z0-9][A-Z0-9.-]{3,}", (f.get("Title", "") + " " + f.get("FileLeafRef", "")).upper())
                if any(number == normalize_number(token.removesuffix(".PDF").removesuffix(".XML")) for token in tokens):
                    possible_number = True
                    break
        overlap = False
        for line in current["lines"]:
            start, end = line.get("start"), line.get("end")
            if not isinstance(start, str) or not isinstance(end, str) or not line.get("label"):
                continue
            if line.get("recurrence") in (None, "Einmalig"):
                continue
            for row in self.cost_rows.values():
                f = row["fields"]
                same_scope = (line.get("component") and f.get("field_3") == line["component"] or
                              norm(f.get("Title") or "") == norm(line["label"]))
                old_start, old_end = day_from_column(f.get("field_11")), day_from_column(f.get("field_12"))
                if (same_scope and vendor_match(vendor, f.get("field_2")) and old_start and old_end
                        and max(start, old_start) <= min(end, old_end)):
                    overlap = True
                    break
            if overlap:
                break
        exact = self.source["sha256"] in self.earlier_originals or current["originalHash"] in self.earlier_originals
        return Inventory(self.complete, exact, possible_number, overlap, self.draft.get("booking"))


def collect(graph, scope, item_id):
    scope.validate()
    if type(item_id) is not int or item_id < 1:
        raise ValueError("Invalid file item ID")
    denied = []
    try:
        invoices, _ = graph.list_rows(scope.site_id, scope.invoices_id, INVOICE_FIELDS)
    except ReadDenied:
        denied.append("Rechnungsbibliothek")
    try:
        costs, _ = graph.list_rows(scope.site_id, scope.costs_id, COST_FIELDS)
    except ReadDenied:
        denied.append("Kostenpositionen")
    if denied:
        raise InvalidDecision("SharePoint verweigert den Lesezugriff auf " + " und ".join(denied) +
                              " (HTTP 403). Die Listenrechte der Anwendungsidentität prüfen.")
    drive_id = graph.library_id(scope.site_id, scope.invoices_id)
    drive_rows, cursor = graph.drive_files(drive_id)

    files = {}
    for entry in drive_rows.values():
        if isinstance(entry.get("file"), dict) and not entry.get("deleted"):
            index = get_item_id(entry)
            if index in files:
                raise ReadFailed("Repeated invoice file item")
            files[index] = entry
    library_file_ids = {
        int(key) for key, row in invoices.items()
        if row["fields"].get("FileLeafRef") and "folder" not in str(row["fields"].get("ContentType", "")).casefold()
    }
    if library_file_ids != set(files) or item_id not in files:
        raise ReadFailed("The invoice inventory changed before processing")
    file = files[item_id]
    if not file["name"].lower().endswith(INVOICE_SUFFIXES):
        raise InvalidDecision("Erwartet wird eine PDF- oder XML-Rechnung.")
    digest, data = graph.read_file(drive_id, file, keep_bytes=True)
    source = source_identity({
        "item": item_id, "version": invoices[str(item_id)]["fields"].get("_UIVersionString"),
        "sha256": digest, "url": file.get("webUrl"),
    }, scope.site_url, scope.library_path)
    draft = read_original(data, source, scope.buyers)
    candidate = linked_booking(draft, invoices, costs, files)

    def ancestor(entry):
        digest, archive = graph.read_file(drive_id, entry, keep_bytes=True)
        try:
            keys = {digest, *original_fingerprints(archive)}
        except (PdfReadError, ParseError, TypeError, KeyError, ValueError, UnicodeError, OSError):
            # Its outer content can still establish an exact duplicate.
            return {digest}, False, None
        booking = None
        if candidate is not None and get_item_id(entry) == candidate:
            try:
                reader = PdfReader(BytesIO(archive), strict=False)
                printed = telekom([page.extract_text(extraction_mode="layout") or "" for page in reader.pages])
                if visible_signature(printed) == draft["printedKey"]:
                    booking = {"url": entry["webUrl"], "number": printed["number"]}
            except (PdfReadError, ValueError, KeyError, IndexError, TypeError, OSError):
                pass  # The number match alone still blocks publication.
        return keys, True, booking

    history = [older for older_id, older in files.items() if older_id < item_id
               and older.get("name", "").lower().endswith(INVOICE_SUFFIXES)]
    fingerprints, complete = set(), True
    with ThreadPoolExecutor(max_workers=4) as pool:
        for ancestors, inspected, booking in pool.map(ancestor, history):
            complete = complete and inspected
            fingerprints.update(ancestors)
            if booking:
                draft = bind({**draft, "booking": booking})
    if graph.drive_files(drive_id, cursor)[0] or version_rows(invoices) != version_rows(
        graph.list_rows(scope.site_id, scope.invoices_id, INVOICE_FIELDS)[0]
    ) or version_rows(costs) != version_rows(graph.list_rows(scope.site_id, scope.costs_id, COST_FIELDS)[0]):
        raise ReadFailed("The invoice inventory changed during processing")
    return Snapshot(source, draft, invoices, costs, frozenset(fingerprints), complete)
