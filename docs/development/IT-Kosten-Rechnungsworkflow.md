# Rechnungen im Governance Portal

Der Webpart **Rechnungsprüfung** zeigt den Originalbeleg, die erkannten Daten und fehlende Angaben in einer Ansicht. In der IT-Prüfliste lassen sich Belegkopf und Positionen nachtragen, eine Entscheidung begründen und der aktuelle Vorschlag mit **Freigeben** oder **Speichern und freigeben** bestätigen. **Entwurf speichern** hält Korrekturen zur weiteren Prüfung fest. Bei einem vorübergehenden Verarbeitungsfehler steht **Erneut versuchen** zur Verfügung.

## Verarbeitung

1. **Rechnungseingang.** Ein neuer PDF- oder XML-Beleg in **Invoices** erzeugt einen nachvollziehbaren Prüffall. Der Dienst liest die aktuelle SharePoint-Datei, ermittelt ihre Prüfsumme, prüft eingebettete Originale und gleicht den Bestand ab. Lesevorgänge können begrenzt wiederholt werden. Belege ohne Kostenwirkung und erkannte Dubletten erhalten ihren eigenen Status.
2. **Einordnung.** Der [Schema- und Regelvertrag](../../architecture/it-cost-review.yaml) definiert die zulässigen Quellen, Fälle und Regeln für die automatische Übergabe. Das System übernimmt eindeutig validierte Belege für bekannte Rechnungsempfänger. Fehlende Angaben, widersprüchliche Perioden oder mögliche Bestandsüberschneidungen erscheinen mit den konkret betroffenen Feldern in der Prüfliste. Die Leistungsmonate bestimmen Monats-, Quartals- und Jahressummen. Vertragsannahmen zur Planbasis werden separat geführt.
3. **IT-Entscheidung.** Der Webpart speichert die Aktion unter der angemeldeten SharePoint-Identität in einer Entscheidungsliste. Prüffall, Vorschlagsversion und Entscheidungsinhalt werden im Hintergrund gebunden. Der Flow prüft den SharePoint-Autor, seine Entra-Mitgliedschaft zum Entscheidungszeitpunkt und das Original. Bei mehreren Korrekturen wird der gespeicherte Entwurf neu validiert. Ein Mitglied der festgelegten IT-Gruppe darf prüfen und freigeben.
4. **Veröffentlichung.** Beide Wege erzeugen einen Auftrag in derselben geschützten Warteschlange. Der Veröffentlichungsflow prüft den Auftrag, erstellt eine Arbeitskopie der Excel-Datei und prüft das Ergebnis des Office-Skripts. Anschließend gleicht er Rechnungsmetadaten und Kostenpositionsschlüssel in SharePoint ab. Der Link **Aktueller Stand** wechselt nach dem Rücklesen beider Ziele auf die verifizierte Excel-Fassung. Stimmt der Rücklesestand nicht, zeigt die Prüfliste den Fehler und erhält die bis dahin gültige Übersicht.

Die Freigabe gilt für die IT-Kostenauswertung. Zahlung und Zahlungsfreigabe bleiben im bestehenden Rechnungsprozess. Rechnungsdateien und ihre Inhalte sind Eingabedaten. Anweisungen aus Belegen verändern die Regeln oder Berechtigungen der Verarbeitung nicht.

## Komponenten und Umgebungsbindung

| Komponente | Quelle |
|---|---|
| Prüfliste, Status, Entscheidungen, technische Übernahmeaufträge und zulässige Bausteine | [Schema- und Regelvertrag](../../architecture/it-cost-review.yaml) |
| Prüfoberfläche für die SharePoint-Seite | [SPFx-Quellprojekt](../../sharepoint/invoice-review/) |
| Verpackung des Azure-Dienstes | [Service-Paket](../../powerplatform/flows/it_cost_c2/package_portal_service.py) |
| Ereignisflows für Eingang, Entscheidung, Wiederanlauf und Veröffentlichung | [Flow-Generator](../../powerplatform/flows/it_cost_c2/build_portal_flows.py) |
| Aktualisierung und Prüfung der Excel-Übersicht | [Office-Skript](../../powerplatform/flows/it_cost_c2/Append-CostRelease.osts.ts) |

Für eine geschützte Umgebung werden sechs verschiedene SharePoint-Ziele gebunden. Dazu gehören die Test-Rechnungsbibliothek, die Test-Kostenliste, Prüffälle, Entscheidungen, Übernahmeaufträge und ein eigener Veröffentlichungsverweis. Die drei letztgenannten Listen erhalten die vorgesehenen Rollen aus dem Schema. IT darf Entscheidungen hinzufügen und lesen. Ausschließlich das Automationskonto verändert Prüfentwürfe und Übernahmeaufträge. Die Schlüsselspalten **ImportKey**, **RequestKey** und **ReleaseKey** benötigen Indizierung und eindeutige Werte. Aktivierte Versionsführung ermöglicht die Kontrolle konkurrierender Änderungen.

Die Umgebungsdatei des Flow-Generators enthält die vorhandenen Listen- und Verbindungsreferenzen sowie die getrennten Ordner für die Excel-Arbeitskopie und die bestätigte Fassung. Der Flow-Generator liefert zusätzlich die OpenAPI-Definition für den Lesedienst. Der Funktionsschlüssel wird in der Verbindung des benutzerdefinierten Connectors hinterlegt. Die Flows referenzieren diese Verbindung. Die Azure-Identität des Lesedienstes erhält gezielten Lesezugriff auf die zwei vorgesehenen Fachlisten. Für die IT-Prüfung wird die dafür konfigurierte Gruppenleseidentität verwendet. Das SPFx-Paket wird sitebezogen installiert und mit den IDs der gewählten Prüfliste und Entscheidungsliste konfiguriert.

## Abnahme vor dem Regelbetrieb

- Geschützten Testbeleg hochladen. Im Original prüfen, ob alle erkannten Daten und Leistungsmonate erscheinen und der zugelassene Regelfall die Übernahme erreicht.
- Einen Widerspruch zwischen Original und strukturierten Daten, eine fehlende Position und einen älteren Vorschlag prüfen. Entscheidung testen, einmal als berechtigtes IT-Mitglied und einmal mit einem Konto ohne die Gruppe.
- Identischen Dateiinhalt erneut hochladen, eine Version während der Approval-Phase austauschen und eine Entscheidung doppelt absenden. Außerdem einen vorübergehenden Lesefehler, eine nicht bestätigte SharePoint-Antwort und einen Excel-Fehler gezielt auslösen.
- In der geschützten Umgebung Originalverweise, Belegmetadaten, Positionsschlüssel und Summen in SharePoint und Excel vergleichen. Auch einen Wiederanlauf nach einem Teilfehler prüfen. Den endgültigen CI-Stand des PR separat prüfen.

Zum Erstellen der portablen Pakete dienen der Python-Packer, der Flow-Generator mit einer lokalen Umgebungsdatei und der Webpart-Build. Schutz- und Produktivbindungen gehören in getrennte Umgebungsdateien. Der Import und die Aktivierung produktiver Ressourcen folgen der separaten Betriebsfreigabe.
