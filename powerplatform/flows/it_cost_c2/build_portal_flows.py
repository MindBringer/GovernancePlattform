"""Render the invoice connector and four solution-aware flows for prechecked environment bindings."""

from copy import deepcopy
from dataclasses import dataclass
import argparse
import json
from pathlib import Path
import re
from urllib.parse import quote, urlsplit
from uuid import UUID

from business_sync_flow import SharePointTargets, as_json, cancel as terminal, entity, extend, property_expression
from manual_release_flow import action, all_of, condition, item_path, list_path, literal
from portal_review import CATEGORIES, COMPONENTS, RECURRENCES

SCHEMA = "https://schema.management.azure.com/providers/Microsoft.Logic/schemas/2016-06-01/workflowdefinition.json#"
SP = "/providers/Microsoft.PowerApps/apis/shared_sharepointonline"
EXCEL = "/providers/Microsoft.PowerApps/apis/shared_excelonlinebusiness"
USERS = "/providers/Microsoft.PowerApps/apis/shared_office365users"
API_PREFIX = "/providers/Microsoft.PowerApps/apis/"
SERVICE_CONNECTION = "invoice_service"
SERVICE_OPERATIONS = ("intake", "decision", "publication", "membership", "recovery")
READ = {"Accept":"application/json;odata=verbose", "Content-Type":"application/json;odata=verbose"}
EXPLICIT_RESULTS = ["Succeeded", "Failed", "TimedOut"]
END = ("Succeeded", "Failed", "Skipped", "TimedOut")
ID = "int(triggerBody()?['ID'])"
CASE = "body('Read_Case')?['d']"
REQUEST = "body('Read_Request')?['d']"
PACKET = "json(body('Read_Review_Case')?['d']?['ProposalData'])"
CANDIDATE = "body('Analyse_Invoice')"
DECISION = "body('Validate_Decision')"
POINTER = "body('Read_Active_Pointer')?['d']"
REPORT = "body('Update_Protected_Workbook')?['packet']"
CHECKS = REPORT + "?['checks']"
CASE_FIELDS = ("Id,Title,SourceItemId,ImportKey,SourceInvoice,ReviewSourcePreview,InvoiceDraft,IntakeStatus,"
               "ReleaseStatus,Resolution,ActiveRequest,ProposalData,ProposalVersion,ReviewState")
REQUEST_FIELDS = "Id,AuthorId,EditorId,Author/EMail,Created,Modified,ReviewCaseId,ExpectedVersion,Decision,Changes,RequestKey"
JOB_FIELDS = "Id,Title,ReleaseKey,ReviewCaseId,ExpectedVersion,Authority,DecisionRequestId,DecisionSnapshot,Packet,Receipt,State"
POINTER_FIELDS = "Id,Title,ReleaseId,WorkbookPath,Manifest,Excel_x002d__x00dc_bersicht"


@dataclass(frozen=True)
class Bindings:
    site: str
    api: str
    lists: dict
    entities: dict
    connections: dict
    pointer_id: int
    draft_folder: str
    release_folder: str
    workbook: dict

    @classmethod
    def load(cls, values):
        result = cls(**values)
        site, api = urlsplit(result.site), urlsplit(result.api)
        if (site.scheme != "https" or site.hostname != site.netloc or not site.hostname.endswith(".sharepoint.com")
                or not re.fullmatch(r"/sites/[A-Za-z0-9_-]+", site.path) or site.query or site.fragment):
            raise ValueError("The exact SharePoint site is required")
        if (api.scheme != "https" or api.hostname != api.netloc or not api.hostname.endswith(".azurewebsites.net")
                or api.path != "/api/it-kosten" or api.query or api.fragment):
            raise ValueError("Authenticated Azure Function endpoint required without a key in the URL")
        if set(result.lists) != {"invoices", "positions", "review", "decisions", "releases", "pointer"}:
            raise ValueError("Configure the six prechecked SharePoint targets")
        result.lists.update({k: str(UUID(v)) for k, v in result.lists.items()})
        if len(set(result.lists.values())) != 6 or set(result.entities) != set(result.lists):
            raise ValueError("Exact, distinct SharePoint targets and their entity types are required")
        if any(not re.fullmatch(r"SP\.Data\.[A-Za-z0-9_]+", v) for v in result.entities.values()):
            raise ValueError("Invalid SharePoint entity type")
        if type(result.pointer_id) is not int or result.pointer_id < 1:
            raise ValueError("An existing active pointer item is required")
        for path in (result.draft_folder, result.release_folder):
            parts = path.split("/")
            if not path.startswith("/") or path.endswith("/") or len(parts) < 2 or any(
                p in (".", "..") or re.search(r"[%?#'\\]", p) for p in parts
            ):
                raise ValueError("Invalid SharePoint folder path")
        if result.draft_folder == result.release_folder:
            raise ValueError("Use a separate restricted working folder")
        if set(result.workbook) != {"source", "drive", "scriptSource", "scriptDrive", "scriptId"} or not all(
            isinstance(v, str) and v for v in result.workbook.values()
        ):
            raise ValueError("Configure the verified Excel drive and Office Script")
        expected = {"sharepoint": SP, "excel": EXCEL, "directory_users": USERS}
        if set(result.connections) != {*expected, SERVICE_CONNECTION}:
            raise ValueError("Configure SharePoint, Excel, directory and invoice service connections")
        service_binding = result.connections[SERVICE_CONNECTION]["api"]
        service_id = service_binding.get("id") or API_PREFIX + service_binding.get("name", "")
        if service_id in expected.values() or not re.fullmatch(API_PREFIX + r"shared_[a-z0-9_-]+", service_id):
            raise ValueError("Bind the environment's authenticated invoice custom connector")
        expected[SERVICE_CONNECTION] = service_id
        for name, binding in result.connections.items():
            if (binding.get("api", {}).get("id") != expected[name]
                    and binding.get("api", {}).get("name") != expected[name].rsplit("/", 1)[-1]):
                raise ValueError("Connection connector mismatch: " + name)
            if not binding.get("connection", {}).get("connectionReferenceLogicalName") or not binding.get("connectionName"):
                raise ValueError("Bind the environment's verified connection reference")
        return result


def dynamic(values):
    return "@" + property_expression("json('{}')", values)


def json_body(entity_name, values, fixed=None):
    return "@string(" + property_expression(as_json({**entity(entity_name), **(fixed or {})}), values) + ")"


def record(step):
    return f"body('{step}')?['d']"


def etag(step):
    return f"coalesce(outputs('{step}')?['headers']?['ETag'],{record(step)}?['__metadata']?['etag'],'')"


def genuine_tag(value):
    return all_of(f"not(empty({value}))", f"not(equals({value},'*'))")


def op(settings, name, identifier, parameters, previous=None, *, connection="sharepoint", write=False):
    if connection == SERVICE_CONNECTION:
        resource = settings.connections[connection]["api"]
        api = resource.get("id") or API_PREFIX + resource["name"]
    else:
        api = {"sharepoint": SP, "excel": EXCEL, "directory_users": USERS}[connection]
    spec = {"host": {"apiId": api, "connectionName": connection, "operationId": identifier},
            "authentication":"@parameters('$authentication')", "parameters": parameters}
    if write:
        spec["retryPolicy"] = {"type":"none"}
    return action(name, "OpenApiConnection", previous, inputs=spec)


def http_sharepoint(settings, name, uri, previous=None, *, body=None, match=None):
    headers = dict(READ)
    if match:
        headers["X-HTTP-Method"] = "MERGE"
    encoded = as_json(headers)
    if match:
        encoded = f"setProperty({encoded},'IF-MATCH',{match})"
    params = {"dataset":settings.site,"parameters/uri":uri,"parameters/method":"POST" if body else "GET",
              "parameters/headers":"@" + encoded}
    if body:
        params["parameters/body"] = body
    return op(settings, name,"HttpRequest",params,previous,write=bool(body))


def service(settings, name, operation, body, previous=None):
    # Bind top-level body properties. Object-valued parameters remain whole expressions.
    parameters = {"operation": operation, **{"body/" + key: value for key, value in body.items()}}
    node = op(settings, name, "ProcessInvoice", parameters, previous, connection=SERVICE_CONNECTION)
    node["inputs"]["retryPolicy"] = {"type":"exponential","count":3,"interval":"PT30S"}
    return node


def connector(settings):
    text = {"type":"string"}
    obj = {"type":"object", "additionalProperties":True}
    flag = {"type":"boolean"}
    request = {
        "item":{"type":"integer","format":"int32"}, "draft":obj, "packet":obj, "legacy":obj, "existing":obj,
        "actor":text, "decision":obj, "authority":text, "beforeWorkbook":flag, "resume":flag, "sourceUrl":text,
    }
    result = {"status":text, "reason":text, "draft":obj, "packet":obj, "name":text, "version":text, "key":text}
    api = urlsplit(settings.api)
    return {
        "swagger":"2.0", "info":{"title":"Governance Portal Rechnungslesedienst","version":"1.0",
                                "description":"Analysiert genau einen SharePoint-Beleg und validiert Vorschläge."},
        "host":api.netloc, "basePath":api.path, "schemes":["https"],
        "consumes":["application/json"], "produces":["application/json"],
        "securityDefinitions":{"invoice_key":{"type":"apiKey","in":"header","name":"x-functions-key"}},
        "security":[{"invoice_key":[]}],
        "paths":{"/{operation}":{"post":{
            "operationId":"ProcessInvoice", "summary":"Rechnungsbeleg prüfen",
            "parameters":[
                {"in":"path","name":"operation","required":True,"type":"string","enum":list(SERVICE_OPERATIONS)},
                {"in":"body","name":"body","required":True,"schema":{"type":"object","properties":request}},
            ],
            "responses":{"200":{"description":"Prüfstatus","schema":{"type":"object","properties":result}},
                         "default":{"description":"Dienst vorübergehend nicht verfügbar"}},
        }}},
    }


def item(settings, kind, key, fields=""):
    return item_path(settings.lists[kind], key, fields)


def endpoint(settings, kind, fields=""):
    return list_path(settings.lists[kind]) + "/items" + ("?$select=" + fields if fields else "")


def trigger(settings, kind, operation, *, expression=None):
    result = op(settings, "Invoice_Event",operation,{"dataset":settings.site,"table":settings.lists[kind]})
    result.pop("runAfter")
    result.update(recurrence={"frequency":"Minute","interval":1},
                  splitOn="@triggerBody()?['value']", runtimeConfiguration={"concurrency":{"runs":1}})
    if expression:
        result["conditions"] = [{"expression":"@" + expression}]
    return result


def definition(settings, name, event, actions, connections):
    return {"displayName":name, "connections":{key:settings.connections[key] for key in connections},
            "definition":{"$schema":SCHEMA, "contentVersion":"1.0.0.0",
                          "parameters":{"$authentication":{"type":"SecureObject"},"$connections":{"type":"Object"}},
                          "triggers":{"Invoice_Event":event}, "actions":actions, "outputs":{}}}


def patch_case(settings, name, _after_read, current, version, values, previous=None):
    return http_sharepoint(settings, name, item(settings, "review", current), previous,
        body=json_body(settings.entities["review"], values),match=version)


def decision_snapshot(request):
    return dynamic({key: f"{request}?['{key}']" for key in
                    ("Id","ReviewCaseId","AuthorId","ExpectedVersion","Decision","Changes","RequestKey")}).removeprefix("@")


def make_release(settings, case_id, draft, result, authority, decision_id, previous):
    packet = f"{result}?['packet']"
    return http_sharepoint(settings,"Enqueue_Release",endpoint(settings,"releases"),previous,
        body=json_body(settings.entities["releases"],{
            "Title":f"concat('IT-Kosten ',{packet}?['proposal']?['number'])",
            "ReleaseKey":f"concat('ITK-',string({case_id}),'-',{packet}?['version'])",
            "ReviewCaseId":case_id, "ExpectedVersion":f"{draft}?['version']", "Packet":f"string({packet})",
            "DecisionRequestId":decision_id,"Authority":literal(authority), "State":literal("Vorgemerkt"),
            "Receipt":"string(json('{}'))",
            "DecisionSnapshot":f"string({decision_snapshot(REQUEST)})" if authority == "it" else "''",
        }))


def keep_result(settings, name, case, case_etag, body, previous=None, source=False):
    draft, packet = body + "?['draft']", body + "?['packet']"
    status = (f"if(equals({body}?['status'],'approved'),'Freigabebereit',"
              f"if(equals({body}?['status'],'draft'),if(empty({draft}?['issues']),'Freigabebereit','In Prüfung'),{body}?['status']))")
    values = {
        "InvoiceDraft":f"string({draft})", "IntakeStatus":status,
        "ProposalData":f"if(empty({packet}),'',string({packet}))",
        "ProposalVersion":f"coalesce({packet}?['version'],'')",
        "ReviewState":f"if(contains(createArray('Dublette','Kein Rechnungsbeleg'),{status}),'Abgelehnt',"
                      f"if(equals({status},'Freigabebereit'),'Freigabebereit','In Prüfung'))",
        "ReleaseStatus":f"if(empty({packet}),'','Vorgemerkt')",
        "Resolution":f"if(empty({draft}?['issues']),'',first({draft}?['issues'])?['message'])",
        "ActiveRequest":"''",
    }
    if source:
        values.update(SourceItemId=f"int({draft}?['source']?['item'])",
                      SourceInvoice=f"setProperty({as_json({'__metadata':{'type':'SP.FieldUrlValue'},'Description':'Originalrechnung öffnen'})},'Url',{draft}?['source']?['url'])")
    return patch_case(settings,name,None,case,case_etag,values,previous)


def confirm_case_write(settings, actions, case_id, draft, previous):
    step = "Read_Stored_Draft"
    actions[step] = http_sharepoint(settings,step,item(settings,"review",case_id,CASE_FIELDS))
    actions[step]["runAfter"] = {previous:EXPLICIT_RESULTS}
    actions["Verify_Stored_Draft"] = condition("Verify_Stored_Draft",step,
        f"equals(json(if(empty({record(step)}?['InvoiceDraft']),'{{}}',{record(step)}?['InvoiceDraft']))?['version'],{draft}?['version'])",
        {"Stop_Without_Draft":terminal("Stop_Without_Draft","Der Prüffall wurde nicht bestätigt. Bitte Status erneut prüfen.")})


def confirm_enqueued_job(settings, actions, case_id, body, previous, authority):
    quote_mark = "decodeUriComponent('%27')"
    packet = body + "?['packet']"
    key = f"concat('ITK-',string({case_id}),'-',{packet}?['version'])"
    query = (f"@concat({literal(endpoint(settings,'releases',JOB_FIELDS)+'&$top=2&$filter=')},"
             f"uriComponent(concat('ReleaseKey eq ',{quote_mark},{key},{quote_mark})))")
    read = http_sharepoint(settings,"Read_Enqueued_Job",query)
    read["runAfter"] = {previous:EXPLICIT_RESULTS}
    actions["Read_Enqueued_Job"] = read
    job = "first(body('Read_Enqueued_Job')?['d']?['results'])"
    actions["Verify_Enqueued_Job"] = condition("Verify_Enqueued_Job","Read_Enqueued_Job",
        all_of("equals(length(body('Read_Enqueued_Job')?['d']?['results']),1)",
               f"equals({job}?['Authority'],{literal(authority)})",
               f"equals({job}?['Packet'],string({packet}))"),
        {"Flag_Missing_Job":patch_case(settings,"Flag_Missing_Job",None,case_id,etag("Read_Stored_Draft"),
                                      {"ReleaseStatus":"'Übernahmefehler'",
                                       "Resolution":"'Die Vormerkung konnte nicht bestätigt werden. Bitte Prüffall öffnen.'"}),
         "Stop_With_No_Job":action("Stop_With_No_Job","Terminate","Flag_Missing_Job",inputs={"runStatus":"Cancelled"})})


def intake_flow(settings):
    new_pdf = ("and(equals(triggerBody()?['{IsFolder}'],false),"
               "or(endsWith(toLower(coalesce(triggerBody()?['{FilenameWithExtension}'],'')),'.pdf'),"
               "endsWith(toLower(coalesce(triggerBody()?['{FilenameWithExtension}'],'')),'.xml')))")
    source_file = record("Read_Invoice_Metadata")
    case_key = f"concat('invoice-',string({ID}),'-',coalesce({source_file}?['OData__UIVersionString'],''))"
    lookup = f"@concat({literal(endpoint(settings,'review',CASE_FIELDS) + '&$top=2&$filter=')},uriComponent(concat('ImportKey eq ''',outputs('Import_Key'),'''')))"
    current = "first(body('Read_Intake_Case')?['d']?['results'])"
    current_id = current + "?['Id']"
    current_etag = current + "?['__metadata']?['etag']"
    initial = {
        "Read_Invoice_Metadata":http_sharepoint(settings,"Read_Invoice_Metadata",
            item(settings,"invoices",ID,"Id,FileLeafRef,OData__UIVersionString,File/UniqueId&$expand=File")),
        "Import_Key":action("Import_Key","Compose","Read_Invoice_Metadata",inputs="@" + case_key),
        "Find_Intake_Case":http_sharepoint(settings,"Find_Intake_Case",lookup,"Import_Key"),
    }
    need_new = condition("Create_Intake_Case_If_Missing","Find_Intake_Case",
                         "empty(body('Find_Intake_Case')?['d']?['results'])",{})
    preview = f"concat({literal(settings.site + '/_layouts/15/embed.aspx?UniqueId=')},string({source_file}?['File']?['UniqueId']))"
    need_new["actions"]["Create_Intake_Case"] = http_sharepoint(settings,"Create_Intake_Case",endpoint(settings,"review"),
        body=json_body(settings.entities["review"],{
            "Title":f"concat('Rechnung ',{source_file}?['FileLeafRef'])","SourceItemId":ID,
            "ImportKey":"outputs('Import_Key')","ReviewSourcePreview":preview,
            "ActiveRequest":"outputs('Import_Key')",
        }, {"IntakeStatus":"Eingegangen","ReviewState":"Offen"}))
    initial["Create_Intake_Case_If_Missing"] = need_new
    fresh = http_sharepoint(settings,"Read_Intake_Case",lookup)
    fresh["runAfter"] = {"Create_Intake_Case_If_Missing":EXPLICIT_RESULTS}
    initial["Read_Intake_Case"] = fresh
    guard = condition("Handle_Intake_Case","Read_Intake_Case",
        all_of("equals(length(body('Read_Intake_Case')?['d']?['results']),1)",
               f"contains(createArray('Eingegangen','Technischer Fehler'),coalesce({current}?['IntakeStatus'],''))",
               genuine_tag(current_etag)),{})
    nested = {
        "Analyse_Invoice":service(settings,"Analyse_Invoice","intake",{"item":"@" + ID}),
    }
    okay = condition("Invoice_Analysis_Complete","Analyse_Invoice",
                     all_of(f"not(empty({CANDIDATE}?['draft']))",
                            f"equals(int({CANDIDATE}?['draft']?['source']?['item']),{ID})"),{})
    okay["runAfter"] = {"Analyse_Invoice":EXPLICIT_RESULTS}
    okay["actions"]["Store_Invoice_Draft"] = keep_result(settings,"Store_Invoice_Draft",current_id,current_etag,CANDIDATE,source=True)
    confirm_case_write(settings,okay["actions"],current_id,CANDIDATE+"?['draft']","Store_Invoice_Draft")
    queue = condition("Queue_Rule_Based_Release","Verify_Stored_Draft",f"not(empty({CANDIDATE}?['packet']))",{})
    queue["actions"]["Enqueue_Release"] = make_release(settings,current_id,CANDIDATE+"?['draft']",CANDIDATE,"rules","0",None)
    confirm_enqueued_job(settings,queue["actions"],current_id,CANDIDATE,"Enqueue_Release","rules")
    okay["actions"]["Queue_Rule_Based_Release"] = queue
    okay["else"]["actions"]["Show_Intake_Failure"] = patch_case(settings,"Show_Intake_Failure",None,current_id,current_etag,{
        "IntakeStatus":"'Technischer Fehler'","Resolution":f"coalesce({CANDIDATE}?['reason'],'Original oder Bestand kann derzeit nicht gelesen werden.')",
    })
    nested["Invoice_Analysis_Complete"] = okay
    guard["actions"] = nested
    initial["Handle_Intake_Case"] = guard
    return definition(settings,"IT-Kosten – Rechnungseingang",trigger(settings,"invoices","GetOnNewFileItems",expression=new_pdf),
                      initial,("sharepoint",SERVICE_CONNECTION))


def request_result(settings, name, state, message, previous=None):
    return http_sharepoint(settings,name,item(settings,"decisions",ID),previous,
        body=json_body(settings.entities["decisions"],{"ResultState":literal(state),"ResultMessage":message}),
        match=etag("Read_Request"))


def decision_flow(settings):
    case_id = f"int({REQUEST}?['ReviewCaseId'])"
    actions = {"Read_Request":http_sharepoint(settings,"Read_Request",
                                               item(settings,"decisions",ID,REQUEST_FIELDS + "&$expand=Author"))}
    immutable = condition("Verify_Request","Read_Request",all_of(
        f"equals({REQUEST}?['Id'],{ID})", f"greater(int(coalesce({REQUEST}?['AuthorId'],0)),0)",
        f"equals({REQUEST}?['AuthorId'],{REQUEST}?['EditorId'])", f"equals({REQUEST}?['Created'],{REQUEST}?['Modified'])",
        f"not(empty({REQUEST}?['Author']?['EMail']))", genuine_tag(etag("Read_Request"))),{})
    immutable["else"]["actions"]["Reject_Changed_Request"] = terminal("Reject_Changed_Request","Entscheidungseintrag wurde geändert.")
    inner = immutable["actions"]
    inner["Resolve_Author"] = op(settings, "Resolve_Author","UserProfile_V2",
                                 {"id":f"@{REQUEST}?['Author']?['EMail']","$select":"id,userPrincipalName,mail"},
                                 connection="directory_users")
    inner["Read_Case"] = http_sharepoint(settings,"Read_Case",item(settings,"review",case_id,CASE_FIELDS),"Resolve_Author")
    accepted = condition("Verify_Ready_For_Decision","Read_Case",all_of(
        f"equals({CASE}?['Id'],{case_id})", genuine_tag(etag("Read_Case")),
        f"not(contains(createArray('Dublette','Kein Rechnungsbeleg'),coalesce({CASE}?['IntakeStatus'],'')))",
        f"not(empty({CASE}?['InvoiceDraft']))", f"not(empty(body('Resolve_Author')?['id']))",
        f"or(equals(toLower(coalesce(body('Resolve_Author')?['userPrincipalName'],'')),toLower({REQUEST}?['Author']?['EMail'])),"
        f"equals(toLower(coalesce(body('Resolve_Author')?['mail'],'')),toLower({REQUEST}?['Author']?['EMail'])))",
        f"not(contains(createArray('Vorgemerkt','Wird übernommen','Veröffentlicht','Abgelehnt'),coalesce({CASE}?['ReleaseStatus'],'')))"),{})
    accepted["else"]["actions"]["Refuse_Stale_Case"] = request_result(settings,"Refuse_Stale_Case","Korrektur nötig",
                                                                     "'Fall neu laden oder laufende Übernahme abwarten.'")
    steps = accepted["actions"]
    steps["Validate_Decision"] = service(settings,"Validate_Decision","decision",{
        "draft":f"@json({CASE}?['InvoiceDraft'])","actor":"@body('Resolve_Author')?['id']",
        "decision":dynamic({
            "expectedVersion":f"{REQUEST}?['ExpectedVersion']",
            "action":f"{REQUEST}?['Decision']",
            "changes":f"json(if(empty({REQUEST}?['Changes']),'{{}}',{REQUEST}?['Changes']))",
        }),
    })
    processed = condition("Decision_Can_Be_Stored","Validate_Decision",
        f"contains(createArray('draft','approved','rejected','Freigabebereit','In Prüfung','Dublette prüfen','Dublette','Kein Rechnungsbeleg'),coalesce({DECISION}?['status'],''))",{})
    processed["runAfter"] = {"Validate_Decision":EXPLICIT_RESULTS}
    processed["else"]["actions"]["Report_Decision_Failure"] = request_result(settings,"Report_Decision_Failure","Korrektur nötig",
        f"coalesce({DECISION}?['reason'],'Die Anfrage konnte nicht geprüft werden. Erneut abrufen.')")
    rejected = condition("Decision_Is_Rejection",None,f"equals({DECISION}?['status'],'rejected')",{})
    rejected["actions"]["Store_Reason"] = patch_case(settings,"Store_Reason",None,case_id,etag("Read_Case"),
        {"ReviewState":"'Abgelehnt'","ReleaseStatus":"'Abgelehnt'","Resolution":f"json({REQUEST}?['Changes'])?['reason']"})
    rejected["else"]["actions"]["Store_Reviewed_Draft"] = keep_result(settings,"Store_Reviewed_Draft",case_id,etag("Read_Case"),DECISION)
    confirm_case_write(settings,rejected["else"]["actions"],case_id,DECISION+"?['draft']","Store_Reviewed_Draft")
    queue = condition("Queue_IT_Release","Verify_Stored_Draft",f"not(empty({DECISION}?['packet']))",{})
    queue["actions"]["Enqueue_Release"] = make_release(settings,case_id,DECISION+"?['draft']",DECISION,"it",ID,None)
    confirm_enqueued_job(settings,queue["actions"],case_id,DECISION,"Enqueue_Release","it")
    rejected["else"]["actions"]["Queue_IT_Release"] = queue
    processed["actions"]["Decision_Is_Rejection"] = rejected
    processed["actions"]["Confirm_Decision"] = request_result(settings,"Confirm_Decision","Gespeichert",
        f"if(not(empty({DECISION}?['packet'])),'Freigabe erfasst. Übernahme vorgemerkt.',"
        "if(equals(body('Validate_Decision')?['status'],'rejected'),'Ablehnung gespeichert.','Prüfstand gespeichert.'))",
        "Decision_Is_Rejection")
    steps["Decision_Can_Be_Stored"] = processed
    inner["Verify_Ready_For_Decision"] = accepted
    actions["Verify_Request"] = immutable
    return definition(settings,"IT-Kosten – Prüflisten-Entscheidung",trigger(settings,"decisions","GetOnNewItems",expression="not(equals(triggerBody()?['Decision'],'retry'))"),actions,
                      ("sharepoint","directory_users",SERVICE_CONNECTION))


def recovery_flow(settings):
    """Retry a technical failure or import a legacy draft through an authentic IT request."""
    case_id = f"int({REQUEST}?['ReviewCaseId'])"
    key = f"concat('ITK-',string({case_id}),'-',{CASE}?['ProposalVersion'])"
    query = f"@concat({literal(endpoint(settings,'releases',JOB_FIELDS) + '&$top=2&$filter=')},uriComponent(concat('ReleaseKey eq ',decodeUriComponent('%27'),{key},decodeUriComponent('%27'))))"
    current_job = "first(body('Find_Recovery_Job')?['d']?['results'])"
    request_trigger = trigger(settings,"decisions","GetOnNewItems",expression="equals(triggerBody()?['Decision'],'retry')")
    steps = {
        "Read_Request":http_sharepoint(settings,"Read_Request",item(settings,"decisions",ID,REQUEST_FIELDS + "&$expand=Author")),
        "Read_Case":http_sharepoint(settings,"Read_Case",item(settings,"review",case_id,CASE_FIELDS),"Read_Request"),
    }
    version = (f"if(empty({CASE}?['InvoiceDraft']),{etag('Read_Case')},"
               f"json(if(empty({CASE}?['InvoiceDraft']),'{{}}',{CASE}?['InvoiceDraft']))?['version'])")
    request_is_current = condition("Check_Recovery_Request","Read_Case",all_of(
        f"equals({REQUEST}?['Decision'],'retry')", f"equals({REQUEST}?['AuthorId'],{REQUEST}?['EditorId'])",
        f"equals({REQUEST}?['Created'],{REQUEST}?['Modified'])",f"equals({REQUEST}?['ExpectedVersion'],{version})",
        f"equals({CASE}?['Id'],{case_id})",f"not(equals({CASE}?['ReviewState'],'Abgelehnt'))",
        f"not(contains(createArray('Veröffentlicht','Abgelehnt','Wird übernommen'),coalesce({CASE}?['ReleaseStatus'],'')))",
        genuine_tag(etag("Read_Case")), genuine_tag(etag("Read_Request"))),{})
    request_is_current["else"]["actions"]["Show_Recovery_Conflict"] = request_result(settings,"Show_Recovery_Conflict",
        "Korrektur nötig","'Der Fall kann mit diesem Versionsstand nicht erneut gestartet werden.'")
    inner = request_is_current["actions"]
    inner["Resolve_Recovery_Author"] = op(settings, "Resolve_Recovery_Author","UserProfile_V2",
        {"id":f"@{REQUEST}?['Author']?['EMail']","$select":"id,userPrincipalName,mail"},connection="directory_users")
    inner["Authorize_Recovery"] = service(settings,"Authorize_Recovery","membership",{"actor":"@body('Resolve_Recovery_Author')?['id']"},
                                           "Resolve_Recovery_Author")
    allow = condition("Check_Recovery_Authority","Authorize_Recovery",all_of(
        "equals(body('Authorize_Recovery')?['status'],'member')",
        f"or(equals(toLower(coalesce(body('Resolve_Recovery_Author')?['userPrincipalName'],'')),toLower({REQUEST}?['Author']?['EMail'])),"
        f"equals(toLower(coalesce(body('Resolve_Recovery_Author')?['mail'],'')),toLower({REQUEST}?['Author']?['EMail'])))"),{})
    allow["else"]["actions"]["Show_Recovery_Denied"] = request_result(settings,"Show_Recovery_Denied","Korrektur nötig",
                                                                      "'Die IT-Freigabeberechtigung fehlt.'")
    is_publication = condition("Restart_Publication_Or_Intake",None,f"equals({CASE}?['ReleaseStatus'],'Übernahmefehler')",{})
    job_ok = condition("Verify_Recovery_Job","Find_Recovery_Job",all_of(
        "equals(length(body('Find_Recovery_Job')?['d']?['results']),1)",
        f"equals({current_job}?['ExpectedVersion'],{version})",
        f"equals({current_job}?['State'],'Übernahmefehler')",
        genuine_tag(current_job+"?['__metadata']?['etag']")), {})
    job_ok["actions"] = {
        "Mark_Case_For_Restart":patch_case(settings,"Mark_Case_For_Restart",None,case_id,etag("Read_Case"),
            {"ReleaseStatus":"'Vorgemerkt'","Resolution":"'Übernahme zum Wiederanlauf vorgemerkt.'"}),
        "Restore_Release_Queue":http_sharepoint(settings,"Restore_Release_Queue",
            item(settings,"releases",current_job+"?['Id']"),"Mark_Case_For_Restart",
            body=json_body(settings.entities["releases"],{"State":"'Vorgemerkt'"}),match=current_job+"?['__metadata']?['etag']"),
        "Confirm_Recovery":request_result(settings,"Confirm_Recovery","Vorgemerkt","'Die geprüfte Übernahme wird erneut versucht.'","Restore_Release_Queue"),
    }
    job_ok["else"]["actions"]["Show_No_Recovery_Job"] = request_result(settings,"Show_No_Recovery_Job","Korrektur nötig",
        "'Es wurde kein passender alter Auftrag gefunden. Den Fall erneut prüfen, bevor eine Freigabe erteilt wird.'")
    is_publication["actions"] = {
        "Find_Recovery_Job":http_sharepoint(settings,"Find_Recovery_Job",query),
        "Verify_Recovery_Job":job_ok,
    }
    recovered = "body('Read_Recovery_Draft')"
    readable = condition("Recovery_Has_Draft","Read_Recovery_Draft",f"not(empty({recovered}?['draft']))",{})
    readable["runAfter"] = {"Read_Recovery_Draft":EXPLICIT_RESULTS}
    readable["actions"]["Save_Recovered_Case"] = keep_result(settings,"Save_Recovered_Case",case_id,
        etag("Read_Case"),recovered,source=True)
    confirm_case_write(settings,readable["actions"],case_id,recovered+"?['draft']","Save_Recovered_Case")
    again = condition("Requeue_Automatic_Release","Verify_Stored_Draft",f"not(empty({recovered}?['packet']))",{})
    again["actions"]["Enqueue_Release"] = make_release(settings,case_id,recovered+"?['draft']",recovered,"rules","0",None)
    confirm_enqueued_job(settings,again["actions"],case_id,recovered,"Enqueue_Release","rules")
    readable["actions"]["Requeue_Automatic_Release"] = again
    readable["actions"]["Confirm_Intake_Recovery"] = request_result(settings,"Confirm_Intake_Recovery","Gespeichert",
        "'Der Vorschlag wurde erneut aufgebaut.'","Requeue_Automatic_Release")
    readable["else"]["actions"]["Report_Intake_Recovery_Failure"] = request_result(settings,"Report_Intake_Recovery_Failure","Korrektur nötig",
        f"coalesce({recovered}?['reason'],'Original oder Bestand kann derzeit nicht gelesen werden.')")
    is_publication["else"]["actions"] = {"Read_Recovery_Draft":service(settings,"Read_Recovery_Draft","recovery",{
        "item":f"@int(coalesce({CASE}?['SourceItemId'],0))",
        "sourceUrl":f"@coalesce({CASE}?['SourceInvoice']?['Url'],'')",
        "legacy":f"@json(if(empty({CASE}?['ProposalData']),'{{}}',{CASE}?['ProposalData']))",
        "existing":f"@json(if(empty({CASE}?['InvoiceDraft']),'{{}}',{CASE}?['InvoiceDraft']))",
    }),"Recovery_Has_Draft":readable}
    allow["actions"]["Restart_Publication_Or_Intake"] = is_publication
    inner["Check_Recovery_Authority"] = allow
    steps["Check_Recovery_Request"] = request_is_current
    return definition(settings,"IT-Kosten – Geschützter Wiederanlauf",request_trigger,steps,
                      ("sharepoint","directory_users",SERVICE_CONNECTION))


def file_op(settings, name, operation, field_values, previous=None, write=False):
    return op(settings, name,operation,{"dataset":settings.site,**field_values},previous,write=write)


def publication_flow(settings):
    job = record("Read_Release_Job")
    case = record("Read_Review_Case")
    job_case_id = f"int({job}?['ReviewCaseId'])"
    source_record = item(settings,"invoices",f"int({PACKET}?['source']?['item'])","Id,OData__UIVersionString")
    pointer = item(settings,"pointer",str(settings.pointer_id))
    pointer_get = item(settings,"pointer",str(settings.pointer_id),POINTER_FIELDS)
    site_path = urlsplit(settings.site).path
    name = "outputs('Release_Filename')"
    draft_path = f"@concat({literal(settings.draft_folder+'/')},{name})"
    release_path = f"concat({literal(settings.release_folder+'/')},{name})"
    workbook_path = f"concat({literal(site_path)},{release_path})"
    workbook_url = f"concat({literal(settings.site + quote(settings.release_folder, safe='/') + '/')},{name})"
    is_it = f"equals({job}?['Authority'],'it')"
    stages = {
        "Read_Release_Job":http_sharepoint(settings,"Read_Release_Job",item(settings,"releases",ID,JOB_FIELDS)),
        "Read_Review_Case":http_sharepoint(settings,"Read_Review_Case",item(settings,"review",job_case_id,CASE_FIELDS),"Read_Release_Job"),
    }
    can_start = condition("Verify_Release_Job","Read_Review_Case",all_of(
        f"equals({job}?['State'],'Vorgemerkt')",
        f"equals(json({case}?['InvoiceDraft'])?['version'],{job}?['ExpectedVersion'])",
        f"equals({case}?['ProposalVersion'],json({job}?['Packet'])?['version'])",
        f"equals({case}?['ProposalData'],{job}?['Packet'])",
        genuine_tag(etag("Read_Release_Job")), genuine_tag(etag("Read_Review_Case"))),
        {"Reject_Unbound_Release":terminal("Reject_Unbound_Release","Der Veröffentlichungsauftrag gehört zu einer veralteten Version.")})
    stages["Verify_Release_Job"] = can_start
    stages["Claim_Release_Job"] = http_sharepoint(settings,"Claim_Release_Job",item(settings,"releases",ID),
        "Verify_Release_Job",body=json_body(settings.entities["releases"],{
            "State":"'Wird übernommen'","Receipt":"string(setProperty(json('{}'),'attempt',workflow()?['run']?['name']))",
        }),match=etag("Read_Release_Job"))
    stages["Read_Claimed_Job"] = http_sharepoint(settings,"Read_Claimed_Job",item(settings,"releases",ID,JOB_FIELDS))
    stages["Read_Claimed_Job"]["runAfter"] = {"Claim_Release_Job":EXPLICIT_RESULTS}
    stages["Verify_Claimed_Job"] = condition("Verify_Claimed_Job","Read_Claimed_Job",all_of(
        "equals(body('Read_Claimed_Job')?['d']?['State'],'Wird übernommen')",
        "equals(json(body('Read_Claimed_Job')?['d']?['Receipt'])?['attempt'],workflow()?['run']?['name'])"),
        {"Reject_Claim":terminal("Reject_Claim","Ein anderer Lauf bearbeitet den Auftrag.")})
    # This gate uses the system author of the protected decision, never an identity stated by the webpart.
    human = condition("Resolve_Publication_Actor","Verify_Claimed_Job",is_it,{})
    human["actions"] = {
        "Read_Decision_Author":http_sharepoint(settings,"Read_Decision_Author",
            item(settings,"decisions",f"int({job}?['DecisionRequestId'])",REQUEST_FIELDS + "&$expand=Author")),
        "Read_Approver_Profile":op(settings, "Read_Approver_Profile","UserProfile_V2",
            {"id":"@body('Read_Decision_Author')?['d']?['Author']?['EMail']","$select":"id,userPrincipalName,mail"},
            "Read_Decision_Author",connection="directory_users"),
        "Confirm_Approval_Record":condition("Confirm_Approval_Record","Read_Approver_Profile",all_of(
            f"equals(body('Read_Decision_Author')?['d']?['ReviewCaseId'],{job_case_id})",
            "equals(body('Read_Decision_Author')?['d']?['Decision'],'approve')",
            f"equals(string({decision_snapshot(record('Read_Decision_Author'))}),{job}?['DecisionSnapshot'])",
            "or(equals(toLower(coalesce(body('Read_Approver_Profile')?['userPrincipalName'],'')),toLower(body('Read_Decision_Author')?['d']?['Author']?['EMail'])),equals(toLower(coalesce(body('Read_Approver_Profile')?['mail'],'')),toLower(body('Read_Decision_Author')?['d']?['Author']?['EMail'])))",
        ), {"Publication_Approval_Invalid":terminal("Publication_Approval_Invalid","Der ursprüngliche IT-Freigabeeintrag ist ungültig.")})
    }
    stages["Resolve_Publication_Actor"] = human
    runtime_source = {"draft":f"@json({case}?['InvoiceDraft'])","packet":"@" + PACKET,
                      "authority":f"@{job}?['Authority']",
                      "actor":f"@if({is_it},body('Read_Approver_Profile')?['id'],'')",
                      "resume":f"@not(empty(json(coalesce({job}?['Receipt'],'{{}}'))?['attempt']))"}
    stages.update({
        "Verify_Current_Original":service(settings,"Verify_Current_Original","publication",{**runtime_source,"beforeWorkbook":True},"Resolve_Publication_Actor"),
        "Read_Active_Pointer":http_sharepoint(settings,"Read_Active_Pointer",pointer_get,"Verify_Current_Original"),
        "Verify_Baseline":condition("Verify_Baseline","Read_Active_Pointer",all_of(
            "equals(body('Verify_Current_Original')?['status'],'verified')",
            genuine_tag(etag("Read_Active_Pointer")),
            f"or(startsWith(coalesce({POINTER}?['WorkbookPath'],''),{literal(site_path+settings.release_folder+'/')}),"
            f"startsWith(coalesce({POINTER}?['WorkbookPath'],''),{literal(site_path+'/')}))",
            f"not(equals({POINTER}?['ReleaseId'],{job}?['ReleaseKey']))",
        ), {"Reject_Baseline":terminal("Reject_Baseline","Original, Freigabe oder aktiver Bericht ist nicht eindeutig.")}),
        "Release_Filename":action("Release_Filename","Compose","Verify_Baseline",
                                  inputs="@concat('IT-Kosten-Freigabe-',workflow()?['run']?['name'],'.xlsx')"),
        "Read_Current_Workbook":file_op(settings,"Read_Current_Workbook","GetFileContentByPath",
            {"path":f"@substring({POINTER}?['WorkbookPath'],{len(site_path)})","inferContentType":True},"Release_Filename"),
        "Update_Protected_Workbook":service(settings,"Update_Protected_Workbook","publication",{
            **runtime_source,"beforeWorkbook":True,
            "existing":dynamic({"name":name, "content":"base64(body('Read_Current_Workbook'))"})
        },"Read_Current_Workbook"),
        "Verify_Checked_Workbook":condition("Verify_Checked_Workbook","Update_Protected_Workbook",all_of(
            "equals(body('Update_Protected_Workbook')?['status'],'verified')",
            f"not(empty({REPORT}?['content']))",
            f"equals(length(coalesce({CHECKS}?['workbookHash'],'')),64)",
            f"equals(length(coalesce({CHECKS}?['storageHash'],'')),64)",
            f"equals({CHECKS}?['state'],'verified')",
            f"equals({CHECKS}?['invoice'],{PACKET}?['proposal']?['number'])",
            f"equals({CHECKS}?['positions'],length({PACKET}?['proposal']?['lines']))",
            f"equals({CHECKS}?['netCents'],{PACKET}?['proposal']?['net_cents'])",
            f"equals({CHECKS}?['sourceHash'],{PACKET}?['source']?['sha256'])",
            f"equals({CHECKS}?['reportName'],{name})",
        ), {"Reject_Workbook":terminal("Reject_Workbook","Die geprüfte Excel-Fassung konnte nicht bestätigt werden.")}),
        "Create_Protected_Workbook":file_op(settings,"Create_Protected_Workbook","CreateFile",
            {"folderPath":settings.draft_folder,"name":"@" + name,
             "body":f"@base64ToBinary({REPORT}?['content'])"},"Verify_Checked_Workbook",True),
        "Read_Checked_Workbook":file_op(settings,"Read_Checked_Workbook","GetFileContentByPath",
            {"path":draft_path,"inferContentType":True},"Create_Protected_Workbook"),
        "Inspect_Stored_Workbook":service(settings,"Inspect_Stored_Workbook","publication",{
            **runtime_source,
            "existing":dynamic({"expectedStorageHash":f"{CHECKS}?['storageHash']",
                                "content":"base64(body('Read_Checked_Workbook'))"})
        },"Read_Checked_Workbook"),
        "Verify_Protected_Bytes":condition("Verify_Protected_Bytes","Inspect_Stored_Workbook",all_of(
            "equals(body('Inspect_Stored_Workbook')?['status'],'verified')",
            f"equals(body('Inspect_Stored_Workbook')?['packet']?['storageHash'],{CHECKS}?['storageHash'])",
            "equals(length(coalesce(body('Inspect_Stored_Workbook')?['packet']?['workbookHash'],'')),64)"),
            {"Reject_Changed_Copy":terminal("Reject_Changed_Copy","Die zurückgelesene Arbeitskopie weicht vom Prüfergebnis ab.")}),
        "Save_Immutable_Release":file_op(settings,"Save_Immutable_Release","CreateFile",
            {"folderPath":settings.release_folder,"name":"@" + name,"body":"@body('Read_Checked_Workbook')"},"Verify_Protected_Bytes",True),
        "Read_Immutable_Release":file_op(settings,"Read_Immutable_Release","GetFileContentByPath",
            {"path":"@" + release_path,"inferContentType":True},"Save_Immutable_Release"),
        "Verify_Immutable_Bytes":condition("Verify_Immutable_Bytes","Read_Immutable_Release",
            "equals(base64(body('Read_Immutable_Release')),base64(body('Read_Checked_Workbook')))",
            {"Reject_Artifact":terminal("Reject_Artifact","Die gespeicherte Excel-Fassung stimmt nicht mit der geprüften Kopie überein.")}),
        "Recheck_Original":service(settings,"Recheck_Original","publication",runtime_source,"Verify_Immutable_Bytes"),
        "Verify_Before_Business_Write":condition("Verify_Before_Business_Write","Recheck_Original",
            "equals(body('Recheck_Original')?['status'],'verified')",
            {"Reject_Late_Change":terminal("Reject_Late_Change","Original oder Freigaberecht hat sich geändert.")}),
        "Read_Source_Before_Commit":http_sharepoint(settings,"Read_Source_Before_Commit",source_record,"Verify_Before_Business_Write"),
        "Read_Review_Before_Commit":http_sharepoint(settings,"Read_Review_Before_Commit",
            item(settings,"review",job_case_id,CASE_FIELDS),"Read_Source_Before_Commit"),
        "Verify_Review_Before_Commit":condition("Verify_Review_Before_Commit","Read_Review_Before_Commit",
            f"and(equals({etag('Read_Review_Before_Commit')},{etag('Read_Review_Case')}),"
            "equals(body('Read_Source_Before_Commit')?['d']?['OData__UIVersionString'],body('Recheck_Original')?['version']))",
            {"Reject_Late_Review_Edit":terminal("Reject_Late_Review_Edit","Die Prüfdaten oder Bibliotheksversion hat sich geändert.")}),
        "Build_Release_Manifest":action("Build_Release_Manifest","Compose","Verify_Review_Before_Commit",inputs=dynamic({
            "id":f"{job}?['ReleaseKey']","workbook":workbook_url,"jobId":ID,
            "checks":f"setProperty(setProperty({CHECKS},'renderedHash',{CHECKS}?['workbookHash']),"
                     "'workbookHash',body('Inspect_Stored_Workbook')?['packet']?['workbookHash'])",
        })),
        "Switch_Active_Pointer":http_sharepoint(settings,"Switch_Active_Pointer",pointer,"Build_Release_Manifest",
            body=json_body(settings.entities["pointer"],{"ReleaseId":f"{job}?['ReleaseKey']","WorkbookPath":workbook_path,
                "Manifest":"string(outputs('Build_Release_Manifest'))",
                "Excel_x002d__x00dc_bersicht":f"setProperty({as_json({'__metadata':{'type':'SP.FieldUrlValue'},'Description':'Aktuelle Excel-Übersicht öffnen'})},'Url',{workbook_url})"}),
            match="outputs('Read_Active_Pointer')?['headers']?['ETag']"),
        "Confirm_Active_Pointer":http_sharepoint(settings,"Confirm_Active_Pointer",pointer_get),
        "Verify_Live_Pointer":condition("Verify_Live_Pointer","Confirm_Active_Pointer",all_of(
            f"equals({record('Confirm_Active_Pointer')}?['ReleaseId'],{job}?['ReleaseKey'])",
            f"equals({record('Confirm_Active_Pointer')}?['WorkbookPath'],{workbook_path})",
            f"equals({record('Confirm_Active_Pointer')}?['Manifest'],string(outputs('Build_Release_Manifest')))"),
            {"Reject_Unpublished_Workbook":terminal("Reject_Unpublished_Workbook","Die aktive Excel-Fassung wurde nicht bestätigt.")}),
        "Published_And_Verified":action("Published_And_Verified","Compose","Verify_Live_Pointer",inputs="@outputs('Build_Release_Manifest')"),
    })
    stages["Confirm_Active_Pointer"]["runAfter"] = {"Switch_Active_Pointer":EXPLICIT_RESULTS}
    for step in ("Read_Current_Workbook", "Update_Protected_Workbook", "Create_Protected_Workbook",
                 "Read_Checked_Workbook", "Inspect_Stored_Workbook", "Save_Immutable_Release", "Read_Immutable_Release"):
        stages[step]["runtimeConfiguration"] = {"secureData":{"properties":["inputs","outputs"]}}
    raw = definition(settings,"IT-Kosten – Gemeinsame Veröffentlichung",
        trigger(settings,"releases","GetOnUpdatedItems",expression="equals(triggerBody()?['State'],'Vorgemerkt')"),
        stages,("sharepoint","directory_users",SERVICE_CONNECTION))
    targets = SharePointTargets(settings.lists["invoices"],settings.entities["invoices"],
        settings.lists["positions"],settings.entities["positions"],tuple(sorted(COMPONENTS)),tuple(sorted(CATEGORIES)),
        tuple(sorted(RECURRENCES)),settings.entities["pointer"])
    built = extend(raw,targets,manual=False)
    actions = built["definition"]["actions"]
    actions["Record_Published_Job"] = http_sharepoint(settings,"Record_Published_Job",item(settings,"releases",ID),
        "Published_And_Verified", body=json_body(settings.entities["releases"],{
            "State":"'Veröffentlicht'","Receipt":"string(outputs('Published_And_Verified'))",
        }),match=etag("Read_Claimed_Job"))
    actions["Record_Published_Case"] = patch_case(settings,"Record_Published_Case",None,job_case_id,
        etag("Read_Review_Before_Commit"),{"ReleaseStatus":"'Veröffentlicht'","Resolution":"'Invoices, Kostenpositionen und Excel wurden abgeglichen.'"},
        "Published_And_Verified")
    wrap_release_errors(built, settings, job_case_id)
    return built


def wrap_release_errors(flow, settings, case_id):
    """Keep failures visible, including connector failures after a conditional write."""
    definition = flow["definition"]
    program = definition["actions"]
    starting = ("Read_Release_Job", "Read_Review_Case", "Verify_Release_Job",
                "Claim_Release_Job", "Read_Claimed_Job", "Verify_Claimed_Job")
    main = {name: program[name] for name in starting}
    scope = {name: node for name, node in program.items() if name not in starting}
    scope["Resolve_Publication_Actor"]["runAfter"] = {}
    receipt_state = "body('Read_Claimed_Job')?['d']?['Receipt']"
    problem = "Die Übernahme konnte nicht bestätigt werden. Der bisherige Excel-Stand bleibt verfügbar."

    def state_updates(prefix, message):
        job_tag = etag("Read_Claimed_Job")
        case_tag = etag("Read_Review_Case")
        return {
            prefix + "_Job":http_sharepoint(settings,prefix+"_Job",item(settings,"releases",ID),
                body=json_body(settings.entities["releases"],{"State":"'Übernahmefehler'","Receipt":receipt_state}),
                match=job_tag),
            prefix + "_Case":patch_case(settings,prefix+"_Case",None,case_id,case_tag,
                {"ReleaseStatus":"'Übernahmefehler'","Resolution":literal(message)}),
        }

    def finalize_guard(nodes):
        for name, node in list(nodes.items()):
            if node["type"] == "Terminate":
                if name in {"Reject_Unbound_Release","Reject_Claim"}:
                    continue
                message = node.get("inputs",{}).get("runError",{}).get("message", problem)
                prefix = "Receipt_" + name
                updates = state_updates(prefix, message)
                node["runAfter"] = {key:EXPLICIT_RESULTS for key in updates}
                nodes.update(updates)
            else:
                for children in (node.get("actions"), node.get("else",{}).get("actions")):
                    if children:
                        finalize_guard(children)
    finalize_guard(scope)
    main["Publish_Invoice"] = action("Publish_Invoice","Scope","Verify_Claimed_Job",actions=scope)
    failure = action("Inspect_Publication_Failure","Scope",actions={
        "Read_Pointer_After_Failure":http_sharepoint(settings,"Read_Pointer_After_Failure",item(settings,"pointer",str(settings.pointer_id),POINTER_FIELDS)),
    })
    failure["runAfter"] = {"Publish_Invoice":["Failed","TimedOut"]}
    active = condition("Pointer_Was_Already_Committed","Read_Pointer_After_Failure",
        f"equals(body('Read_Pointer_After_Failure')?['d']?['ReleaseId'],body('Read_Release_Job')?['d']?['ReleaseKey'])",{})
    active["actions"] = {
        "Confirm_Job_After_Pointer":http_sharepoint(settings,"Confirm_Job_After_Pointer",item(settings,"releases",ID),
            body=json_body(settings.entities["releases"],{"State":"'Veröffentlicht'",
                "Receipt":"body('Read_Pointer_After_Failure')?['d']?['Manifest']"}),match=etag("Read_Claimed_Job")),
        "Confirm_Case_After_Pointer":patch_case(settings,"Confirm_Case_After_Pointer",None,case_id,etag("Read_Review_Case"),
            {"ReleaseStatus":"'Veröffentlicht'","Resolution":"'Excel-Veröffentlichung wurde unabhängig zurückgelesen.'"}),
    }
    pointer_after_failure = record("Read_Pointer_After_Failure")
    baseline = record("Read_Active_Pointer")
    restore = condition("Clear_Our_Failed_Reservation",None,all_of(
        f"equals({pointer_after_failure}?['Manifest'],concat('GP-COST-SYNC:',workflow()?['run']?['name']))",
        f"equals({pointer_after_failure}?['ReleaseId'],{baseline}?['ReleaseId'])",
        genuine_tag(etag("Read_Pointer_After_Failure"))),{})
    restore["actions"]["Restore_Pointer_Manifest"] = http_sharepoint(settings,"Restore_Pointer_Manifest",
        item(settings,"pointer",settings.pointer_id),
        body=json_body(settings.entities["pointer"],{"Manifest":f"{baseline}?['Manifest']"}),
        match=etag("Read_Pointer_After_Failure"))
    failed = state_updates("Failed_Release",problem)
    for node in failed.values():
        node["runAfter"] = {"Clear_Our_Failed_Reservation":EXPLICIT_RESULTS}
    active["else"]["actions"] = {"Clear_Our_Failed_Reservation":restore, **failed}
    failure["actions"]["Pointer_Was_Already_Committed"] = active
    main["Inspect_Publication_Failure"] = failure
    definition["actions"] = main


def build_portal_flows(settings):
    return {"invoice-intake":intake_flow(settings),"invoice-decision":decision_flow(settings),
            "invoice-publication":publication_flow(settings),"invoice-recovery":recovery_flow(settings)}


if __name__ == "__main__":
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("bindings",type=Path)
    command.add_argument("out",type=Path)
    args = command.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    settings = Bindings.load(json.loads(args.bindings.read_text()))
    (args.out / "invoice-connector.openapi.json").write_text(json.dumps(connector(settings),ensure_ascii=False,indent=2)+"\n",
                                                              encoding="utf-8")
    for name, flow in build_portal_flows(settings).items():
        (args.out / (name + ".json")).write_text(json.dumps(flow, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
