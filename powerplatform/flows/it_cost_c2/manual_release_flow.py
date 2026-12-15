"""Extend the established Excel release flow with a native manual SharePoint entry."""

from copy import deepcopy
import json


POSITION_FIELDS = (
    "Id,Title,ReviewCaseId,LineNumber,Quantity,UnitNet,NetAmount,TaxRate,ServiceFrom,ServiceTo,"
    "CostCategory,Recurrence,AuthorId,EditorId,Created,Modified"
)
APPROVAL_FIELDS = (
    "Id,Title,ReviewCaseId,InvoiceVendor,InvoiceNumber,InvoiceDate,DueDate,InvoiceNet,InvoiceTax,"
    "InvoiceGross,ExpectedLines,SelectedLinesId,ConfirmApproval,AuthorId,EditorId,Created,Modified"
)
VERBOSE = "application/json;odata=verbose"
APPROVAL_ENTITY = "SP.Data.ITKostenManuelleFreigabenListItem"
REVIEW_ENTITY = "SP.Data.ITKostenRechnungspruefungListItem"
ORIGINAL = "first(body('Read_Original_Hash')?['cases'])"
CURRENT_CASE = "body('Read_Review_Case')?['d']"
APPROVAL = "body('Read_Approval')?['d']"
CASE_ID = APPROVAL + "?['ReviewCaseId']"
SELECTED = "coalesce(" + APPROVAL + "?['SelectedLinesId']?['results'],json('[]'))"
PACKET = "body('Validate_Manual_Proposal')?['packet']"
PROPOSAL_VERSION = PACKET + "?['version']"


def literal(text):
    return "'" + text.replace("'", "''") + "'"


def list_path(guid):
    return f"_api/web/lists(guid'{guid}')"


def item_path(guid, identifier, fields=""):
    path = list_path(guid) + "/items"
    suffix = "?$select=" + fields if fields else ""
    if str(identifier).isdecimal():
        return f"{path}({int(identifier)}){suffix}"
    return (f"@concat({literal(path)},decodeUriComponent('%28'),string(int({identifier})),"
            f"decodeUriComponent('%29'),{literal(suffix)})")


def action(name, kind, previous=None, **payload):
    return {"type": kind, "metadata": {"nodeId": name}, "runAfter": {previous: ["Succeeded"]} if previous else {}, **payload}


def native(template, name, uri, previous=None, method="GET", body=None, etag=None):
    node = deepcopy(template)
    node["runAfter"] = {previous: ["Succeeded"]} if previous else {}
    node["metadata"]["nodeId"] = name
    parameters = node["inputs"]["parameters"]
    parameters.update({"parameters/method": method, "parameters/uri": uri})
    if body is not None:
        parameters["parameters/body"] = body
    if etag:
        headers = {"Accept": VERBOSE, "Content-Type": VERBOSE, "X-HTTP-Method": "MERGE"}
        parameters["parameters/headers"] = f"@setProperty(json({literal(json.dumps(headers))}),'IF-MATCH',{etag})"
    return node


def condition(name, previous, expr, on_failure):
    return action(name, "If", previous, expression="@" + expr, actions={}, **{"else": {"actions": on_failure}})


def all_of(*terms):
    return "and(" + ",".join(terms) + ")"


def as_date(expr, optional=False):
    local = f"formatDateTime(convertTimeZone({expr},'UTC','W. Europe Standard Time'),'yyyy-MM-dd')"
    return "@" + (f"if(empty({expr}),json('null'),{local})" if optional else local)


def substitute(obj, expressions):
    if isinstance(obj, str):
        for old, new in expressions:
            obj = obj.replace(old, new)
        return obj
    if isinstance(obj, list):
        return [substitute(item, expressions) for item in obj]
    if isinstance(obj, dict):
        return {key: substitute(value, expressions) for key, value in obj.items()}
    return obj


def build(template, *, approvals, positions, review, sources, previous_approvals, test_source=None):
    definition = deepcopy(template["definition"])
    trigger = next(iter(definition["triggers"].values()))
    site = trigger["inputs"]["parameters"]["dataset"]
    protected = test_source is not None
    trigger["inputs"]["parameters"]["table"] = approvals
    marker = "startsWith(coalesce(triggerBody()?['Title'],''),'[TEST]')"
    trigger["conditions"] = [{"expression": "@" + (marker if protected else f"not({marker})")}]
    definition["triggers"] = {"New_Manual_Approval": trigger}
    old = definition["actions"]
    sharepoint = old["Read_Approval"]
    approval_item = item_path(approvals, "triggerBody()?['ID']")
    author_unchanged = "outputs('Read_Approval')?['headers']?['ETag']"

    def get(name, uri, previous):
        return native(sharepoint, name, uri, previous)

    def feedback(name, status, comment, previous=None, version=None, etag=author_unchanged):
        item = f"setProperty(setProperty(json('{{\"__metadata\":{{\"type\":\"{APPROVAL_ENTITY}\"}}}}'),'ProcessingStatus',{literal(status)}),'ProcessingMessage',{comment})"
        if version:
            item = f"setProperty({item},'GeneratedVersion',{version})"
        return native(sharepoint, name, approval_item, previous, "POST", f"@string({item})", etag)

    def reject(name, comment, expression=False):
        note = "Feedback_" + name
        message = comment if expression else literal(comment)
        return {
            note: feedback(note, "Korrektur nötig", message),
            "Stop_" + name: action("Stop_" + name, "Terminate", note, inputs={"runStatus": "Cancelled"}),
        }

    # The trusted SharePoint author and the Entra membership checks still come from the regular flow.
    order = list(old)
    steps = {name: old[name] for name in order[:order.index("Read_Review_Case")]}
    steps = substitute(steps, [(previous_approvals, approvals), ("Pr_x00fc_ffall_x002d_ID", "ReviewCaseId")])
    steps["Read_Approval"] = get("Read_Approval", item_path(approvals, "triggerBody()?['ID']", APPROVAL_FIELDS), None)
    author = APPROVAL + "?['AuthorId']"
    scope = "startsWith(coalesce(" + APPROVAL + "?['Title'],''),'[TEST]')"
    scopes = (scope, f"equals(int({CASE_ID}),1)") if protected else (f"not({scope})",)
    steps["Verify_Approval_Event"]["expression"] = "@" + all_of(
        f"equals(int({APPROVAL}?['Id']),int(triggerBody()?['ID']))",
        f"greater(int(coalesce({CASE_ID},0)),0)",
        f"greater(int(coalesce({author},0)),0)",
        f"equals({author},{APPROVAL}?['EditorId'])",
        f"equals({APPROVAL}?['Created'],{APPROVAL}?['Modified'])",
        f"equals({APPROVAL}?['ConfirmApproval'],'Freigabe erteilen')",
        f"not(or(empty({author_unchanged}),equals({author_unchanged},'*')))",
        *scopes,
    )
    # The test and production use the same two restricted forms with identical author checks.
    if "Find_Nonmember_Test_Role" in steps:
        del steps["Find_Nonmember_Test_Role"]
        for name in ("Find_Unexpected_Access", "Verify_Approval_Register"):
            steps[name] = deepcopy(template["authorityReference"][name])
            steps[name] = substitute(steps[name], [(previous_approvals, approvals)])

    state = CURRENT_CASE + "?['ReviewState']"
    case_data = "json(" + CURRENT_CASE + "?['ProposalData'])"
    source_id = "outputs('Bind_Original')?['item']"
    original_value = f"coalesce({case_data}?['source']?['item'],{case_data}?['itemId'])"
    original_hash = f"coalesce({case_data}?['source']?['sha256'],{case_data}?['sha256'])"
    case_etag = "outputs('Read_Review_Case')?['headers']?['ETag']"
    scopes = (
        f"equals(string({source_id}),{literal(test_source['item'])})",
        f"equals(outputs('Bind_Original')?['sha256'],{literal(test_source['sha256'])})",
    ) if protected else (
        f"empty({CURRENT_CASE}?['ProposalVersion'])",
        f"not(startsWith(coalesce({CURRENT_CASE}?['Title'],''),'[TEST]'))",
        f"contains(createArray('Offen','In Prüfung','Freigabebereit'),{state})",
    )
    steps.update({
        "Read_Review_Case": get("Read_Review_Case", item_path(review, CASE_ID, "Id,Title,ImportKey,ProposalVersion,ProposalData,ReviewState"), "Verify_Entra_Membership"),
        "Verify_Case_Has_Source": condition(
            "Verify_Case_Has_Source", "Read_Review_Case",
            all_of(f"not(empty({CURRENT_CASE}?['ProposalData']))", f"not(or(empty({case_etag}),equals({case_etag},'*')))"),
            reject("Case_Has_No_Source", "Für diese Prüffall-ID liegt kein nachvollziehbarer Originalbeleg vor."),
        ),
        "Bind_Original": action("Bind_Original", "Compose", "Verify_Case_Has_Source",
                                inputs={"item": "@" + original_value, "sha256": "@" + original_hash}),
        "Verify_Eligible_Case": condition(
            "Verify_Eligible_Case", "Bind_Original",
            all_of(f"greater(int(coalesce({source_id},0)),1)", "equals(length(coalesce(outputs('Bind_Original')?['sha256'],'')),64)", *scopes),
            reject("Case_Not_Eligible", "Dieser Prüffall hat bereits einen Vorschlag oder ist für die manuelle Freigabe nicht geöffnet."),
        ),
    })
    source_check = deepcopy(old["Read_Original_Hash"])
    source_check["inputs"]["parameters"].update({"afterId": f"@sub(int({source_id}),1)", "throughId": f"@int({source_id})"})
    steps.update({
        "Read_Original_Version": get("Read_Original_Version", item_path(sources, source_id, "Id,OData__UIVersionString"), "Verify_Eligible_Case"),
        "Read_Original_Hash": source_check,
        "Verify_Original_Candidate": condition(
            "Verify_Original_Candidate", "Read_Original_Hash",
            all_of("equals(body('Read_Original_Hash')?['businessWriteCount'],0)", "equals(length(body('Read_Original_Hash')?['cases']),1)"),
            reject("Original_Duplicate_Or_Missing", "Der Originalbeleg ist eine Dublette oder kann nicht mehr sicher abgeglichen werden."),
        ),
    })
    discovered = f"{ORIGINAL}?['source']?['publicationDraft']"
    original_checks = [
        f"equals(string({ORIGINAL}?['itemId']),string({source_id}))",
        f"equals({ORIGINAL}?['sha256'],outputs('Bind_Original')?['sha256'])",
        f"equals({ORIGINAL}?['version'],body('Read_Original_Version')?['d']?['OData__UIVersionString'])",
        f"startsWith(coalesce({ORIGINAL}?['sourceUrl'],''),{literal(site + '/Invoices/')})",
        "not(empty(outputs('Read_Original_Version')?['headers']?['ETag']))",
    ]
    if not protected:
        original_checks += [
            f"empty({ORIGINAL}?['possibleCostPositions'])",
            f"not(contains(toLower(coalesce({discovered}?['reason'],'')),'duplicate'))",
            f"not(contains(toLower(coalesce({discovered}?['reason'],'')),'revision'))",
        ]
    steps["Verify_Original_Hash"] = condition(
        "Verify_Original_Hash", "Verify_Original_Candidate", all_of(*original_checks),
        reject("Original_Changed", "Der Originalbeleg hat sich geändert oder es liegt bereits eine mögliche Übernahme vor. Bitte den Prüffall abgleichen."),
    )
    from_rows = "body('Read_Position_Entries')?['d']"
    count = APPROVAL + "?['ExpectedLines']"
    row = "item()"
    matches = all_of(
        f"contains({SELECTED},{row}?['Id'])",
        f"equals({row}?['AuthorId'],{row}?['EditorId'])",
        f"equals({row}?['Created'],{row}?['Modified'])",
        f"lessOrEquals(ticks({row}?['Created']),ticks({APPROVAL}?['Created']))",
    )
    pos_prefix = list_path(positions) + "/items?$select=" + POSITION_FIELDS + "&$filter=ReviewCaseId%20eq%20"
    mapping = {key: f"@{row}?['{value}']" for key, value in {
        "caseId": "ReviewCaseId", "id": "Id", "number": "LineNumber", "label": "Title", "quantity": "Quantity",
        "unitNet": "UnitNet", "net": "NetAmount", "tax": "TaxRate", "category": "CostCategory", "recurrence": "Recurrence",
    }.items()}
    mapping.update({"start": as_date(f"{row}?['ServiceFrom']"), "end": as_date(f"{row}?['ServiceTo']")})
    native_invoice = {key: f"@{APPROVAL}?['{value}']" for key, value in {
        "vendor": "InvoiceVendor", "number": "InvoiceNumber", "net": "InvoiceNet", "tax": "InvoiceTax",
        "gross": "InvoiceGross", "count": "ExpectedLines",
    }.items()}
    native_invoice.update({"date": as_date(f"{APPROVAL}?['InvoiceDate']"), "due": as_date(f"{APPROVAL}?['DueDate']", True)})
    position_acl = deepcopy(steps["Find_IT_Access"]["inputs"])
    position_acl["from"] = "@body('Read_Position_Roles')?['d']?['results']"
    unexpected = deepcopy(steps["Find_Unexpected_Access"]["inputs"])
    unexpected["from"] = position_acl["from"]
    steps.update({
        "Read_Position_Register": get("Read_Position_Register", list_path(positions) + "?$select=Id,HasUniqueRoleAssignments,EnableVersioning", "Verify_Original_Hash"),
        "Read_Position_Roles": get("Read_Position_Roles", list_path(positions) + "/roleassignments?$expand=Member,RoleDefinitionBindings", "Read_Position_Register"),
        "Find_Position_IT_Role": action("Find_Position_IT_Role", "Query", "Read_Position_Roles", inputs=position_acl),
        "Find_Unexpected_Position_Role": action("Find_Unexpected_Position_Role", "Query", "Find_Position_IT_Role", inputs=unexpected),
        "Verify_Position_Roles": condition(
            "Verify_Position_Roles", "Find_Unexpected_Position_Role",
            all_of("equals(body('Read_Position_Register')?['d']?['HasUniqueRoleAssignments'],true)",
                   "equals(body('Read_Position_Register')?['d']?['EnableVersioning'],true)",
                   "equals(length(body('Find_Position_IT_Role')),1)", "empty(body('Find_Unexpected_Position_Role'))"),
            reject("Position_Permissions", "Die Berechtigungen des Positionsregisters konnten nicht bestätigt werden."),
        ),
        "Read_Position_Entries": get("Read_Position_Entries", f"@concat({literal(pos_prefix)},string(int({CASE_ID})),'&$top=500')", "Verify_Position_Roles"),
        "Match_Selected_Positions": action("Match_Selected_Positions", "Query", "Read_Position_Entries",
                                            inputs={"from": f"@{from_rows}?['results']", "where": "@" + matches}),
        "Verify_Selected_Positions": condition(
            "Verify_Selected_Positions", "Match_Selected_Positions",
            all_of("empty(" + from_rows + "?['__next'])", f"equals(length({SELECTED}),int(coalesce({count},0)))",
                   f"equals(length(body('Match_Selected_Positions')),length({SELECTED}))", f"greater(length({SELECTED}),0)"),
            reject("Selection_Not_Consistent", "Bitte genau die erfassten Positionen dieses Prüffalls auswählen und ihre Anzahl angeben."),
        ),
        "Map_Positions": action("Map_Positions", "Select", "Verify_Selected_Positions",
                                inputs={"from": "@body('Match_Selected_Positions')", "select": mapping}),
        "Build_Manual_Input": action("Build_Manual_Input", "Compose", "Map_Positions", inputs={
            "caseId": f"@int({CASE_ID})", "approvalId": f"@int({APPROVAL}?['Id'])", "invoice": native_invoice,
            "positions": "@body('Map_Positions')",
            "source": {key: f"@{ORIGINAL}?['{value}']" for key, value in {
                "item": "itemId", "version": "version", "sha256": "sha256", "url": "sourceUrl",
            }.items()},
        }),
    })
    validator = deepcopy(source_check)
    validator["metadata"]["nodeId"] = "Validate_Manual_Proposal"
    validator["runAfter"] = {"Build_Manual_Input": ["Succeeded"]}
    validator["inputs"]["host"]["operationId"] = "ValidateManualCostProposal"
    validator["inputs"]["parameters"] = {"body": "@outputs('Build_Manual_Input')"}
    steps["Validate_Manual_Proposal"] = validator
    steps["Verify_Manual_Proposal"] = condition(
        "Verify_Manual_Proposal", "Validate_Manual_Proposal",
        all_of("equals(body('Validate_Manual_Proposal')?['status'],'verified')",
               f"equals(length(coalesce({PROPOSAL_VERSION},'')),64)",
               f"equals(int(coalesce({PACKET}?['manualApproval']?['approvalId'],0)),int({APPROVAL}?['Id']))"),
        reject("Invalid_Form", "coalesce(body('Validate_Manual_Proposal')?['message'],'Die Belegdaten konnten nicht geprüft werden.')", True),
    )

    downstream = {name: old[name] for name in order[order.index("Read_Active_Pointer"):]}
    downstream = substitute(downstream, [
        (f"json({CURRENT_CASE}?['ProposalData'])", PACKET),
        (CURRENT_CASE + "?['ProposalVersion']", PROPOSAL_VERSION),
        ("Pr_x00fc_ffall_x002d_ID", "ReviewCaseId"),
        (previous_approvals, approvals),
        ("'Abnahme-Entra-'", "'Abnahme-Manuell-'") if protected else ("'Stand-'", "'Stand-Manuell-'"),
    ])
    downstream["Read_Active_Pointer"]["runAfter"] = {"Verify_Manual_Proposal": ["Succeeded"]}
    current_manifest = downstream["Build_Release_Manifest"]["inputs"]
    downstream["Build_Release_Manifest"]["inputs"] = (
        f"@setProperty(setProperty({current_manifest[1:]},'approvalRoute','manuell'),'reviewCaseId',{CASE_ID})"
    )
    steps.update(downstream)
    predecessor = "Published_And_Verified"
    if not protected:
        case_body = f"setProperty(setProperty(json('{{\"__metadata\":{{\"type\":\"{REVIEW_ENTITY}\"}}}}'),'ProposalVersion',{PROPOSAL_VERSION}),'ProposalData',string({PACKET}))"
        steps["Record_Proposal_On_Case"] = native(
            sharepoint, "Record_Proposal_On_Case", item_path(review, CASE_ID), predecessor, "POST",
            f"@string({case_body})", case_etag,
        )
        predecessor = "Record_Proposal_On_Case"
    success = "Veröffentlicht"
    note = "Der Beleg wurde übernommen. Die neue Excel-Übersicht ist unter Aktueller Stand verfügbar."
    if protected:
        note = "Der geschützte Abnahmebeleg wurde erfolgreich in der Testkopie übernommen."
    steps["Confirm_Manual_Receipt"] = feedback("Confirm_Manual_Receipt", success, literal(note), predecessor, version=PROPOSAL_VERSION)
    if not protected:
        steps["Confirm_Manual_Receipt"]["runAfter"][predecessor] += ["Failed", "TimedOut"]
    failure = ("Der Lauf wurde vor der Bestätigung unterbrochen. Bitte zuerst den aktuellen Excel-Stand prüfen. "
               "Wenn der Beleg dort fehlt, kann die Freigabe erneut erfasst werden.")
    steps["Report_Processing_Error"] = feedback(
        "Report_Processing_Error", "Prüfung erforderlich", literal(failure),
    )
    # Guard rejections give a specific message. A connector failure before commit also gets a receipt.
    steps["Report_Processing_Error"]["runAfter"] = {
        "Published_And_Verified": ["Failed", "TimedOut", "Skipped"],
        "Verify_Entra_Membership": ["Succeeded"],
    }
    # Never replace a newer, more specific receipt. Both updates use the original item ETag.
    definition["actions"] = steps
    return {
        "displayName": "IT-Kosten – RLDatix manuelle Abnahme (geschützt)" if protected else "IT-Kosten – Manuelle Freigabe und Excel-Veröffentlichung",
        "definition": definition, "connections": deepcopy(template["connections"]),
    }
