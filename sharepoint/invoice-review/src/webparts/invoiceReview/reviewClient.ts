import { SPHttpClient, SPHttpClientResponse } from '@microsoft/sp-http';
import { Changes, Decision, makeDecision, ReviewItem, validListId } from './model';

interface SharePointResult<T> { d: T }
interface ItemsResult<T> { results: T[] }
export interface DecisionReceipt { Id: number; ResultState?: string; ResultMessage?: string }

export class ReviewClient {
  private readonly review: string;
  private readonly decisions: string;
  private readonly options = { headers: { Accept: 'application/json;odata=verbose', 'odata-version': '' } };

  public constructor(private readonly http: SPHttpClient, site: string, reviewId: string, decisionId: string) {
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

  public async cases(): Promise<ReviewItem[]> {
    const fields = ['Id', 'Title', 'InvoiceDraft', 'ProposalData', 'ProposalVersion', 'ReviewState', 'ReviewReason',
      'ReviewSourcePreview', 'SourceInvoice', 'IntakeStatus', 'ReleaseStatus', 'Resolution', 'ActiveRequest', 'ReviewPublicationResult'];
    const values = await this.get<ItemsResult<ReviewItem>>(this.review + '/items?$select=' +
      fields.join(',') + '&$orderby=Id desc&$top=100');
    return values.results.filter(row => !row.Title.startsWith('[TEST]'));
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

  public async submit(caseId: number, version: string, action: Decision, changes: Changes): Promise<DecisionReceipt> {
    const entry = await makeDecision(caseId, version, action, changes);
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
