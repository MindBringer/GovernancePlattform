"""Project a sealed invoice proposal into a readable SharePoint review form."""

from copy import deepcopy
from datetime import date, datetime, time, timezone
from json import dumps
from zoneinfo import ZoneInfo

from manual_entry_page import POSITION_PAGE


REVIEW_FIELDS = {
    "ReviewVendor": ("Lieferant", "vendor", "text"),
    "ReviewNumber": ("Rechnungsnummer", "number", "text"),
    "ReviewInvoiceDate": ("Rechnungsdatum", "date", "date"),
    "ReviewDueDate": ("Fällig am", "due", "date"),
    "ReviewNet": ("Rechnungsnetto (€)", "net_cents", "amount"),
    "ReviewTax": ("Umsatzsteuer (€)", "tax_cents", "amount"),
    "ReviewGross": ("Rechnungsbrutto (€)", "gross_cents", "amount"),
}


def calendar_value(value):
    return datetime.combine(date.fromisoformat(value), time(12), tzinfo=ZoneInfo("Europe/Berlin")).astimezone(
        timezone.utc
    ).isoformat().replace("+00:00", "Z")


def euros(cents):
    return f"{cents / 100:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".") + " €"


def display_day(value):
    return date.fromisoformat(value).strftime("%d.%m.%Y") if value else "offen"


def review_values(proposal):
    values = {}
    for field, (_, key, kind) in REVIEW_FIELDS.items():
        value = proposal.get(key)
        if value is not None and kind == "date":
            value = calendar_value(value)
        elif value is not None and kind == "amount":
            value = value / 100
        values[field] = value
    lines = []
    for line in proposal.get("lines", []):
        text = f"{line['number']}. {line['label']} · {euros(line['net_cents'])} netto"
        dates = f"{display_day(line.get('start'))} bis {display_day(line.get('end'))}"
        category = line.get("category") or "Kostenart offen"
        repeat = line.get("recurrence") or "Wiederholung offen"
        lines.append(f"{text}\n{dates} · {category} · {repeat}")
    values["ReviewLines"] = "\n\n".join(lines) or None
    return values


def original_column():
    return {
        "$schema": "https://developer.microsoft.com/json-schemas/sp/v2/column-formatting.schema.json",
        "elmType": "a", "txtContent": "Originalrechnung öffnen",
        "attributes": {"href": "@currentField", "target": "_blank", "rel": "noopener"},
        "style": {"display": "=if(@currentField == '', 'none', 'inline-block')"},
    }


def original_preview():
    return {
        "elmType": "button", "txtContent": "PDF-Vorschau",
        "attributes": {"class": "ms-fontColor-themePrimary", "title": "Original in SharePoint anzeigen"},
        "style": {"display": "=if([$ReviewSourcePreview] == '', 'none', 'inline-block')",
                  "background-color": "transparent", "border-width": "0", "cursor": "pointer"},
        "customRowAction": {"action": "embed", "actionInput": {"src": "[$ReviewSourcePreview]", "height": "720", "width": "800"}},
    }


def form():
    comparison = {
        "elmType": "a", "txtContent": "Beleg und Vorschlag nebeneinander",
        "attributes": {"href": "[$ReviewComparisonPage]"},
        "style": {"display": "=if([$ReviewComparisonPage] == '', 'none', 'inline-block')", "margin-right": "16px"},
    }
    manual_entry = {
        "elmType": "a", "txtContent": "Beleg und Eingabe nebeneinander",
        "attributes": {"href": f"=@currentWeb + '/SitePages/{POSITION_PAGE}'"},
        "style": {"margin-right": "16px", "display": (
            "=if(([$ReviewState] == 'Offen' || [$ReviewState] == 'In Prüfung') && "
            "[$ProposalVersion] == '' && [$ReviewPublicationResult] == '', 'inline-block', 'none')"
        )},
    }
    header = [
        {"elmType": "div", "txtContent": "='Prüffall ' + [$ID] + ' · ' + if([$ReviewNumber] == '', [$Title], [$ReviewNumber])",
         "attributes": {"class": "ms-fontSize-20 ms-fontWeight-semibold"}},
        {"elmType": "div", "style": {"margin-top": "10px"}, "children": [manual_entry, comparison, original_preview()]},
    ]
    return {
        "headerJSONFormatter": {"elmType": "div", "style": {"padding": "8px 0 16px"}, "children": header},
        "bodyJSONFormatter": {"sections": [
            {"displayname": "Original und Prüfhinweis", "fields": ["Originalrechnung", "Prüfstatus", "Klärgrund", "Veröffentlichung"]},
            {"displayname": "Rechnungsdaten aus dem Beleg", "fields": [spec[0] for spec in REVIEW_FIELDS.values()]},
            {"displayname": "Positionsvorschlag", "fields": ["Vorgeschlagene Positionen"]},
            {"displayname": "Bearbeitung", "fields": ["Zuständig", "Begründung"]},
            {"displayname": "Freigabedaten für vollständige Vorschläge", "fields": ["Vorschlagsversion"]},
        ]},
    }


def publication_column():
    return {
        "$schema": "https://developer.microsoft.com/json-schemas/sp/v2/column-formatting.schema.json",
        "elmType": "div",
        "children": [
            {"elmType": "a", "attributes": {"href": "=if([$ReviewComparisonPage] == '', @currentWeb + '/Lists/ITKostenRechnungspruefung/DispForm.aspx?ID=' + [$ID], [$ReviewComparisonPage])"},
             "style": {"margin-right": "12px"}, "txtContent": "Beleg und Vorschlag prüfen"},
            original_preview(),
        ],
    }


def uri_parameters(value):
    return dumps(value, ensure_ascii=False, separators=(",", ":"))


def configure_reader_retries(definition):
    reader = definition["actions"]["Read_Invoice"]
    if reader["type"] != "OpenApiConnection":
        raise ValueError("Read_Invoice must be the authenticated invoice reader")
    # An unstable library snapshot returns 503 before the flow writes a review case.
    reader["inputs"]["retryPolicy"] = {"type": "exponential", "count": 3, "interval": "PT30S"}


def intake_with_prefill(template, source_list):
    """Populate visible fields while the existing intake creates the review case."""
    updated = deepcopy(template)
    definition = updated["definition"]
    configure_reader_retries(definition)
    branch = definition["actions"]["One_Readable_Case"]["actions"]["Source_Matches_Upload"]["actions"]["Only_New_Import_Key"]["actions"]
    create = branch["Create_Protected_Review"]
    params = create["inputs"]["parameters"]
    # The prior intake uses the same bound source check for both ProposalData and the ready state.
    case = "first(body('Read_Invoice')?['cases'])"
    packet = f"{case}?['source']?['publicationDraft']?['packet']"
    bound = params["item/ProposalVersion"].removeprefix("@if(").split(f",{packet}?['version'],'')")[0]
    assert bound.startswith("and(") and "sha256" in bound
    proposal = "outputs('Bind_Prefill')"
    ready = f"and({bound},empty({case}?['source']?['publicationDraft']?['reason']),not(empty({packet}?['proposal']?['lines'])))"
    params["item/ProposalVersion"] = f"@if({ready},{packet}?['version'],'')"
    params["item/ReviewReason"] = (
        f"@if({ready},'Rechnungsdaten und Positionen aus dem Beleg übernommen. Bitte vor der Freigabe am Original prüfen.',"
        f"concat('Manuelle Prüfung erforderlich. ',coalesce({case}?['source']?['publicationDraft']?['reason'],'Vorschlag unvollständig.')))"
    )
    for field, (_, key, kind) in REVIEW_FIELDS.items():
        expr = f"{proposal}?['{key}']"
        if kind == "amount":
            expr = f"if(equals({expr},null),null,div(float(coalesce({expr},0)),100.0))"
        params["item/" + field] = "@" + expr
    params["item/ReviewLines"] = "@join(body('Format_Proposed_Positions'),decodeUriComponent('%0A%0A'))"
    unique_id = "body('Read_Prepared_Original')?['d']?['File']?['UniqueId']"
    params["item/ReviewSourcePreview"] = (
        f"@if(empty({unique_id}),null,concat('{params['dataset']}/_layouts/15/embed.aspx?UniqueId=',{unique_id}))"
    )
    item = "item()"
    def service_day(key):
        value = f"{item}?['{key}']"
        return f"if(empty({value}),'offen',formatDateTime(coalesce({value},'1900-01-01'),'dd.MM.yyyy'))"

    line_label = (
        f"@concat(string({item}?['number']),'. ',{item}?['label'],' · ',"
        f"formatNumber(div(float({item}?['net_cents']),100.0),'N2','de-DE'),' € netto',decodeUriComponent('%0A'),"
        f"{service_day('start')},' bis ',{service_day('end')},' · ',"
        f"coalesce({item}?['category'],'Kostenart offen'),' · ',coalesce({item}?['recurrence'],'Wiederholung offen'))"
    )
    auth = deepcopy(create["inputs"]["host"])
    auth["operationId"] = "HttpRequest"
    uri = f"@concat('_api/web/lists(guid''{source_list}'')/items(',string({case}?['itemId']),')?$select=File/UniqueId&$expand=File')"
    branch.update({
        "Bind_Prefill": {"type": "Compose", "runAfter": {}, "metadata": {"nodeId": "Bind_Prefill"},
                         "inputs": f"@if({bound},{packet}?['proposal'],json('{{}}'))"},
        "Format_Proposed_Positions": {"type": "Select", "runAfter": {"Bind_Prefill": ["Succeeded"]},
                                     "metadata": {"nodeId": "Format_Proposed_Positions"},
                                     "inputs": {"from": f"@coalesce({proposal}?['lines'],json('[]'))", "select": line_label}},
        "Read_Prepared_Original": {
            "type": "OpenApiConnection", "runAfter": {"Format_Proposed_Positions": ["Succeeded"]},
            "metadata": {"nodeId": "Read_Prepared_Original"},
            "inputs": {
                "host": auth, "authentication": create["inputs"]["authentication"], "retryPolicy": {"type": "none"},
                "parameters": {"dataset": params["dataset"], "parameters/method": "GET", "parameters/uri": uri,
                               "parameters/headers": "@json('{\"Accept\":\"application/json;odata=verbose\"}')"},
            },
        },
    })
    create["runAfter"] = {"Read_Prepared_Original": ["Succeeded", "Failed", "TimedOut"]}
    return updated
