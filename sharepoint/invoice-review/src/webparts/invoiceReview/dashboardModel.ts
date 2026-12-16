import type { ReviewItem } from './model';

export type Bucket = 'open' | 'pending' | 'failed' | 'posted' | 'closed';
export function status(row: ReviewItem): string {
  return row.ReleaseStatus || row.IntakeStatus || row.ReviewState || 'Eingegangen';
}

export function bucket(row: ReviewItem): Bucket {
  switch (status(row)) {
    case 'Veröffentlicht': return 'posted';
    case 'Vorgemerkt': case 'Wird übernommen': return 'pending';
    case 'Abgelehnt': case 'Dublette': case 'Kein Rechnungsbeleg': return 'closed';
    default: return /fehler|gescheitert|fehlgeschlagen/i.test(status(row)) ? 'failed' : 'open';
  }
}

export function requestedCase(search: string): number | undefined {
  const value = new URLSearchParams(search).get('fall');
  if (value === null) return undefined;
  if (!/^[1-9]\d{0,9}$/.test(value) || Number(value) > 2147483647) throw new Error('Der Link zum Prüffall ist ungültig.');
  return Number(value);
}

// The pointer names the current verified file. Never construct a version from a timestamp.
export function workbookLink(site: string, path?: string): string | undefined {
  if (!path || !path.startsWith('/') || /[\\?#]|%2f|%5c|%2e/i.test(path)) return undefined;
  try {
    const base = new URL(site);
    const target = new URL(path, base.origin);
    if (target.origin !== base.origin || target.protocol !== 'https:' || target.username || target.password ||
      !target.pathname.toLowerCase().startsWith(base.pathname.replace(/\/$/, '').toLowerCase() + '/') ||
      !/\.xlsx$/i.test(target.pathname)) return undefined;
    target.searchParams.set('web', '1');
    return target.href;
  } catch {
    return undefined;
  }
}

export function uploadPath(site: string, name: string, size: number): string {
  if (!/^[^"*:<>?/\\|%]+\.(pdf|xml)$/i.test(name) || name.trim() !== name ||
      Array.from(name).some(char => char.charCodeAt(0) < 32) ||
      name.startsWith('.') || name.length > 200 || name.indexOf('..') >= 0) {
    throw new Error('Bitte eine PDF- oder XML-Datei mit einem einfachen Dateinamen wählen.');
  }
  const max = /\.pdf$/i.test(name) ? 32 : 2;
  if (!Number.isSafeInteger(size) || size <= 0 || size > max * 1024 * 1024) {
    throw new Error('Die Datei ist leer oder größer als ' + max + ' MB.');
  }
  const literal = (text: string): string => encodeURIComponent(text.replace(/'/g, "''")).replace(/'/g, '%27');
  const folder = literal(decodeURIComponent(new URL(site).pathname).replace(/\/$/, '') + '/Invoices');
  return site + "/_api/web/GetFolderByServerRelativePath(decodedUrl='" + folder +
    "')/Files/AddUsingPath(decodedUrl='" + literal(name) + "',overwrite=false)";
}
