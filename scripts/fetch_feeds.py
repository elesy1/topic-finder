#!/usr/bin/env python3
"""쇼츠·릴스 소재 발굴용 피드 수집기 (9개 분야).

scripts/fetch_feeds.py 는 아래 9개 분야를 수집해 data/feeds.json 으로 저장한다.
GitHub Actions(.github/workflows/update-feeds.yml)에서 2시간마다 실행되어
정적 웹앱(index.html)에 데이터를 공급한다.

분야
    trend    🔥 트렌드
    wildlife 🐾 야생동물·자연
    space    🚀 우주·천문·물리
    mind     🧠 심리·뇌과학·건강
    mystery  🕰️ 미스터리·역사
    tech     💻 IT·AI·테크
    economy  💰 경제·주식·재테크
    travel   ✈️ 세계 신기한 곳·여행
    life     💡 생활 상식·꿀팁

사용:
    python scripts/fetch_feeds.py            # 수집해서 data/feeds.json 갱신
    python scripts/fetch_feeds.py --check    # 수집만 하고 파일은 쓰지 않음
    python scripts/fetch_feeds.py --check -v # 피드별 성공/실패까지 출력
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
OUT_FILE = ROOT / "data" / "feeds.json"

# 브라우저 UA → 실패하면 단순 UA 로 한 번 더 시도한다.
UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (compatible; PickleTopicFinder/1.0)",
]
ACCEPT = "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"
TIMEOUT = 12

MRSS = "{http://search.yahoo.com/mrss/}"
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"
MAX_DETAIL = 600        # 카드에서 펼쳐 보여줄 긴 요약 길이
SUMMARY_LEN = 140       # 카드에 깔리는 기본 요약 길이

CATEGORY_ORDER = [
    "trend",
    "wildlife",
    "space",
    "mind",
    "mystery",
    "tech",
    "economy",
    "travel",
    "life",
]
CATEGORY_LABELS = {
    "trend": "🔥 트렌드",
    "wildlife": "🐾 야생동물·자연",
    "space": "🚀 우주·천문·물리",
    "mind": "🧠 심리·뇌과학·건강",
    "mystery": "🕰️ 미스터리·역사",
    "tech": "💻 IT·AI·테크",
    "economy": "💰 경제·주식·재테크",
    "travel": "✈️ 세계 신기한 곳·여행",
    "life": "💡 생활 상식·꿀팁",
}

MAX_PER_CATEGORY = 35   # 탭 하나에 보여줄 최대 건수
MIN_PER_CATEGORY = 20   # 이보다 적으면 예비 피드를 추가로 당긴다

VERBOSE = "-v" in sys.argv or "--verbose" in sys.argv


def log(msg: str) -> None:
    print(msg, file=sys.stderr if msg.startswith("  !") else sys.stdout)


def strip_html(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


TEASER_RE = re.compile(r"link for teaser title:\s*\S+", re.I)
READMORE_RE = re.compile(r"\bread more\b\s*\.*", re.I)


def clean_summary(s: str, limit: int = SUMMARY_LEN) -> str:
    """피드 요약에서 사이트 장치 문구를 덜어낸다."""
    s = TEASER_RE.sub(" ", s)
    s = READMORE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" .·|-")
    return s[:limit].strip()


# ── 썸네일 추출 ──────────────────────────────────────────────────────────

IMG_SRC_RE = re.compile(r"<img[^>]+src\s*=\s*[\"']([^\"']+)[\"']", re.I)
IMG_EXT_RE = re.compile(r"\.(jpe?g|png|webp|gif|avif)(\?|#|$)", re.I)
BAD_IMG_RE = re.compile(r"(feedburner|doubleclick|\.gif\?|\.svg|pixel|spacer|blank\.)", re.I)


def valid_image_url(u: str) -> str:
    """http(s) 절대 주소의 이미지 URL 만 통과시킨다 (상대 경로·data: 제외)."""
    u = (u or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    if not re.match(r"^https?://", u, re.I):
        return ""
    if len(u) > 1200 or BAD_IMG_RE.search(u):
        return ""
    try:
        p = urlparse(u)
    except Exception:  # noqa: BLE001
        return ""
    if not p.netloc or "." not in (p.hostname or ""):
        return ""
    return u


def image_from_node(node: ET.Element, html_blobs: list[str]) -> str:
    """media:content / media:thumbnail / enclosure / 본문 <img> 순서로 썸네일을 찾는다."""
    for el in node.iter():
        tag = el.tag
        if tag == MRSS + "thumbnail":
            u = valid_image_url(el.attrib.get("url", ""))
            if u:
                return u
        elif tag == MRSS + "content":
            typ = (el.attrib.get("type") or "").lower()
            medium = (el.attrib.get("medium") or "").lower()
            url = el.attrib.get("url", "")
            if medium == "image" or typ.startswith("image") or (
                not typ and not medium and IMG_EXT_RE.search(url)
            ):
                u = valid_image_url(url)
                if u:
                    return u
        elif tag == "enclosure":
            typ = (el.attrib.get("type") or "").lower()
            url = el.attrib.get("url", "")
            if typ.startswith("image") or (not typ and IMG_EXT_RE.search(url)):
                u = valid_image_url(url)
                if u:
                    return u
        elif tag == "{http://www.w3.org/2005/Atom}link":
            typ = (el.attrib.get("type") or "").lower()
            if el.attrib.get("rel") == "enclosure" and typ.startswith("image"):
                u = valid_image_url(el.attrib.get("href", ""))
                if u:
                    return u

    for blob in html_blobs:
        if not blob:
            continue
        for m in IMG_SRC_RE.finditer(blob):
            u = valid_image_url(html.unescape(m.group(1)))
            if u:
                return u
    return ""


# ── 한국어 번역 (비한국어 항목만) ────────────────────────────────────────

TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
SEP = "\n@@@\n"          # 번역 결과에서도 그대로 보존되는 구분자 (@@SEP@@ 는 '9월'로 번역됨)
TR_TIMEOUT = 20
TR_WORKERS = 5


def hangul_ratio(s: str) -> float:
    letters = re.findall(r"[A-Za-z가-힣]", s or "")
    if not letters:
        return 0.0
    return sum(1 for c in letters if "가" <= c <= "힣") / len(letters)


def needs_translation(s: str) -> bool:
    """한글 비율이 낮은(= 한국어가 아닌) 텍스트만 번역한다."""
    s = (s or "").strip()
    if len(s) < 2:
        return False
    return hangul_ratio(s) < 0.35


def _translate_raw(text: str) -> str:
    """구글 번역 무료 엔드포인트 1회 호출 (실패 시 빈 문자열)."""
    for attempt in range(3):
        try:
            r = requests.post(
                TRANSLATE_URL,
                data={"client": "gtx", "sl": "auto", "tl": "ko", "dt": "t", "q": text},
                timeout=TR_TIMEOUT,
            )
            if r.status_code == 200:
                segs = (r.json() or [None])[0] or []
                return "".join(s[0] for s in segs if s and s[0]).strip()
            if r.status_code in (429, 500, 502, 503):
                time.sleep(1.5 * (attempt + 1))
                continue
            return ""
        except Exception:  # noqa: BLE001
            time.sleep(1.0 * (attempt + 1))
    return ""


def translate_many(texts: list[str]) -> list[str]:
    """구분자로 묶어 한 번에 번역. 구분자 수가 어긋나면 그 배치만 개별 번역."""
    if not texts:
        return []
    if len(texts) == 1:
        return [_translate_raw(texts[0])]
    joined = _translate_raw(SEP.join(texts))
    if joined:
        parts = re.split(r"\s*@@@\s*", joined)
        if len(parts) == len(texts):
            return [p.strip() for p in parts]
    return [_translate_raw(t) for t in texts]


def _chunk(texts: list[str], max_items: int, max_chars: int) -> list[list[str]]:
    out: list[list[str]] = []
    cur: list[str] = []
    size = 0
    for t in texts:
        if cur and (len(cur) >= max_items or size + len(t) > max_chars):
            out.append(cur)
            cur, size = [], 0
        cur.append(t)
        size += len(t) + len(SEP)
    if cur:
        out.append(cur)
    return out


def translate_jobs(jobs: list[tuple[dict, str]], max_items: int, max_chars: int) -> list[tuple[dict, str]]:
    """(항목, 원문) 목록을 묶어 병렬 번역하고 (항목, 번역문) 으로 돌려준다."""
    if not jobs:
        return []
    batches = _chunk([t for _, t in jobs], max_items, max_chars)
    pairs: list[tuple[list[tuple[dict, str]], list[str]]] = []
    i = 0
    for b in batches:
        pairs.append((jobs[i:i + len(b)], b))
        i += len(b)

    results: dict[int, list[str]] = {}
    with ThreadPoolExecutor(max_workers=TR_WORKERS) as ex:
        futs = {ex.submit(translate_many, b): k for k, (_, b) in enumerate(pairs)}
        for f in as_completed(futs):
            k = futs[f]
            try:
                results[k] = f.result()
            except Exception:  # noqa: BLE001
                results[k] = [""] * len(pairs[k][1])

    out: list[tuple[dict, str]] = []
    for k, (jb, b) in enumerate(pairs):
        outs = results.get(k) or [""] * len(b)
        for (it, _), tr in zip(jb, outs):
            out.append((it, (tr or "").strip()))
    return out


def add_translations(categories: dict[str, dict]) -> dict:
    """모든 카테고리의 최종 항목에 title_ko / summary_ko / detail_ko 를 붙인다."""
    title_jobs: list[tuple[dict, str]] = []
    body_jobs: list[tuple[dict, str]] = []
    for cat in CATEGORY_ORDER:
        for it in categories.get(cat, {}).get("items", []) or []:
            title = it.get("title") or ""
            if needs_translation(title):
                title_jobs.append((it, title.strip()))
            body = (it.get("detail") or it.get("summary") or "").strip()
            if needs_translation(body):
                body_jobs.append((it, body[:MAX_DETAIL]))

    stats = {
        "title_attempted": len(title_jobs),
        "body_attempted": len(body_jobs),
        "title_ok": 0,
        "body_ok": 0,
    }

    t0 = time.time()
    for it, tr in translate_jobs(title_jobs, max_items=14, max_chars=3500):
        it["title_ko"] = tr
        if tr:
            stats["title_ok"] += 1
    for it, tr in translate_jobs(body_jobs, max_items=10, max_chars=5500):
        tr = tr[:MAX_DETAIL].strip()
        it["detail_ko"] = tr
        it["summary_ko"] = tr[:SUMMARY_LEN].strip()
        if tr:
            stats["body_ok"] += 1

    stats["seconds"] = round(time.time() - t0, 1)
    log(
        f"[번역] 제목 {stats['title_ok']}/{stats['title_attempted']} · "
        f"요약 {stats['body_ok']}/{stats['body_attempted']} ({stats['seconds']}s)"
    )
    return stats


def http_get(url: str) -> requests.Response | None:
    """UA 를 바꿔가며 최대 2회 시도. 200 이 아니면 None."""
    for ua in UAS:
        try:
            r = requests.get(
                url,
                timeout=TIMEOUT,
                headers={"User-Agent": ua, "Accept": ACCEPT},
                allow_redirects=True,
            )
            if r.status_code == 200:
                return r
            if VERBOSE:
                log(f"  ! {url}: HTTP {r.status_code}")
        except Exception as e:  # noqa: BLE001
            if VERBOSE:
                log(f"  ! {url}: {type(e).__name__}")
        time.sleep(0.2)
    return None


def parse_feed(url: str, source_name: str, limit: int = 8) -> list[dict]:
    """RSS 2.0 / RSS 1.0(RDF) / Atom 을 모두 읽는다."""
    r = http_get(url)
    if r is None:
        return []
    try:
        root = ET.fromstring(r.content)
    except Exception as e:  # noqa: BLE001
        log(f"  ! {source_name}: XML 파싱 실패 ({type(e).__name__})")
        return []

    out: list[dict] = []
    ns = {"a": "http://www.w3.org/2005/Atom"}

    # RSS 2.0 · RSS 1.0 공통 <item>
    for it in root.findall(".//item")[:limit]:
        title = strip_html(it.findtext("title") or "")
        link = (it.findtext("link") or "").strip()
        if not link:
            # RSS 1.0 은 link 가 rdf:about 속성인 경우가 있다
            link = it.attrib.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about", "")
        raw_html = it.findtext(CONTENT_NS) or ""
        raw_desc = it.findtext("description") or ""
        full = strip_html(raw_html) if len(strip_html(raw_html)) >= len(strip_html(raw_desc)) else strip_html(raw_desc)
        if title:
            out.append({
                "title": title,
                "summary": clean_summary(full, SUMMARY_LEN),
                "detail": clean_summary(full, MAX_DETAIL),
                "url": link,
                "source": source_name,
                "image": image_from_node(it, [raw_html, raw_desc]),
            })

    # Atom <entry>
    if not out:
        for en in root.findall(".//a:entry", ns)[:limit]:
            title = strip_html(en.findtext("a:title", default="", namespaces=ns))
            link = ""
            for ln in en.findall("a:link", ns):
                if ln.attrib.get("rel", "alternate") == "alternate":
                    link = ln.attrib.get("href", "")
                    break
            if not link:
                el = en.find("a:link", ns)
                link = el.attrib.get("href", "") if el is not None else ""
            raw_sum = en.findtext("a:summary", default="", namespaces=ns)
            raw_con = en.findtext("a:content", default="", namespaces=ns)
            full = strip_html(raw_con) if len(strip_html(raw_con)) >= len(strip_html(raw_sum)) else strip_html(raw_sum)
            if title:
                out.append({
                    "title": title,
                    "summary": clean_summary(full, SUMMARY_LEN),
                    "detail": clean_summary(full, MAX_DETAIL),
                    "url": link,
                    "source": source_name,
                    "image": image_from_node(en, [raw_con, raw_sum]),
                })

    if VERBOSE:
        log(f"  · {source_name}: {len(out)}건")
    return out


def fetch_wiki_ko() -> list[dict]:
    now_kst = datetime.now(KST)
    url = (
        f"https://ko.wikipedia.org/api/rest_v1/feed/featured/"
        f"{now_kst.year}/{now_kst.month:02d}/{now_kst.day:02d}"
    )
    r = http_get(url)
    if r is None:
        return []
    try:
        data = r.json()
    except Exception:  # noqa: BLE001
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
                "detail": text[:MAX_DETAIL],
                "url": page_url or "https://ko.wikipedia.org",
                "source": "위키 오늘의 역사",
                "image": "",
            })
    if VERBOSE:
        log(f"  · 위키 오늘의 역사: {len(out)}건")
    return out


def fetch_hackernews() -> list[dict]:
    r = http_get("https://hacker-news.firebaseio.com/v0/topstories.json")
    if r is None:
        return []
    try:
        ids = r.json()[:6]
    except Exception:  # noqa: BLE001
        return []

    def get_one(sid):
        rr = http_get(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json")
        if rr is None:
            return None
        try:
            d = rr.json()
        except Exception:  # noqa: BLE001
            return None
        if d and d.get("title"):
            return {
                "title": d["title"],
                "summary": f"추천 {d.get('score', 0)} · 댓글 {d.get('descendants', 0)}",
                "detail": "",
                "url": d.get("url") or f"https://news.ycombinator.com/item?id={sid}",
                "source": "Hacker News",
                "image": "",
            }
        return None

    out = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for res in ex.map(get_one, ids):
            if res:
                out.append(res)
    if VERBOSE:
        log(f"  · Hacker News: {len(out)}건")
    return out


# ── 분야별 피드 목록 (2026-12-05 실제 호출로 HTTP 200 + 파싱 확인한 소스만) ──
FEEDS: dict[str, list[tuple[str, str, int]]] = {
    "trend": [
        ("구글 트렌드 KR", "https://trends.google.com/trending/rss?geo=KR", 8),
        ("구글 트렌드 US", "https://trends.google.com/trending/rss?geo=US", 6),
        ("구글 뉴스 KR", "https://news.google.com/rss?hl=ko&gl=KR&ceid=KR:ko", 8),
        ("구글 뉴스 세계", "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko", 6),
    ],
    "wildlife": [
        ("Mongabay", "https://news.mongabay.com/feed/", 8),
        ("LiveScience Animals", "https://www.livescience.com/feeds/tag/animals", 8),
        ("ScienceDaily 동물·식물", "https://www.sciencedaily.com/rss/plants_animals.xml", 8),
        ("Earth.com", "https://www.earth.com/feed/", 6),
    ],
    "space": [
        ("NASA Breaking News", "https://www.nasa.gov/news-release/feed/", 7),
        ("Space.com", "https://www.space.com/feeds/all", 8),
        ("Phys.org 우주", "https://phys.org/rss-feed/space-news/", 6),
        ("Phys.org 물리", "https://phys.org/rss-feed/physics-news/", 5),
        ("ScienceDaily 우주", "https://www.sciencedaily.com/rss/space_time.xml", 6),
        ("Universe Today", "https://www.universetoday.com/feed/", 4),
    ],
    "mind": [
        ("ScienceDaily 뇌·심리", "https://www.sciencedaily.com/rss/mind_brain.xml", 8),
        ("ScienceDaily 건강", "https://www.sciencedaily.com/rss/health_medicine.xml", 7),
        ("PsyPost", "https://www.psypost.org/feed/", 7),
        ("Medical Xpress", "https://medicalxpress.com/rss-feed/", 7),
        ("Greater Good Magazine", "https://greatergood.berkeley.edu/rss/articles", 5),
    ],
    "mystery": [
        ("Atlas Obscura", "https://www.atlasobscura.com/feeds/latest", 8),
        ("Mental Floss", "https://www.mentalfloss.com/rss.xml", 6),
        ("Smithsonian History", "https://www.smithsonianmag.com/rss/history/", 6),
        ("LiveScience Archaeology", "https://www.livescience.com/feeds/tag/archaeology", 6),
    ],
    "tech": [
        ("GeekNews", "https://news.hada.io/rss/news", 8),
        ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index", 6),
        ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/", 5),
        ("The Verge", "https://www.theverge.com/rss/index.xml", 5),
    ],
    "economy": [
        ("한국경제", "https://www.hankyung.com/feed/economy", 6),
        ("매일경제", "https://www.mk.co.kr/rss/30000001/", 6),
        ("연합뉴스 경제", "https://www.yna.co.kr/rss/economy.xml", 6),
        ("구글 뉴스 경제", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko", 6),
        ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html", 4),
        ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", 4),
    ],
    "travel": [
        ("Smithsonian Travel", "https://www.smithsonianmag.com/rss/travel/", 6),
        ("Matador Network", "https://matadornetwork.com/feed/", 6),
        ("Nomadic Matt", "https://www.nomadicmatt.com/travel-blog/feed/", 5),
        ("The Points Guy", "https://thepointsguy.com/feed/", 5),
        ("구글 뉴스 여행", "https://news.google.com/rss/search?q=%EC%97%AC%ED%96%89&hl=ko&gl=KR&ceid=KR:ko", 8),
    ],
    "life": [
        ("Lifehacker", "https://lifehacker.com/rss", 8),
        ("Lifehack", "https://www.lifehack.org/feed", 5),
        ("Wise Bread", "https://www.wisebread.com/rss.xml", 6),
        ("Apartment Therapy", "https://www.apartmenttherapy.com/main.rss", 5),
        ("The Kitchn", "https://www.thekitchn.com/main.rss", 5),
        ("구글 뉴스 생활 꿀팁", "https://news.google.com/rss/search?q=%EC%83%9D%ED%99%9C%20%EA%BF%80%ED%8C%81&hl=ko&gl=KR&ceid=KR:ko", 6),
    ],
}

# 주 피드가 죽어 20건을 못 채울 때만 당기는 예비 피드
BACKUP_FEEDS: dict[str, list[tuple[str, str, int]]] = {
    "trend": [
        ("구글 뉴스 주요뉴스", "https://news.google.com/rss/headlines/section/topic/NATION?hl=ko&gl=KR&ceid=KR:ko", 6),
    ],
    "wildlife": [
        ("Discover Magazine", "https://www.discovermagazine.com/rss/all", 6),
        ("LiveScience 전체", "https://www.livescience.com/feeds/all", 6),
        ("One Green Planet", "https://www.onegreenplanet.org/feed/", 6),
        ("Phys.org 생물", "https://phys.org/rss-feed/biology-news/", 6),
    ],
    "space": [
        ("Astronomy.com", "https://www.astronomy.com/feed/", 5),
        ("Sky & Telescope", "https://skyandtelescope.org/astronomy-news/feed/", 5),
    ],
    "mind": [
        ("HuffPost 건강", "https://www.huffpost.com/section/healthy-living/feed", 6),
        ("Medical Xpress 전체", "https://medicalxpress.com/rss-feed/", 6),
    ],
    "mystery": [
        ("LiveScience History", "https://www.livescience.com/feeds/tag/history", 6),
        ("Smithsonian SmartNews", "https://www.smithsonianmag.com/rss/smart-news/", 6),
    ],
    "tech": [
        ("Wired", "https://www.wired.com/feed/rss", 6),
        ("Engadget", "https://www.engadget.com/rss.xml", 6),
        ("Phys.org 기술", "https://phys.org/rss-feed/technology-news/", 6),
    ],
    "economy": [
        ("서울경제", "https://www.sedaily.com/rss/newsall", 6),
        ("머니투데이", "https://rss.mt.co.kr/mt_news.xml", 6),
        ("한겨레 경제", "https://www.hani.co.kr/rss/economy/", 6),
    ],
    "travel": [
        ("Atlas Obscura", "https://www.atlasobscura.com/feeds/latest", 6),
        ("스미소니언 여행", "https://www.smithsonianmag.com/rss/travel/", 6),
    ],
    "life": [
        ("Mental Floss", "https://www.mentalfloss.com/rss.xml", 6),
        ("Wise Bread 전체", "https://www.wisebread.com/rss.xml", 6),
    ],
}

# RSS 로 읽을 수 없어 따로 처리하는 소스
EXTRA_TASKS = {
    "mystery": [fetch_wiki_ko],
    "tech": [fetch_hackernews],
}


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
            if "KR" in src or "한국" in src or "경제" in src or "여행" in src or "생활" in src:
                it["url"] = f"https://www.google.com/search?hl=ko&gl=kr&q={q}"
            else:
                it["url"] = f"https://www.google.com/search?hl=en&gl=us&q={q}"
            if not it.get("summary"):
                it["summary"] = (
                    "급상승 검색어 — 검색 결과로 바로 연결합니다"
                    if "트렌드" in src
                    else "검색 결과로 바로 연결합니다"
                )
        out.append(it)
    return out


def dedupe(items: list[dict]) -> list[dict]:
    """제목이 같거나(대소문자·문장부호 무시) 사실상 같은 항목은 하나만 남긴다."""
    out, seen = [], set()
    for it in items:
        t = (it.get("title") or "").strip()
        key = re.sub(r"[^0-9a-z가-힣]+", "", t.lower())
        if not t or key in seen:
            continue
        seen.add(key)
        it["title"] = t
        it["summary"] = (it.get("summary") or "").strip()
        it["url"] = (it.get("url") or "").strip()
        it["source"] = (it.get("source") or "").strip()
        out.append(it)
    return out


def run_tasks(tasks, workers: int = 8) -> list[dict]:
    """병렬로 받되 결과는 task 순서대로 이어 붙인다.

    목록 순서가 곧 우선순위다 (앞 소스가 위에, 뒤 소스는 건수 상한에서 잘린다).
    """
    raw: list[list[dict]] = [[] for _ in tasks]
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fn): i for i, fn in enumerate(tasks)}
        for f in as_completed(futs):
            i = futs[f]
            try:
                raw[i] = f.result() or []
            except Exception as e:  # noqa: BLE001
                log(f"  ! unexpected: {type(e).__name__} {e}")
    return [it for chunk in raw for it in chunk]


def fetch_category(cat: str) -> list[dict]:
    log(f"[{cat}] 수집 중...")
    tasks = [
        (lambda n=n, u=u, l=l: parse_feed(u, n, l))
        for n, u, l in FEEDS.get(cat, [])
    ] + list(EXTRA_TASKS.get(cat, []))
    items = dedupe(run_tasks(tasks))

    if len(items) < MIN_PER_CATEGORY:
        log(f"  · {cat}: {len(items)}건 — 예비 피드 추가 수집")
        backups = [
            (lambda n=n, u=u, l=l: parse_feed(u, n, l))
            for n, u, l in BACKUP_FEEDS.get(cat, [])
        ]
        items = dedupe(items + run_tasks(backups))

    items = fix_links(items)[:MAX_PER_CATEGORY]
    log(f"[{cat}] {len(items)}건")
    return items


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
    prev_cats = prev.get("categories") or {}

    categories: dict[str, dict] = {}
    failures: list[str] = []
    thin: list[str] = []

    for cat in CATEGORY_ORDER:
        try:
            items = fetch_category(cat)
        except Exception as e:  # noqa: BLE001
            log(f"[{cat}] 실패: {e}")
            items = []

        if items and len(items) < MIN_PER_CATEGORY:
            thin.append(cat)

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
                log(f"[{cat}] 수집 0건 → 지난 데이터 {len(old_items)}건 유지")
                continue

        categories[cat] = {
            "label": CATEGORY_LABELS[cat],
            "items": items,
            "count": len(items),
            "generated_at": datetime.now(KST).isoformat(timespec="seconds"),
        }

    total = sum(c.get("count", 0) for c in categories.values())

    tr_stats = {"skipped": True}
    if not check_only and total > 0:
        tr_stats = add_translations(categories)

    now = datetime.now(KST)
    payload = {
        "generated_at": now.isoformat(timespec="seconds"),
        "generated_at_kst": now.strftime("%Y-%m-%d %H:%M KST"),
        "categories": categories,
        "totals": {cat: categories.get(cat, {}).get("count", 0) for cat in CATEGORY_ORDER},
        "total": total,
        "translated": tr_stats,
        "with_image": sum(
            1 for cat in CATEGORY_ORDER for it in (categories.get(cat, {}).get("items") or []) if it.get("image")
        ),
        "failed_categories": failures,
        "thin_categories": thin,
    }

    print(json.dumps(payload["totals"], ensure_ascii=False), "total:", total)

    if check_only:
        print("(--check: 파일을 쓰지 않았습니다)")
        return 0 if total > 0 else 1

    if total == 0:
        log("모든 카테고리가 0건이라 파일을 쓰지 않습니다.")
        return 1

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"저장 완료: {OUT_FILE} ({OUT_FILE.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
