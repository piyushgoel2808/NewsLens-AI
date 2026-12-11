"""Web Search Retrieval Engine for Live Internet Grounding."""

from __future__ import annotations

import os
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class WebSearchResult:
    """Structured search result from a live web query."""

    title: str
    url: str
    snippet: str
    source: str
    published_date: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "source": self.source,
            "published_date": self.published_date,
        }


class WebSearchEngine:
    """Executes live web search to complement newspaper archive research."""

    def __init__(
        self,
        newsdata_api_key: str | None = None,
        serper_api_key: str | None = None,
        tavily_api_key: str | None = None,
    ) -> None:
        try:
            from app.core.config import get_settings
            settings = get_settings()
        except Exception:
            settings = None

        self._newsdata_key = (
            newsdata_api_key
            if newsdata_api_key is not None
            else (os.getenv("NEWSDATA_API_KEY") or (getattr(settings, "newsdata_api_key", None) if settings else None))
        )
        self._serper_key = (
            serper_api_key
            if serper_api_key is not None
            else (os.getenv("SERPER_API_KEY") or (getattr(settings, "serper_api_key", None) if settings else None))
        )
        self._tavily_key = (
            tavily_api_key
            if tavily_api_key is not None
            else (os.getenv("TAVILY_API_KEY") or (getattr(settings, "tavily_api_key", None) if settings else None))
        )
        self.last_status: str = "idle"
        self.last_provider: str | None = None
        self.last_error: str | None = None
        self.provider_errors: dict[str, str] = {}

    async def search_with_status(self, query: str, num_results: int = 5) -> dict[str, Any]:
        """Search the live web and return both results and structured provider diagnostics."""
        results = await self.search(query, num_results=num_results)
        return {
            "results": results,
            "status": self.last_status,
            "provider_used": self.last_provider,
            "errors": dict(self.provider_errors),
        }

    async def search(self, query: str, num_results: int = 5) -> list[WebSearchResult]:
        """Search the live web using the best available search provider."""
        self.last_status = "idle"
        self.last_provider = None
        self.last_error = None
        self.provider_errors = {}

        clean_query = query.strip()
        if not clean_query:
            self.last_status = "empty"
            return []

        logger.info(
            "Executing live web search",
            extra={"query": clean_query, "num_results": num_results},
        )

        # 1. Try NewsData.io (High-fidelity news & journalism search) if key is set
        if self._newsdata_key:
            try:
                results = await self._search_newsdata(clean_query, num_results)
                if results:
                    self.last_status = "ok"
                    self.last_provider = "newsdata"
                    return results
            except Exception as e:
                self.provider_errors["newsdata"] = str(e)
                logger.warning("NewsData.io web search failed, falling back", extra={"error": str(e)})

        # 2. Try Serper (Google Search API) if key is set
        if self._serper_key:
            try:
                results = await self._search_serper(clean_query, num_results)
                if results:
                    self.last_status = "ok"
                    self.last_provider = "serper"
                    return results
            except Exception as e:
                self.provider_errors["serper"] = str(e)
                logger.warning("Serper web search failed, falling back", extra={"error": str(e)})

        # 3. Try Tavily Search API if key is set
        if self._tavily_key:
            try:
                results = await self._search_tavily(clean_query, num_results)
                if results:
                    self.last_status = "ok"
                    self.last_provider = "tavily"
                    return results
            except Exception as e:
                self.provider_errors["tavily"] = str(e)
                logger.warning("Tavily web search failed, falling back", extra={"error": str(e)})

        # 4. Default: DuckDuckGo HTML / Instant Search (no API key required)
        try:
            ddg_results = await self._search_duckduckgo(clean_query, num_results)
            if ddg_results:
                self.last_status = "ok"
                self.last_provider = "duckduckgo"
                return ddg_results
        except Exception as e:
            self.provider_errors["duckduckgo"] = str(e)
            logger.warning("DuckDuckGo web search failed", extra={"error": str(e)})

        if self.provider_errors:
            self.last_status = "error"
            self.last_error = "; ".join(f"{k}: {v}" for k, v in self.provider_errors.items())
        else:
            self.last_status = "empty"
        return []

    async def _search_newsdata(self, query: str, num_results: int) -> list[WebSearchResult]:
        """Execute news search via NewsData.io API."""
        url = "https://newsdata.io/api/1/news"
        params = {
            "apikey": self._newsdata_key,
            "q": query[:256],
            "language": "en",
        }

        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(url, params=params)
            if resp.status_code != 200:
                self.provider_errors["newsdata"] = f"HTTP {resp.status_code}"
                logger.warning(
                    "NewsData.io returned non-200 status",
                    extra={"status_code": resp.status_code, "body": resp.text[:200]},
                )
                return []
            data = resp.json()

        results: list[WebSearchResult] = []
        for item in data.get("results", [])[:num_results]:
            title = item.get("title") or "Live News"
            link = item.get("link") or ""
            snippet = item.get("description") or item.get("title") or ""
            source = item.get("source_name") or item.get("source_id") or "NewsData.io"
            published_date = item.get("pubDate")
            results.append(
                WebSearchResult(
                    title=title,
                    url=link,
                    snippet=snippet,
                    source=source,
                    published_date=published_date,
                )
            )
        return results

    async def _search_serper(self, query: str, num_results: int) -> list[WebSearchResult]:
        """Execute Google Search via Serper API."""
        url = "https://google.serper.dev/search"
        headers = {
            "X-API-KEY": self._serper_key or "",
            "Content-Type": "application/json",
        }
        payload = {"q": query, "num": num_results}

        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code != 200:
                self.provider_errors["serper"] = f"HTTP {resp.status_code}"
                return []
            data = resp.json()

        results: list[WebSearchResult] = []
        for item in data.get("organic", [])[:num_results]:
            title = item.get("title", "Web Source")
            link = item.get("link", "")
            snippet = item.get("snippet", "")
            source = urllib.parse.urlparse(link).netloc or "Google"
            date = item.get("date")
            results.append(
                WebSearchResult(
                    title=title,
                    url=link,
                    snippet=snippet,
                    source=source,
                    published_date=date,
                )
            )
        return results

    async def _search_tavily(self, query: str, num_results: int) -> list[WebSearchResult]:
        """Execute search via Tavily API."""
        url = "https://api.tavily.com/search"
        payload = {
            "api_key": self._tavily_key,
            "query": query,
            "max_results": num_results,
            "search_depth": "basic",
        }

        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code != 200:
                self.provider_errors["tavily"] = f"HTTP {resp.status_code}"
                return []
            data = resp.json()

        results: list[WebSearchResult] = []
        for item in data.get("results", [])[:num_results]:
            title = item.get("title", "Web Source")
            link = item.get("url", "")
            snippet = item.get("content", "")
            source = urllib.parse.urlparse(link).netloc or "Tavily"
            results.append(
                WebSearchResult(
                    title=title,
                    url=link,
                    snippet=snippet,
                    source=source,
                    published_date=item.get("published_date"),
                )
            )
        return results

    async def _search_duckduckgo(self, query: str, num_results: int) -> list[WebSearchResult]:
        """Execute free search via DuckDuckGo HTML endpoint."""
        url = "https://html.duckduckgo.com/html/"
        data = {"q": query, "b": ""}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
        }

        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.post(url, data=data, headers=headers)
            if resp.status_code != 200:
                self.provider_errors["duckduckgo"] = f"HTTP {resp.status_code}"
                html = ""
            else:
                html = resp.text

        # Regex parsing for DuckDuckGo HTML results
        results: list[WebSearchResult] = []
        if html:
            if any(marker in html.lower() for marker in ("anomaly-modal", "g-recaptcha", "bots use duckduckgo")):
                self.provider_errors.setdefault("duckduckgo", "Blocked by anti-bot challenge")
            ddg_pattern = (
                r'<div class="result__body">[\s\S]*?<a class="result__(?:url|a)"[^>]*href="([^"]+)"'
                r'[\s\S]*?<a class="result__snippet[^>]*>([\s\S]*?)</a>'
            )
            result_blocks = re.findall(ddg_pattern, html, re.IGNORECASE)
        else:
            result_blocks = []

        for match in result_blocks[:num_results]:
            raw_url, raw_snippet = match
            # DuckDuckGo redirect decode
            clean_url = raw_url
            if "uddg=" in raw_url:
                parsed = urllib.parse.parse_qs(urllib.parse.urlparse(raw_url).query)
                clean_url = parsed.get("uddg", [raw_url])[0]

            clean_snippet = re.sub(r"<[^>]+>", "", raw_snippet).strip()
            # Extract title if present in snippet block
            domain = urllib.parse.urlparse(clean_url).netloc or "Web"
            title = f"{domain} - {query[:40]}"

            results.append(
                WebSearchResult(
                    title=title,
                    url=clean_url,
                    snippet=clean_snippet,
                    source=domain,
                )
            )

        # Fallback to DuckDuckGo Instant Answer JSON API if HTML scraping returned 0 matches
        if not results:
            try:
                api_url = "https://api.duckduckgo.com/"
                async with httpx.AsyncClient(timeout=6.0) as client:
                    resp_json = await client.get(
                        api_url,
                        params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
                    )
                    if resp_json.status_code == 200:
                        jdata = resp_json.json()
                        abstract = (jdata.get("AbstractText") or "").strip()
                        abs_url = jdata.get("AbstractURL") or ""
                        abs_src = jdata.get("AbstractSource") or "DuckDuckGo"
                        if abstract and abs_url:
                            results.append(
                                WebSearchResult(
                                    title=jdata.get("Heading") or query[:50],
                                    url=abs_url,
                                    snippet=abstract,
                                    source=abs_src,
                                )
                            )
                        for topic in (jdata.get("RelatedTopics") or [])[:num_results]:
                            if isinstance(topic, dict) and topic.get("Text") and topic.get("FirstURL"):
                                results.append(
                                    WebSearchResult(
                                        title=str(topic["Text"])[:60],
                                        url=str(topic["FirstURL"]),
                                        snippet=str(topic["Text"]),
                                        source="DuckDuckGo",
                                    )
                                )
                                if len(results) >= num_results:
                                    break
                    else:
                        self.provider_errors.setdefault(
                            "duckduckgo",
                            f"HTML search failed and Instant Answer API returned HTTP {resp_json.status_code}",
                        )
            except Exception as ia_err:
                self.provider_errors.setdefault("duckduckgo", f"Instant Answer fallback failed: {ia_err}")

        return results[:num_results]
