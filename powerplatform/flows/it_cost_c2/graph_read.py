"""Bounded, read-only SharePoint access through Graph for the invoice pilot."""

from __future__ import annotations

import hashlib
import time
from email.utils import parsedate_to_datetime
from threading import local
from urllib.parse import quote, urlencode, urlsplit

import requests

GRAPH = "https://graph.microsoft.com/v1.0"
MAX_FILE_BYTES = 32 * 1024 * 1024
RETRY_STATUS = frozenset((429, 502, 503, 504))


class ReadFailed(Exception):
    pass


class ReadDenied(ReadFailed):
    """Distinguish a missing permission from a transient failure without exposing Graph URLs."""


class GraphRead:
    def __init__(self, token: str, sharepoint_host: str, seconds: float = 85):
        self._authorization = {"Authorization": "Bearer " + token}
        self._sharepoint_host = sharepoint_host.lower()
        self._deadline = time.monotonic() + seconds
        self._local = local()

    def _session(self) -> requests.Session:
        if not hasattr(self._local, "session"):
            self._local.session = requests.Session()
        return self._local.session

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining < 1:
            raise ReadFailed("Read deadline reached")
        return remaining

    def _get(self, url: str, *, use_graph_token: bool) -> requests.Response:
        parts = urlsplit(url)
        host = parts.netloc.lower()
        if use_graph_token:
            allowed = host == "graph.microsoft.com"
        else:
            allowed = host == self._sharepoint_host or host.endswith(".files.1drv.com")
        if parts.scheme != "https" or not allowed or parts.username or parts.password:
            raise ReadFailed("Unexpected download host")
        if use_graph_token and not parts.path.startswith("/v1.0/"):
            raise ReadFailed("Unexpected Graph API version")
        session = self._session()
        headers = self._authorization if use_graph_token else {}
        for attempt in range(3):
            remaining = self._remaining()
            try:
                response = session.get(
                    url, headers=headers, stream=True, allow_redirects=False,
                    timeout=(min(5, remaining), min(12, remaining)),
                )
            except requests.RequestException:
                if attempt == 2:
                    raise ReadFailed("Network read failed") from None
                time.sleep(min(2 ** attempt, self._remaining() - 0.5))
                continue
            if response.status_code not in RETRY_STATUS or attempt == 2:
                return response
            retry = response.headers.get("Retry-After")
            response.close()
            delay = 2 ** attempt
            if retry is not None:
                try:
                    delay = max(delay, int(retry))
                except ValueError:
                    try:
                        delay = max(delay, parsedate_to_datetime(retry).timestamp() - time.time())
                    except (TypeError, ValueError):
                        pass
            if delay + 1 >= self._remaining():
                raise ReadFailed("Graph retry exceeds the request budget")
            time.sleep(delay)
        raise AssertionError("Retry loop exhausted")

    def json(self, url: str) -> dict:
        with self._get(url, use_graph_token=True) as response:
            if response.status_code == 403:
                raise ReadDenied()
            if response.status_code != 200:
                raise ReadFailed(f"Graph status {response.status_code}")
            try:
                data = response.json()
            except (ValueError, requests.RequestException):
                raise ReadFailed("Unreadable Graph response") from None
        if not isinstance(data, dict):
            raise ReadFailed("Unexpected Graph response")
        return data

    def iter_pages(self, start: str):
        url = start
        seen = set()
        while url:
            if url in seen or len(seen) >= 100:
                raise ReadFailed("Invalid Graph page continuation")
            seen.add(url)
            page = self.json(url)
            if not isinstance(page.get("value"), list):
                raise ReadFailed("Graph page missing rows")
            yield page
            url = page.get("@odata.nextLink")

    def list_rows(self, site: str, list_id: str, fields: tuple[str, ...]) -> tuple[dict, int]:
        query = urlencode({"$expand": "fields($select=" + ",".join(fields) + ")", "$top": 100})
        path = f"{GRAPH}/sites/{quote(site, safe='')}/lists/{quote(list_id, safe='')}/items"
        rows, pages = {}, 0
        for page in self.iter_pages(path + "?" + query):
            pages += 1
            for row in page["value"]:
                row_id = str(row["id"])
                if row_id in rows or not isinstance(row.get("fields"), dict):
                    raise ReadFailed("Repeated list item or missing fields")
                rows[row_id] = row
        return rows, pages

    def library_id(self, site: str, list_id: str) -> str:
        path = f"{GRAPH}/sites/{quote(site, safe='')}/lists/{quote(list_id, safe='')}/drive?$select=id"
        result = self.json(path)
        if not result.get("id"):
            raise ReadFailed("Library drive ID unavailable")
        return result["id"]

    def drive_files(self, drive_id: str, start: str | None = None) -> tuple[dict, str]:
        query = urlencode({"$select": "id,name,webUrl,eTag,size,file,folder,deleted,sharepointIds,createdDateTime"})
        url = start or f"{GRAPH}/drives/{quote(drive_id, safe='')}/root/delta?{query}"
        items, cursor = {}, None
        for page in self.iter_pages(url):
            for item in page["value"]:
                items[item["id"]] = item
            cursor = page.get("@odata.deltaLink")
        if not cursor:
            raise ReadFailed("Graph drive enumeration ended without checkpoint")
        return items, cursor

    def read_file(self, drive_id: str, item: dict, *, keep_bytes: bool) -> tuple[str, bytes | None]:
        encoded = (quote(value, safe="") for value in (drive_id, item["id"]))
        drive, item_id = encoded
        address = f"{GRAPH}/drives/{drive}/items/{item_id}/content"
        expected_size = item.get("size")
        if not isinstance(expected_size, int) or expected_size < 0 or expected_size > MAX_FILE_BYTES:
            raise ReadFailed("File size exceeds pilot limits or is unknown")
        response = self._get(address, use_graph_token=True)
        if response.status_code in (301, 302, 303, 307, 308):
            signed_address = response.headers.get("Location")
            response.close()
            if not signed_address:
                raise ReadFailed("Missing signed file download")
            response = self._get(signed_address, use_graph_token=False)
        size, digest = 0, hashlib.sha256()
        chunks = [] if keep_bytes else None
        try:
            with response:
                if response.status_code == 403:
                    raise ReadDenied()
                if response.status_code != 200:
                    raise ReadFailed(f"File content status {response.status_code}")
                for chunk in response.iter_content(chunk_size=65536):
                    self._remaining()
                    size += len(chunk)
                    if size > expected_size:
                        raise ReadFailed("File grew during read")
                    digest.update(chunk)
                    if chunks is not None:
                        chunks.append(chunk)
        except requests.RequestException:
            raise ReadFailed("Interrupted file download") from None
        if size != expected_size:
            raise ReadFailed("File length differs from inventory metadata")
        return digest.hexdigest(), b"".join(chunks) if chunks is not None else None
