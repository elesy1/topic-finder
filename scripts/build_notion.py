#!/usr/bin/env python3
"""노션 중복 방지 대장 → data/notion.json

miniapps/topic-finder/app.py 의 노션 마크다운 파싱(extract_titles_from_markdown)을
그대로 가져와, 두 대장의 "소재 제목"만 뽑아 정적 웹앱이 읽을 수 있는 JSON으로 저장한다.

  · 쇼츠·릴스 소재 대장 (중복 방지) : 42766b44-06eb-81e3-a3aa-c090a520ffff
  · 인스타 게시물 중복 방지 목록   : 41d66b44-06eb-8112-a5d7-fa3d5d614dc6

공개 저장소(elesy1/topic-finder)에 올라가므로 제목과 구분(쇼츠 / 인스타)만 담는다.
개인정보, 내부 URL, 메모, 상태, 담당자 등은 절대 넣지 않는다.

`notion` CLI 가 있는 환경(로컬)에서만 실행한다. GitHub Actions 에서는 돌지 않는다.

사용:
    python scripts/build_notion.py                 # notion CLI 로 두 페이지 읽어 갱신
    python scripts/build_notion.py --from-md a.md b.md   # 저장된 마크다운으로 갱신
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
OUT_FILE = ROOT / "data" / "notion.json"

SHORTS_PAGE_ID = "42766b44-06eb-81e3-a3aa-c090a520ffff"
INSTA_PAGE_ID = "41d66b44-06eb-8112-a5d7-fa3d5d614dc6"

SHORTS_LABEL = "쇼츠"
INSTA_LABEL = "인스타"

# 표 칸 이름이 소재 제목으로 잘못 잡히는 경우 방지
GENERIC_NON_TOPICS = {"내용", "메모", "비고", "상태", "합계", "계", "구분", "날짜", "번호", "소재", "제목", "키워드"}

# 개인정보/내부 정보가 제목 칸에 섞여 들어오는 것을 막는 최소 방어
BLOCK_PATTERNS = [
    re.compile(r"@[A-Za-z0-9_]{3,}"),          # 핸들
    re.compile(r"01[0-9]-?\d{3,4}-?\d{4}"),    # 전화번호
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),    # 이메일
    re.compile(r"https?://", re.I),            # URL
    re.compile(r"app\.notion\.com", re.I),
]


def strip_html(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def _read_saved(path_str: str) -> str:
    """notion CLI가 준 saved_to 경로를 읽는다. 상대 경로는 작업 루트(/workspace) 기준."""
    p = Path(path_str)
    candidates = [p] if p.is_absolute() else [Path.cwd() / p, Path("/workspace") / p, ROOT / p]
    for c in candidates:
        if c.exists():
            return c.read_text(encoding="utf-8", errors="ignore")
    return ""


def fetch_notion_markdown(page_id: str) -> str:
    res = subprocess.run(
        ["notion", "pages", "inspect", page_id],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if res.returncode != 0:
        print(f"! notion inspect 실패 ({page_id}): {res.stderr[:300]}", file=sys.stderr)
        return ""
    stdout = res.stdout
    try:
        envelope = json.loads(stdout)
    except Exception:  # noqa: BLE001
        # 셸 출력에 EXTERNAL_UNTRUSTED_CONTENT 마커/출처 줄이 섞여 있을 수 있다
        s = re.sub(r"<<<[^>]*>>>", "", stdout)
        s = re.sub(r"^Source: notion\s*$", "", s, flags=re.M)
        start, end = s.find("{"), s.rfind("}")
        if start < 0 or end <= start:
            return ""
        try:
            envelope = json.loads(s[start:end + 1])
        except Exception:  # noqa: BLE001
            return ""
    data = envelope.get("data") or {}
    mk = data.get("markdown")
    if isinstance(mk, dict):
        if mk.get("saved_to"):
            txt = _read_saved(mk["saved_to"])
            if txt:
                return txt
        if mk.get("text"):
            return mk["text"]
    elif isinstance(mk, str):
        return mk
    if data.get("saved_to"):
        raw = _read_saved(data["saved_to"])
        if raw:
            try:
                inner = json.loads(raw)
                return ((inner.get("data") or {}).get("markdown") or {}).get("text", "") or raw
            except Exception:  # noqa: BLE001
                return raw
    return ""


def is_private(s: str) -> bool:
    return any(p.search(s) for p in BLOCK_PATTERNS)


def extract_titles_from_markdown(md: str, source_label: str) -> list[dict]:
    """app.py 의 extract_titles_from_markdown 과 같은 규칙."""
    items: list[dict] = []
    seen: set[str] = set()
    title_col_idx = None
    table_mode = None  # None(헤더 전) / 'title' / 'skip'
    skip_words = {"메인", "피크리", "카드뉴스", "릴스", "쇼츠", "소재 등록", "완성", "제작일", "담당", "형태"}

    for line in md.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            title_col_idx = None
            table_mode = None
            continue
        if line.startswith("| ---"):
            continue
        cols = [strip_html(c) for c in line.strip("|").split("|")]
        if len(cols) < 2:
            continue

        # 헤더 줄: 제목 열 위치를 잡는다
        if any(h in cols[0] for h in ("#", "편", "번호", "구분", "키워드", "제작일", "날짜", "순번")):
            title_col_idx = None
            for idx, h in enumerate(cols):
                if any(k in h for k in ("소재", "주제", "제목", "키워드")):
                    title_col_idx = idx
                    break
            # 제목 열이 없는 표(예: 제외 영역·집계 표)는 소재 목록이 아니므로 건너뛴다
            table_mode = "title" if title_col_idx is not None else "skip"
            continue
        if table_mode == "skip":
            continue

        candidate = ""
        if title_col_idx is not None and title_col_idx < len(cols):
            candidate = cols[title_col_idx]
        else:
            for c in cols[1:]:
                if not c or c.isdigit() or re.match(r"^\d{4}-\d{2}-\d{2}", c):
                    continue
                if any(c.startswith(sw) for sw in skip_words) and len(c) < 12:
                    continue
                candidate = c
                break

        if not candidate:
            continue
        candidate = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", candidate).strip()
        if candidate in GENERIC_NON_TOPICS:
            continue
        if len(candidate) < 2 or candidate in seen:
            continue
        if is_private(candidate):
            continue
        seen.add(candidate)
        items.append({"title": candidate, "source": source_label})
    return items


def main() -> int:
    args = sys.argv[1:]
    if "--from-md" in args:
        paths = [a for a in args[args.index("--from-md") + 1:] if not a.startswith("--")]
        if len(paths) < 2:
            print("--from-md 뒤에 쇼츠 대장 md, 인스타 목록 md 두 경로가 필요합니다.", file=sys.stderr)
            return 2
        shorts_md = Path(paths[0]).read_text(encoding="utf-8", errors="ignore")
        insta_md = Path(paths[1]).read_text(encoding="utf-8", errors="ignore")
    else:
        print("노션 두 페이지 읽는 중...")
        shorts_md = fetch_notion_markdown(SHORTS_PAGE_ID)
        insta_md = fetch_notion_markdown(INSTA_PAGE_ID)

    shorts_items = extract_titles_from_markdown(shorts_md, SHORTS_LABEL)
    insta_items = extract_titles_from_markdown(insta_md, INSTA_LABEL)

    # 같은 제목이 양쪽에 있으면 한 번만, 출처는 합쳐서
    merged: list[dict] = []
    index: dict[str, dict] = {}
    for it in shorts_items + insta_items:
        key = re.sub(r"\s+", "", it["title"]).lower()
        if key in index:
            if it["source"] not in index[key]["source"]:
                index[key]["source"] = f"{index[key]['source']}+{it['source']}"
            continue
        copy = dict(it)
        index[key] = copy
        merged.append(copy)

    now = datetime.now(KST)
    payload = {
        "generated_at": now.isoformat(timespec="seconds"),
        "generated_at_kst": now.strftime("%Y-%m-%d %H:%M KST"),
        "counts": {
            "shorts": len(shorts_items),
            "insta": len(insta_items),
            "total": len(merged),
        },
        "items": merged,
    }

    print(json.dumps(payload["counts"], ensure_ascii=False))
    if not merged:
        print("제목을 하나도 못 뽑았습니다. 파일을 쓰지 않습니다.", file=sys.stderr)
        return 1

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"저장 완료: {OUT_FILE} ({OUT_FILE.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
