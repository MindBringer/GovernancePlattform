"""Local C2 ledger. The HTTP surface can stage proposals, and never approves them."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from pypdf.errors import PdfReadError

from invoice import ReviewRequired, extract, norm

CONTRACT = json.loads((Path(__file__).resolve().parents[3]/'architecture/it-cost-c2.yaml').read_text())
LIMIT = CONTRACT['limits']['pdfBytes']
PAGE_LIMIT = CONTRACT['limits']['pdfPages']
RULES = CONTRACT['ruleVersion']


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def key(values) -> str:
    return digest(canonical(values).encode('utf-8'))


def invoice_key(invoice: dict) -> str:
    return key([norm(invoice[k]) for k in ('vendor','buyer','number','type','currency')])


def invoice_signature(invoice: dict) -> str:
    fields = ('number','product','order','start','end','quantity','unit_cents','net_cents','tax_percent')
    return key([invoice['date'], invoice['due'], invoice['net_cents'], invoice['tax_cents'], invoice['gross_cents'],
                [[line[k] for k in fields] for line in invoice['lines']]])


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


class Ledger:
    def __init__(self, database):
        self.database = database
        with self.connect() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, source_key TEXT NOT NULL, version TEXT NOT NULL,
                    sha TEXT NOT NULL, source TEXT NOT NULL, state TEXT NOT NULL,
                    reference TEXT, invoice_key TEXT, signature TEXT, proposal TEXT, proposal_hash TEXT,
                    reasons TEXT NOT NULL, created TEXT NOT NULL, UNIQUE(source_key, version)
                );
                CREATE INDEX IF NOT EXISTS c2_jobs_hash ON jobs(sha);
                CREATE INDEX IF NOT EXISTS c2_jobs_invoice ON jobs(invoice_key, state);
                CREATE TABLE IF NOT EXISTS archive (
                    sha TEXT PRIMARY KEY, reference TEXT NOT NULL, published INTEGER NOT NULL,
                    invoice_key TEXT, signature TEXT, invoice TEXT
                );
                CREATE INDEX IF NOT EXISTS c2_archive_invoice ON archive(invoice_key);
                CREATE TABLE IF NOT EXISTS publications (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id), proposal_hash TEXT NOT NULL,
                    actor TEXT NOT NULL, approved TEXT NOT NULL, reasons TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS positions (
                    line_key TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES publications(job_id),
                    ordinal INTEGER NOT NULL, net INTEGER NOT NULL, line TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reviews (
                    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
                    proposal_hash TEXT, action TEXT NOT NULL, actor TEXT NOT NULL,
                    reviewer TEXT, note TEXT NOT NULL, recorded TEXT NOT NULL
                );
            ''')

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.database, timeout=15)
        conn.row_factory=sqlite3.Row
        try:
            conn.execute('PRAGMA foreign_keys=ON')
            with conn:
                yield conn
        finally:
            conn.close()

    def register_archive(self, sha: str, reference: str, published: bool, invoice=None):
        """Load verified DEV snapshot evidence. A stored file can be known but unposted."""
        if not re.fullmatch('[0-9a-f]{64}',sha) or not reference:
            raise ValueError('Invalid archive evidence')
        evidence = (invoice_key(invoice), invoice_signature(invoice), canonical(invoice)) if invoice else (None, None, None)
        with self.connect() as conn:
            conn.execute('INSERT INTO archive VALUES (?,?,?,?,?,?)',(sha,reference,int(published),*evidence))

    @staticmethod
    def response(job, replay=False):
        r = {'id':job['id'], 'state':job['state'], 'replay':replay, 'reasons':json.loads(job['reasons']),
             'source':json.loads(job['source']), 'reference':job['reference'], 'proposal_hash':job['proposal_hash']}
        if job['proposal']:
            p=json.loads(job['proposal'])
            r.update(invoice_number=p['number'], net_cents=p['net_cents'], line_count=len(p['lines']), pages=p['source_pages'])
        return r

    def stage(self, source: dict, pdf: bytes):
        if not 0 < len(pdf) <= LIMIT:
            raise ValueError('PDF size outside the C2 contract')
        sha=digest(pdf)
        source_key=key([source[k] for k in ('site','library','item')])
        version=source['version']
        job_id=key([source_key,version])
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            previous=conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
            if previous:
                if previous['sha'] != sha:
                    raise ValueError('SOURCE_VERSION_COLLISION')
                return self.response(previous, replay=True)
            state, reasons, ref, invoice, identity, signature = 'awaiting_approval', [], None, None, None, None
            archived=conn.execute('SELECT * FROM archive WHERE sha=?',(sha,)).fetchone()
            exact=conn.execute("SELECT id, state FROM jobs WHERE sha=? AND state<>'duplicate' ORDER BY created,id LIMIT 1",(sha,)).fetchone()
            prior_source=conn.execute('SELECT id FROM jobs WHERE source_key=? ORDER BY created DESC,rowid DESC LIMIT 1',(source_key,)).fetchone()
            if archived or exact:
                state='duplicate'
                ref=archived['reference'] if archived else exact['id']
                published=archived['published'] if archived else exact['state']=='published'
                reasons=['SAME_FILE','ORIGINAL_PUBLISHED' if published else 'ORIGINAL_NOT_PUBLISHED']
            else:
                try:
                    invoice=extract(pdf, PAGE_LIMIT)
                except ReviewRequired as exc:
                    state, reasons='needs_review',[str(exc)]
                except (PdfReadError, ValueError, OverflowError, TypeError):
                    state, reasons='needs_review',['UNREADABLE_OR_INVALID_PDF']
                if invoice:
                    identity,signature=invoice_key(invoice),invoice_signature(invoice)
                    known=conn.execute("SELECT * FROM jobs WHERE invoice_key=? AND state IN ('awaiting_approval','needs_review','published') ORDER BY state='published' DESC, rowid LIMIT 1",(identity,)).fetchone()
                    known_archive=conn.execute('SELECT * FROM archive WHERE invoice_key=? ORDER BY published DESC, sha LIMIT 1',(identity,)).fetchone()
                    if known or known_archive:
                        use_archive=known_archive is not None and (known_archive['published'] or not known or known['state']!='published')
                        original=known_archive if use_archive else known
                        original_published=original['published'] if use_archive else original['state']=='published'
                        state='duplicate' if signature==original['signature'] else 'revision_review'
                        reasons=['SAME_INVOICE'] if state=='duplicate' else ['INVOICE_REVISION']
                        if state=='duplicate':
                            reasons.append('ORIGINAL_PUBLISHED' if original_published else 'ORIGINAL_NOT_PUBLISHED')
                        ref=original['reference'] if use_archive else original['id']
                    else:
                        if not invoice['due']:
                            reasons.append('DUE_DATE_MISSING')
                        if any(not line.get('category') for line in invoice['lines']):
                            reasons.append('UNMAPPED_LINE')
                        conflicts=self.overlaps(conn,invoice)
                        if conflicts:
                            reasons.append('SERVICE_OVERLAP')
                        invoice['overlaps']=conflicts
                        if reasons:
                            state='needs_review'
                if prior_source and state != 'duplicate':
                    state='revision_review'
                    reasons.append('SOURCE_REVISION')
                    ref=prior_source['id']
            proposal=canonical(invoice) if invoice is not None else None
            proposal_hash=key([RULES,source,sha,invoice]) if proposal else None
            conn.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (job_id,source_key,version,sha,canonical(source),state,ref,identity,signature,proposal,
                          proposal_hash,canonical(reasons),utcnow()))
            return self.response(conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone())

    @staticmethod
    def overlaps(conn, current):
        # Compare the two identities and the position, never the filename or just the invoice month.
        scopes={line['product']:[] for line in current['lines']}
        posted=conn.execute("""SELECT id AS reference,proposal FROM jobs WHERE state='published'
                              UNION ALL SELECT reference,invoice FROM archive WHERE published=1 AND invoice IS NOT NULL
                              ORDER BY reference""")
        for entry in posted:
            old=json.loads(entry['proposal'])
            if (norm(old['vendor']),norm(old['buyer'])) != (norm(current['vendor']),norm(current['buyer'])):
                continue
            for p in old['lines']:
                if p['product'] in scopes:
                    scopes[p['product']].append((entry['reference'],p))
        conflicts=[]
        for line in current['lines']:
            for job_id, earlier in scopes[line['product']]:
                if max(line['start'],earlier['start']) <= min(line['end'],earlier['end']):
                    conflicts.append({'line':line['number'], 'reference':job_id, 'other_line':earlier['number'],
                                      'same_order':line['order']==earlier['order']})
        return conflicts

    def publish_dev(self, job_id, proposal_hash, blob, actor, acknowledged=(), interrupt=None):
        """Operate only on this local test DB. The C3 identity and decision adapter stays separate."""
        if not actor.startswith('dev:'):
            raise ValueError('Expected a dedicated DEV fixture identity')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job=conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
            if not job or digest(blob)!=job['sha']:
                raise ValueError('STALE_DECISION')
            if job['state'] not in ('awaiting_approval','needs_review','published') or not job['proposal']:
                raise ValueError('NOT_ELIGIBLE_FOR_PUBLICATION')
            if not proposal_hash or proposal_hash!=job['proposal_hash']:
                raise ValueError('STALE_DECISION')
            if job['state']=='published':
                return self.response(job,replay=True)
            newer=conn.execute('SELECT id FROM jobs WHERE source_key=? AND sha<>? AND rowid>(SELECT rowid FROM jobs WHERE id=?)',
                               (job['source_key'],job['sha'],job_id)).fetchone()
            if newer:
                raise ValueError('STALE_DECISION')
            reasons=json.loads(job['reasons'])
            if 'UNMAPPED_LINE' in reasons:
                raise ValueError('UNRESOLVED_REVIEW')
            if set(acknowledged)!=set(reasons):
                raise ValueError('UNRESOLVED_REVIEW')
            invoice=json.loads(job['proposal'])
            if self.overlaps(conn,invoice)!=invoice['overlaps']:
                raise ValueError('STALE_POSITION_MATCH')
            conn.execute('INSERT INTO publications VALUES (?,?,?,?,?)',(job_id,proposal_hash,actor,utcnow(),job['reasons']))
            for i,line in enumerate(invoice['lines'],1):
                conn.execute('INSERT INTO positions VALUES (?,?,?,?,?)',
                             (key([job['invoice_key'],line['number']]),job_id,i,line['net_cents'],canonical(line)))
                if interrupt:
                    interrupt(i)
            count, net=conn.execute('SELECT count(*),sum(net) FROM positions WHERE job_id=?',(job_id,)).fetchone()
            if (count,net)!=(len(invoice['lines']),invoice['net_cents']):
                raise ValueError('READBACK_MISMATCH')
            conn.execute("UPDATE jobs SET state='published' WHERE id=?",(job_id,))
            return self.response(conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone())

    def report_totals(self):
        with self.connect() as conn:
            return dict(conn.execute('SELECT count(*) AS positions,coalesce(sum(p.net),0) AS net_cents '
                                    "FROM positions p JOIN jobs j ON p.job_id=j.id WHERE j.state='published'").fetchone())

    def review_queue(self):
        with self.connect() as conn:
            jobs = conn.execute("""SELECT jobs.*,(SELECT reviewer FROM reviews WHERE job_id=jobs.id
                                AND action='assign' ORDER BY id DESC LIMIT 1) AS reviewer FROM jobs
                                WHERE state IN ('needs_review','revision_review') ORDER BY created,id""")
            return [dict(self.response(job),reviewer=job['reviewer']) for job in jobs]

    def assign_review(self, job_id, actor, reviewer, note):
        if not all(isinstance(value,str) and value.startswith('dev:') and value[4:].strip()
                   for value in (actor,reviewer)) or not note.strip():
            raise ValueError('REVIEW_ASSIGNMENT_REQUIRED')
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job = conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
            if not job or job['state'] not in ('needs_review','revision_review'):
                raise ValueError('REVIEW_NOT_OPEN')
            conn.execute("""INSERT INTO reviews(job_id,proposal_hash,action,actor,reviewer,note,recorded)
                            VALUES(?,?,'assign',?,?,?,?)""",
                         (job_id,job['proposal_hash'],actor,reviewer,note,utcnow()))
            return dict(self.response(job),reviewer=reviewer)

    def assign_lines(self, job_id, proposal_hash, reviewer, lines, note):
        """Resolve classification only. Preserve original amounts, dates and other review reasons."""
        if not note.strip():
            raise ValueError('REVIEW_NOTE_REQUIRED')
        choices=CONTRACT['manualAssignment']
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job=conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
            owner=conn.execute("SELECT reviewer FROM reviews WHERE job_id=? AND action='assign' ORDER BY id DESC LIMIT 1",
                               (job_id,)).fetchone()
            if not owner or owner['reviewer']!=reviewer:
                raise ValueError('REVIEWER_NOT_ASSIGNED')
            if not job or job['state']!='needs_review' or not job['proposal'] or proposal_hash!=job['proposal_hash']:
                raise ValueError('STALE_DECISION')
            invoice=json.loads(job['proposal'])
            pending={line['number']:line for line in invoice['lines'] if not line.get('category')}
            if not pending or set(lines)!=set(pending):
                raise ValueError('INCOMPLETE_LINE_ASSIGNMENT')
            for number, line in pending.items():
                edit=lines[number]
                if (set(edit)!={'category','component','recurrence'} or edit['category'] not in choices['categories']
                    or edit['recurrence'] not in choices['repeat'] or not isinstance(edit['component'],str)
                    or not edit['component'].strip()):
                    raise ValueError('INVALID_LINE_CLASSIFICATION')
                line.update(edit)
            reasons=[item for item in json.loads(job['reasons']) if item!='UNMAPPED_LINE']
            next_hash=key([RULES,json.loads(job['source']),job['sha'],invoice])
            conn.execute('UPDATE jobs SET proposal=?,proposal_hash=?,reasons=?,state=? WHERE id=?',
                         (canonical(invoice),next_hash,canonical(reasons),'needs_review' if reasons else 'awaiting_approval',job_id))
            conn.execute("""INSERT INTO reviews(job_id,proposal_hash,action,actor,reviewer,note,recorded)
                            VALUES(?,?,'classify',?,?,?,?)""",
                         (job_id,next_hash,reviewer,reviewer,canonical({'note':note,'lines':lines}),utcnow()))
            return self.response(conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone())


def checked_intake(ledger, envelope, allowed_site, allowed_library):
    source=envelope['source']
    required={'site','library','item','version','url'}
    if not isinstance(source,dict) or set(source)!=required or any(not isinstance(source[k],str) or not source[k] or len(source[k])>2048 for k in required):
        raise ValueError('INVALID_SOURCE')
    url,site=map(urlsplit,(source['url'],allowed_site))
    if (source['site']!=allowed_site or source['library']!=allowed_library or
        (url.scheme,url.netloc)!=(site.scheme,site.netloc) or not url.path.startswith(site.path.rstrip('/')+'/')):
        raise ValueError('SOURCE_OUTSIDE_DEV')
    blob=base64.b64decode(envelope['pdf_base64'],validate=True)
    return ledger.stage(source,blob)


def handler_for(ledger, site, library, token):
    class IntakeHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path!='/api/c2/intake':
                self.reply(404,{'error':'UNKNOWN_ROUTE'})
                return
            if not secrets.compare_digest(self.headers.get('X-C2-Token','').encode(),token.encode()):
                self.reply(401,{'error':'UNAUTHORIZED'})
                return
            try:
                length=int(self.headers['Content-Length'])
                if not 0<length<=(LIMIT*4//3)+16384:
                    raise ValueError('PAYLOAD_SIZE')
                envelope=json.loads(self.rfile.read(length))
                result=checked_intake(ledger,envelope,site,library)
            except (ValueError, TypeError, KeyError, binascii.Error):
                self.reply(400,{'error':'INVALID_INTAKE'})
            except sqlite3.OperationalError:
                self.reply(503,{'error':'LEDGER_UNAVAILABLE'})
            else:
                self.reply(200,result)

        def reply(self, status, data):
            payload=canonical(data).encode()
            self.send_response(status)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return IntakeHandler


if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Start the local C2 DEV intake service on loopback.')
    parser.add_argument('--db',required=True)
    parser.add_argument('--site',required=True)
    parser.add_argument('--library',required=True)
    parser.add_argument('--port',type=int,default=8080)
    args=parser.parse_args()
    secret=os.environ.get('DEV_C2_TOKEN','')
    if not secret:
        parser.error('DEV_C2_TOKEN is required')
    with ThreadingHTTPServer(('127.0.0.1',args.port),handler_for(Ledger(args.db),args.site,args.library,secret)) as server:
        server.serve_forever()
