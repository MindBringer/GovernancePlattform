import { SPHttpClient, SPHttpClientResponse } from '@microsoft/sp-http';
import { uploadPath, workbookLink } from './dashboardModel';
import { Changes, Decision, failureTag, makeDecision, ReviewItem, validListId } from './model';

interface SharePointResult<T> { d: T }
interface ItemsResult<T> { results: T[] }
export interface DecisionReceipt { Id: number; ResultState?: string; ResultMessage?: string }

export class ReviewClient {
  private readonly review: string;
  private readonly decisions: string;
  private readonly options = { headers: { Accept: 'application/json;odata=verbose', 'odata-version': '' } };

  public constructor(private readonly http: SPHttpClient, private readonly site: string, reviewId: string, decisionId: string) {
    if (!validListId(reviewId) || !validListId(decisionId) || reviewId.toLowerCase() === decisionId.toLowerCase()) {
      throw new Error('Für die Rechnungsprüfung müssen die Prüf- und Entscheidungsliste eingerichtet sein.');
    }
    this.review = site + "/_api/web/lists(guid'" + reviewId + "')";
    this.decisions = site + "/_api/web/lists(guid'" + decisionId + "')";
  }

  private async get<T>(path: string): Promise<T> {
    const result = await this.http.get(path, SPHttpClient.configurations.v1, this.options);
    if (!result.ok) throw new Error(result.status === 403 ?
      'Dein Konto hat keinen Zugriff auf die Rechnungsprüfung.' : 'SharePoint konnte den Prüfstand nicht laden.');
    return (await result.json() as SharePointResult<T>).d;
  }

  public async cases(wanted?: number): Promise<ReviewItem[]> {
    const fields = ['Id', 'Title', 'InvoiceDraft', 'ProposalData', 'ProposalVersion', 'ReviewState', 'ReviewReason',
      'ReviewSourcePreview', 'SourceInvoice', 'IntakeStatus', 'ReleaseStatus', 'Resolution', 'ActiveRequest', 'ReviewPublicationResult'];
    const values = await this.get<ItemsResult<ReviewItem>>(this.review + '/items?$select=' +
      fields.join(',') + '&$orderby=Id desc&$top=100');
    if (wanted && Number.isSafeInteger(wanted) && !values.results.some(row => row.Id === wanted)) {
      const match = await this.get<ItemsResult<ReviewItem>>(this.review + '/items?$select=' +
        fields.join(',') + '&$filter=Id%20eq%20' + wanted + '&$top=1');
      values.results.push(...match.results);
    }
    return values.results.filter(row => !(row.Title || '').startsWith('[TEST]'));
  }

  public async overview(): Promise<ReviewItem[]> {
    const rows: ReviewItem[] = [];
    let before = 0;
    for (;;) {
      const filter = before ? '&$filter=Id%20lt%20' + before : '';
      const page = await this.get<ItemsResult<ReviewItem>>(this.review +
        '/items?$select=Id,Title,ReviewState,IntakeStatus,ReleaseStatus,SourceInvoice,InvoiceDraft,ProposalData,ProposalVersion' +
        '&$orderby=Id%20desc&$top=100' + filter);
      rows.push(...page.results.filter(row => !(row.Title || '').startsWith('[TEST]')));
      if (page.results.length < 100) return rows;
      const cursor = page.results[page.results.length - 1].Id;
      if (!Number.isSafeInteger(cursor) || cursor <= 0 || (before && cursor >= before)) {
        throw new Error('Die Prüfliste konnte nicht vollständig geladen werden.');
      }
      before = cursor;
    }
  }

  public async currentWorkbook(pointerId: string): Promise<string | undefined> {
    if (!validListId(pointerId)) return undefined;
    try {
      const item = await this.get<{ WorkbookPath?: string }>(
        this.site + "/_api/web/lists(guid'" + pointerId + "')/items(1)?$select=WorkbookPath");
      return workbookLink(this.site, item.WorkbookPath);
    } catch {
      return undefined;
    }
  }

  public async canUpload(invoiceId: string): Promise<boolean> {
    if (!validListId(invoiceId)) return false;
    try {
      const library = await this.get<{ EffectiveBasePermissions?: { Low: string }; RootFolder: { ServerRelativeUrl: string } }>(
        this.site + "/_api/web/lists(guid'" + invoiceId +
        "')?$select=EffectiveBasePermissions,RootFolder/ServerRelativeUrl&$expand=RootFolder");
      return Boolean(Number(library.EffectiveBasePermissions?.Low) & 2) &&
        library.RootFolder.ServerRelativeUrl === decodeURIComponent(new URL(this.site).pathname).replace(/\/$/, '') + '/Invoices';
    } catch {
      return false;
    }
  }

  public async upload(file: File): Promise<void> {
    const path = uploadPath(this.site, file.name, file.size);
    const result = await this.http.post(path, SPHttpClient.configurations.v1, {
      headers: { ...this.options.headers, 'Content-Type': 'application/octet-stream' }, body: file
    });
    if (result.ok) return;
    if (result.status === 403) throw new Error('Dir fehlt das Recht, Belege in Invoices hinzuzufügen.');
    if (result.status === 409 || result.status === 412 || await result.text().then(text => text.includes('-2130575257'))) {
      throw new Error('Der Dateiname ist schon vorhanden. Bitte den bestehenden Beleg in Invoices prüfen.');
    }
    throw new Error('Upload nicht bestätigt. Bitte zuerst in Invoices nachsehen.');
  }

  public async canDecide(): Promise<boolean> {
    try {
      const permissions = await this.get<{ EffectiveBasePermissions?: { Low: string } }>(
        this.decisions + '?$select=EffectiveBasePermissions');
      return Boolean(Number(permissions.EffectiveBasePermissions?.Low) & 2);
    } catch {
      return false;
    }
  }

  public async decisionsFor(caseId: number): Promise<DecisionReceipt[]> {
    const input = Number.isSafeInteger(caseId) ? caseId : 0;
    const result = await this.get<ItemsResult<DecisionReceipt>>(this.decisions +
      '/items?$select=Id,ResultState,ResultMessage&$orderby=Id desc&$top=1&$filter=ReviewCaseId%20eq%20' + input);
    return result.results;
  }

  public async submit(caseId: number, version: string, action: Decision, changes: Changes,
    failed?: ReviewItem): Promise<DecisionReceipt> {
    const tag = failed ? failureTag(failed, version) : undefined;
    let expected = version;
    if (action === 'retry' && !failed && !/^[0-9a-f]{64}$/.test(version)) {
      // A collection returns the short metadata tag. The flow reads an individual
      // item and uses its HTTP ETag for concurrency, falling back to the body.
      if (!Number.isSafeInteger(caseId) || caseId < 1) throw new Error('Unbekannter Prüffall.');
      const result = await this.http.get(this.review + '/items(' + caseId +
        ')?$select=Id,ReviewState,ReleaseStatus,InvoiceDraft,ActiveRequest', SPHttpClient.configurations.v1, this.options);
      if (!result.ok) throw new Error('Der aktuelle Prüfstand konnte nicht geladen werden.');
      const { d: current } = await result.json() as SharePointResult<ReviewItem>;
      if (current.Id !== caseId || current.InvoiceDraft || current.ActiveRequest || current.ReleaseStatus ||
          current.ReviewState === 'Abgelehnt' || current.__metadata?.etag !== version) {
        throw new Error('Dieser Fall wurde inzwischen geändert. Bitte den Status aktualisieren.');
      }
      expected = result.headers.get('ETag') || version;
    }
    const entry = await makeDecision(caseId, expected, action, changes, tag);
    if (failed) {
      const current = await this.get<ReviewItem>(this.review + '/items(' + caseId +
        ')?$select=Id,ReviewState,ReleaseStatus,InvoiceDraft,ProposalVersion,ActiveRequest');
      if (failed.Id !== caseId || current.Id !== caseId || failureTag(current, version) !== tag ||
          failed.ProposalVersion !== current.ProposalVersion) {
        throw new Error('Der Auftrag wurde inzwischen geändert. Bitte den Status aktualisieren.');
      }
    }
    const { ListItemEntityTypeFullName: entityType } = await this.get<{ ListItemEntityTypeFullName: string }>(
      this.decisions + '?$select=ListItemEntityTypeFullName');
    const result: SPHttpClientResponse = await this.http.post(this.decisions + '/items',
      SPHttpClient.configurations.v1,
      { headers: { ...this.options.headers, 'Content-Type': 'application/json;odata=verbose' },
        body: JSON.stringify({ __metadata: { type: entityType }, ...entry }) });
    if (result.ok) {
      const { d: row } = await result.json() as SharePointResult<DecisionReceipt>;
      if (row.Id) return row;
    }
    if (result.status !== 403) {
      // Reconcile an identical request even when SharePoint returned a transport error after writing it.
      const prior = await this.get<ItemsResult<DecisionReceipt>>(this.decisions +
        "/items?$select=Id,ResultState,ResultMessage&$top=1&$filter=RequestKey%20eq%20%27" + entry.RequestKey + '%27');
      if (prior.results.length === 1) return prior.results[0];
    }
    throw new Error(result.status === 403 ? 'Die Entscheidung erfordert eine Freigabeberechtigung in der IT-Gruppe.' :
      'SharePoint hat die Entscheidung noch nicht bestätigt. Bitte zuerst den Status aktualisieren.');
  }
}
