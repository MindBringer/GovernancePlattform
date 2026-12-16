export type Editable = Record<string, string | number | undefined>;
export interface Issue { field: string; code: string; message: string }
export interface Draft {
  version: string;
  document: string;
  invoice: Editable;
  lines: Editable[];
  issues: Issue[];
  evidence: Record<string, string>;
  booking?: { url: string; number: string };
}
export interface ReviewItem {
  Id: number;
  Title: string;
  __metadata?: { etag?: string };
  InvoiceDraft?: string;
  ProposalData?: string;
  ProposalVersion?: string;
  ReviewState?: string;
  ReviewReason?: string;
  ReviewSourcePreview?: string;
  SourceInvoice?: { Url: string };
  IntakeStatus?: string;
  ReleaseStatus?: string;
  Resolution?: string;
  ActiveRequest?: string;
  ReviewPublicationResult?: string;
}
export interface Changes {
  invoice?: Editable;
  lines?: Editable[];
  reason?: string;
  addressed?: string[];
}
export type Decision = 'save' | 'approve' | 'reject' | 'retry';

const uuid = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
export const validListId = (id: string): boolean => uuid.test(id);

const invoiceKeys = ['vendor', 'buyer', 'number', 'date', 'due', 'currency', 'net_cents', 'tax_cents', 'gross_cents'];
const lineKeys = ['number', 'label', 'quantity', 'unit_cents', 'net_cents', 'tax_percent', 'start',
  'end', 'category', 'component', 'recurrence'];
function editable(value: unknown, keys: string[]): Editable {
  const result: Editable = {};
  if (!value || typeof value !== 'object') return result;
  const object = value as Record<string, unknown>;
  keys.forEach(key => {
    const field = object[key];
    if (typeof field === 'number' || typeof field === 'string') result[key] = field;
  });
  return result;
}

export function asDraft(row: ReviewItem): Draft | undefined {
  try {
    if (row.InvoiceDraft) {
      const current = JSON.parse(row.InvoiceDraft) as Draft;
      if (!current.version || !Array.isArray(current.lines) || !Array.isArray(current.issues)) return undefined;
      return {
        version: current.version, document: current.document, invoice: editable(current.invoice, invoiceKeys),
        lines: current.lines.map(line => editable(line, lineKeys)), issues: current.issues, evidence: current.evidence || {},
        booking: current.booking
      };
    }
    const legacy = JSON.parse(row.ProposalData || '{}') as {
      document?: string; version?: string; proposal?: Editable & { lines?: Editable[] };
    };
    if (row.ProposalVersion && legacy.proposal) {
      return {
        version: row.ProposalVersion, document: legacy.document || 'invoice',
        invoice: editable(legacy.proposal, invoiceKeys),
        lines: (legacy.proposal.lines || []).map(line => editable(line, lineKeys)), issues: [], evidence: {}
      };
    }
  } catch {
    return undefined;
  }
  return undefined;
}

export function portalUrl(site: string, value: string | undefined, preview = false): string | undefined {
  try {
    if (!value) return undefined;
    const base = new URL(site);
    const url = new URL(value, site);
    if (url.protocol !== 'https:' || url.origin !== base.origin || url.username || url.password) return undefined;
    const root = base.pathname.replace(/\/$/, '').toLowerCase();
    const path = url.pathname.toLowerCase();
    if (preview) {
      const uid = url.searchParams.get('UniqueId')?.replace(/[{}]/g, '');
      if (path !== root + '/_layouts/15/embed.aspx' || !uid || !uuid.test(uid)) return undefined;
    } else if (!path.startsWith(root + '/') || !/\.(pdf|xml)$/.test(path) || url.search) return undefined;
    return url.href;
  } catch {
    return undefined;
  }
}

export function duplicateReview(site: string, draft?: Draft): { href: string; reason: string } | undefined {
  const booking = draft?.booking;
  const href = portalUrl(site, booking?.url);
  if (!href || !booking || !/^\d{8}$/.test(booking.number) ||
      !draft?.issues.some(entry => entry.code === 'BOOKED_COPY')) return undefined;
  return { href, reason: 'Dublette der bereits erfassten Rechnung ' + booking.number + '. Keine weitere Kostenposition.' };
}

export function parseMoney(value: string): number | undefined {
  const clean = value.trim().replace(',', '.');
  if (!/^-?\d{1,8}(?:\.\d{1,2})?$/.test(clean)) return undefined;
  const negative = clean.startsWith('-');
  const [whole, fraction = ''] = clean.replace(/^-/, '').split('.');
  return (negative ? -1 : 1) * (Number(whole) * 100 + Number((fraction + '00').slice(0, 2)));
}

const reviewVersion = /^[0-9a-f]{64}$/;
const listVersion = /^(?:W\/)?"[A-Za-z0-9{},-]{1,80}"$/;

export function retryVersion(row: ReviewItem, draft?: Draft): string | undefined {
  if (row.InvoiceDraft) return draft?.version;
  const tag = row.__metadata?.etag;
  return tag && listVersion.test(tag) ? tag : undefined;
}

export function failureTag(row: ReviewItem, draftVersion: string): string {
  const etag = row.__metadata?.etag;
  if (row.ReleaseStatus !== 'Übernahmefehler' || row.ActiveRequest || row.ReviewState === 'Abgelehnt' ||
      !reviewVersion.test(row.ProposalVersion || '') || !reviewVersion.test(draftVersion) ||
      !etag || !listVersion.test(etag) || asDraft(row)?.version !== draftVersion) {
    throw new Error('Der fehlgeschlagene Auftrag ist nicht eindeutig. Bitte den Fall neu laden.');
  }
  return etag;
}

export async function makeDecision(caseId: number, version: string, action: Decision, changes: Changes, failedAt?: string):
Promise<{ Title: string; ReviewCaseId: number; ExpectedVersion: string; Decision: Decision; Changes: string; RequestKey: string }> {
  if (!Number.isSafeInteger(caseId) || caseId < 1 || !(reviewVersion.test(version) || (action === 'retry' && listVersion.test(version)))) {
    throw new Error('Der Vorschlag ist nicht aktuell. Bitte den Prüffall neu laden.');
  }
  const serialized = JSON.stringify(changes);
  // One attempt per confirmed failure. The server still validates the original invoice and proposal.
  if (failedAt !== undefined && (action !== 'retry' || !reviewVersion.test(version) ||
      !listVersion.test(failedAt) || serialized !== '{}')) throw new Error('Ungültiger Wiederanlauf.');
  const identity: unknown[] = [caseId, version, action, changes];
  if (failedAt !== undefined) identity.push(['Übernahmefehler', failedAt]);
  const bytes = new TextEncoder().encode(JSON.stringify(identity));
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return {
    Title: 'Rechnungsprüfung ' + caseId, ReviewCaseId: caseId, ExpectedVersion: version,
    Decision: action, Changes: serialized,
    RequestKey: Array.from(new Uint8Array(hash), value => ('0' + value.toString(16)).slice(-2)).join('')
  };
}
