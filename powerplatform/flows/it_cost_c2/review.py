"""Manage a local C2 test review queue and manual assignment."""

import argparse
import json
from pathlib import Path

from intake import Ledger


def main():
    parser=argparse.ArgumentParser(description='Review costs in the local C2 test ledger')
    parser.add_argument('--db',type=Path,required=True)
    commands=parser.add_subparsers(dest='operation',required=True)
    commands.add_parser('queue')
    assign=commands.add_parser('assign')
    assign.add_argument('job')
    assign.add_argument('actor')
    assign.add_argument('reviewer')
    assign.add_argument('note')
    classify=commands.add_parser('classify')
    classify.add_argument('job')
    classify.add_argument('proposal_hash')
    classify.add_argument('reviewer')
    classify.add_argument('file',type=Path)
    classify.add_argument('note')
    args=parser.parse_args()
    ledger=Ledger(args.db)
    if args.operation=='queue':
        result=ledger.review_queue()
    elif args.operation=='assign':
        result=ledger.assign_review(args.job,args.actor,args.reviewer,args.note)
    else:
        lines=json.loads(args.file.read_text(encoding='utf-8'))
        result=ledger.assign_lines(args.job,args.proposal_hash,args.reviewer,lines,args.note)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
