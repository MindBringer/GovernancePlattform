"""SharePoint fields and form sections for manually checked invoices."""

from xml.etree.ElementTree import Element, SubElement, tostring

POSITION_TITLE_HELP = "Leistung kurz benennen. Bei einer Sammelposition den gemeinsamen Zweck nennen, zum Beispiel ERP-Dienstleistungen inklusive Reise und Hotel."


def fields(rules, position_list_id=None, pick_field="Title"):
    # Dict order is also the basic form order when modern layouts are unavailable.
    position = {
        "ReviewCaseId": ("Prüffall-ID", "Number", "Die Nummer oben im Prüffall eintragen. Für alle Positionen und die Freigabe gilt dieselbe Nummer.", True, {"Decimals": "0", "Min": "1", "Indexed": "TRUE"}),
        "LineNumber": ("Positionsnummer", "Number", "Bei einer Sammelposition 1 eintragen. Mehrere Erfassungszeilen mit 1, 2, 3 fortlaufend nummerieren.", True, {"Decimals": "0", "Min": "1"}),
        "Quantity": ("Menge", "Number", "Bei einer Pauschale oder Sammelposition 1 eintragen. Sonst die abgerechnete Menge aus dem Beleg übernehmen.", True, {"Decimals": "3", "Min": "0.001", "default": "1"}),
        "UnitNet": ("Einzelpreis netto (€)", "Currency", "Bei Menge 1 ist das Feld optional. Bei jeder anderen Menge den Nettopreis pro Einheit eintragen. Menge mal Einzelpreis muss zum Positionsnetto passen.", False, {"Decimals": "2", "LCID": "1031"}),
        "NetAmount": ("Positionsnetto (€)", "Currency", "Betrag ohne Umsatzsteuer. Bei einer Sammelposition die Nettobeträge der zusammengefassten Belegzeilen addieren.", True, {"Decimals": "2", "LCID": "1031"}),
        "TaxRate": ("Umsatzsteuersatz (%)", "Number", "Den Steuersatz als Zahl eingeben, zum Beispiel 19 oder 0. Für verschiedene Steuersätze eigene Zeilen anlegen.", True, {"Decimals": "2", "Min": "0", "Max": "100"}),
        "ServiceFrom": ("Leistung von", "DateTime", "Ersten belegten Leistungs- oder Liefertag eintragen. Die Kostenübersicht verwendet den Leistungszeitraum.", True, {"Format": "DateOnly"}),
        "ServiceTo": ("Leistung bis", "DateTime", "Letzten belegten Leistungstag eintragen. Bei einer eintägigen Leistung gilt in beiden Feldern dasselbe Datum.", True, {"Format": "DateOnly"}),
        "CostCategory": ("Kostenart", "Choice", "Kategorie für Excel wählen. Reise- und Hotelkosten dürfen mit der zugehörigen Dienstleistung zusammengefasst werden, wenn die Kosten demselben Auswertungsmonat zugeordnet werden.", True, {"choices": rules["categories"]}),
        "Recurrence": ("Wiederholung", "Choice", "Bei einem einzelnen Auftrag Einmalig wählen. Eine dokumentierte Vertragsrate entsprechend ihrem Abrechnungstakt kennzeichnen.", True, {"choices": rules["repeat"]}),
    }
    approval = {
        "ReviewCaseId": ("Prüffall-ID", "Number", "Dieselbe Nummer wie bei den erfassten Positionen verwenden.", True, {"Decimals": "0", "Min": "1", "Indexed": "TRUE"}),
        "InvoiceVendor": ("Lieferant", "Text", "Name des Rechnungsausstellers laut Beleg.", True, {"MaxLength": "160"}),
        "InvoiceNumber": ("Rechnungsnummer", "Text", "Rechnungsnummer genau wie auf dem Beleg übernehmen.", True, {"MaxLength": "80"}),
        "InvoiceDate": ("Rechnungsdatum", "DateTime", "Datum des Originalbelegs.", True, {"Format": "DateOnly"}),
        "DueDate": ("Fällig am", "DateTime", "Das ausdrücklich angegebene Fälligkeitsdatum eintragen. Bei einer Zahlungsbedingung wie „sofort netto“ ohne Datumsangabe kann das Feld leer bleiben.", False, {"Format": "DateOnly"}),
        "InvoiceNet": ("Rechnungsnetto (€)", "Currency", "Gesamtnetto auf dem Beleg. Die ausgewählten Erfassungszeilen müssen zusammen genau diesen Betrag ergeben.", True, {"Decimals": "2", "LCID": "1031"}),
        "InvoiceTax": ("Umsatzsteuer (€)", "Currency", "Gedruckten Steuerbetrag übernehmen. Bei einem steuerfreien Beleg 0 eintragen.", True, {"Decimals": "2", "LCID": "1031"}),
        "InvoiceGross": ("Rechnungsbrutto (€)", "Currency", "Endbetrag einschließlich Steuer. Rechnungsnetto plus Umsatzsteuer muss zum Rechnungsbrutto passen.", True, {"Decimals": "2", "LCID": "1031"}),
        "ExpectedLines": ("Anzahl erfasster Positionen", "Number", "Die ausgewählten Zeilen aus der Positionserfassung zählen. Bei einer Sammelposition steht hier 1, auch wenn mehrere Zeilen auf dem Original stehen.", True, {"Decimals": "0", "Min": "1", "Max": str(rules["sharePointForm"]["maxPositions"])}),
        "SelectedLines": ("Erfasste Positionen", "LookupMulti", "Die gespeicherten Positionen dieser Prüffall-ID auswählen. Bei einer Sammelposition genau die eine Zeile auswählen.", True,
                          {"Mult": "TRUE", "List": "{" + (position_list_id or "") + "}", "ShowField": pick_field}),
        "ConfirmApproval": ("Freigabe bestätigen", "Choice", "Nach dem Abgleich mit dem Original „Freigabe erteilen“ wählen und speichern. Das startet die Veröffentlichung.", True, {"choices": ["Freigabe erteilen"]}),
        "ProcessingStatus": ("Verarbeitung", "Text", "Status des automatischen Abgleichs.", False, {"ShowInNewForm": "FALSE", "ShowInEditForm": "FALSE"}),
        "ProcessingMessage": ("Rückmeldung", "Note", "Abgleich oder notwendige Korrektur.", False, {"ShowInNewForm": "FALSE", "ShowInEditForm": "FALSE", "RichText": "FALSE"}),
        "GeneratedVersion": ("Vorschlagsversion", "Text", "Automatisch aus Beleg und ausgewählten Positionen erzeugt.", False,
                             {"ShowInNewForm": "FALSE", "ShowInEditForm": "FALSE", "MaxLength": "64"}),
    }
    return position, approval


def field_xml(name, spec):
    title, kind, description, required, metadata = spec
    attributes = {key: value for key, value in metadata.items() if key not in {"choices", "default"}}
    root = Element("Field", {"Name": name, "StaticName": name, "DisplayName": title, "Type": kind,
                             "Description": description, "Required": "TRUE" if required else "FALSE", **attributes})
    if "choices" in metadata:
        choices = SubElement(root, "CHOICES")
        for choice in metadata["choices"]:
            SubElement(choices, "CHOICE").text = choice
    if "default" in metadata:
        SubElement(root, "Default").text = metadata["default"]
    return tostring(root, encoding="unicode")


def form_layout(title, hints, sections, link=None):
    children = [
        {"elmType": "div", "attributes": {"class": "ms-fontSize-20 ms-fontWeight-semibold"}, "txtContent": title},
        *({"elmType": "div", "style": {"margin-top": "6px"}, "txtContent": hint} for hint in hints),
    ]
    if link:
        url, label = link
        children.append({"elmType": "a", "attributes": {"href": url, "target": "_blank"},
                         "style": {"margin-top": "6px", "display": "inline-block"}, "txtContent": label})
    return {
        "headerJSONFormatter": {"elmType": "div", "style": {"padding": "8px 0 16px"}, "children": children},
        "bodyJSONFormatter": {"sections": [{"displayname": name, "fields": items} for name, items in sections]},
    }


def position_form():
    return form_layout("Position erfassen", [
        "Felder mit * sind Pflicht. Die Prüffall-ID verbindet die Zeile mit dem Original.",
        "Sammelpositionen sind möglich, wenn die zusammengefassten Kosten zum selben Auswertungsmonat sowie zur selben Kostenart und zum selben Steuersatz gehören.",
    ], [
        ("Beleg und Position", ["Prüffall-ID", "Positionsnummer", "Leistung oder Artikel"]),
        ("Beträge", ["Menge", "Einzelpreis netto (€)", "Positionsnetto (€)", "Umsatzsteuersatz (%)"]),
        ("Zeitraum und Zuordnung", ["Leistung von", "Leistung bis", "Kostenart", "Wiederholung"]),
    ])


def approval_form(position_url):
    return form_layout("Rechnung manuell freigeben", [
        "Felder mit * sind Pflicht. Erst die Positionen speichern und dann unten auswählen.",
        "Bei einer Sammelposition genau eine Zeile auswählen und als Anzahl 1 eintragen.",
    ], [
        ("Rechnungsbezug", ["Prüffall-ID", "Lieferant", "Rechnungsnummer", "Rechnungsdatum", "Fällig am", "Bezeichnung"]),
        ("Belegbeträge", ["Rechnungsnetto (€)", "Umsatzsteuer (€)", "Rechnungsbrutto (€)"]),
        ("Positionen und Freigabe", ["Anzahl erfasster Positionen", "Erfasste Positionen", "Freigabe bestätigen"]),
        ("Rückmeldung", ["Verarbeitung", "Rückmeldung"]),
    ], (position_url, "Positionen erfassen"))
