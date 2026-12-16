import { asDraft, portalUrl, ReviewItem } from './model';
import { bucket, Bucket, status } from './dashboardModel';
import { ReviewClient } from './reviewClient';
import styles from './dashboard.module.scss';

function node<K extends keyof HTMLElementTagNameMap>(tag: K, value = '', css = ''): HTMLElementTagNameMap[K] {
  const part = document.createElement(tag);
  part.textContent = value;
  part.className = css;
  return part;
}

function link(name: string, url: string, css = ''): HTMLAnchorElement {
  const part = node('a', name, css);
  part.href = url;
  part.target = '_blank';
  part.rel = 'noopener noreferrer';
  part.setAttribute('data-interception', 'off');
  return part;
}

function button(name: string, action: () => void, css = ''): HTMLButtonElement {
  const part = node('button', name, css);
  part.type = 'button';
  part.addEventListener('click', action);
  return part;
}

const money = new Intl.NumberFormat('de-DE', { style: 'currency', currency: 'EUR' });
const labels: Record<Bucket, string> = {
  open: 'Zu prüfen', pending: 'In Übernahme', failed: 'Fehler', posted: 'Veröffentlicht', closed: 'Abgeschlossen'
};

type OpenReview = (id: number, reload: () => Promise<void>) => void;

function entry(row: ReviewItem, site: string, openReview: OpenReview | undefined, reload: () => Promise<void>): HTMLLIElement {
  const draft = asDraft(row);
  const number = draft?.invoice.number;
  const amount = draft?.invoice.gross_cents;
  const group = bucket(row);
  const item = node('li', '', styles.item);
  const details = node('div', '', styles.details);
  const title = number ? [draft?.invoice.vendor, number].filter(Boolean).join(' · ') : row.Title;
  const href = site + '/SitePages/IT-Kosten-Rechnungspruefung.aspx?fall=' + row.Id;
  const heading = link(String(title || 'Rechnung'), href, styles.company);
  const meta = node('span', 'Fall ' + row.Id);
  if (!row.InvoiceDraft && group === 'open') meta.append(' · Älterer Fall');
  if (draft?.issues.length && group === 'open') meta.append(' · ' + draft.issues.length + (draft.issues.length === 1 ? ' Hinweis' : ' Hinweise'));
  const source = portalUrl(site, row.SourceInvoice?.Url);
  if (source) meta.append(' · ', link('Original', source));
  details.append(heading, meta);
  const value = typeof amount === 'number' && draft?.invoice.currency === 'EUR' ? money.format(amount / 100) : '–';
  const price = node('span', value, styles.amount);
  price.title = 'Rechnungsbetrag brutto';
  const badge = node('span', status(row), styles.badge);
  badge.dataset.group = group;
  const label = group === 'failed' ? 'Fehler prüfen' : group !== 'open' ? 'Ansehen' :
    draft?.booking ? 'Dublette prüfen' : row.InvoiceDraft ? 'Bearbeiten & freigeben' : 'Zur Bearbeitung';
  const open = openReview ? button(label, () => openReview(row.Id, reload), styles.action) : link(label, href, styles.action);
  if (openReview) open.setAttribute('aria-haspopup', 'dialog');
  open.setAttribute('aria-label', open.textContent + ' · Fall ' + row.Id);
  item.append(details, price, badge, open);
  return item;
}

function uploader(client: ReviewClient, reload: () => Promise<void>): HTMLElement {
  const area = node('div', '', styles.drop);
  const input = node('input');
  input.type = 'file';
  input.accept = '.pdf,.xml';
  input.multiple = true;
  input.hidden = true;
  const pick = button('Belege hochladen', () => input.click(), styles.upload);
  const hint = node('span', 'Hier ablegen oder auswählen · PDF bis 32 MB, XML bis 2 MB');
  const report = node('ul', '', styles.report);
  report.setAttribute('role', 'status');
  area.append(input, pick, hint, report);
  const send = async (files: File[]): Promise<void> => {
    if (!files.length || pick.disabled) return;
    pick.disabled = true;
    report.replaceChildren();
    let done = 0;
    try {
      for (const file of files) {
        const line = node('li', file.name + ' wird hochgeladen …');
        report.append(line);
        try {
          await client.upload(file);
          done++;
          line.textContent = file.name + ' · Eingegangen. Der Prüffall erscheint nach dem automatischen Einlesen.';
        } catch (error) {
          line.className = styles.error;
          line.textContent = file.name + ' · ' + (error instanceof Error && !(error instanceof TypeError) ?
            error.message : 'Bitte vor einem neuen Versuch den Eingang in Invoices prüfen.');
        }
      }
      if (done) await reload();
    } finally {
      pick.removeAttribute('disabled');
    }
  };
  input.onchange = () => {
    const files = Array.from(input.files || []);
    input.value = '';
    send(files).catch(() => { hint.textContent = 'Bitte den Eingang in Invoices prüfen.'; });
  };
  area.ondragover = event => { event.preventDefault(); area.dataset.drag = 'true'; };
  area.ondragleave = () => { area.dataset.drag = 'false'; };
  area.ondrop = event => {
    event.preventDefault();
    event.stopPropagation();
    area.dataset.drag = 'false';
    send(Array.from(event.dataTransfer?.files || [])).catch(() => { hint.textContent = 'Bitte den Eingang in Invoices prüfen.'; });
  };
  return area;
}

export function renderDashboard(root: HTMLElement, client: ReviewClient, site: string, invoiceId: string, pointerId: string,
  openReview?: OpenReview): void {
  const frame = node('section', '', styles.frame);
  const head = node('header', '', styles.head);
  const heading = node('div');
  heading.append(node('h2', 'Rechnungen & Kosten'), node('span', 'Vom Eingang bis zur Kostenübersicht'));
  const excel = node('div');
  head.append(heading, excel);
  const nav = node('nav', '', styles.nav);
  nav.setAttribute('aria-label', 'IT-Kosten');
  nav.append(link('Rechnungsbibliothek', site + '/Invoices/Forms/Alle%20Rechnungen.aspx'),
    link('Kostenpositionen', site + '/Lists/ITKostenpositionen/AllItems.aspx'),
    link('Rechnungsprüfung', site + '/SitePages/IT-Kosten-Rechnungspruefung.aspx'));
  const upload = node('div');
  const tiles = node('div', '', styles.filters);
  const toolbar = node('div', '', styles.toolbar);
  const search = node('input');
  search.type = 'search';
  search.placeholder = 'Lieferant, Nummer, Fall …';
  search.setAttribute('aria-label', 'Prüffälle durchsuchen');
  const summary = node('p', 'Prüfliste wird geladen …', styles.summary);
  summary.setAttribute('role', 'status');
  const results = node('div');
  let rows: ReviewItem[] = [];
  let active: Bucket | 'all' = 'open';
  let limit = 8;
  const filters = new Map<Bucket | 'all', HTMLButtonElement>();

  const draw = (): void => {
    const term = search.value.toLocaleLowerCase('de-DE').trim();
    const matches = rows.filter(row => {
      if (!term) return true;
      const invoice = asDraft(row)?.invoice;
      return [row.Title, 'Fall ' + row.Id, invoice?.vendor, invoice?.number, status(row)].join(' ').toLocaleLowerCase('de-DE').includes(term);
    });
    const filtered = (key: Bucket | 'all'): ReviewItem[] => key === 'all' ? matches : matches.filter(row => bucket(row) === key);
    filters.forEach((control, key) => {
      control.setAttribute('aria-pressed', String(active === key));
      control.replaceChildren(node('strong', String(filtered(key).length)), node('span', key === 'all' ? 'Alle Fälle' : labels[key]));
    });
    const visible = filtered(active);
    const list = node('ul', '', styles.list);
    visible.slice(0, limit).forEach(row => list.append(entry(row, site, openReview, load)));
    results.replaceChildren(list);
    if (active === 'open' && visible.length) {
      results.prepend(node('p', 'Rechts am Fall die Bearbeitung öffnen, den Beleg vergleichen und fehlende Werte ergänzen. ' +
        'Bei älteren Fällen zuerst „Vorschlag aufbereiten“ wählen. Die Freigabe betrifft nur die Kostenübersicht.', styles.guide));
    }
    if (active === 'failed' && visible.length) {
      results.prepend(node('p', 'Diese Fälle sind noch nicht veröffentlicht. Bitte zuerst die Ursache klären und den Bestand prüfen. ' +
        'Bei einem Übernahmefehler bleibt der Vorschlag erhalten. Den Beleg nicht erneut hochladen.', styles.error));
    }
    if (!visible.length) {
      results.append(node('p', term ? 'Keine passenden Vorgänge in dieser Ansicht.' :
        active === 'open' ? 'Zurzeit ist keine Rechnung zur Prüfung offen.' : 'Keine Vorgänge in dieser Ansicht.', styles.empty));
    } else if (limit < visible.length) {
      results.append(button('Weitere anzeigen', () => { limit += 8; draw(); }, styles.more));
    }
  };
  (['open', 'pending', 'failed', 'posted', 'all'] as const).forEach(key => {
    const filter = button('', () => { active = key; limit = 8; draw(); }, styles.filter);
    filter.dataset.group = key;
    filters.set(key, filter);
    tiles.append(filter);
  });
  tiles.hidden = true;
  search.oninput = () => { limit = 8; draw(); };
  const refresh = node('button', 'Aktualisieren', styles.refresh);
  refresh.type = 'button';
  async function load(): Promise<void> {
    if (refresh.disabled) return;
    refresh.disabled = true;
    summary.textContent = 'Stand wird aktualisiert …';
    summary.className = styles.summary;
    try {
      const current = await client.currentWorkbook(pointerId);
      excel.replaceChildren(current ? link('Excel-Übersicht öffnen ↗', current, styles.excel) :
        link('Zur Veröffentlichung ↗', site + '/Lists/ITKostenVeroeffentlichung/AllItems.aspx', styles.excel));
      rows = await client.overview();
      tiles.hidden = false;
      draw();
      summary.textContent = 'Stand ' + new Date().toLocaleString('de-DE', { hour: '2-digit', minute: '2-digit' }) +
        ' Uhr · Beträge brutto · Ältere Fälle können bereits gebucht sein.';
    } catch (error) {
      summary.className = styles.error;
      summary.textContent = 'Stand nicht aktualisiert. ' + (error instanceof Error ? error.message : 'Bitte erneut versuchen.');
    } finally {
      refresh.removeAttribute('disabled');
    }
  };
  refresh.onclick = () => { load().catch(() => undefined); };
  toolbar.append(node('h3', 'Vorgänge'), search, refresh);
  frame.append(head, nav, upload, toolbar, tiles, results, summary);
  root.replaceChildren(frame);
  client.canUpload(invoiceId).then(allowed => {
    upload.replaceChildren(allowed ? uploader(client, load) :
      node('p', 'Direktupload nicht verfügbar. Den Zugriff auf Invoices über die Rechnungsbibliothek prüfen.', styles.summary));
  }).catch(() => { upload.textContent = 'Bitte die Rechnungsbibliothek öffnen.'; });
  load().catch(() => undefined);
}
