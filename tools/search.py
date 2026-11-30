"""检索数据源：Bing RSS、Hacker News(Algolia)、arXiv。全部走公开接口，无需 Key。"""

import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

from tools.extract import strip_tags, try_json
from tools.http import Fetcher

BING_RSS = "https://www.bing.com/search?format=rss&q={q}&count={n}"
HN_API = "https://hn.algolia.com/api/v1/search?query={q}&hitsPerPage={n}"
ARXIV_API = (
    "http://export.arxiv.org/api/query?search_query=all:%22{q}%22"
    "&start=0&max_results={n}&sortBy=relevance"
)
ATOM = "{http://www.w3.org/2005/Atom}"


async def bing_rss(fetcher: Fetcher, query: str, count: int = 10) -> list[dict]:
    res = await fetcher.get(BING_RSS.format(q=quote_plus(query), n=count))
    if not res.ok or "<rss" not in res.text:
        return []
    try:
        root = ET.fromstring(res.text)
    except ET.ParseError:
        return []
    items = []
    for item in root.iter("item"):
        title = strip_tags(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        desc = strip_tags(item.findtext("description") or "")
        if title and link.startswith("http"):
            items.append({"title": title[:200], "url": link, "snippet": desc[:300], "source": "bing"})
    return items


async def hackernews(fetcher: Fetcher, query: str, count: int = 15) -> list[dict]:
    res = await fetcher.get(HN_API.format(q=quote_plus(query), n=count))
    if not res.ok:
        return []
    data = try_json(res.text) or {}
    items = []
    for hit in (data or {}).get("hits", []):
        title = (hit.get("title") or hit.get("story_title") or "").strip()
        url = (hit.get("url") or hit.get("story_url") or "").strip()
        if not title:
            continue
        if not url:
            url = f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
        items.append({
            "title": title[:200],
            "url": url,
            "snippet": f"HN points={hit.get('points')} comments={hit.get('num_comments')}",
            "source": "hn",
        })
    return items


async def arxiv(fetcher: Fetcher, query: str, count: int = 15) -> list[dict]:
    res = await fetcher.get(ARXIV_API.format(q=quote_plus(query), n=count))
    if not res.ok or "<feed" not in res.text:
        return []
    try:
        root = ET.fromstring(res.text)
    except ET.ParseError:
        return []
    items = []
    for entry in root.findall(f"{ATOM}entry"):
        title = strip_tags(entry.findtext(f"{ATOM}title") or "")
        link = (entry.findtext(f"{ATOM}id") or "").strip()
        summary = strip_tags(entry.findtext(f"{ATOM}summary") or "")
        if title and link:
            items.append({
                "title": title[:200],
                "url": link,
                "snippet": summary[:300],
                "source": "arxiv",
            })
    return items


async def multi_search(fetcher: Fetcher, queries: list[str], per_query: int = 8,
                       use_hn: bool = True, use_arxiv: bool = True) -> list[dict]:
    out: list[dict] = []
    for q in queries:
        out.extend(await bing_rss(fetcher, q, per_query))
        if use_hn:
            out.extend(await hackernews(fetcher, q, 8))
        if use_arxiv:
            out.extend(await arxiv(fetcher, q, 6))
    return out
