"""Helpers for extracting citations from Gemini Google Search grounding."""

import logging
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

GROUNDING_REDIRECT_HOST = "vertexaisearch.cloud.google.com"

logger = logging.getLogger(__name__)


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


def is_trusted_source(url, trusted_domains):
    if not isinstance(url, str):
        return False
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or port not in (None, 443)
    ):
        return False

    host = parsed.hostname.lower()
    return any(host == domain or host.endswith(f".{domain}") for domain in trusted_domains)


def _resolve_grounding_source(url, trusted_domains):
    if not isinstance(url, str):
        return None
    if is_trusted_source(url, trusted_domains):
        return url

    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.hostname != GROUNDING_REDIRECT_HOST
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or not parsed.path.startswith("/grounding-api-redirect/")
    ):
        return None

    request = Request(url, method="HEAD")
    try:
        with build_opener(NoRedirectHandler).open(request, timeout=3) as response:
            destination = response.geturl()
    except HTTPError as exc:
        try:
            if exc.code not in (301, 302, 303, 307, 308):
                logger.warning("grounding_source_resolution_failed status=%s", exc.code)
                return None
            location = exc.headers.get("Location")
            if not location:
                return None
            destination = urljoin(url, location)
        finally:
            exc.close()
    except (URLError, TimeoutError) as exc:
        logger.warning("grounding_source_resolution_failed error=%s", type(exc).__name__)
        return None

    return destination if is_trusted_source(destination, trusted_domains) else None


def grounded_sources(response, *, trusted_domains, max_sources=6):
    sources = []
    seen_urls = set()
    for candidate in getattr(response, "candidates", []) or []:
        metadata = getattr(candidate, "grounding_metadata", None)
        for chunk in getattr(metadata, "grounding_chunks", []) or []:
            web_source = getattr(chunk, "web", None)
            source_url = getattr(web_source, "uri", None)
            if not source_url:
                continue
            source_url = _resolve_grounding_source(source_url, trusted_domains)
            if source_url is None or source_url in seen_urls:
                continue
            seen_urls.add(source_url)
            title = getattr(web_source, "title", None)
            title = (
                title
                if isinstance(title, str) and title
                else urlparse(source_url).hostname or "Source"
            )
            sources.append(
                {
                    "title": title[:200],
                    "url": source_url,
                }
            )
            if len(sources) >= max_sources:
                return sources
    return sources
