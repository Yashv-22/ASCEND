"""Owner-authorized RSS/Atom reader with strict network and content bounds."""

import email.utils
import codecs
import http.client
import html
import ipaddress
import re
import socket
import ssl
from datetime import datetime, timezone as datetime_timezone
from html.parser import HTMLParser
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from django.core.exceptions import ValidationError
from django.utils import timezone

from workspace.services import normalize_url

from .base import DiscoveryAdapter, DiscoveryBatch
from .local import normalize_candidate


MAX_FEED_BYTES = 1_000_000
MAX_FEED_ITEMS = 100
MAX_EXCERPT_LENGTH = 12_000
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag.casefold() in {"script", "style"}:
            self.ignored_depth += 1

    def handle_endtag(self, tag):
        if tag.casefold() in {"script", "style"} and self.ignored_depth:
            self.ignored_depth -= 1

    def handle_data(self, data):
        if not self.ignored_depth:
            text = " ".join(data.split())
            if text:
                self.parts.append(text)


def _plain_text(value):
    extractor = _TextExtractor()
    try:
        extractor.feed(html.unescape(value or ""))
        extractor.close()
    except Exception:
        return ""
    return " ".join(extractor.parts)[:MAX_EXCERPT_LENGTH]


def _local_name(tag):
    return tag.rsplit("}", 1)[-1].casefold()


def _children(element, name):
    return [child for child in list(element) if _local_name(child.tag) == name.casefold()]


def _child_text(element, name):
    child = next(iter(_children(element, name)), None)
    if child is None:
        return ""
    return " ".join("".join(child.itertext()).split())


def _atom_link(element):
    for link in _children(element, "link"):
        rel = (link.attrib.get("rel") or "alternate").casefold()
        href = (link.attrib.get("href") or "").strip()
        if rel in {"alternate", ""} and href:
            return href
    return ""


def _parse_published(value):
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return None
    if timezone.is_naive(parsed):
        parsed = parsed.replace(tzinfo=datetime_timezone.utc)
    return parsed


def _host(value):
    try:
        return value.encode("idna").decode("ascii").casefold().rstrip(".")
    except UnicodeError as exc:
        raise ValidationError("The configured feed host is invalid.") from exc


def _feed_target(config):
    feed_url = str((config.configuration or {}).get("feed_url") or "").strip()
    try:
        parts = urlsplit(feed_url)
        port = parts.port
    except ValueError as exc:
        raise ValidationError("The configured feed URL is malformed.") from exc
    hostname = parts.hostname
    if parts.scheme.casefold() != "https" or not hostname or parts.username or parts.password:
        raise ValidationError("RSS / Atom feeds must use HTTPS and must not contain credentials.")
    if port not in (None, 443):
        raise ValidationError("RSS / Atom feeds may use HTTPS port 443 only.")
    host = _host(hostname)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValidationError("RSS / Atom feed configuration must use an owner-reviewed domain name, not an IP address.")
    allowed = {_host(str(domain).strip()) for domain in (config.allowed_domains or []) if str(domain).strip()}
    if not allowed or host not in allowed:
        raise ValidationError("The feed host is not in the source's configured domain allowlist.")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return host, path


def _resolve_public_address(host):
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise OSError("DNS resolution failed for the configured feed host.") from exc
    addresses = list(dict.fromkeys(answer[4][0] for answer in answers))
    if not addresses:
        raise OSError("DNS returned no feed host addresses.")
    parsed = []
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if not ip.is_global:
            raise OSError("The configured feed host resolved to a non-public address.")
        parsed.append(address)
    return parsed[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a validated IP while retaining hostname TLS verification."""

    def __init__(self, hostname, address, *, timeout):
        super().__init__(hostname, port=443, timeout=timeout, context=ssl.create_default_context())
        self.pinned_address = address

    def connect(self):
        raw = socket.create_connection((self.pinned_address, 443), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _fetch_feed(config):
    host, path = _feed_target(config)
    address = _resolve_public_address(host)
    connection = _PinnedHTTPSConnection(host, address, timeout=min(max(config.timeout_seconds, 2), 15))
    headers = {
        "Host": host,
        "User-Agent": "ASCEND local RSS reader/1.0 (owner initiated)",
        "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    if config.etag:
        headers["If-None-Match"] = config.etag[:300]
    if config.last_modified:
        headers["If-Modified-Since"] = config.last_modified[:120]
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status in REDIRECT_STATUSES:
            raise OSError("RSS feed redirects are not followed.")
        if response.status == 304:
            return 304, {}, b""
        if response.status != 200:
            raise OSError(f"RSS feed returned HTTP {response.status}.")
        content_type = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().casefold()
        if content_type and content_type not in {
            "application/rss+xml", "application/atom+xml", "application/xml", "text/xml",
        }:
            raise OSError("RSS feed returned an unsupported content type.")
        body = response.read(MAX_FEED_BYTES + 1)
        if len(body) > MAX_FEED_BYTES:
            raise OSError("RSS feed exceeded the 1 MB response limit.")
        return 200, {"etag": response.getheader("ETag", "")[:300], "last_modified": response.getheader("Last-Modified", "")[:120]}, body
    finally:
        connection.close()


def _parse_feed(body, limit):
    if not body:
        raise ValueError("The feed response was empty.")
    if body.startswith(codecs.BOM_UTF32_BE) or body.startswith(b"\x00\x00\x00<"):
        encoding = "utf-32"
    elif body.startswith(codecs.BOM_UTF32_LE) or body.startswith(b"<\x00\x00\x00"):
        encoding = "utf-32"
    elif body.startswith(codecs.BOM_UTF16_BE) or body.startswith(b"\x00<\x00?"):
        encoding = "utf-16"
    elif body.startswith(codecs.BOM_UTF16_LE) or body.startswith(b"<\x00?\x00"):
        encoding = "utf-16"
    elif body.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    else:
        encoding = "utf-8"
    try:
        xml_text = body.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValueError("The source returned XML in an unsupported or malformed encoding.") from exc
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml_text, flags=re.IGNORECASE):
        raise ValueError("XML declarations with DTDs or entities are not accepted.")
    # Decode first so UTF-16/32 declarations cannot evade the DTD check; remove
    # the declaration because ElementTree receives already-decoded text.
    xml_text = re.sub(r"^\ufeff?\s*<\?xml\s+[^?]*\?>", "", xml_text, count=1, flags=re.IGNORECASE)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError("The source returned malformed RSS / Atom XML.") from exc
    root_name = _local_name(root.tag)
    if root_name == "feed":
        entries = _children(root, "entry")
        atom = True
    else:
        channel = next(iter(_children(root, "channel")), root)
        entries = _children(channel, "item")
        atom = False
    output = []
    invalid = 0
    for entry in entries[:min(max(limit, 1), MAX_FEED_ITEMS)]:
        title = _child_text(entry, "title")[:220]
        link = _atom_link(entry) if atom else _child_text(entry, "link").strip()
        if not link:
            guid = _child_text(entry, "id" if atom else "guid").strip()
            if guid.startswith(("https://", "http://")):
                link = guid
        try:
            normalized_link = normalize_url(link)
        except ValidationError:
            normalized_link = ""
        if not title or not normalized_link:
            invalid += 1
            continue
        identifier = _child_text(entry, "id" if atom else "guid").strip()[:200]
        text_element = next(iter(_children(entry, "encoded")), None)
        if text_element is None:
            text_element = next(iter(_children(entry, "summary" if atom else "description")), None)
        excerpt = _plain_text("".join(text_element.itertext()) if text_element is not None else "")
        published_text = _child_text(entry, "published" if atom else "pubdate") or _child_text(entry, "updated" if atom else "date")
        candidate = {
            "title": title,
            "source_url": link,
            "source_record_id": identifier,
            "original_text": excerpt,
            "published_at": _parse_published(published_text),
        }
        output.append(normalize_candidate(candidate))
    return output, invalid, len(entries)


class RSSAtomAdapter(DiscoveryAdapter):
    key = "owner_rss"

    def discover(self, config, cursor="", limit=50):
        _require_owner_permission(config)
        status, validators, body = _fetch_feed(config)
        if status == 304:
            return DiscoveryBatch([], diagnostics={"http_status": 304, "not_modified": True}, not_modified=True)
        items, invalid, total = _parse_feed(body, limit)
        diagnostics = {
            "http_status": status,
            "invalid_entries": invalid,
            "entries_in_response": total,
        }
        return DiscoveryBatch(
            items,
            diagnostics=diagnostics,
            next_cursor="",
            etag=validators.get("etag", ""),
            last_modified=validators.get("last_modified", ""),
        )


def _require_owner_permission(config):
    if config.category != config.Category.RSS_ATOM:
        raise ValidationError("The RSS adapter cannot run for a different source category.")
    if not config.enabled:
        raise ValidationError("This discovery source is disabled.")
    if config.permission_status != config.PermissionStatus.VERIFIED:
        raise ValidationError("Owner permission evidence has not been recorded for this feed.")
    if not config.permission_evidence.strip() or not config.policy_url.strip() or not config.last_policy_verified:
        raise ValidationError("Record the source policy URL, review date and permission evidence before running this feed.")
    _feed_target(config)

