#!/usr/bin/env python3
"""쇼츠·릴스 소재 발굴용 피드 수집기.

miniapps/topic-finder/app.py 의 4개 카테고리(trend / nature / mystery / tech)
피드 수집 로직을 그대로 가져와 data/feeds.json 으로 저장한다.
GitHub Actions 에서 2시간마다 실행되어 정적 웹앱(index.html)에 데이터를 공급한다.

사용:
    python scripts/fetch_feeds.py            # 수집해서 data/feeds.json 갱신
    python scripts/fetch_feeds.py --check    # 수집만 하고 파일은 쓰지 않음
"""

from __future__ import annotations

import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
OUT_FILE = ROOT / "data" / "feeds.json"

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; PickleTopicFinder/1.0)"}
TIMEOUT = 8

CATEGORY_ORDER = ["trend", "nature", "mystery", "tech"]
CATEGORY_LABELS = {
    "trend": "🔥 트렌드",
    "nature": "🔬 자연·과학",
    "mystery": "🕰️ 미스터리·역사",
    "tech": "💡 IT·AI·경제",
}


def strip_html(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def parse_rss(url: str, source_name: str, limit: int = 8) -> list[dict]:
    try:
        r = requests.get(url, timeout=TIMEOUT, headers=HEADERS)
        if r.status_code != 200:
            print(f"  ! {source_name}: HTTP {r.status_code}", file=sys.stderr)
            return []
        root = ET.fromstring(r.content)
    except Exception as e:  # noqa: BLE001
        print(f"  ! {source_name}: {e}", file=sys.stderr)
        return []

    out: list[dict] = []
    # RSS 2.0 <item>
    items = root.findall(".//item")
    if items:
        for it in items[:limit]:
            title = strip_html(it.findtext("title") or "")
            link = (it.findtext("link") or "").strip()
            desc = strip_html(it.findtext("description") or "")[:140]
            if title:
                out.append({"title": title, "summary": desc, "url": link, "source": source_name})
        print(f"  · {source_name}: {len(out)}건")
        return out

    # Atom <entry>
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entries = root.findall(".//a:entry", ns)
    for en in entries[:limit]:
        title = strip_html(en.findtext("a:title", default="", namespaces=ns))
        link_el = en.find("a:link", ns)
        link = link_el.attrib.get("href", "") if link_el is not None else ""
        desc = strip_html(
            en.findtext("a:summary", default="", namespaces=ns)
            or en.findtext("a:content", default="", namespaces=ns)
        )[:140]
        if title:
            out.append({"title": title, "summary": desc, "url": link, "source": source_name})
    print(f"  · {source_name}: {len(out)}건")
    return out


def fetch_wiki_ko() -> list[dict]:
    now_kst = datetime.now(KST)
    url = (
        f"https://ko.wikipedia.org/api/rest_v1/feed/featured/"
        f"{now_kst.year}/{now_kst.month:02d}/{now_kst.day:02d}"
    )
    try:
        r = requests.get(url, timeout=TIMEOUT, headers=HEADERS)
        if r.status_code != 200:
            print(f"  ! 위키 오늘의 역사: HTTP {r.status_code}", file=sys.stderr)
            return []
        data = r.json()
    except Exception as e:  # noqa: BLE001
        print(f"  ! 위키 오늘의 역사: {e}", file=sys.stderr)
        return []

    out = []
    for ev in (data.get("onthisday") or [])[:6]:
        text = strip_html(ev.get("text") or "")
        year = ev.get("year")
        pages = ev.get("pages") or []
        page_url = ""
        if pages:
            page_url = ((pages[0].get("content_urls") or {}).get("desktop") or {}).get("page", "")
        if text:
            out.append({
                "title": f"[{year}년 오늘] {text[:70]}",
                "summary": text[:140],
                "url": page_url or "https://ko.wikipedia.org",
                "source": "위키 오늘의 역사",
            })
    print(f"  · 위키 오늘의 역사: {len(out)}건")
    return out


def fetch_hackernews() -> list[dict]:
    try:
        ids = requests.get(
            "https://hacker-news.firebaseio.com/v0/topstories.json",
            timeout=TIMEOUT,
            headers=HEADERS,
        ).json()[:6]
    except Exception as e:  # noqa: BLE001
        print(f"  ! Hacker News: {e}", file=sys.stderr)
        return []

    def get_one(sid):
        try:
            d = requests.get(
                f"https://hacker-news.firebaseio.com/v0/item/{sid}.json",
                timeout=TIMEOUT,
                headers=HEADERS,
            ).json()
            if d and d.get("title"):
                return {
                    "title": d["title"],
                    "summary": f"추천 {d.get('score', 0)} · 댓글 {d.get('descendants', 0)}",
                    "url": d.get("url") or f"https://news.ycombinator.com/item?id={sid}",
                    "source": "Hacker News",
                }
        except Exception:  # noqa: BLE001
            pass
        return None

    out = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for r in ex.map(get_one, ids):
            if r:
                out.append(r)
    print(f"  · Hacker News: {len(out)}건")
    return out


def category_tasks(cat: str) -> list:
    if cat == "trend":
        return [
            lambda: parse_rss("https://trends.google.com/trending/rss?geo=KR", "구글 트렌드 KR", 8),
            lambda: parse_rss("https://trends.google.com/trending/rss?geo=US", "구글 트렌드 US", 6),
            lambda: parse_rss("https://news.google.com/rss?hl=ko&gl=KR&ceid=KR:ko", "구글 뉴스 KR", 8),
        ]
    if cat == "nature":
        return [
            lambda: parse_rss("https://www.sciencedaily.com/rss/plants_animals.xml", "ScienceDaily", 8),
            lambda: parse_rss("https://www.livescience.com/feeds/all", "LiveScience", 8),
            lambda: parse_rss("https://phys.org/rss-feed/biology-news/", "Phys.org", 6),
        ]
    if cat in ("mystery", "history"):
        return [
            lambda: parse_rss("https://www.atlasobscura.com/feeds/latest", "Atlas Obscura", 8),
            lambda: parse_rss("https://www.mentalfloss.com/rss.xml", "Mental Floss", 8),
            fetch_wiki_ko,
        ]
    if cat == "tech":
        return [
            lambda: parse_rss("https://news.hada.io/rss/news", "GeekNews", 10),
            fetch_hackernews,
        ]
    return []


def looks_like_feed_url(url: str) -> bool:
    return (
        not url
        or "trending/rss" in url
        or re.search(r"/rss(\?|$)", url) is not None
        or url.rstrip("/") in (
            "https://trends.google.com",
            "https://news.google.com",
            "https://news.hada.io",
        )
    )


def fix_links(items: list[dict]) -> list[dict]:
    """원문 링크가 피드 주소뿐인 항목은 검색 페이지로 돌린다.

    구글 트렌드는 급상승 검색어만 주고 기사 링크를 주지 않으므로, 제목으로
    검색 결과를 열어 주지 않으면 '원문 보기'가 RSS 주소만 열게 된다.
    """
    out = []
    for it in items:
        url = (it.get("url") or "").strip()
        if looks_like_feed_url(url):
            title = it.get("title") or ""
            src = it.get("source") or ""
            term = re.sub(r"^\[[^\]]*\]\s*", "", title).strip()
            q = quote(term)
            if "구글 트렌드 KR" in src or "구글 뉴스 KR" in src:
                it["url"] = f"https://www.google.com/search?hl=ko&gl=kr&q={q}"
            else:
                it["url"] = f"https://www.google.com/search?hl=en&gl=us&q={q}"
            if not it.get("summary"):
                it["summary"] = "급상승 검색어 — 검색 결과로 바로 연결합니다" if "트렌드" in src else "검색 결과로 바로 연결합니다"
        out.append(it)
    return out


def fetch_category(cat: str) -> list[dict]:
    print(f"[{cat}] 수집 중...")
    raw_items: list[dict] = []
    tasks = category_tasks(cat)
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(fn) for fn in tasks]
        for f in as_completed(futs):
            try:
                raw_items.extend(f.result())
            except Exception as e:  # noqa: BLE001
                print(f"  ! unexpected: {e}", file=sys.stderr)

    # 제목 기준 중복 제거 (순서 유지)
    out, seen = [], set()
    for it in raw_items:
        t = (it.get("title") or "").strip()
        if not t or t in seen:
            continue
        seen.add(t)
        it["title"] = t
        it["summary"] = (it.get("summary") or "").strip()
        it["url"] = (it.get("url") or "").strip()
        out.append(it)
    return fix_links(out)


def load_previous() -> dict:
    if OUT_FILE.exists():
        try:
            return json.loads(OUT_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


def main() -> int:
    check_only = "--check" in sys.argv
    prev = load_previous()
    prev_cats = (prev.get("categories") or {})

    categories: dict[str, dict] = {}
    failures: list[str] = []

    for cat in CATEGORY_ORDER:
        try:
            items = fetch_category(cat)
        except Exception as e:  # noqa: BLE001
            print(f"[{cat}] 실패: {e}", file=sys.stderr)
            items = []

        if not items:
            # 수집이 통째로 실패하면 지난 데이터를 유지한다 (빈 파일로 덮어쓰지 않음)
            old = prev_cats.get(cat) or {}
            old_items = old.get("items") or []
            if old_items:
                categories[cat] = {
                    "label": CATEGORY_LABELS[cat],
                    "items": old_items,
                    "count": len(old_items),
                    "stale": True,
                    "previous_generated_at": old.get("generated_at") or prev.get("generated_at"),
                }
                failures.append(cat)
                print(f"[{cat}] 수집 0건 → 지난 데이터 {len(old_items)}건 유지")
                continue

        categories[cat] = {
            "label": CATEGORY_LABELS[cat],
            "items": items,
            "count": len(items),
            "generated_at": datetime.now(KST).isoformat(timespec="seconds"),
        }

    total = sum(c.get("count", 0) for c in categories.values())
    now = datetime.now(KST)
    payload = {
        "generated_at": now.isoformat(timespec="seconds"),
        "generated_at_kst": now.strftime("%Y-%m-%d %H:%M KST"),
        "categories": categories,
        "totals": {cat: categories.get(cat, {}).get("count", 0) for cat in CATEGORY_ORDER},
        "total": total,
        "failed_categories": failures,
    }

    print(json.dumps(payload["totals"], ensure_ascii=False), "total:", total)

    if check_only:
        print("(--check: 파일을 쓰지 않았습니다)")
        return 0

    if total == 0:
        print("모든 카테고리가 0건이라 파일을 쓰지 않습니다.", file=sys.stderr)
        return 1

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"저장 완료: {OUT_FILE} ({OUT_FILE.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
