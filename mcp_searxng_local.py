#!/app/venv/bin/python3
# -*- coding: utf-8 -*-
"""SearXNG local MCP server (FastMCP API).

Points to the locally deployed SearXNG instance (supervisor-managed).
Uses FastMCP + @mcp.tool() which is compatible with mcp >= 1.28.
"""

import os
import sys

# Ensure we use the venv's mcp package (the user-packages one may be older).
sys.path = [p for p in sys.path if "user-packages" not in p]

import requests
from mcp.server.fastmcp import FastMCP

SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://127.0.0.1:9090").rstrip("/")

mcp = FastMCP("searXNG-local")


def _do_search(query: str, max_results: int = 10, language: str = "zh-CN") -> list[str]:
    """Perform search via SearXNG backend."""
    params = {
        "q": query,
        "format": "json",
        "language": language,
        "safesearch": 1,
        "pageno": 1,
    }
    resp = requests.get(f"{SEARXNG_URL}/search", params=params, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    results = data.get("results", [])[:max_results]
    out = []
    for idx, r in enumerate(results, start=1):
        title = r.get("title") or ""
        url = r.get("url") or ""
        content = (r.get("content") or "").strip()
        snippet = content[:300] if content else ""
        out.append(f"[{idx}] {title}\n    {url}\n    {snippet}")
    return out


@mcp.tool()
def web_search(query: str, max_results: int = 10, language: str = "zh-CN") -> str:
    """Search the web via local SearXNG instance.

    Args:
        query: Search query string.
        max_results: Maximum number of results to return (default 10).
        language: Search language code (default zh-CN).
    """
    try:
        items = _do_search(query, max_results=int(max_results), language=language)
        if not items:
            return "No results found."
        return "\n".join(items)
    except Exception as e:
        return f"Search failed: {e}"


if __name__ == "__main__":
    mcp.run()
