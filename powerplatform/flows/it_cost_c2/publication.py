"""Validate and publish a complete Excel-backed release in the test ledger."""

from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import json
from zipfile import BadZipFile

from openpyxl import load_workbook

from intake import CONTRACT, canonical, digest, key, utcnow


def euro_cents(value):
    if not isinstance(value, (int, float, Decimal)) or isinstance(value, bool):
        raise ValueError('WORKBOOK_MISSING_VALUE')
    return int((Decimal(str(value))*100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def iso(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def index_rows(sheet, key_columns, width, keep_existing_duplicates=False):
    values = {}
    occurrences=Counter()
    for row in sheet.iter_rows(min_row=6, max_col=width, values_only=True):
        if row[0] is None:
            continue
        identity = tuple(row[c] for c in key_columns)
        occurrences[identity]+=1
        if occurrences[identity]>1 and not keep_existing_duplicates:
            raise ValueError(f'WORKBOOK_DUPLICATE_ROW:{sheet.title}')
        if keep_existing_duplicates:
            identity=(*identity,occurrences[identity])
        values[identity] = row
    return values


def check_counted_rows(rows, flag_column):
    counted=Counter()
    for identity,row in rows.items():
        flag=row[flag_column]
        if flag not in (0,1):
            raise ValueError('WORKBOOK_INVALID_INCLUSION')
        counted[identity[:-1]]+=flag
    if any(count>1 for count in counted.values()):
        raise ValueError('WORKBOOK_DUPLICATE_COUNTED_ROW')


def read_report(workbook):
    if not 0 < len(workbook) <= CONTRACT['release']['workbookBytes']:
        raise ValueError('WORKBOOK_SIZE')
    try:
        book=load_workbook(BytesIO(workbook),read_only=True,data_only=True)
    except (BadZipFile, OSError, ValueError) as error:
        raise ValueError('WORKBOOK_UNREADABLE') from error
    try:
        expected_headers={
            'Positionen': ('Position-ID','Rechnung','Quelldatei'),
            'Monatszuordnung': ('Position-ID','Leistungsmonat','Monatsanteil'),
            'Belegprüfung': ('Quelldatei','Rechnung','Anbieter'),
            'Kostenperioden': ('Periode','Ebene','Gesamt netto'),
        }
        for name, fields in expected_headers.items():
            if name not in book or tuple(c.value for c in book[name][5][:3]) != fields:
                raise ValueError(f'WORKBOOK_SCHEMA:{name}')
        positions=index_rows(book['Positionen'],(0,),19,keep_existing_duplicates=True)
        months=index_rows(book['Monatszuordnung'],(0,1),10,keep_existing_duplicates=True)
        check_counted_rows(positions,14)
        check_counted_rows(months,5)
        invoices=index_rows(book['Belegprüfung'],(0,1),13)
        periods=index_rows(book['Kostenperioden'],(0,1),12)
        summary=book['Übersicht']
        if any(euro_cents(summary[f'D{row}'].value)!=0 for row in range(29,34)):
            raise ValueError('WORKBOOK_RECONCILIATION')
        intake_total=euro_cents(summary['A6'].value)
        if any(sum(euro_cents(row[column]) for row in table.values())!=intake_total
               for table,column in ((positions,15),(months,6),(invoices,8))):
            raise ValueError('WORKBOOK_RECONCILIATION')
        plan=tuple(cells for cells in book['Planbasis'].iter_rows(values_only=True))
        return positions, months, invoices, periods, intake_total, plan
    finally:
        book.close()


def unchanged_history(previous, candidate):
    for name, old, new in zip(('Positionen','Monatszuordnung','Belegprüfung'),previous,candidate):
        if any(new.get(key)!=row for key,row in old.items()):
            raise ValueError(f'WORKBOOK_HISTORY_CHANGED:{name}')


def inspect_release(previous, candidate, proposal):
    history=read_report(previous)
    updated=read_report(candidate)
    unchanged_history(history,updated)
    positions, months, invoices, periods, net, plan=updated
    if history[-1]!=plan:
        raise ValueError('WORKBOOK_PLAN_CHANGED')
    if net-history[-2]!=proposal['net_cents']:
        raise ValueError('WORKBOOK_RELEASE_TOTAL')
    number=proposal['number']
    details={line['number']:line for line in proposal['lines']}
    rows=[r for k,r in positions.items() if k not in history[0]]
    additions=[r for k,r in invoices.items() if k not in history[2]]
    if len(additions)!=1 or additions[0][1]!=number:
        raise ValueError('WORKBOOK_INVOICE_MISSING')
    name,_,vendor,receipt_net,receipt_gross=additions[0][:5]
    if (vendor,euro_cents(receipt_net),euro_cents(receipt_gross))!=(
        proposal['vendor'],proposal['net_cents'],proposal['gross_cents'],
    ):
        raise ValueError('WORKBOOK_INVOICE_TOTAL')
    if len(rows)!=len(details):
        raise ValueError('WORKBOOK_POSITION_COUNT')
    expected_months={}
    for row in rows:
        identity=row[0]
        prefix,_,n=identity.rpartition(':')
        matching=[line for ref,line in details.items() if ref.lstrip('0')==n.lstrip('0')]
        if prefix!=number or len(matching)!=1 or row[1:4]!=(number,name,vendor):
            raise ValueError('WORKBOOK_POSITION_KEY')
        line=matching[0]
        facts=(row[4],row[5],row[6],euro_cents(row[9]),iso(row[11]),iso(row[12]),iso(row[13]))
        exact=(line['label'],line['category'],line['recurrence'],line['net_cents'],line['start'],line['end'],proposal['date'])
        if facts!=exact:
            raise ValueError('WORKBOOK_POSITION_CONTENT')
        expected_months.update({(identity,month):net for month,net in line['months'].items()})
        del details[line['number']]
    if details:
        raise ValueError('WORKBOOK_POSITION_MISSING')
    month_rows=[row for k,row in months.items() if k not in history[1]]
    added_months={(row[0],iso(row[1])[:7]):euro_cents(row[6]) for row in month_rows}
    if len(month_rows)!=len(added_months) or added_months!=expected_months:
        raise ValueError('WORKBOOK_ALLOCATION')
    expected_periods=defaultdict(int)
    for (_,month),amount in added_months.items():
        year,n=month.split('-')
        expected_periods[(month,'Monat')]+=amount
        expected_periods[(f'{year} Q{(int(n)-1)//3+1}','Quartal')]+=amount
        expected_periods[(year,'Jahr')]+=amount
    for identity,amount in expected_periods.items():
        if identity not in periods or euro_cents(periods[identity][2])-euro_cents(history[3][identity][2])!=amount:
            raise ValueError('WORKBOOK_PERIOD_TOTAL')
    return {'positions':len(rows),'monthAssignments':len(added_months),'addedNetCents':proposal['net_cents'],
            'reportNetCents':net}


class Releases:
    def __init__(self, ledger):
        self.ledger=ledger
        with ledger.connect() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS cost_releases (
                    id TEXT PRIMARY KEY, predecessor TEXT REFERENCES cost_releases(id),
                    job_id TEXT REFERENCES publications(job_id), proof TEXT NOT NULL,
                    workbook_hash TEXT NOT NULL, workbook BLOB NOT NULL, prepared TEXT NOT NULL, activated TEXT,
                    UNIQUE(job_id,predecessor)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS cost_release_job_once ON cost_releases(job_id) WHERE activated IS NOT NULL;
                CREATE TABLE IF NOT EXISTS cost_release_pointer (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    release_id TEXT NOT NULL REFERENCES cost_releases(id)
                );
            ''')

    def baseline(self, workbook):
        totals=read_report(workbook)
        sha=digest(workbook)
        release=key(['baseline',sha])
        with self.ledger.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current=conn.execute('SELECT release_id FROM cost_release_pointer').fetchone()
            if current and current['release_id']!=release:
                raise ValueError('RELEASE_ALREADY_INITIALIZED')
            if not current:
                timestamp=utcnow()
                conn.execute('INSERT INTO cost_releases VALUES (?,NULL,NULL,?,?,?,?,?)',
                             (release,canonical({'reportNetCents':totals[-2]}),sha,workbook,timestamp,timestamp))
                conn.execute('INSERT INTO cost_release_pointer VALUES (1,?)',(release,))
        return release

    def current(self):
        with self.ledger.connect() as conn:
            release=conn.execute('''SELECT r.id,r.proof,r.workbook_hash FROM cost_releases r
                                  JOIN cost_release_pointer p ON p.release_id=r.id''').fetchone()
            return dict(release) if release else None

    def current_workbook(self):
        with self.ledger.connect() as conn:
            release=conn.execute('''SELECT r.workbook,r.workbook_hash FROM cost_releases r
                                  JOIN cost_release_pointer p ON p.release_id=r.id''').fetchone()
            if not release or digest(release['workbook'])!=release['workbook_hash']:
                raise ValueError('RELEASE_DAMAGED')
            return release['workbook']

    def prepare(self, previous, job_id, workbook):
        with self.ledger.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            stored=conn.execute('SELECT id,workbook_hash FROM cost_releases WHERE job_id=? AND predecessor=?',
                                (job_id,previous)).fetchone()
            sha=digest(workbook)
            if stored:
                if stored['workbook_hash']!=sha:
                    raise ValueError('RELEASE_CONFLICT')
                return stored['id']
            if conn.execute('SELECT 1 FROM cost_releases WHERE job_id=? AND activated IS NOT NULL',(job_id,)).fetchone():
                raise ValueError('RELEASE_ALREADY_PUBLISHED')
            base=conn.execute('''SELECT workbook,workbook_hash FROM cost_releases r
                               JOIN cost_release_pointer p ON p.release_id=r.id WHERE r.id=?''',(previous,)).fetchone()
            if not base or digest(base['workbook'])!=base['workbook_hash']:
                raise ValueError('STALE_RELEASE')
            job=conn.execute('''SELECT j.proposal,j.source,j.sha,p.proposal_hash FROM jobs j
                              JOIN publications p ON p.job_id=j.id
                              WHERE j.id=? AND j.state='published' AND j.proposal_hash=p.proposal_hash''',(job_id,)).fetchone()
            if not job:
                raise ValueError('RELEASE_NOT_APPROVED')
            proposal=json.loads(job['proposal'])
            for row,line in zip(conn.execute('SELECT line FROM positions WHERE job_id=? ORDER BY ordinal',(job_id,)),
                                proposal['lines'],strict=True):
                if row['line']!=canonical(line):
                    raise ValueError('RELEASE_POSITIONS_MISMATCH')
            recap=inspect_release(base['workbook'],workbook,proposal)
            proof={'reconciliation':recap,'source':json.loads(job['source']),'sourceHash':job['sha'],
                   'proposalHash':job['proposal_hash'],'approvedInvoice':proposal}
            release=key([previous,job_id,job['proposal_hash'],sha])
            conn.execute('INSERT INTO cost_releases VALUES (?,?,?,?,?,?,?,NULL)',
                         (release,previous,job_id,canonical(proof),sha,workbook,utcnow()))
            return release

    def activate(self, release_id):
        with self.ledger.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current=conn.execute('SELECT release_id FROM cost_release_pointer').fetchone()
            if current and current['release_id']==release_id:
                return False
            candidate=conn.execute('SELECT predecessor,workbook_hash,workbook FROM cost_releases WHERE id=?',(release_id,)).fetchone()
            if not candidate or not current or candidate['predecessor']!=current['release_id']:
                raise ValueError('STALE_RELEASE')
            if digest(candidate['workbook'])!=candidate['workbook_hash']:
                raise ValueError('RELEASE_DAMAGED')
            update=conn.execute('UPDATE cost_release_pointer SET release_id=? WHERE singleton=1 AND release_id=?',
                                (release_id,candidate['predecessor']))
            if update.rowcount!=1:
                raise ValueError('STALE_RELEASE')
            conn.execute('UPDATE cost_releases SET activated=? WHERE id=?',(utcnow(),release_id))
            return True
