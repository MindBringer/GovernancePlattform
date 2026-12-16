import { BaseClientSideWebPart } from '@microsoft/sp-webpart-base';
import { IPropertyPaneConfiguration, PropertyPaneTextField, PropertyPaneToggle } from '@microsoft/sp-property-pane';
import { asDraft, Decision, Draft, duplicateReview, Editable, failureTag, Issue, parseMoney, portalUrl, retryVersion, ReviewItem } from './model';
import { renderDashboard } from './dashboard';
import { requestedCase } from './dashboardModel';
import { ReviewClient } from './reviewClient';
import choices from './costChoices.json';
import styles from './InvoiceReviewWebPart.module.scss';

interface Properties { reviewListId: string; decisionListId: string; dashboard?: boolean; invoiceListId: string; pointerListId: string }
type Field = [key: string, label: string, type: string, options?: readonly string[]];
type View = { item: ReviewItem; draft?: Draft; changed: boolean; note: string; acknowledged: Set<string> };
const headerFields: Field[] = [
  ['vendor', 'Lieferant', 'text'], ['buyer', 'Rechnungsempfänger', 'text'], ['number', 'Rechnungsnummer', 'text'],
  ['date', 'Rechnungsdatum', 'date'], ['due', 'Fällig am, falls im Beleg angegeben', 'date'], ['currency', 'Währung', 'text'],
  ['net_cents', 'Netto (€)', 'money'], ['tax_cents', 'Umsatzsteuer (€)', 'money'], ['gross_cents', 'Brutto (€)', 'money']
];
const positionFields: Field[] = [
  ['label','Leistung oder Artikel','text'], ['quantity','Menge','decimal'], ['unit_cents','Einzelpreis netto (€)','money'],
  ['net_cents','Positionsnetto (€)','money'], ['tax_percent','Umsatzsteuer (%)','decimal'],
  ['start','Leistungsbeginn','date'], ['end','Leistungsende','date'],
  ['category','Kostenkategorie','select',choices.categories], ['component','Kostenbaustein','select',choices.components],
  ['recurrence','Wiederholung','select',choices.recurrences]
];
const confirmCodes = new Set(['PERIOD_CONFLICT','POSSIBLE_OVERLAP','DOCUMENT_TYPE','LOW_CONFIDENCE','SOURCE_CONFLICT','INVENTORY']);
const fieldHelp: Record<string, string> = {
  buyer: 'Rechnungsempfänger wie auf dem Beleg angegeben.',
  due: 'Leer lassen, wenn kein Fälligkeitsdatum angegeben ist.',
  label: 'Bezeichnung der berechneten Leistung oder Artikelgruppe.',
  quantity: 'Bei einer zusammengefassten Position die Menge 1 verwenden.',
  start: 'Erster Tag der berechneten Leistung. Der Zeitraum bestimmt die Monatsauswertung.',
  end: 'Letzter Tag der berechneten Leistung. Bei einem einzelnen Leistungstag dasselbe Datum wählen.',
  component: 'Bei Bedarf einem bestehenden Vertrag oder Kostenbaustein zuordnen.',
  recurrence: 'Bei einer einmaligen Anschaffung Einmalig auswählen. Für laufende Kosten den Abrechnungsrhythmus angeben.'
};

function element<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, className?: string): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function button(label: string, action: () => void, primary = false): HTMLButtonElement {
  const node = element('button', label, primary ? styles.primary : styles.button);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

export default class InvoiceReviewWebPart extends BaseClientSideWebPart<Properties> {
  private client?: ReviewClient;
  private canDecide = false;
  private busy = false;
  private view?: View;
  private items: ReviewItem[] = [];
  private live = element('p', '', styles.status);
  private list = element('nav', '', styles.list);
  private details = element('section', '', styles.details);
  private revision = 0;
  private watch?: ReturnType<typeof setTimeout>;
  private waitingFor?: number;
  private focusId?: number;

  public render(): void {
    this.stopPolling();
    this.waitingFor = undefined;
    this.revision++;
    this.live.setAttribute('role','status');
    this.list.setAttribute('aria-label','Rechnungen');
    const page = element('div', undefined, styles.page);
    const toolbar = element('div', undefined, styles.toolbar);
    toolbar.append(element('h2','Rechnungsprüfung'), button('Status aktualisieren', () => { this.watchTask(this.refresh()); }));
    const back = element('a', 'Zur IT-Kostenübersicht');
    back.href = this.context.pageContext.web.absoluteUrl + '/SitePages/IT-Kosten.aspx';
    toolbar.append(back);
    page.append(toolbar, this.live);
    const layout = element('div', undefined, styles.layout);
    layout.append(this.list, this.details);
    page.append(layout);
    this.domElement.replaceChildren(page);
    try {
      this.client = new ReviewClient(this.context.spHttpClient, this.context.pageContext.web.absoluteUrl,
        this.properties.reviewListId, this.properties.decisionListId);
      if (this.properties.dashboard) {
        renderDashboard(this.domElement, this.client, this.context.pageContext.web.absoluteUrl,
          this.properties.invoiceListId, this.properties.pointerListId, (id, reload) => {
            this.view = undefined;
            this.focusId = id;
            this.canDecide = false;
            this.details.replaceChildren();
            this.status('Fall wird geladen …');
            const dialog = element('dialog', undefined, styles.dialog);
            dialog.setAttribute('aria-label', 'Rechnungsprüfung · Fall ' + id);
            const close = (): void => {
              if (this.busy || (this.view?.changed && !window.confirm('Ungespeicherte Eingaben verwerfen?'))) return;
              this.stopPolling();
              this.waitingFor = undefined;
              this.focusId = undefined;
              this.view = undefined;
              this.revision++;
              dialog.close();
              dialog.remove();
              this.watchTask(reload());
            };
            dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
            toolbar.replaceChildren(element('h2', 'Prüffall ' + id),
              button('Status aktualisieren', () => { this.watchTask(this.refresh()); }), button('Zurück zum Dashboard', close));
            page.replaceChildren(toolbar, this.live, this.details);
            dialog.append(page);
            this.domElement.append(dialog);
            dialog.showModal();
            this.watchTask(this.refresh());
          });
        return;
      }
      this.view = undefined;
      this.watchTask(this.refresh());
    } catch (error) {
      this.status(error);
    }
  }

  private watchTask(task: Promise<void>): void {
    task.catch(error => this.status(error));
  }

  private status(value: unknown): void {
    this.live.textContent = value instanceof Error ? value.message : String(value);
  }

  private async refresh(silent = false): Promise<void> {
    if (!this.client) return;
    const turn = ++this.revision;
    try {
      const wanted = this.focusId || this.view?.item.Id || requestedCase(window.location.search);
      const [items, permitted] = await Promise.all([this.client.cases(wanted), this.client.canDecide()]);
      if (turn !== this.revision) return;
      this.items = items;
      this.canDecide = permitted;
      const selected = wanted ? items.find(row => row.Id === wanted) : items[0];
      if (selected && !this.view?.changed) this.select(selected, false);
      if (!selected && !this.view?.changed) {
        this.view = undefined;
        this.details.replaceChildren();
      }
      this.renderList();
      if (wanted && !selected) this.status('Dieser Prüffall ist nicht verfügbar. Bitte den Link oder den Zugriff prüfen.');
      else if (!silent) this.status(items.length ? '' : 'Es liegen noch keine Rechnungen zur Prüfung vor.');
    } catch (error) {
      if (turn === this.revision) this.status(error);
    }
  }

  private renderList(): void {
    const requests = element('ul');
    this.items.forEach(row => {
      const entry = element('li');
      const control = button(row.Title, () => this.select(row, true));
      if (row.Id === this.view?.item.Id) control.setAttribute('aria-current','true');
      entry.append(control, element('small', row.ReleaseStatus || row.IntakeStatus || row.ReviewState));
      requests.append(entry);
    });
    this.list.replaceChildren(requests);
  }

  private select(row: ReviewItem, userAction: boolean): void {
    if (userAction && this.view?.changed && !window.confirm('Ungespeicherte Eingaben in diesem Prüffall verwerfen?')) return;
    this.stopPolling();
    this.view = { item: row, draft: asDraft(row), note: '', acknowledged: new Set<string>(), changed: false };
    this.draw();
    if (userAction) this.renderList();
  }

  private makeEditor(target: Editable, fields: Field[], path: string, messages: Issue[],
    evidence: Record<string, string>, disabled: boolean): HTMLElement {
    const section = element('div', undefined, styles.formGrid);
    fields.forEach(([key, title, type, options]) => {
      const label = element('label', undefined, styles.field);
      label.append(element('span', title));
      const control = type === 'select' ? element('select') : element('input');
      if (control instanceof HTMLSelectElement) {
        control.append(new Option('Auswählen', ''));
        options?.forEach(value => control.append(new Option(value, value)));
      } else {
        control.type = type === 'date' ? 'date' : 'text';
        if (type === 'money' || type === 'decimal') control.inputMode = 'decimal';
      }
      const current = target[key];
      control.value = current === null || current === undefined ? '' :
        (type === 'money' ? (Number(current) / 100).toFixed(2).replace('.', ',') : String(current));
      control.disabled = disabled;
      const fieldPath = path + '.' + key;
      const notes = messages.filter(message => message.field === fieldPath);
      if (notes.length) {
        control.setAttribute('aria-invalid', 'true');
        label.append(control, element('small', notes.map(message => message.message).join(' '), styles.problem));
      } else {
        label.append(control);
        if (evidence[fieldPath]) label.append(element('small', 'Erkannt aus ' + evidence[fieldPath]));
        if (fieldHelp[key]) label.append(element('small', fieldHelp[key]));
      }
      control.addEventListener('input', () => {
        target[key] = type === 'money' ? parseMoney(control.value) : control.value;
        if (type === 'money' && control instanceof HTMLInputElement) {
          control.setCustomValidity(control.value && target[key] === undefined ? 'Gültigen Eurobetrag eingeben.' : '');
          control.reportValidity();
        }
        if (this.view) this.view.changed = true;
        this.updateApproveLabel();
      });
      section.append(label);
    });
    return section;
  }

  private updateApproveLabel(): void {
    const approve = this.details.querySelector<HTMLButtonElement>('[data-approve]');
    if (approve) approve.textContent = this.view?.changed ? 'Speichern und freigeben' : 'Freigeben';
  }

  private draw(): void {
    this.details.replaceChildren();
    if (!this.view) return;
    const { item, draft } = this.view;
    const state = item.ReleaseStatus || item.IntakeStatus || item.ReviewState || 'Eingegangen';
    const resolved = ['Veröffentlicht', 'Abgelehnt', 'Dublette', 'Kein Rechnungsbeleg', 'Vorgemerkt', 'Wird übernommen'].indexOf(state) >= 0;
    const site = this.context.pageContext.web.absoluteUrl;
    const prior = duplicateReview(site, draft);
    const failed = state === 'Übernahmefehler';
    const waiting = this.waitingFor === item.Id;
    const disabled = !this.canDecide || this.busy || waiting || resolved || !!draft?.booking || failed;
    this.details.append(element('h3', draft?.invoice.number?.toString() || item.Title), element('p', state, styles.status));
    if (!this.canDecide && !resolved) this.details.append(element('p',
      'Nur lesbar. Bitte den Zugriff der IT-Gruppe auf die Entscheidungsliste prüfen.', styles.problem));
    if (waiting) this.details.append(element('p', 'Die Anfrage wird bearbeitet. Die Ansicht aktualisiert sich automatisch.'));
    const resolution = item.Resolution || item.ReviewPublicationResult || item.ReviewReason;
    if (resolution) this.details.append(element('p', resolution));
    if (prior) {
      const link = element('a', 'Bereits erfasste Rechnung vergleichen');
      link.href = prior.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      const actions = element('div', undefined, styles.actions);
      actions.append(link);
      if (this.canDecide && !this.busy && !waiting && !resolved && state === 'Dublette prüfen') {
        actions.append(button('Als Dublette ablehnen', () => {
          if (this.view) this.view.note = prior.reason;
          this.watchTask(this.submit('reject'));
        }, true), button('Bestand erneut prüfen', () => { this.watchTask(this.submit('retry')); }));
      }
      this.details.append(actions);
    }
    const split = element('div', undefined, styles.split);
    const preview = element('section', undefined, styles.preview);
    preview.append(element('h4','Originalbeleg'));
    const previewHref = portalUrl(site, item.ReviewSourcePreview, true);
    const documentHref = portalUrl(site, item.SourceInvoice?.Url);
    const href = previewHref || (documentHref && documentHref.toLowerCase().endsWith('.pdf') ? documentHref : undefined);
    if (href) {
      const frame = element('iframe', undefined, styles.frame);
      frame.title = 'Geschützte Vorschau des Originalbelegs';
      frame.src = href;
      preview.append(frame);
    }
    if (documentHref) {
      const link = element('a','Original in SharePoint öffnen');
      link.href = documentHref;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      preview.append(link);
    }
    const editor = element('form', undefined, styles.editor);
    editor.addEventListener('submit', event => event.preventDefault());
    split.append(preview, editor);
    this.details.append(split);
    if (failed) {
      editor.append(element('p', 'Die Veröffentlichung ist fehlgeschlagen. Die zuletzt bestätigte Excel-Fassung bleibt aktiv. ' +
        'Bitte zuerst den Bestand und die Fehlerursache prüfen. Der Wiederanlauf verwendet den bestehenden Auftrag unverändert.'));
      if (this.canDecide && !this.busy && !waiting && !draft?.booking) {
        try {
          failureTag(item, draft?.version || '');
          editor.append(button('Erneut versuchen', () => { this.watchTask(this.submit('retry')); }, true));
        } catch {
          editor.append(element('p', 'Auftrag oder Version unklar. Bitte den Status aktualisieren.', styles.problem));
        }
      }
    }
    if (!draft || !item.InvoiceDraft) {
      editor.append(element('p', state === 'Technischer Fehler' ? 'Der Beleg konnte noch nicht gelesen werden.' :
        'Dieser ältere Fall benötigt einmalig einen aktuellen Entwurf. Nach dem Aufbereiten erscheinen hier die ' +
        'Rechnungsdaten und Positionen zum Ergänzen sowie die Schaltfläche „Freigeben“. Es erfolgt keine manuelle Freigabe durch das Aufbereiten.'));
      if (!disabled && retryVersion(item, draft) && (documentHref || item.ProposalData || item.ActiveRequest)) {
        editor.append(button('Vorschlag aufbereiten', () => { this.watchTask(this.submit('retry')); }, true));
      } else if (!documentHref) {
        editor.append(element('p', 'Für diesen Fall muss der Originalbeleg in Invoices verknüpft sein.'));
      }
      return;
    }
    editor.append(element('h4','Rechnungsdaten'), this.makeEditor(draft.invoice, headerFields, 'invoice', draft.issues, draft.evidence, disabled));
    editor.append(element('h4','Positionen'));
    draft.lines.forEach((row, index) => {
      const fieldset = element('fieldset', undefined, styles.position);
      fieldset.append(element('legend', 'Position ' + (index + 1)),
        this.makeEditor(row, positionFields, 'lines.' + index, draft.issues, draft.evidence, disabled));
      if (!disabled) fieldset.append(button('Position entfernen', () => {
        draft.lines.splice(index, 1);
        if (this.view) this.view.changed = true;
        this.draw();
      }));
      editor.append(fieldset);
    });
    if (!disabled && draft.lines.length < 100) editor.append(button('Position hinzufügen', () => {
      draft.lines.push({ number: String(draft.lines.length + 1), quantity: '1' });
      if (this.view) this.view.changed = true;
      this.draw();
    }));
    const messages = draft.issues.filter(entry => (entry.message !== resolution || confirmCodes.has(entry.code)) &&
      (!entry.field || entry.field === 'invoice' || entry.field === 'lines' || confirmCodes.has(entry.code)));
    if (messages.length) {
      const list = element('ul', undefined, styles.messages);
      messages.forEach(entry => {
        const row = element('li', entry.message);
        if (confirmCodes.has(entry.code) && !disabled) {
          const label = element('label', undefined, styles.confirm);
          const confirmed = element('input');
          confirmed.type = 'checkbox';
          confirmed.checked = this.view?.acknowledged.has(entry.code) || false;
          confirmed.addEventListener('change', () => {
            if (confirmed.checked) this.view?.acknowledged.add(entry.code);
            else this.view?.acknowledged.delete(entry.code);
            if (this.view) this.view.changed = true;
            this.updateApproveLabel();
          });
          label.append(confirmed, document.createTextNode('Am Original geprüft'));
          row.append(label);
        }
        list.append(row);
      });
      editor.append(list);
    }
    if (disabled) return;
    if (state === 'Technischer Fehler') {
      editor.append(button('Erneut versuchen', () => { this.watchTask(this.submit('retry')); }, true));
      return;
    }
    const reason = element('label', undefined, styles.field);
    const note = element('textarea');
    note.maxLength = 500;
    note.value = this.view.note;
    note.addEventListener('input', () => {
      if (this.view) {
        this.view.note = note.value;
        this.view.changed = true;
      }
      this.updateApproveLabel();
    });
    reason.append(element('span', 'Prüfhinweis bei Abweichung oder Ablehnung'), note,
      element('small', 'Bei „Am Original geprüft“ kurz beschreiben, was du abgeglichen hast. Bei Ablehnung den Grund nennen.'));
    editor.append(reason);
    const actions = element('div', undefined, styles.actions);
    const approve = button(this.view.changed ? 'Speichern und freigeben' : 'Freigeben', () => {
      if (this.view?.acknowledged.size && !note.value.trim()) {
        this.status('Bitte die bestätigten Abweichungen im Prüfhinweis kurz erläutern.');
        note.focus();
        return;
      }
      if (editor.reportValidity()) this.watchTask(this.submit('approve'));
    }, true);
    approve.dataset.approve = 'true';
    actions.append(approve, button('Entwurf speichern', () => { this.watchTask(this.submit('save')); }),
      button('Ablehnen', () => { this.watchTask(this.submit('reject')); }));
    editor.prepend(actions, element('p', 'Fehlende Angaben am Original prüfen und hier eintragen. Beträge in Euro, ' +
      'Zeitraum je Position. Entwurf speichern lässt den Fall offen. Freigeben übernimmt die geprüften Kosten und löst keine Zahlung aus.'));
    const finish = button('Zur Freigabe', () => { approve.focus(); approve.scrollIntoView({ block: 'center' }); });
    editor.append(finish);
  }

  private async submit(action: Decision): Promise<void> {
    const view = this.view;
    const draft = view?.draft;
    if (!view || !this.client || this.busy || this.waitingFor === view.item.Id || !this.canDecide) return;
    const version = action === 'retry' ? retryVersion(view.item, draft) : draft?.version;
    if (!version || (!draft && action !== 'retry')) return;
    if (action === 'reject' && !view.note.trim()) {
      this.status('Bitte eine kurze Begründung zur Ablehnung eingeben.');
      return;
    }
    this.busy = true;
    const changes = action === 'retry' ? {} : {
      ...(action === 'reject' || !view.changed ? {} : { invoice: draft?.invoice, lines: draft?.lines }),
      ...(view.note ? { reason: view.note } : {}),
      ...(view.acknowledged.size ? { addressed: Array.from(view.acknowledged) } : {})
    };
    this.draw();
    try {
      const failure = view.item.ReleaseStatus === 'Übernahmefehler' ? view.item : undefined;
      const receipt = await this.client.submit(view.item.Id, version, action, changes, failure);
      view.changed = false;
      this.waitingFor = view.item.Id;
      this.status(action === 'retry' && !view.item.InvoiceDraft ? 'Vorschlag wird aufbereitet …' : action === 'retry' ? 'Wiederanlauf angefordert. Bitte auf die Bestätigung warten.' :
        'Entscheidung gespeichert. Die Verarbeitung läuft.');
      this.watchTask(this.pollDecision(view.item.Id, receipt.Id));
    } catch (error) {
      this.status(error);
    } finally {
      this.busy = false;
      this.draw();
    }
  }

  private async pollDecision(caseId: number, expected: number, attempt = 0): Promise<void> {
    if (!this.client || this.waitingFor !== caseId) return;
    try {
      const [receipt] = await this.client.decisionsFor(caseId);
      if (this.waitingFor !== caseId) return;
      if (receipt?.Id === expected && receipt.ResultState && receipt.ResultState !== 'Neu') {
        this.waitingFor = undefined;
        await this.refresh(true);
        this.status(receipt.ResultMessage || receipt.ResultState);
        return;
      }
      if (attempt < 22) {
        this.watch = setTimeout(() => { this.watchTask(this.pollDecision(caseId, expected, attempt + 1)); }, 4000);
      } else {
        this.waitingFor = undefined;
        await this.refresh(true);
        this.status('Die Entscheidung ist gespeichert. Mit „Status aktualisieren“ kannst du den späteren Stand abrufen.');
      }
    } catch (error) {
      if (this.waitingFor === caseId) {
        this.waitingFor = undefined;
        this.draw();
        this.status(error);
      }
    }
  }

  private stopPolling(): void {
    if (this.watch !== undefined) clearTimeout(this.watch);
    this.watch = undefined;
  }

  protected onDispose(): void {
    this.stopPolling();
    this.waitingFor = undefined;
    this.revision++;
  }

  protected getPropertyPaneConfiguration(): IPropertyPaneConfiguration {
    return { pages: [{ groups: [{ groupName: 'Rechnungsprüfung', groupFields: [
      PropertyPaneTextField('reviewListId', { label: 'ID der SharePoint-Prüfliste' }),
      PropertyPaneTextField('decisionListId', { label: 'ID der geschützten Entscheidungsliste' }),
      PropertyPaneToggle('dashboard', { label: 'IT-Kosten als Übersicht anzeigen' }),
      PropertyPaneTextField('invoiceListId', { label: 'ID der Bibliothek Invoices' }),
      PropertyPaneTextField('pointerListId', { label: 'ID der Veröffentlichungsliste' })
    ] }] }] };
  }
}
