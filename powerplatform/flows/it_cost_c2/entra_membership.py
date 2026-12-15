"""Check membership in one configured Entra group using a read-only identity."""

from urllib.parse import urlsplit
from uuid import UUID

from graph_read import GRAPH, GraphRead, ReadFailed


def object_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("An Entra object UUID is required")
    canonical = str(UUID(value))
    if value.lower() != canonical:
        raise ValueError("A canonical Entra object UUID is required")
    return canonical


def is_group_member(graph: GraphRead, group_id: str, user_id: str) -> bool:
    """Return false only after successfully reading all membership pages."""
    start = f"{GRAPH}/groups/{object_id(group_id)}/transitiveMembers"
    expected_path = urlsplit(start).path
    target = object_id(user_id)
    url = start
    seen: set[str] = set()
    while url is not None:
        if not isinstance(url, str) or url in seen or len(seen) >= 100:
            raise ReadFailed("Invalid membership continuation")
        address = urlsplit(url)
        if (
            address.scheme != "https" or address.netloc != "graph.microsoft.com"
            or address.path != expected_path or address.fragment
        ):
            raise ReadFailed("Unexpected membership continuation")
        seen.add(url)
        page = graph.json(url)
        rows = page.get("value")
        if not isinstance(rows, list):
            raise ReadFailed("Incomplete group membership response")
        for entry in rows:
            if not isinstance(entry, dict):
                raise ReadFailed("Invalid group member")
            kind = entry.get("@odata.type")
            if not isinstance(kind, str) or not kind.startswith("#microsoft.graph."):
                raise ReadFailed("Missing group member type")
            try:
                member_id = object_id(entry.get("id"))
            except ValueError:
                raise ReadFailed("Missing group member ID") from None
            if kind == "#microsoft.graph.user" and member_id == target:
                return True
        url = page.get("@odata.nextLink")
    return False
