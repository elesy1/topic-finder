# topic-finder (GitHub Pages)

쇼츠·릴스 소재 발굴 + 노션 중복 대조 정적 웹앱.
→ https://elesy1.github.io/topic-finder/

미니앱(피클 웹뷰)에서 외부 원문 링크가 바로 열리지 않는 문제 때문에, 브라우저에서 여는
GitHub Pages 정적 사이트로 옮긴 버전입니다. 모든 항목의 **원문 보기 ↗** 는
`target="_blank" rel="noopener noreferrer"` 링크라 터치하면 새 탭에서 바로 열립니다.

## 구성

| 경로 | 설명 |
| --- | --- |
| `index.html` | 모바일 퍼스트 웹앱 (9개 분야 탭 · 검색 · 중복 숨기기 · 선택 후 제목+링크 복사) |
| `data/feeds.json` | 9개 분야 최신 피드 (요청 시 갱신) |
| `data/notion.json` | 노션 중복 방지 대장 제목 목록 (제목 + 구분만) |
| `scripts/fetch_feeds.py` | 피드 수집기 — `miniapps/topic-finder/app.py` 의 수집 로직 이식 |
| `scripts/build_notion.py` | 노션 대장 → `data/notion.json` (로컬에서 `notion` CLI 로 실행) |
| `workflow/update-feeds.yml` | 매 2시간 + 수동 실행용 워크플로 사본 (현재 저장소에서는 Actions에서 **수동 실행 전용으로 사용**) |
| `manifest.json`, `sw.js` | PWA 메타 + 오프라인 캐시 |

## 분야

| 탭 | 소스 |
| --- | --- |
| 🔥 트렌드 | 구글 트렌드 KR/US, 구글 뉴스 KR·세계 |
| 🐾 야생동물·자연 | Mongabay, LiveScience Animals, ScienceDaily 동물·식물, Earth.com, Discover Magazine |
| 🚀 우주·천문·물리 | NASA Breaking News, Space.com, Phys.org 우주/물리, ScienceDaily 우주, Universe Today |
| 🧠 심리·뇌과학·건강 | ScienceDaily 뇌·심리/건강, PsyPost, Medical Xpress, Greater Good Magazine |
| 🕰️ 미스터리·역사 | Atlas Obscura, Mental Floss, Smithsonian History, LiveScience Archaeology, 위키백과 오늘의 역사 |
| 💻 IT·AI·테크 | GeekNews, Hacker News, Ars Technica, TechCrunch AI, The Verge |
| 💰 경제·주식·재테크 | 한국경제, 매일경제, 연합뉴스 경제, 구글 뉴스 경제, CNBC, MarketWatch |
| ✈️ 세계 신기한 곳·여행 | Smithsonian Travel, Matador Network, Nomadic Matt, The Points Guy, 구글 뉴스 여행 |
| 💡 생활 상식·꿀팁 | Lifehacker, Lifehack, Wise Bread, Apartment Therapy, The Kitchn, 구글 뉴스 생활 꿀팁 |

피드는 실제 호출에서 HTTP 200 + 파싱 성공한 소스만 남겼습니다. 주 피드가 죽어 한 분야가
20건을 못 채우면 `scripts/fetch_feeds.py` 의 `BACKUP_FEEDS` 에서 예비 소스를 더 당깁니다.
분야당 최대 35건, 전체 200건 이상을 유지합니다.

## 카드 구성 (2026-12-05 추가)

- **썸네일**: 수집기가 `media:content` / `media:thumbnail` / 이미지 `enclosure` / 본문 `<img>`
  순서로 찾은 HTTP(S) 이미지 URL 을 `image` 에 담고, 카드 오른쪽 86px 썸네일로 깔아 줍니다
  (`loading="lazy"`, 깨진 이미지는 `onerror` 로 숨김).
- **한국어 번역**: 한글 비율 35% 미만인 항목만 구글 번역으로 `title_ko` / `summary_ko` /
  `detail_ko` 를 채웁니다. 카드에는 한국어 제목이 본문 제목으로, 원문 제목은 그 아래 작은 줄로
  함께 보입니다. 노션 중복 대조는 원문 제목 + `title_ko` 를 모두 토큰화해 매칭합니다.
- **미리보기**: 기본 요약(140자)보다 긴 `detail_ko`(최대 600자) / `detail` 이 있으면
  `원문 보기 ↗` 옆 `미리보기 ▾` 버튼으로 카드 안에서 한국어·원문 요약을 펼쳐 봅니다.
- 번역은 `\n@@@\n` 구분자로 10~15건씩 묶어 병렬 처리하고, 구분자 수가 어긋난 배치만
  개별 번역으로 폴백합니다. (`@@SEP@@` 는 번역기가 `9월`로 바꿔 버립니다.)

## 중복 대조 방식

`miniapps/topic-finder/app.py` 의 `tokenize` + `find_duplicate` 규칙을 브라우저 JS로 이식했습니다.
제목·요약에서 한글 2자 이상 / 영문 3자 이상 토큰을 뽑아 불용어를 빼고, 노션 대장 제목과
**토큰 2개 이상 겹치면 중복**으로 봅니다(노션 제목이 한 토큰뿐이면 그 1개가 겹칠 때).

## 갱신

- 피드: 지금은 **필요할 때 갱신**합니다. `python scripts/fetch_feeds.py` 로 `data/feeds.json` 을 새로 받아
  커밋·push 하면 Pages 에 바로 반영됩니다. (2시간 자동 갱신은 워크플로의 `schedule` 로 켜고 끌 수 있고,
  현재는 커밋 기록만 쌓이는 걸 피하려고 꺼 둔 상태입니다.)
- 노션 목록: Actions 에서는 `notion` CLI 인증이 없으므로 **로컬에서 수동 갱신**합니다.

```bash
notion pages inspect 42766b44-06eb-81e3-a3aa-c090a520ffff   # 쇼츠·릴스 대장
notion pages inspect 41d66b44-06eb-8112-a5d7-fa3d5d614dc6   # 인스타 중복 방지 목록
python scripts/build_notion.py
git add data/notion.json && git commit -m "chore: update notion list" && git push
```

## 프라이버시

공개 저장소입니다. `data/notion.json` 에는 **소재 제목과 구분(쇼츠/인스타)만** 담고,
핸들·전화번호·이메일·URL·메모·담당자·상태는 스크립트에서 걸러 넣지 않습니다.
