# Rechnungen im Governance Portal

Der Webpart **Rechnungsprüfung** zeigt den Originalbeleg, die erkannten Daten und fehlende Angaben in einer Ansicht. In der IT-Prüfliste lassen sich Belegkopf und Positionen nachtragen, eine Entscheidung begründen und der aktuelle Vorschlag mit **Freigeben** oder **Speichern und freigeben** bestätigen. **Entwurf speichern** hält Korrekturen zur weiteren Prüfung fest. Bei einem vorübergehenden Verarbeitungsfehler steht **Erneut versuchen** zur Verfügung.

## Verarbeitung

1. **Rechnungseingang.** Ein neuer PDF- oder XML-Beleg in **Invoices** erzeugt einen nachvollziehbaren Prüffall. Der Dienst liest die aktuelle SharePoint-Datei, ermittelt ihre Prüfsumme, prüft eingebettete Originale und gleicht den Bestand ab. Lesevorgänge können begrenzt wiederholt werden. Belege ohne Kostenwirkung und erkannte Dubletten erhalten ihren eigenen Status.
2. **Einordnung.** Der [Schema- und Regelvertrag](../../architecture/it-cost-review.yaml) definiert die zulässigen Quellen, Fälle und Regeln für die automatische Übergabe. Das System übernimmt eindeutig validierte Belege für bekannte Rechnungsempfänger. Fehlende Angaben, widersprüchliche Perioden oder mögliche Bestandsüberschneidungen erscheinen mit den konkret betroffenen Feldern in der Prüfliste. Die Leistungsmonate bestimmen Monats-, Quartals- und Jahressummen. Vertragsannahmen zur Planbasis werden separat geführt.
3. **IT-Entscheidung.** Der Webpart speichert die Aktion unter der angemeldeten SharePoint-Identität in einer Entscheidungsliste. Prüffall, Vorschlagsversion und Entscheidungsinhalt werden im Hintergrund gebunden. Der Flow prüft den SharePoint-Autor, seine Entra-Mitgliedschaft zum Entscheidungszeitpunkt und das Original. Bei mehreren Korrekturen wird der gespeicherte Entwurf neu validiert. Ein Mitglied der festgelegten IT-Gruppe darf prüfen und freigeben.
4. **Veröffentlichung.** Beide Wege erzeugen einen Auftrag in derselben geschützten Warteschlange. Der Veröffentlichungsflow prüft den Auftrag, erstellt eine Arbeitskopie der Excel-Datei und prüft die vom Rechnungsdienst erstellte Excel-Fassung. Anschließend gleicht er Rechnungsmetadaten und Kostenpositionsschlüssel in SharePoint ab. Der Link **Aktueller Stand** wechselt nach dem Rücklesen beider Ziele auf die verifizierte Excel-Fassung. Stimmt der Rücklesestand nicht, zeigt die Prüfliste den Fehler und erhält die bis dahin gültige Übersicht.

Die Freigabe gilt für die IT-Kostenauswertung. Zahlung und Zahlungsfreigabe bleiben im bestehenden Rechnungsprozess. Rechnungsdateien und ihre Inhalte sind Eingabedaten. Anweisungen aus Belegen verändern die Regeln oder Berechtigungen der Verarbeitung nicht.

## Einstieg über IT-Kosten

Auf der Seite **IT-Kosten** zeigt der Webpart die Vorgänge, die das angemeldete Konto lesen darf. **Zu prüfen** enthält auch ältere offene Einträge. Vor deren Freigabe den Bestand prüfen. **In Übernahme** steht für vorgemerkte und laufende Veröffentlichungen. **Fehler** öffnet die betroffenen Vorgänge. **Alle Fälle** schließt abgelehnte Belege und Dubletten ein. Die Suche filtert alle Zähler. Die Beträge in der Liste sind Bruttobeträge. Die Auswertung weist Nettokosten nach Leistungsmonat aus.

Ein oder mehrere Originale auswählen oder auf **Belege hochladen** ziehen. Pro Beleg eine PDF-Datei bis 32 MB oder eine XML-Datei bis 2 MB verwenden. Der Upload unter der aktuellen SharePoint-Identität ersetzt keine Datei. **Aktualisieren** lädt die Vorgänge und den Verweis auf die zuletzt geprüfte Excel-Datei erneut. Bei einem unbestätigten Upload zuerst die Bibliothek öffnen. **Prüfen** öffnet den gewählten Fall neben dem Original, auch außerhalb der jüngsten 100 Fälle.

Für die Startseite das Website-Paket 1.2.0.0 installieren und denselben Webpart wie auf der Prüfseite mit `dashboard=true` einbinden. `reviewListId`, `decisionListId`, `invoiceListId` und `pointerListId` bezeichnen die lokalen Listen. Der Webpart prüft Zielordner und Hinzufügerecht. Der gültige Excel-Pfad kommt aus `WorkbookPath` des Veröffentlichungseintrags 1. Auf der Prüfseite bleibt der Übersichtsmodus aus. Der Direktlink verwendet `?fall=<Nummer>`. Die Seite erteilt keine zusätzlichen Zugriffsrechte.

## Wiederanlauf nach einem Übernahmefehler

Der Reiter **Fehler** öffnet den betroffenen Auftrag mit dem unveränderlichen Vorschlag. Nach Klärung der technischen Ursache den aktiven Excel-Stand, bereits übernommene Positionen und die Originaldatei abgleichen. Ein berechtigtes IT-Mitglied kann über **Erneut versuchen** denselben Auftrag fortsetzen. Die Annahme der Anfrage bestätigt noch keine Veröffentlichung.

Bei einer fehlgeschlagenen Veröffentlichung liest der Webpart den Fall direkt vor dem Absenden erneut. Eine geänderte Fallversion, ein getauschter Vorschlag oder ein laufender beziehungsweise abgeschlossener Auftrag stoppt den Versuch. Der Anfrageschlüssel umfasst zusätzlich die SharePoint-Version des fehlgeschlagenen Falls. Zwei Klicks auf denselben Fehler verwenden denselben Schlüssel. Erst ein neuer Fehlerstand ermöglicht einen neuen Versuch am selben Auftrag. Andere Entscheidungen und reguläre Neuauswertungen behalten ihr bisheriges Schlüsselformat.

## Amazon Business ab Regelstand 1.2

Der Dienst liest zwei deutschsprachige Seiten mit derselben Rechnungsnummer, gleichem Zahlbetrag und einem eindeutigen Steuerblock. Geschäftsadresse und Adressat im Kopf müssen übereinstimmen. Der tatsächliche Lieferant steht zweimal unter **Verkauft von**. Seine Umsatzsteuer-ID muss an beiden Stellen übereinstimmen. Das Lieferziel reicht als Empfängernachweis nicht aus.

* Bei Amazon Business EU, Niederlassung Deutschland, gelten die belegten Leistungstage pro Position. Eindeutige SSD-Artikel mit 19 % Steuer können als einmalige Hardware übernommen werden.
* Bei GETIC SIA gilt der Leistungszeitpunkt im Kopf. Eindeutige Ubiquiti-UVC-Bullet-Kameras mit belegter innergemeinschaftlicher Lieferung und 0 % Steuer können als einmalige Hardware übernommen werden.
* Versandkosten und Aktionsrabatt stehen mit ihrem Vorzeichen einzeln unter **Verbrauch und Versand**. Der Kostenbaustein lautet **Amazon**. Der Dienst kontrolliert Zeilenbrutto, Mengen, ASIN-Zuordnung, Netto, Steuer und Brutto. Die Angabe eines Zahlungsziels allein setzt kein Fälligkeitsdatum.

Unklare Artikel, andere Händler, unterschiedliche Anschriften des Rechnungsempfängers oder ein unvollständiger Bestandsabgleich erfordern die IT-Prüfung. Bei mehreren Steuergruppen oder unklaren Seiten ist die vollständige Rechnung am Original zu prüfen. Die bestehende Freigabeliste für Empfänger bleibt verbindlich. Ein versionsgebundener Wiederanlauf eines unbearbeiteten Falls kann direkt veröffentlichen. Er verwendet den bisherigen Beleg und behält manuell gespeicherte Entwürfe bei.

## Rechnungsempfänger

Für die automatische Übernahme muss der vollständige Empfängername in der konfigurierten Liste stehen. Groß- und Kleinschreibung und unterschiedliche Abstände werden beim Vergleich vereinheitlicht. Ein abweichender Rechtsformzusatz führt zur IT-Prüfung.

Rechnungs-XML muss genau einen Käufer mit eindeutigem Namen ausweisen. Bei UBL hat der eingetragene Firmenname Vorrang vor dem Handelsnamen. Widerspricht eine ausdrücklich bezeichnete Rechnungsadresse im PDF oder einem eingebetteten Original dem XML, zeigt die Prüfung den Konflikt am Feld **Rechnungsempfänger**. Bei PDF-Dateien ohne eigenes Lieferantenlayout wertet der Dienst die Zeile **Rechnungsadresse**, **Rechnungsanschrift** oder **Rechnungsempfänger** mit dem Namen in derselben oder der direkt folgenden Zeile aus. Eine bloße Nennung im Fließtext oder in der Lieferadresse reicht für die automatische Übernahme nicht aus. Fehlt die eindeutige Zuordnung, prüft die IT den Namen am Original und ergänzt oder korrigiert ihn im Formular.

## Freigabe und Fehlerbehebung

1. **In Prüfung** öffnen und das Original neben den Vorschlagsdaten vergleichen. Für eine unveränderte Rechnung genügt **Freigeben**. Einen abweichenden Betrag oder Leistungszeitraum direkt am Feld korrigieren und **Speichern und freigeben** wählen. Eine Differenz zwischen Netto, Steuer und Brutto hält die Übernahme an. Die konkrete Abweichung steht auch am betroffenen Feld.
2. **Vorgemerkt** bestätigt den Auftrag. **Status aktualisieren** zeigt den weiteren Verlauf. Bei **Veröffentlicht** lässt sich die neue Fassung über **Aktueller Stand** öffnen.
3. Bei **Übernahmefehler** bleibt die bisherige Übersicht erreichbar. Zuerst die zuletzt ausgeführte Aktion im Veröffentlichungsflow, die Rechnungsnummer, die vorhandenen Positionsschlüssel und die aktive Excel-Fassung prüfen. Eine bereits gebuchte Rechnung mit dem Bestand abgleichen. Nach Behebung eines technischen Fehlers im selben Fall **Erneut versuchen** wählen. Der Wiederanlauf verwendet die geprüfte Freigabe und denselben Auftrag. Ein erneuter Upload würde einen weiteren Prüffall anlegen.

Für den Betrieb sind der Status von Prüffall und Auftrag sowie der zurückgelesene Excel-Verweis ausschlaggebend. Power Automate kann einen Lauf mit behandeltem Excel-Fehler als erfolgreich anzeigen. In diesem Fall zeigt die Prüfliste **Übernahmefehler**. Der Fehlerpfad darf keine neue Fassung als aktuell ausweisen.

## Wenn eine Rechnung erneut hochgeladen wird

Ein erfolgreicher Eingangsflow bestätigt zunächst die Bearbeitung des Uploads. Die Übernahme ist erst mit **Veröffentlicht** und dem Rücklesen der Rechnung, der Kostenpositionen und des Excel-Verweises abgeschlossen. Bei einem bereits erfassten Beleg bleibt die veröffentlichte Übersicht unverändert.

| Anzeige | Was die IT tun kann |
|---|---|
| **Dublette** | Das Original ist bereits vorhanden oder die sichtbare Rechnung stimmt mit dem früheren Beleg und allen zugehörigen Kostenpositionen überein. Es ist keine Freigabe erforderlich. |
| **Dublette prüfen** | **Bereits erfasste Rechnung vergleichen** öffnet den früheren Beleg. Bei übereinstimmender Leistung mit **Als Dublette ablehnen** abschließen. Die Begründung wird automatisch ergänzt. Haben sich die Bestandsdaten geändert, **Bestand erneut prüfen** wählen. |
| **In Prüfung** | Abweichende Inhalte, fehlende Nachweise und mögliche Rechnungskorrekturen anhand der Hinweise klären. Bei gleicher Nummer und abweichenden Beträgen darf keine weitere Buchung über eine Bestätigung erzwungen werden. |

Der Abgleich nach Regelstand 1.1 ignoriert führende Nullen ausschließlich bei rein numerischen Rechnungsnummern. Bei Telekom-Belegen mit eingebettetem XML vergleicht der Dienst zusätzlich die sichtbaren Rechnungsköpfe und Positionen. Für den Nachweis einer bereits gebuchten Fassung müssen der verknüpfte frühere Beleg einschließlich Auftrag und Material, der Lieferant, die Beträge, Mengen, Steuersätze und die Leistungsdaten zusammenpassen. Das Rechnungsdatum und die Leistungstage aus SharePoint werden in deutscher Ortszeit gelesen. Der Betrag allein reicht nie aus.

Bei einer ausdrücklich einmaligen Bereitstellung schlägt der Dienst bei abweichendem XML-Zeitraum den sichtbaren Leistungstag vor und zeigt beide Angaben. Die Abweichung stoppt die automatische Veröffentlichung. Eine bestätigte Bestandskopie mit widersprüchlichem Zeitraum bleibt für die Übernahme gesperrt. Die IT kann sie mit einem Klick ablehnen. Der Dienst liest die betroffenen Daten vor der Entscheidung erneut.

Sowohl die Regelverarbeitung als auch die IT-Freigabe prüfen die Rechnungsnummer vor der Excel-Bearbeitung und unmittelbar vor der Übernahme erneut. Nur ein Wiederanlauf zur selben Datei und unveränderten Nummer darf bestehende Teilpositionen fortsetzen. Die SharePoint-Prüfung vergleicht anschließend alle gespeicherten Positionswerte. Der Rechnungsdienst prüft zusätzlich die Tabellen **KostenPositionen** und **BelegAbgleich**, auch bei unterschiedlich formatierten Nummern.

## Vom Dashboard zur Entscheidung

Unter **Zu prüfen** öffnet **Bearbeiten & freigeben** den Beleg mit den Eingabefeldern in einem Dialog. Bei älteren Einträgen zunächst **Zur Bearbeitung** und dann **Vorschlag aufbereiten** wählen. Der Dialog prüft die Listenversion am Einzelabruf und verwendet dessen HTTP-ETag für den Wiederanlauf. Nach der Serverantwort erscheinen die Felder. Bei geändertem Stand neu laden. Eine Aufbereitung ersetzt keine persönliche Freigabe. Bereits veröffentlichte, abgelehnte oder in Übernahme befindliche Fälle bleiben gesperrt.

Beträge in Euro eingeben, den belegten Leistungszeitraum je Position prüfen und die Kostenkategorie wählen. Bei bestätigten Abweichungen den Prüfhinweis ergänzen. **Entwurf speichern** hält den Fall offen. **Freigeben** oder **Speichern und freigeben** beauftragt die Kostenübernahme. Nur die IT-Gruppe darf entscheiden. Bei Übernahmefehlern erst Original, Bestand und aktiven Bericht abgleichen und anschließend den vorhandenen Auftrag fortsetzen.

## Excel-Veröffentlichung

Die Office-Scripts-Aufrufe lieferten auch bei einem parameterlosen Leseskript auf einer separaten Testmappe HTTP 502. Der Flow nutzt für die achtblättrige Vorlage die vorhandene authentifizierte Operation `publication`. Bei der Erstellung enthält `existing` den Kopiennamen und die aktive XLSX als Base64. Der Dienst verarbeitet die Datei im Arbeitsspeicher, wiederholt die Original- und Freigabeprüfung und gibt die neue Fassung mit Prüfnachweis zurück. Er erhält keine weiteren Graph-Rechte. Die Binärdaten sind im Ausführungsverlauf geschützt. Es erfolgt kein automatischer Wechsel auf ein zweites Schreibverfahren.

Die Vorlage darf maximal 2.000.000 Bytes umfassen. Geänderte Tabellen, fehlende Kontrollwerte, Dubletten oder abweichende Prüfergebnisse stoppen die Veröffentlichung. Der Dienst ergänzt Positionen, Monatszuordnungen, Belegprüfung, Rechnungsmonate und Leistungsperioden. Die monatliche Planbasis bleibt eigenständig. Der Dienst vergleicht die zurückgelesene Arbeitskopie mit der erzeugten Fassung anhand der SHA-256-Prüfsumme über alle benannten Paketbestandteile. SharePoint übersetzt beim Speichern die Beschriftungen des Dokumenttyps zwischen Deutsch und Englisch und erneuert technische Schema- und Elementkennungen. Nur diese Werte in den beiden bekannten Metadaten-Dateien sowie geprüfte leere Office-Füllblöcke sind vom Vergleich ausgenommen. Alle Blätter, Formeln, Beziehungen, Formatierungen und sonstigen Inhalte müssen unverändert bleiben. Die anschließende Veröffentlichung muss bytegenau der geprüften Arbeitskopie entsprechen. Für den benutzerdefinierten Connector muss die Power-Automate-Lizenzierung des Flows oder Eigentümers vor der Aktivierung geprüft sein. Erst danach folgen die bestehenden SharePoint-Prüfungen und der bedingte Wechsel des aktiven Berichts. Bei Rücknahme zuerst neue Veröffentlichungen anhalten, Prüfnachweise sichern und die letzte bestätigte Fassung beibehalten. Das frühere Office-Skript dient dem Vergleich.

## Komponenten und Umgebungsbindung

| Komponente | Quelle |
|---|---|
| Prüfliste, Status, Entscheidungen, technische Übernahmeaufträge und zulässige Bausteine | [Schema- und Regelvertrag](../../architecture/it-cost-review.yaml) |
| Prüfoberfläche für die SharePoint-Seite | [SPFx-Quellprojekt](../../sharepoint/invoice-review/) |
| Verpackung des Azure-Dienstes | [Service-Paket](../../powerplatform/flows/it_cost_c2/package_portal_service.py) |
| Ereignisflows für Eingang, Entscheidung, Wiederanlauf und Veröffentlichung | [Flow-Generator](../../powerplatform/flows/it_cost_c2/build_portal_flows.py) |
| Aktualisierung und Prüfung der Excel-Übersicht | [Excel-Erstellung im Rechnungsdienst](../../powerplatform/flows/it_cost_c2/workbook_release.py) |

Für eine geschützte Umgebung werden sechs verschiedene SharePoint-Ziele gebunden. Dazu gehören die Test-Rechnungsbibliothek, die Test-Kostenliste, Prüffälle, Entscheidungen, Übernahmeaufträge und ein eigener Veröffentlichungsverweis. Die drei letztgenannten Listen erhalten die vorgesehenen Rollen aus dem Schema. IT darf Entscheidungen hinzufügen und lesen. Ausschließlich das Automationskonto verändert Prüfentwürfe und Übernahmeaufträge. Die Schlüsselspalten **ImportKey**, **RequestKey** und **ReleaseKey** benötigen Indizierung und eindeutige Werte. Aktivierte Versionsführung ermöglicht die Kontrolle konkurrierender Änderungen.

Die Umgebungsdatei des Flow-Generators enthält die vorhandenen Listen- und Verbindungsreferenzen sowie die getrennten Ordner für die Excel-Arbeitskopie und die bestätigte Fassung. Der Flow-Generator liefert zusätzlich die OpenAPI-Definition für den Lesedienst. Der Funktionsschlüssel wird in der Verbindung des benutzerdefinierten Connectors hinterlegt. Die Flows referenzieren diese Verbindung. Die Azure-Identität des Lesedienstes erhält gezielten Lesezugriff auf die zwei vorgesehenen Fachlisten. Für die IT-Prüfung wird die dafür konfigurierte Gruppenleseidentität verwendet. Das SPFx-Paket wird sitebezogen installiert und mit den IDs der gewählten Prüfliste und Entscheidungsliste konfiguriert.

Für den produktiven Connector einen eigenen Funktionsschlüssel der Funktion `invoice_portal` verwenden. Der Name `default` kann sowohl unter den App-Schlüsseln als auch an der einzelnen Funktion vorkommen. Hostschlüssel gelten für die gesamte Funktions-App. Der administrative Schlüssel `_master` gehört in keine dieser Verbindungen. Schlüsselwerte bleiben im Verbindungsspeicher.

Der Generator bindet die Eingabefelder über die vom Connector veröffentlichten Pfade der Form `body/…`. Die Entscheidung wird als ein Objekt unter `body/decision` übergeben. Darin stehen Vorschlagsversion, Aktion und Änderungen. Vor dem Aktivieren die gespeicherten Definitionen und Verbindungen mit dem erzeugten Stand abgleichen. Die Entwurfsvalidierung allein erkennt unzulässige Unterpfade nicht zuverlässig.

## Abnahme vor dem Regelbetrieb

- Geschützten Testbeleg hochladen. Im Original prüfen, ob alle erkannten Daten und Leistungsmonate erscheinen und der zugelassene Regelfall die Übernahme erreicht.
- Einen Widerspruch zwischen Original und strukturierten Daten, eine fehlende Position und einen älteren Vorschlag prüfen. Entscheidung testen, einmal als berechtigtes IT-Mitglied und einmal mit einem Konto ohne die Gruppe.
- Identischen Dateiinhalt erneut hochladen, eine Version während der Approval-Phase austauschen und eine Entscheidung doppelt absenden. Außerdem einen vorübergehenden Lesefehler, eine nicht bestätigte SharePoint-Antwort und einen Excel-Fehler gezielt auslösen.
- In der geschützten Umgebung Originalverweise, Belegmetadaten, Positionsschlüssel und Summen in SharePoint und Excel vergleichen. Auch einen Wiederanlauf nach einem Teilfehler prüfen. Den endgültigen CI-Stand des PR separat prüfen.
- Eine bereits erfasste PDF-Rechnung als abweichend verpackte XML-Fassung prüfen. Eine zweite Rechnung mit identischem Betrag und anderer Nummer dient als Gegenprobe. Einen Konflikt zwischen einmaligem Bereitstellungstag und XML-Zeitraum sowie einen nachträglichen Eintrag vor der Veröffentlichung prüfen.
- Meldet der Dienst HTTP 403 für Rechnungsbibliothek oder Kostenpositionen, die Leserechte der Anwendungsidentität an genau den genannten Listen prüfen. Bei einer vorübergehenden Störung mit HTTP 503 greifen die begrenzten Wiederholungen.

Zum Erstellen der portablen Pakete dienen der Python-Packer, der Flow-Generator mit einer lokalen Umgebungsdatei und der Webpart-Build. Schutz- und Produktivbindungen gehören in getrennte Umgebungsdateien. Der Import und die Aktivierung produktiver Ressourcen folgen der separaten Betriebsfreigabe.

## Geschützte Abnahme vom 15.12.2026

Alle vier Ereignisflows wurden zusammen mit dem SharePoint-Webpart, der IT-Gruppenprüfung und Excel Online auf getrennten Listen und Kopien geprüft.

| Prüfung | Beobachtung |
|---|---|
| PDF-Upload und Empfängerprüfung | Ein Prüffall mit Originalvorschau, zwei Wartungspositionen und dem Hinweis zur Empfängerzuordnung |
| Freigabe mit einem Cent Differenz | Feldhinweis beim Bruttobetrag und kein Übernahmeauftrag |
| Korrigierte Freigabe, Rechnung bereits in der Excel-Kopie | Ein Auftrag mit Übernahmefehler. Keine Änderung der Rechnungsmetadaten, Kostenpositionen oder des angezeigten Berichts |
| Wiederanlauf mit bereinigter Arbeitsgrundlage | Derselbe Auftrag wurde veröffentlicht. Rechnungsmetadaten, beide verlinkten Positionen und zwölf Monatszuordnungen wurden zurückgelesen. Monats-, Quartals- und Jahressummen stimmen centgenau. Alle fünf Excel-Kontrollen ergaben null Differenz. |
| Identisches Original unter anderem Dateinamen | Dublette ohne zusätzlichen Auftrag, neue Kostenposition oder Änderung der veröffentlichten Fassung |

Der Produktivverweis blieb während der Abnahme unverändert. Die vier Testflows wurden anschließend ausgeschaltet. Die produktive Verbindung, die Empfängerregeln und die Berechtigungen müssen für den Regelbetrieb gesondert geprüft werden.
