"""Build a version-bound SharePoint review proposal from verified invoice bytes."""

import hashlib
import json
import re
from urllib.parse import urlsplit

from pypdf.errors import PdfReadError

from invoice import ReviewRequired, extract


def seal_packet(packet):
    serialized = json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(serialized) > 26_000:
        raise ReviewRequired("PROPOSAL_REQUIRES_SEPARATE_REVIEW")
    return {**packet, "version": hashlib.sha256(serialized).hexdigest()}


def build_proposal(pdf, *, item, version, url, sha256, rule_version, page_limit):
    """Return canonical review data or one reason why manual preparation is required."""
    address = urlsplit(url)
    if (
        not re.fullmatch(r"[1-9][0-9]*", str(item)) or not isinstance(version, str) or not version
        or address.scheme != "https" or not address.hostname or address.username
        or not rule_version or not re.fullmatch(r"[0-9a-f]{64}", sha256)
        or hashlib.sha256(pdf).hexdigest() != sha256
    ):
        return None, "UNVERIFIED_SOURCE"
    try:
        proposal = extract(pdf, page_limit)
    except ReviewRequired as error:
        return None, str(error)
    except (PdfReadError, ValueError, OverflowError, TypeError):
        return None, "UNREADABLE_OR_INVALID_PDF"

    needs_review = None
    if not proposal.get("due"):
        needs_review = "DUE_DATE_MISSING"
    if any(not all(line.get(field) for field in ("category", "component", "recurrence")) for line in proposal["lines"]):
        needs_review = "UNMAPPED_LINE"
    proposal.pop("buyer", None)
    for line in proposal["lines"]:
        line.pop("order", None)
    packet = {
        "document": "invoice",
        "ruleVersion": rule_version,
        "source": {"item": str(item), "version": version, "url": url, "sha256": sha256},
        "proposal": proposal,
    }
    try:
        return seal_packet(packet), needs_review
    except ReviewRequired as error:
        return None, str(error)
