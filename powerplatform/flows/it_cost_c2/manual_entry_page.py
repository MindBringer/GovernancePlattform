"""Render the SharePoint pages that keep the original next to the manual forms."""

from html import escape
from json import dumps
from urllib.parse import urlencode, urlsplit
from uuid import NAMESPACE_URL, uuid5


EMBED = "490d7c76-1824-45b2-9de3-676421c997fa"
POSITION_PAGE = "IT-Kosten-Erfassung.aspx"
APPROVAL_PAGE = "IT-Kosten-Freigabe.aspx"
POSITION_LIST = "ITKostenErfasstePositionen"
APPROVAL_LIST = "ITKostenManuelleFreigaben"
REVIEW_LIST = "ITKostenRechnungspruefung"


def chooser_layout():
    """Open the PDF inside the original pane using normal SharePoint authentication."""
    preview = "[$ReviewSourcePreview]"
    return {
        "$schema": "https://developer.microsoft.com/json-schemas/sp/v2/row-formatting.schema.json",
        "hideColumnHeader": True,
        "hideSelection": True,
        "rowFormatter": {
            "elmType": "div",
            "style": {"padding": "10px 8px", "width": "100%"},
            "children": [
                {"elmType": "div", "txtContent": "='Prüffall ' + [$ID] + ' · ' + [$Title]",
                 "attributes": {"class": "ms-fontWeight-semibold"}},
                {"elmType": "a", "txtContent": "PDF hier anzeigen",
                 "attributes": {"href": preview, "target": "_self", "data-interception": "off"},
                 "style": {"display": f"=if({preview} == '', 'none', 'inline-block')", "margin-top": "4px"}},
                {"elmType": "div", "columnFormatterReference": "[$SourceInvoice]", "style": {"margin-top": "4px"}},
            ],
        },
    }


def _json_attr(value):
    return escape(dumps(value, ensure_ascii=False, separators=(",", ":")), quote=True)


def _position(column, order):
    return {"controlIndex": order, "zoneIndex": 1, "sectionIndex": column, "sectionFactor": 6, "layoutIndex": 1}


def _control(content, data):
    return (
        f'<div data-sp-canvascontrol="" data-sp-canvasdataversion="1.0" '
        f'data-sp-controldata="{_json_attr(data)}">{content}</div>'
    )


def _text(page, column, content):
    data = {"editorType": "CKEditor", "controlType": 4, "id": str(uuid5(NAMESPACE_URL, page + f"#text-{column}")),
            "position": _position(column, 1), "emphasis": {"zoneEmphasis": 0}}
    return _control(f'<div data-sp-rte="">{content}</div>', data)


def _frame(page, column, title, source):
    instance = str(uuid5(NAMESPACE_URL, page + f"#frame-{column}"))
    code = f'<iframe title="{escape(title)}" width="100%" height="740" src="{escape(source, quote=True)}" allowfullscreen=""></iframe>'
    properties = {
        "id": EMBED, "instanceId": instance, "title": "Einbetten", "description": "", "dataVersion": "1.0",
        "properties": {"embedCode": code, "cachedEmbedCode": code, "shouldScaleWidth": True, "tempState": {}},
        "serverProcessedContent": {"htmlStrings": {}, "searchablePlainTexts": {"captionText": ""},
                                   "imageSources": {}, "links": {}},
    }
    data = {"controlType": 3, "id": instance, "webPartId": EMBED, "position": _position(column, 2),
            "emphasis": {"zoneEmphasis": 0}}
    content = f'<div data-sp-webpart="" data-sp-webpartdataversion="1.0" data-sp-webpartdata="{_json_attr(properties)}"></div>'
    return _control(content, data)


def _link(url, text, *, new_tab=False):
    target = ' target="_blank" rel="noopener"' if new_tab else ""
    return f'<a href="{escape(url, quote=True)}"{target}>{escape(text)}</a>'


def split_entry_canvas(site, review_view, *, approval=False):
    root = urlsplit(site)
    review = urlsplit(review_view)
    eligible_view_prefix = root.path + f"/Lists/{REVIEW_LIST}/"
    if root.scheme != "https" or review.scheme != "https" or review.netloc != root.netloc or not review.path.startswith(eligible_view_prefix):
        raise ValueError("The original chooser must be a review view on the same SharePoint site.")
    filename, list_name = (APPROVAL_PAGE, APPROVAL_LIST) if approval else (POSITION_PAGE, POSITION_LIST)
    page = f"{site}/SitePages/{filename}"
    direct_form = f"{site}/Lists/{list_name}/NewForm.aspx"
    saved = f"{site}/Lists/{list_name}/AllItems.aspx?env=Embedded"
    form = direct_form + "?" + urlencode({"env": "Embedded", "Source": saved})
    source = review_view + "?env=Embedded"
    title = "Manuelle Freigabe" if approval else "Position erfassen"
    adjacent = f"{site}/SitePages/" + (POSITION_PAGE if approval else APPROVAL_PAGE)
    next_step = "Positionen erfassen" if approval else "Zur manuellen Freigabe"
    instruction = "Gespeicherte Zeilen dieses Falls auswählen. Für eine Sammelposition 1 als Anzahl eintragen." if approval else (
        "Prüffall-ID aus der Auswahl links übernehmen. Die Zeile speichern und danach zur Freigabe wechseln."
    )
    original_text = (
        "<h2>Originalbeleg</h2><p>Im linken Bereich den gewünschten Prüffall und dann <strong>PDF hier anzeigen</strong> wählen.</p>"
        f"<p>{_link(page, 'Belegauswahl in neuem Tab öffnen', new_tab=True)}</p>"
    )
    data_text = (
        f"<h2>{title}</h2><p>{instruction}</p>"
        f"<p>{_link(direct_form, 'Formular separat öffnen')} · {_link(adjacent, next_step)}</p>"
    )
    return "<div>" + _text(page, 1, original_text) + _frame(page, 1, "Originalbeleg auswählen", source) + (
        _text(page, 2, data_text) + _frame(page, 2, title, form)
    ) + "</div>"
