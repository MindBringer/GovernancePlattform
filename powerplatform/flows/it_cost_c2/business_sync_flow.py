"""Add the SharePoint write and verification stage to an authorized Excel release."""

from copy import deepcopy
from dataclasses import dataclass
import json

from manual_release_flow import action, all_of, condition, item_path, list_path, literal, native


@dataclass(frozen=True)
class SharePointTargets:
    invoice_list: str
    invoice_entity: str
    position_list: str
    position_entity: str
    components: tuple[str, ...]
    categories: tuple[str, ...]
    recurrences: tuple[str, ...]
    pointer_entity: str = "SP.Data.ITKostenVeroeffentlichungListItem"
    review_list: str | None = None


SOURCE = "outputs('Prepare_SharePoint_Packet')?['source']"
PROPOSAL = "outputs('Prepare_SharePoint_Packet')?['proposal']"
NUMBER = PROPOSAL + "?['number']"
VENDOR = PROPOSAL + "?['vendor']"
RESERVATION = "outputs('Reserve_SharePoint_Manifest')"
RESERVED = "body('Read_Reserved_Pointer')?['d']"
SOURCE_RECORD = "body('Read_SharePoint_Invoice')?['d']"
EXPECTED = "body('Build_SharePoint_Positions')"
LOCK_PREFIX = "GP-COST-SYNC:"
RAN = ["Succeeded", "Failed", "TimedOut", "Skipped"]


def as_json(value):
    return f"json({literal(json.dumps(value, ensure_ascii=False, separators=(',', ':')))})"


def entity(name):
    return {"__metadata": {"type": name}}


def property_expression(base, data):
    for name, value in data.items():
        base = f"setProperty({base},{literal(name)},{value})"
    return base


def sets_after(node, **requirements):
    node["runAfter"] = requirements
    return node


def inputs_for_positions(targets):
    row = "item()"
    category = row + "?['category']"
    cadence = row + "?['recurrence']"
    component = row + "?['component']"
    supports = as_json(targets.components)
    apollo = (
        f"if(equals({category},'Wartung'),'NTS Apollo - Wartung',"
        f"if(equals({category},'Lizenzkosten'),'NTS Apollo - Lizenz',"
        f"if(equals({category},'Dienstleistung'),'NTS Apollo - Dienstleistung',null)))"
    )
    known_component = (
        f"if(contains({supports},coalesce({component},'')),{component},"
        f"if(contains(toLower({VENDOR}),'rldatix'),'RLDatix',"
        f"if(contains(toLower({VENDOR}),'nts apollo'),{apollo},"
        f"if(contains({supports},{VENDOR}),{VENDOR},null))))"
    )
    net = f"div(float({row}?['net_cents']),100.0)"
    month_count = f"add(sub(mul(int(substring({row}?['end'],0,4)),12),mul(int(substring({row}?['start'],0,4)),12)),add(sub(int(substring({row}?['end'],5,2)),int(substring({row}?['start'],5,2))),1))"
    columns = {
        "Title": f"@{row}?['label']",
        "field_1": f"@concat({NUMBER},':',formatNumber(int({row}?['number']),'00','en-US'))",
        "field_2": "@" + VENDOR,
        "field_3": "@" + known_component,
        "field_4": "@" + category,
        "field_5": f"@if(equals({cadence},'Einmalig'),'Einmalig',if(contains(createArray('Mengenabhängig','Variabel'),{cadence}),'Variabel','Wiederkehrend'))",
        "field_6": "@" + cadence,
        "field_7": "@" + net,
        "field_8": f"@float({row}?['quantity'])",
        "field_9": f"@div(float({row}?['unit_cents']),100.0)",
        "field_10": f"@float({row}?['tax_percent'])",
        "field_11": f"@concat({row}?['start'],'T12:00:00Z')",
        "field_12": f"@concat({row}?['end'],'T12:00:00Z')",
        "field_13": f"@concat({PROPOSAL}?['date'],'T12:00:00Z')",
        "field_14": "@" + NUMBER,
        "field_15": {"__metadata": {"type": "SP.FieldUrlValue"}, "Url": "@" + SOURCE + "?['url']",
                     "Description": "Originalrechnung öffnen"},
        "field_16": "@outputs('Prepare_SharePoint_File_Name')",
        "field_17": f"@if(equals({cadence},'Einmalig'),null,div({net},float({month_count})))",
        "field_18": "Nein",
        "field_19": "Vertragsbezogene Planbasis separat bestätigen.",
        "field_20": f"@substring({PROPOSAL}?['date'],0,7)",
        "field_21": f"@substring({row}?['start'],0,7)",
        "field_22": f"@int(substring({row}?['start'],0,4))",
        "field_23": "Aus freigegebenem Rechnungsbeleg übernommen.",
    }
    return {**entity(targets.position_entity), **columns}


def position_snapshot():
    """Compare persisted values in the representations returned by SharePoint."""
    result = {}
    scales = {"field_7": "0.00", "field_8": "0.000", "field_9": "0.00", "field_10": "0.00", "field_17": "0.000000"}
    for name in ("Title", *("field_" + str(i) for i in range(1, 24))):
        item = f"item()?['{name}']"
        if name in {"field_11", "field_12", "field_13"}:
            item = f"substring(concat(coalesce({item},''),'          '),0,10)"
        if name == "field_15":
            item += "?['Url']"
        if name in scales:
            item = f"if(equals({item},null),'',formatNumber(float(coalesce({item},0)),{literal(scales[name])},'en-US'))"
        result[name] = f"@string(coalesce({item},''))"
    return result


def row_set(action_name):
    return f"coalesce(body('{action_name}')?['d']?['results'],json('[]'))"


def select(name, predecessor, source, mapping):
    return action(name, "Select", predecessor, inputs={"from": "@" + source, "select": mapping})


def not_empty_etag(expression):
    return f"not(or(empty({expression}),equals({expression},'*')))"


def cancel(name, message):
    return action(name, "Terminate", inputs={"runStatus": "Failed", "runError": {"code": name, "message": message}})


def invoice_matches(row):
    due = PROPOSAL + "?['due']"
    return all_of(
        f"equals(int(coalesce({row}?['Id'],0)),int({SOURCE}?['item']))",
        f"not(empty({row}?['Title']))", f"equals({row}?['VendorName'],{VENDOR})",
        f"equals(substring(concat(coalesce({row}?['InvoiceDate'],''),'          '),0,10),{PROPOSAL}?['date'])",
        f"equals(formatNumber(float(coalesce({row}?['AmountDue'],-999999999)),'0.00','en-US'),formatNumber(div(float({PROPOSAL}?['gross_cents']),100.0),'0.00','en-US'))",
        f"contains(coalesce({row}?['OrderDetails'],''),concat('Rechnungsnummer: ',{NUMBER}))",
        f"or(empty({due}),equals(substring(concat(coalesce({row}?['DueDate'],''),'          '),0,10),{due}))",
    )


def business_scope(http, targets, source_item, source_fields, cost_query):
    expected = "body('Build_SharePoint_Position_Snapshot')"
    existing = "body('Existing_SharePoint_Position_Snapshot')"
    batch = "batch_GPCost"
    changeset = "changeset_GPCost"
    br = "decodeUriComponent('%0D%0A')"
    site = http["inputs"]["parameters"]["dataset"]
    endpoint = site.rstrip("/") + "/" + list_path(targets.position_list) + "/items"
    part_header = [
        "--" + changeset, "Content-Type: application/http", "Content-Transfer-Encoding: binary", "",
        f"POST {endpoint} HTTP/1.1", "Content-Type: application/json;odata=verbose; charset=utf-8", "",
    ]
    part = f"@concat(join({as_json(part_header)},{br}),{br},string(item()),{br})"
    batch_header = ["--" + batch, f"Content-Type: multipart/mixed; boundary={changeset}", ""]
    batch_end = ["--" + changeset + "--", "--" + batch + "--", ""]
    batch_body = (
        f"@concat(join({as_json(batch_header)},{br}),{br},join(body('Encode_SharePoint_Change_Set'),''),"
        f"join({as_json(batch_end)},{br}))"
    )
    add_rows = native(http, "Create_SharePoint_Position_Batch", "_api/$batch", method="POST", body=batch_body)
    add_rows["inputs"]["parameters"]["parameters/headers"] = "@" + as_json({"Content-Type": f"multipart/mixed; boundary={batch}"})
    add_rows["inputs"]["retryPolicy"] = {"type": "none"}
    write_changes = condition("SharePoint_Positions_Are_Missing", "Encode_SharePoint_Change_Set",
                              "greater(length(body('Find_Missing_SharePoint_Positions')),0)", {})
    write_changes["actions"] = {"Create_SharePoint_Position_Batch": add_rows}

    scope = {
        "Read_SharePoint_Invoice": native(http, "Read_SharePoint_Invoice", source_fields),
        "Read_Previous_SharePoint_Positions": native(http, "Read_Previous_SharePoint_Positions", cost_query, "Read_SharePoint_Invoice"),
        "Read_Existing_SharePoint_Position_Keys": select("Read_Existing_SharePoint_Position_Keys",
            "Read_Previous_SharePoint_Positions", row_set("Read_Previous_SharePoint_Positions"), "@item()?['field_1']"),
        "Existing_SharePoint_Position_Snapshot": select("Existing_SharePoint_Position_Snapshot",
            "Read_Existing_SharePoint_Position_Keys", row_set("Read_Previous_SharePoint_Positions"), position_snapshot()),
    }
    source_etag = "outputs('Read_SharePoint_Invoice')?['headers']?['ETag']"
    old_etag = "outputs('Read_Source_Before_Commit')?['headers']?['ETag']"
    same_source = all_of(
        f"equals(int(coalesce({SOURCE_RECORD}?['Id'],0)),int({SOURCE}?['item']))",
        f"equals({SOURCE_RECORD}?['OData__UIVersionString'],body('Read_Source_Before_Commit')?['d']?['OData__UIVersionString'])",
        f"equals({source_etag},{old_etag})", not_empty_etag(source_etag),
    )
    rows_match = f"equals(length(intersection({existing},{expected})),length({existing}))"
    before = condition("Verify_SharePoint_Preconditions", "Existing_SharePoint_Position_Snapshot", all_of(same_source, rows_match), {})
    before["actions"] = {
        "Find_Missing_SharePoint_Positions": action("Find_Missing_SharePoint_Positions", "Query",
            inputs={"from": "@" + EXPECTED, "where": "@not(contains(body('Read_Existing_SharePoint_Position_Keys'),item()?['field_1']))"}),
        "Encode_SharePoint_Change_Set": select("Encode_SharePoint_Change_Set", "Find_Missing_SharePoint_Positions",
            "body('Find_Missing_SharePoint_Positions')", part),
        "SharePoint_Positions_Are_Missing": write_changes,
        "Read_Written_SharePoint_Positions": sets_after(native(http, "Read_Written_SharePoint_Positions", cost_query),
                                                       SharePoint_Positions_Are_Missing=RAN[:3]),
        "Written_SharePoint_Position_Snapshot": select("Written_SharePoint_Position_Snapshot",
            "Read_Written_SharePoint_Positions", row_set("Read_Written_SharePoint_Positions"), position_snapshot()),
    }
    actual = "body('Written_SharePoint_Position_Snapshot')"
    matched = f"equals(length(intersection({actual},{expected})),length({expected}))"
    checked = condition("Verify_SharePoint_Positions", "Written_SharePoint_Position_Snapshot",
                        all_of(matched, f"equals(length({actual}),length({expected}))"), {})
    due = PROPOSAL + "?['due']"
    ref = f"concat('Rechnungsnummer: ',{NUMBER})"
    notes = f"coalesce({SOURCE_RECORD}?['OrderDetails'],'')"
    metadata = property_expression(as_json(entity(targets.invoice_entity)), {
        "Title": f"if(empty({SOURCE_RECORD}?['Title']),concat({VENDOR},' · Rechnung ',{NUMBER}),{SOURCE_RECORD}?['Title'])",
        "VendorName": VENDOR,
        "InvoiceDate": f"concat({PROPOSAL}?['date'],'T12:00:00Z')",
        "AmountDue": f"div(float({PROPOSAL}?['gross_cents']),100.0)",
        "OrderDetails": f"if(contains({notes},{ref}),{notes},concat({notes},if(empty({notes}),'',decodeUriComponent('%0A')),{ref}))",
    })
    metadata = f"@string(if(empty({due}),{metadata},setProperty({metadata},'DueDate',concat({due},'T12:00:00Z'))))"
    missing_metadata = condition("SharePoint_Metadata_Changed", None, f"not({invoice_matches(SOURCE_RECORD)})", {})
    missing_metadata["actions"] = {
        "Write_SharePoint_Invoice": native(http, "Write_SharePoint_Invoice", source_item, method="POST", body=metadata, etag=source_etag),
    }
    checked["actions"] = {
        "SharePoint_Metadata_Changed": missing_metadata,
        "Read_Persisted_SharePoint_Invoice": sets_after(native(http, "Read_Persisted_SharePoint_Invoice", source_fields),
                                                       SharePoint_Metadata_Changed=RAN[:3]),
    }
    before["actions"]["Verify_SharePoint_Positions"] = checked
    scope["Verify_SharePoint_Preconditions"] = before
    return scope


def extend(template, targets, *, manual, fixture_packet=None):
    """Return a candidate that moves the Excel pointer only after all three targets verify."""
    candidate = deepcopy(template)
    actions = candidate["definition"]["actions"]
    switch = actions["Switch_Active_Pointer"]
    if switch["runAfter"] != {"Build_Release_Manifest": ["Succeeded"]}:
        raise ValueError("Unexpected Excel publication boundary")
    http = actions["Read_Active_Pointer"]
    pointer_uri = switch["inputs"]["parameters"]["parameters/uri"]
    pointer_get = http["inputs"]["parameters"]["parameters/uri"]
    previous_manifest = "body('Read_Active_Pointer')?['d']?['Manifest']"
    pointer_etag = "outputs('Read_Active_Pointer')?['headers']?['ETag']"
    lease_etag = "outputs('Read_Reserved_Pointer')?['headers']?['ETag']"
    packet = "body('Validate_Manual_Proposal')?['packet']" if manual else "json(body('Read_Review_Case')?['d']?['ProposalData'])"
    if fixture_packet:
        if targets.review_list is not None:
            raise ValueError("Fixture packets are restricted to isolated stages")
        packet = fixture_packet
    invoice_id = SOURCE + "?['item']"
    invoice_fields = "Id,Title,VendorName,InvoiceDate,DueDate,AmountDue,OrderDetails,OData__UIVersionString"
    source_item = item_path(targets.invoice_list, invoice_id)
    source_fields = item_path(targets.invoice_list, invoice_id, invoice_fields)
    quote = "decodeUriComponent('%27')"
    cost_fields = "Id,Title," + ",".join("field_" + str(i) for i in range(1, 24))
    cost_query = (
        f"@concat({literal(list_path(targets.position_list)+'/items?$select='+cost_fields+'&$top=101&$filter=')},"
        f"uriComponent(concat('field_14 eq ',{quote},replace({NUMBER},{quote},concat({quote},{quote})),{quote})))"
    )
    base = as_json(entity(targets.pointer_entity))
    lock_body = f"@string(setProperty({base},'Manifest',{RESERVATION}))"
    restore = f"@string(setProperty({base},'Manifest',{previous_manifest}))"

    actions.update({
        "Prepare_SharePoint_Packet": action("Prepare_SharePoint_Packet", "Compose", "Build_Release_Manifest", inputs="@" + packet),
        "Prepare_SharePoint_File_Name": action("Prepare_SharePoint_File_Name", "Compose", "Prepare_SharePoint_Packet",
            inputs=f"@decodeUriComponent(last(split(first(split({SOURCE}?['url'],'?')),'/')))"),
        "Find_Invalid_SharePoint_Lines": action("Find_Invalid_SharePoint_Lines", "Query", "Prepare_SharePoint_File_Name",
            inputs={"from": "@" + PROPOSAL + "?['lines']", "where": "@or("
                    f"not(contains({as_json(targets.categories)},item()?['category'])),"
                    f"not(contains({as_json(targets.recurrences)},item()?['recurrence'])))"}),
        "Build_SharePoint_Positions": select("Build_SharePoint_Positions", "Find_Invalid_SharePoint_Lines",
            PROPOSAL + "?['lines']", inputs_for_positions(targets)),
        "Build_SharePoint_Position_Snapshot": select("Build_SharePoint_Position_Snapshot", "Build_SharePoint_Positions",
            EXPECTED, position_snapshot()),
        "Verify_SharePoint_Ready": condition("Verify_SharePoint_Ready", "Build_SharePoint_Position_Snapshot", all_of(
            "equals(length(body('Find_Invalid_SharePoint_Lines')),0)",
            f"greater(length({EXPECTED}),0)", f"lessOrEquals(length({EXPECTED}),100)",
            f"equals(length(union(body('Build_SharePoint_Position_Snapshot'),body('Build_SharePoint_Position_Snapshot'))),length({EXPECTED}))",
            f"not(startsWith(coalesce({previous_manifest},''),{literal(LOCK_PREFIX)}))", not_empty_etag(pointer_etag)),
            {"SharePoint_Not_Ready": cancel("SharePoint_Not_Ready", "SharePoint-Kategorien oder parallele Veröffentlichung prüfen.")}),
        "Reserve_SharePoint_Manifest": action("Reserve_SharePoint_Manifest", "Compose", "Verify_SharePoint_Ready",
                                               inputs=f"@concat({literal(LOCK_PREFIX)},workflow()?['run']?['name'])"),
        "Reserve_Release_Pointer": native(http, "Reserve_Release_Pointer", pointer_uri, "Reserve_SharePoint_Manifest",
                                          "POST", lock_body, pointer_etag),
        "Read_Reserved_Pointer": sets_after(native(http, "Read_Reserved_Pointer", pointer_get), Reserve_Release_Pointer=RAN[:3]),
        "Verify_Reserved_Pointer": condition("Verify_Reserved_Pointer", "Read_Reserved_Pointer",
            all_of(f"equals({RESERVED}?['Manifest'],{RESERVATION})", not_empty_etag(lease_etag),
                   f"equals({RESERVED}?['ReleaseId'],body('Read_Active_Pointer')?['d']?['ReleaseId'])"),
            {"SharePoint_Release_Conflict": cancel("SharePoint_Release_Conflict", "Aktueller Stand hat sich vor der Übernahme geändert.")}),
        "Synchronize_SharePoint": action("Synchronize_SharePoint", "Scope", "Verify_Reserved_Pointer",
            actions=business_scope(http, targets, source_item, source_fields, cost_query)),
    })
    verify_invoice = invoice_matches("body('Read_Persisted_SharePoint_Invoice')?['d']")
    release = native(http, "Restore_Release_Pointer", pointer_uri, method="POST", body=restore, etag=lease_etag)
    failed = cancel("SharePoint_Sync_Incomplete", "Die SharePoint-Übernahme konnte nicht vollständig zurückgelesen werden. Der Excel-Verweis wurde nicht umgestellt.")
    actions["Verify_SharePoint_Readback"] = sets_after(condition("Verify_SharePoint_Readback", None, verify_invoice, {
        "Restore_Release_Pointer": release,
        "SharePoint_Sync_Incomplete": sets_after(failed, Restore_Release_Pointer=RAN[:3]),
    }), Synchronize_SharePoint=RAN[:3])
    switch["runAfter"] = {"Verify_SharePoint_Readback": ["Succeeded"]}
    headers = switch["inputs"]["parameters"]["parameters/headers"]
    if pointer_etag not in headers:
        raise ValueError("Existing switch is missing its conditional read")
    switch["inputs"]["parameters"]["parameters/headers"] = headers.replace(pointer_etag, lease_etag)
    confirmation = actions["Confirm_Active_Pointer"]
    current = "body('Confirm_Active_Pointer')?['d']"
    current_etag = "outputs('Confirm_Active_Pointer')?['headers']?['ETag']"
    cleanup = condition("Release_Abandoned_Reservation", "Confirm_Active_Pointer",
        all_of(f"equals({current}?['Manifest'],{RESERVATION})", not_empty_etag(current_etag)), {})
    cleanup["actions"] = {"Clear_Abandoned_Reservation": native(http, "Clear_Abandoned_Reservation", pointer_uri,
                                                              method="POST", body=restore, etag=current_etag)}
    actions["Release_Abandoned_Reservation"] = cleanup
    for name, node in actions.items():
        if node is confirmation or name == "Release_Abandoned_Reservation":
            continue
        dependencies = node.get("runAfter", {})
        if "Confirm_Active_Pointer" in dependencies:
            dependencies["Release_Abandoned_Reservation"] = dependencies.pop("Confirm_Active_Pointer")
    summary = "Belegmetadaten, Kostenpositionen und aktueller Excel-Stand wurden übernommen und zurückgelesen."
    if targets.review_list and not manual:
        case = "body('Read_Review_Case')?['d']?['Id']"
        case_etag = "outputs('Read_Review_Before_Commit')?['headers']?['ETag']"
        body = {**entity("SP.Data.ITKostenRechnungspruefungListItem"), "ReviewPublicationResult": summary}
        actions["Record_Complete_SharePoint_Release"] = native(http, "Record_Complete_SharePoint_Release",
            item_path(targets.review_list, case), "Published_And_Verified", "POST", "@string(" + as_json(body) + ")", case_etag)
    if targets.review_list and manual:
        case_parameters = actions["Record_Proposal_On_Case"]["inputs"]["parameters"]
        prior = case_parameters["parameters/body"]
        if not prior.startswith("@string(") or not prior.endswith(")"):
            raise ValueError("Unexpected manual approval receipt")
        case_parameters["parameters/body"] = "@string(" + property_expression(
            prior[len("@string("):-1], {"ReviewPublicationResult": literal(summary)}) + ")"
        receipt = actions["Confirm_Manual_Receipt"]["inputs"]["parameters"]
        receipt["parameters/body"] = receipt["parameters/body"].replace(
            "Der Beleg wurde übernommen. Die neue Excel-Übersicht ist unter Aktueller Stand verfügbar.", summary)
    return candidate
