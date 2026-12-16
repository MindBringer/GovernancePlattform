"""Authenticated analysis and authorization for the Power Automate invoice flows."""

from datetime import datetime, timezone
import json
import logging
import os
from urllib.parse import unquote, urlsplit

import azure.functions as func
from azure.identity import ManagedIdentityCredential

from entra_membership import is_group_member, object_id
from graph_read import GraphRead, ReadDenied, ReadFailed
from portal_inventory import (COST_FIELDS, INVOICE_FIELDS, Scope, collect, day_from_column, get_item_id,
                              number_matches, original_link)
from portal_extract import read_original
from portal_review import InvalidDecision, apply_decision, assess, bind, fingerprint, publication_packet, validate

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)
GRAPH_SCOPE = "https://graph.microsoft.com/.default"
MAX_REQUEST_BYTES = 110_000


def response(payload, status=200):
    body = {name: value for name, value in payload.items() if value is not None}
    return func.HttpResponse(json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                             status_code=status, mimetype="application/json", charset="utf-8",
                             headers={"Cache-Control": "no-store"})


def scope_from_environment():
    return Scope(os.environ["GP_REVIEW_SITE_URL"], os.environ["GP_REVIEW_SITE_ID"],
                 os.environ["GP_REVIEW_INVOICES_ID"], os.environ["GP_REVIEW_COSTS_ID"],
                 os.environ["GP_REVIEW_LIBRARY_PATH"], tuple(json.loads(os.environ["GP_REVIEW_BUYERS"])))


def member(user_id, host):
    user_id = object_id(user_id)
    group = object_id(os.environ["GP_IT_APPROVAL_GROUP_ID"])
    identity = object_id(os.environ["GP_IT_APPROVAL_MI_CLIENT_ID"])
    with ManagedIdentityCredential(client_id=identity) as identity_provider:
        acl = GraphRead(identity_provider.get_token(GRAPH_SCOPE).token, host, seconds=38)
        return is_group_member(acl, group, user_id)


def intake_result(snapshot, buyers):
    status, reasons, proposal = assess(snapshot.draft, snapshot.match(snapshot.draft), buyers)
    draft = bind({**snapshot.draft, "issues": reasons})
    return {"status": status, "draft": draft, "packet": publication_packet(draft, proposal) if proposal else None}


def checked_draft(value):
    if not isinstance(value, dict) or not value.get("version") or value["version"] != bind(value)["version"]:
        raise InvalidDecision("Der gespeicherte Vorschlag kann nicht sicher geprüft werden.")
    return value


def decision_result(payload, graph, scope, host):
    saved = checked_draft(payload.get("draft"))
    actor = payload.get("actor")
    request = payload.get("decision")
    if not isinstance(request, dict) or not member(actor, host):
        raise InvalidDecision("Nur Mitglieder der IT-Gruppe dürfen Rechnungen bearbeiten und freigeben.")
    snapshot = collect(graph, scope, saved["source"]["item"])
    if saved.get("booking") and saved["booking"] != snapshot.draft.get("booking") and request.get("action") != "retry":
        raise InvalidDecision("Der frühere Beleg oder seine Kostenpositionen haben sich geändert. Bitte erneut abgleichen.")
    edited = {"invoice": dict(saved["invoice"]), "lines": saved["lines"], "originalHash": saved["originalHash"]}
    changes = request.get("changes") or {}
    if isinstance(changes, dict) and isinstance(changes.get("invoice"), dict):
        edited["invoice"].update(changes["invoice"])
    if isinstance(changes, dict) and isinstance(changes.get("lines"), list):
        edited["lines"] = changes["lines"]
    if any(not isinstance(row, dict) for row in edited["lines"]):
        raise InvalidDecision("Die gemeldeten Positionen sind ungültig.")
    outcome, updated, packet = apply_decision(
        saved, request, actor_is_member=True, inventory=snapshot.match(edited),
        observed_source=snapshot.source, allowed_buyers=scope.buyers,
    )
    if outcome == "retry":
        return intake_result(snapshot, scope.buyers)
    return {"status": outcome, "draft": updated, "packet": packet, "actor": actor if packet else None}


def recover_intake(payload, graph, scope):
    legacy = payload.get("legacy") or {}
    existing = payload.get("existing") or {}
    source = existing.get("source") or legacy.get("source") or {}
    if not source.get("item") and "itemId" in legacy:
        source = {"item": legacy["itemId"], "sha256": legacy.get("sha256")}
    item = payload.get("item") or int(source.get("item") or 0)
    original_link = payload.get("sourceUrl") or ""
    if not item and original_link:
        link = urlsplit(original_link)
        if link.netloc != urlsplit(scope.site_url).netloc or link.scheme != "https":
            raise InvalidDecision("Der frühere Prüffall verweist nicht auf eine Rechnung in Invoices.")
        canonical_url = unquote(link._replace(query="", fragment="").geturl())
        drive = graph.library_id(scope.site_id, scope.invoices_id)
        files, _ = graph.drive_files(drive)
        candidates = [get_item_id(entry) for entry in files.values()
                      if isinstance(entry.get("file"),dict) and unquote(entry.get("webUrl") or "") == canonical_url]
        if len(candidates) != 1:
            raise InvalidDecision("Der verknüpfte Originalbeleg wurde in Invoices nicht eindeutig gefunden.")
        item = candidates[0]
    if not item:
        raise InvalidDecision("Im früheren Prüffall fehlt der Link zum Originalbeleg in Invoices.")
    snapshot = collect(graph, scope, item)
    if not source and original_link and unquote(original_link.split("?",1)[0].split("#",1)[0]) != unquote(snapshot.source["url"]):
        raise InvalidDecision("Der frühere Prüffall verweist auf einen anderen Originalbeleg.")
    if source and (int(source.get("item") or 0) != item or source.get("sha256") != snapshot.source["sha256"]):
        raise InvalidDecision("Der frühere Vorschlag gehört nicht zur aktuellen Originaldatei.")
    older = legacy.get("proposal")
    if snapshot.draft.get("booking"):
        # A legacy edit cannot replace the original evidence of an already posted invoice.
        return intake_result(snapshot, scope.buyers)
    if existing:
        saved = checked_draft(existing)
        if saved["manual"]:
            snapshot = type(snapshot)(snapshot.source, bind({**saved,"source":snapshot.source}), snapshot.invoice_rows,
                                      snapshot.cost_rows, snapshot.earlier_originals, snapshot.complete)
    elif older:
        from portal_review import INVOICE_FIELDS, LINE_FIELDS
        draft = snapshot.draft
        for key in INVOICE_FIELDS:
            if older.get(key) is not None:
                draft["invoice"][key] = older[key]
        if isinstance(older.get("lines"),list) and older["lines"]:
            draft["lines"] = [{key:value for key,value in row.items() if key in LINE_FIELDS}
                              for row in older["lines"] if isinstance(row,dict)]
        draft["manual"] = True
        draft["evidence"].update({f"invoice.{key}":"Vorhandener Prüfvorschlag" for key in INVOICE_FIELDS
                                  if older.get(key) is not None})
    elif original_link:
        # Legacy records linked to an original start as a draft for explicit IT review.
        snapshot.draft["manual"] = True
    return intake_result(snapshot, scope.buyers)


def verify_publication(payload, graph, scope, host):
    draft = checked_draft(payload.get("draft"))
    packet = payload.get("packet")
    if not isinstance(packet, dict):
        raise InvalidDecision("Der geprüfte Veröffentlichungsvorschlag fehlt.")
    problems, proposal = validate(draft["invoice"], draft["lines"])
    if problems or draft.get("issues") or draft.get("booking") or draft.get("document") != "invoice":
        raise InvalidDecision("Der Beleg benötigt eine weitere Prüfung.")
    if packet != publication_packet(draft, proposal):
        raise InvalidDecision("Vorschlag und Freigabe stimmen nicht überein.")
    authority = payload.get("authority")
    if authority == "it":
        if not member(payload.get("actor"), host):
            raise InvalidDecision("Die IT-Freigabe ist nicht mehr berechtigt.")
    elif authority == "rules":
        from portal_review import Inventory
        _, _, permitted = assess(draft, Inventory(True), scope.buyers)
        if permitted != proposal:
            raise InvalidDecision("Die automatische Zuordnung liegt außerhalb der freigegebenen Regeln.")
    else:
        raise InvalidDecision("Die Freigabeherkunft ist ungültig.")

    wanted = draft["source"]
    drive = graph.library_id(scope.site_id, scope.invoices_id)
    files, cursor = graph.drive_files(drive)
    candidates = [entry for entry in files.values() if isinstance(entry.get("file"), dict) and get_item_id(entry) == wanted["item"]]
    if len(candidates) != 1 or unquote(candidates[0].get("webUrl", "")) != unquote(wanted["url"]):
        raise InvalidDecision("Der Originalbeleg wurde verschoben oder fehlt.")
    digest, original_bytes = graph.read_file(drive, candidates[0], keep_bytes=authority == "rules")
    if authority == "rules":
        from portal_review import Inventory
        fresh = read_original(original_bytes, wanted, scope.buyers)
        _, _, eligible = assess(fresh, Inventory(True), scope.buyers)
        if eligible != proposal or fresh["originalHash"] != draft["originalHash"]:
            raise InvalidDecision("Die automatische Zuordnung stimmt nicht mehr mit dem Original überein.")
        if payload.get("beforeWorkbook") is True and not payload.get("resume"):
            snapshot = collect(graph, scope, wanted["item"])
            _, _, unique = assess(fresh, snapshot.match(fresh), scope.buyers)
            if unique != proposal:
                raise InvalidDecision("Der Bestandsabgleich verlangt jetzt eine IT-Prüfung.")
    if graph.drive_files(drive, cursor)[0] or digest != wanted["sha256"]:
        raise InvalidDecision("Das Original hat sich geändert. Bitte erneut prüfen.")
    # A second approval can finish between intake and publication, also under a zero-padded number.
    costs, _ = graph.list_rows(scope.site_id, scope.costs_id, COST_FIELDS)
    for row in number_matches(proposal, costs):
        if not (payload.get("resume") is True and row.get("field_14") == proposal["number"]
                and original_link(row) == unquote(wanted["url"])):
            raise InvalidDecision("Die Rechnung ist inzwischen in den Kostenpositionen erfasst. Bestand prüfen.")
    invoice_rows, _ = graph.list_rows(scope.site_id, scope.invoices_id, INVOICE_FIELDS)
    if str(wanted["item"]) not in invoice_rows:
        raise InvalidDecision("Der Bibliothekseintrag fehlt.")
    observed = invoice_rows[str(wanted["item"])]["fields"]
    if observed.get("_UIVersionString") != wanted["version"]:
        metadata_matches = (("Rechnungsnummer: " + proposal["number"]) in (observed.get("OrderDetails") or "") and
                            observed.get("VendorName") == proposal["vendor"] and
                            day_from_column(observed.get("InvoiceDate")) == proposal["date"]
                            and observed.get("AmountDue") == proposal["gross_cents"] / 100
                            and (not proposal.get("due") or day_from_column(observed.get("DueDate")) == proposal.get("due")))
        if not (payload.get("resume") is True and metadata_matches):
            raise InvalidDecision("Die Rechnungsdatei hat eine neuere Version. Bitte erneut prüfen.")
    result = {"status": "verified", "name": candidates[0]["name"], "version": observed.get("_UIVersionString"),
              "key": fingerprint([wanted["item"], packet["version"]])}
    if "existing" in payload:
        from workbook_release import render_report, verify_stored
        existing = payload["existing"]
        if isinstance(existing, dict) and "expectedStorageHash" in existing:
            result["packet"] = verify_stored(existing)
            return result
        if payload.get("beforeWorkbook") is not True:
            raise InvalidDecision("Für die Excel-Erstellung ist die vollständige Vorprüfung erforderlich.")
        result["packet"] = render_report(payload["existing"], packet, result["name"], datetime.now(timezone.utc).date())
    return result


@app.route(route="it-kosten/{operation}", methods=["POST"], trigger_arg_name="request")
def invoice_portal(request: func.HttpRequest):
    operation = request.route_params.get("operation")
    if operation not in {"intake", "decision", "publication", "membership", "recovery"}:
        return response({"status": "invalid"}, 404)
    if len(request.get_body()) > (3_000_000 if operation == "publication" else MAX_REQUEST_BYTES):
        return response({"status": "invalid", "reason": "Der Vorgang ist zu umfangreich."}, 413)
    try:
        payload = request.get_json()
        if not isinstance(payload, dict):
            raise ValueError("Request body must be an object")
        scope = scope_from_environment()
        scope.validate()
        host = urlsplit(scope.site_url).hostname
        with ManagedIdentityCredential() as identity:
            graph = GraphRead(identity.get_token(GRAPH_SCOPE).token, host)
            if operation == "intake":
                result = intake_result(collect(graph, scope, payload.get("item")), scope.buyers)
            elif operation == "decision":
                result = decision_result(payload, graph, scope, host)
            elif operation == "membership":
                result = {"status": "member" if member(payload.get("actor"),host) else "denied"}
            elif operation == "recovery":
                result = recover_intake(payload, graph, scope)
            else:
                result = verify_publication(payload, graph, scope, host)
        return response(result)
    except InvalidDecision as error:
        return response({"status": "correction", "reason": str(error)})
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        logging.warning("Invalid invoice portal request: %s", type(error).__name__)
        return response({"status": "invalid", "reason": "Der Vorgang ist nicht vollständig konfiguriert."}, 400)
    except ReadDenied:
        return response({"status": "correction", "reason": "Microsoft Graph verweigert den Zugriff (HTTP 403). Die zugewiesenen Leserechte prüfen."})
    except ReadFailed:
        return response({"status": "retry", "reason": "Der Bestand kann derzeit nicht sicher gelesen werden."}, 503)
    except Exception as error:
        logging.error("Invoice portal unavailable: %s", type(error).__name__)
        return response({"status": "retry", "reason": "Die Verarbeitung ist vorübergehend nicht verfügbar."}, 503)
