"""
scout_agent.py - 영미권 1030 타겟 K-컬처 원석 수집, 팩트 시트 심사 & 3단 이미지 안전장치 에이전트
"""

import os
import re
import json
import struct
import urllib.request
from urllib.parse import quote, urlsplit, urlunsplit
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup
from google import genai
from google.genai import types
import config
import parser

KST = timezone(timedelta(hours=9))
TIMEOUT = config.HTTP_TIMEOUT

WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
}


def encode_iri(url: str) -> str:
    parts = urlsplit(url)
    path = quote(parts.path, safe="/:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="=&?:@!$'()*+,;/-._~")
    return urlunsplit((parts.scheme, parts.netloc, path, query, parts.fragment))


def http_get_bytes(url: str, headers: dict | None = None, max_bytes: int = 2_500_000) -> tuple[int, bytes]:
    safe_url = encode_iri(url)
    req = urllib.request.Request(safe_url, headers=headers or WEB_HEADERS)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        status = getattr(resp, "status", 200)
        return status, resp.read(max_bytes)


def get_image_dimensions(data: bytes) -> tuple[int, int]:
    """순수 파이썬 바이너리 헤더 파싱으로 PNG / JPEG / WEBP 해상도(w, h) 추출."""
    if len(data) < 32:
        return 0, 0

    # PNG
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return w, h

    # WEBP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8 " and len(data) >= 30:
            w = struct.unpack("<H", data[26:28])[0] & 0x3FFF
            h = struct.unpack("<H", data[28:30])[0] & 0x3FFF
            return w, h
        if chunk == b"VP8L" and len(data) >= 25:
            b0, b1, b2, b3 = data[21:25]
            w = 1 + (((b1 & 0x3F) << 8) | b0)
            h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
            return w, h
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return w, h

    # JPEG
    if data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 9 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            i += 2
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i:i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 3:i + 7])
                return w, h
            i += seg_len

    return 0, 0


def validate_image_url(url: str) -> bool:
    """200 OK, 용량 >= 15KB, 가로 >= 640px, 세로 >= 360px 검증 (timeout=8, 재시도 없음)."""
    if not parser._is_valid_press_image(url):
        return False
    try:
        status, data = http_get_bytes(url, headers=WEB_HEADERS, max_bytes=3_000_000)
        if status != 200 or len(data) < config.MIN_IMAGE_BYTES:
            return False
        w, h = get_image_dimensions(data)
        return w >= config.MIN_IMAGE_WIDTH and h >= config.MIN_IMAGE_HEIGHT
    except Exception:
        return False


def search_naver_fallback_image(keyword: str) -> str | None:
    """2순위 안전장치: 네이버 이미지 검색 API 1회 빠르게 시도 (키 존재 시, timeout=8)."""
    client_id = os.environ.get("NAVER_CLIENT_ID", "").strip()
    client_secret = os.environ.get("NAVER_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret or not keyword:
        return None

    url = f"https://openapi.naver.com/v1/search/image?query={quote(keyword)}&display=5&sort=sim&filter=large"
    headers = {
        "X-Naver-Client-Id": client_id,
        "X-Naver-Client-Secret": client_secret,
        "User-Agent": WEB_HEADERS["User-Agent"],
    }
    try:
        status, raw = http_get_bytes(url, headers=headers, max_bytes=300_000)
        if status != 200:
            return None
        payload = json.loads(raw.decode("utf-8", errors="ignore"))
        for item in payload.get("items", []):
            link = item.get("link", "").strip()
            if validate_image_url(link):
                return link
    except Exception as e:
        print(f"[Scout] 네이버 보조 이미지 검색 스킵 ({keyword}): {e}", flush=True)
    return None


def resolve_final_url(url: str) -> str:
    """1순위: Google News 등 리다이렉트 링크의 최종 원문 URL 추적 (timeout=8)."""
    if not url:
        return ""
    headers = {
        **WEB_HEADERS,
        "Referer": "https://news.google.com/",
    }
    try:
        safe_url = encode_iri(url)
        req = urllib.request.Request(safe_url, headers=headers)
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            final_url = resp.geturl() or url
            return final_url
    except Exception:
        return url


TRUSTED_KCULTURE_DOMAINS = (
    "soompi.com", "soompi.io", "allkpop.com", "koreaboo.com", "koreaherald.com",
    "heraldcorp.com", "koreatimes.co.kr", "yna.co.kr", "naver.net", "pstatic.net",
    "daumcdn.net", "netflix.com", "nflxso.net", "tmdb.org", "hankyung.com",
    "viki.io", "mydramalist.com", "asianwiki.com"
)


def search_bing_fallback_image(keyword: str) -> str | None:
    """2순위 보조 검색: 신뢰 K-Culture 미디어/CDN 도메인의 실사 보도사진만 엄격 채택."""
    if not keyword:
        return None
    query = f"{keyword} kdrama kpop actor photo -illustration -vector -logo"
    url = f"https://www.bing.com/images/search?q={quote(query)}&form=HDRSC2&first=1"
    headers = {
        **WEB_HEADERS,
        "Referer": "https://www.bing.com/",
    }
    try:
        status, raw = http_get_bytes(url, headers=headers, max_bytes=600_000)
        if status != 200:
            return None
        html = raw.decode("utf-8", errors="ignore")
        matches = re.findall(r'murl&quot;:&quot;(https?://[^&]+?)&quot;', html)
        if not matches:
            matches = re.findall(r'"murl":"(https?://[^"]+?)"', html)

        trusted_candidates = []
        seen = set()
        for m in matches[:40]:
            img_u = m.replace("\\u002f", "/").replace("\\/", "/")
            low = img_u.lower().split("?")[0]
            if img_u in seen or not parser._is_valid_press_image(img_u):
                continue
            if any(d in low for d in TRUSTED_KCULTURE_DOMAINS):
                seen.add(img_u)
                trusted_candidates.append(img_u)

        trusted_candidates.sort(key=lambda u: 0 if u.lower().split("?")[0].endswith((".jpg", ".jpeg", ".webp")) else 1)
        for img_u in trusted_candidates[:10]:
            if validate_image_url(img_u):
                return img_u
    except Exception as e:
        print(f"[Scout] Bing 보조 이미지 검색 스킵 ({keyword}): {e}", flush=True)
    return None


WIKI_HEADERS = {
    "User-Agent": "HallyuzineEditorialBot/2.0 (https://hallyuzine.com; hallyuzine@gmail.com)",
    "Accept": "application/json",
}


def search_wikimedia_commons_images(keyword: str, max_count: int = 3) -> list[dict]:
    """1순위: Wikimedia Commons API에서 CC BY / CC BY-SA / Public Domain 실사 사진 + 원작자/라이선스 추출."""
    if not keyword:
        return []
    url = (
        "https://commons.wikimedia.org/w/api.php?action=query&generator=search"
        f"&gsrnamespace=6&gsrlimit=12&gsrsearch={quote(keyword)}"
        "&prop=imageinfo&iiprop=url|size|extmetadata&iiurlwidth=1200&format=json"
    )
    results: list[dict] = []
    seen: set[str] = set()
    try:
        status, raw = http_get_bytes(url, headers=WIKI_HEADERS, max_bytes=400_000)
        if status != 200:
            return []
        payload = json.loads(raw.decode("utf-8", errors="ignore"))
        pages = (payload.get("query") or {}).get("pages") or {}
        for page in pages.values():
            if len(results) >= max_count:
                break
            infos = page.get("imageinfo") or []
            if not infos:
                continue
            info = infos[0]
            img_url = (info.get("thumburl") or info.get("url") or "").strip()
            width = int(info.get("thumbwidth") or info.get("width") or 0)
            height = int(info.get("thumbheight") or info.get("height") or 0)
            if width < config.MIN_IMAGE_WIDTH or height < config.MIN_IMAGE_HEIGHT:
                continue
            if not parser._is_valid_press_image(img_url, page.get("title", "")):
                continue
            meta = info.get("extmetadata") or {}
            lic_raw = str((meta.get("LicenseShortName") or {}).get("value", "")).strip()
            lic_low = lic_raw.lower()
            if not any(ok in lic_low for ok in ("cc by", "cc-by", "cc0", "public domain", "pd")):
                continue
            artist_html = str((meta.get("Artist") or {}).get("value", "")).strip()
            artist = BeautifulSoup(artist_html, "html.parser").get_text(" ", strip=True)
            artist = re.sub(r"\s+", " ", artist)[:45].strip() or "Wikimedia Contributor"
            key = img_url.split("?")[0]
            if key in seen:
                continue
            if validate_image_url(img_url):
                seen.add(key)
                results.append({
                    "url": img_url,
                    "credit": f"Photo: {artist} / Wikimedia Commons ({lic_raw or 'CC BY-SA'})",
                })
    except Exception as e:
        print(f"[Scout] Wikimedia Commons 검색 스킵 ({keyword}): {e}", flush=True)
    return results


def search_tmdb_images(keyword: str, max_count: int = 2) -> list[dict]:
    """2순위(보조): TMDB_API_KEY 존재 시 드라마/영화 공식 스틸컷 검색."""
    api_key = os.environ.get("TMDB_API_KEY", "").strip()
    if not api_key or not keyword:
        return []
    url = f"https://api.themoviedb.org/3/search/multi?api_key={quote(api_key)}&query={quote(keyword)}&language=en-US"
    results: list[dict] = []
    try:
        status, raw = http_get_bytes(url, headers=WEB_HEADERS, max_bytes=250_000)
        if status != 200:
            return []
        payload = json.loads(raw.decode("utf-8", errors="ignore"))
        for item in payload.get("results", [])[:4]:
            if len(results) >= max_count:
                break
            path = item.get("backdrop_path") or item.get("poster_path")
            if path:
                img_url = f"https://image.tmdb.org/t/p/w1280{path}"
                if validate_image_url(img_url):
                    results.append({
                        "url": img_url,
                        "credit": "Photo: TMDB (Press / Editorial Use)",
                    })
    except Exception as e:
        print(f"[Scout] TMDB 검색 스킵 ({keyword}): {e}", flush=True)
    return results


def resolve_best_images(
    article_url: str,
    category: str,
    entity_keyword: str,
    seed_images: list[str] | None = None,
    exclude_urls: set[str] | None = None,
    source_name: str = "",
) -> list[dict]:
    """
    저작권 안전 3단계 이미지 확보 (최대 3장, 검증 통과한 유효 수량 1~3장만 반환):
    1순위: Wikimedia Commons API (CC BY / CC BY-SA / Public Domain + 원작자·라이선스 표기)
    2순위: TMDB 공식 스틸컷 및 원문 기사 og:image / 본문 고화질 보도사진 (Press / Editorial Use)
    3순위: 1·2순위 부족 시에만 Unsplash 고해상도 에디토리얼 실사 (Photo by [작가명] on Unsplash)
    """
    verified: list[dict] = []
    seen: set[str] = set()

    def add_item(u: str, credit: str) -> None:
        if len(verified) >= 3:
            return
        key = (u or "").split("?")[0]
        if key and key not in seen:
            seen.add(key)
            verified.append({"url": u, "credit": credit})

    # 1순위: Wikimedia Commons API
    for item in search_wikimedia_commons_images(entity_keyword, max_count=3):
        add_item(item["url"], item["credit"])

    # 2순위: TMDB 스틸컷 + 원문 기사 og:image / 본문 고화질 보도사진
    if len(verified) < 3:
        for item in search_tmdb_images(entity_keyword, max_count=3 - len(verified)):
            add_item(item["url"], item["credit"])

    if len(verified) < 3:
        raw_pool: list[str] = []
        for u in (seed_images or []):
            if u and u not in raw_pool:
                raw_pool.append(u)
        if article_url:
            final_url = resolve_final_url(article_url) if "news.google.com" in article_url else article_url
            for u in parser.extract_article_images(final_url, max_images=5, timeout=TIMEOUT):
                if u not in raw_pool:
                    raw_pool.append(u)

        clean_src = parser.clean_source_name(source_name) if source_name else ""
        if not clean_src or "google news" in clean_src.lower():
            clean_src = "Press Desk"
        for u in raw_pool:
            if len(verified) >= 3:
                break
            if validate_image_url(u):
                add_item(u, f"Photo: {clean_src} (Press / Editorial Use)")

    if verified:
        return verified

    # 3순위: 1·2순위 모두 없을 때만 Unsplash 에디토리얼 실사 1장
    cat = config.normalize_category(category)
    pool = config.DEFAULT_CATEGORY_IMAGE_ITEMS.get(cat, config.DEFAULT_CATEGORY_IMAGE_ITEMS["kpop"])
    excluded = exclude_urls or set()
    chosen = next((it for it in pool if it["url"] not in excluded), pool[0])
    print(f"[Scout] 3순위 Unsplash 에디토리얼 적용 [{cat.upper()}]: {chosen['credit']}", flush=True)
    return [chosen]


def fetch_global_en_candidates(existing_urls: set, seen_titles: list[str]) -> list[dict]:
    """영문 K-Culture 전문 RSS (Soompi, Google News US K-Pop / K-Drama & Film) 수집."""
    items_out: list[dict] = []

    for feed in config.GLOBAL_EN_FEEDS:
        source_name = feed["source_name"]
        try:
            status, raw = http_get_bytes(feed["url"], headers=WEB_HEADERS)
            if status != 200:
                print(f"[Scout] 영문 RSS 비정상 응답 ({source_name}): HTTP {status}", flush=True)
                continue
            root = ET.fromstring(raw.decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[Scout] 영문 RSS 오류 ({source_name}): {e}", flush=True)
            continue

        rss_items = root.findall(".//item")
        picked = 0
        for item in rss_items[:15]:
            if picked >= 4:
                break
            title_el = item.find("title")
            link_el = item.find("link")
            desc_el = item.find("description")
            if title_el is None or link_el is None or not title_el.text or not link_el.text:
                continue

            raw_title = re.sub(r"\s+-\s+[^-]+$", "", title_el.text.strip())
            link = link_el.text.strip()
            if not link or link in existing_urls:
                continue
            if any(bad in raw_title.lower() for bad in parser.NOISE_KEYWORDS):
                continue
            if parser.is_duplicate_topic(raw_title, seen_titles):
                continue

            desc_raw = desc_el.text if (desc_el is not None and desc_el.text) else ""
            soup = BeautifulSoup(desc_raw, "html.parser")
            clean_desc = soup.get_text(" ", strip=True)

            seed_imgs = []
            for elem in item.iter():
                tag = elem.tag.lower()
                if tag.endswith("content") or tag.endswith("thumbnail") or tag.endswith("enclosure"):
                    u = elem.attrib.get("url", "").strip()
                    if u and u.startswith("http"):
                        seed_imgs.append(u)
            for img in soup.find_all("img"):
                src = img.get("src", "").strip()
                if src and src.startswith("http"):
                    seed_imgs.append(src)

            seen_titles.insert(0, raw_title)
            items_out.append({
                "category_hint": feed["category_hint"],
                "raw_title": raw_title,
                "source_url": link,
                "source_name": source_name,
                "raw_text": f"{raw_title}\n{clean_desc}"[:2200],
                "seed_images": seed_imgs[:3],
            })
            picked += 1

        print(f"[Scout] 영문 피드 수집 완료 ({source_name}): {picked}건 확보 (전체 {len(rss_items)}건)", flush=True)

    return items_out


def fetch_naver_news_candidates(existing_urls: set, seen_titles: list[str]) -> list[dict]:
    client_id = os.environ.get("NAVER_CLIENT_ID", "").strip()
    client_secret = os.environ.get("NAVER_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return []

    queries = [
        ("kpop", "케이팝 빌보드 OR 월드투어 OR 컴백"),
        ("ott", "넷플릭스 한국드라마 OR K드라마 OR 한국영화"),
    ]
    headers = {
        "X-Naver-Client-Id": client_id,
        "X-Naver-Client-Secret": client_secret,
        "User-Agent": WEB_HEADERS["User-Agent"],
    }
    items_out: list[dict] = []

    for cat_hint, q in queries:
        url = f"https://openapi.naver.com/v1/search/news.json?query={quote(q)}&display=10&sort=date"
        try:
            status, raw = http_get_bytes(url, headers=headers, max_bytes=300_000)
            if status != 200:
                continue
            payload = json.loads(raw.decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[Scout] 네이버 뉴스 API 오류 ({cat_hint}): {e}", flush=True)
            continue

        picked = 0
        for item in payload.get("items", []):
            if picked >= 4:
                break
            raw_title = BeautifulSoup(item.get("title", ""), "html.parser").get_text(" ", strip=True)
            clean_desc = BeautifulSoup(item.get("description", ""), "html.parser").get_text(" ", strip=True)
            link = (item.get("originallink") or item.get("link") or "").strip()
            if not raw_title or not link or link in existing_urls:
                continue
            if any(bad in raw_title.lower() for bad in parser.NOISE_KEYWORDS):
                continue
            if parser.is_duplicate_topic(raw_title, seen_titles):
                continue

            seen_titles.insert(0, raw_title)
            items_out.append({
                "category_hint": cat_hint,
                "raw_title": raw_title,
                "source_url": link,
                "source_name": "Naver News",
                "raw_text": f"{raw_title}\n{clean_desc}"[:2200],
                "seed_images": [],
            })
            picked += 1

    return items_out


def fetch_global_rss_candidates(existing_urls: set, seen_titles: list[str]) -> list[dict]:
    items_out: list[dict] = []
    for feed in config.RSS_FEEDS:
        try:
            status, raw = http_get_bytes(feed["url"], headers=parser.HEADERS)
            if status != 200:
                continue
            root = ET.fromstring(raw.decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[Scout] RSS 오류 ({feed['source_name']}): {e}", flush=True)
            continue

        picked = 0
        for item in root.findall(".//item")[:15]:
            if picked >= 4:
                break
            title_el = item.find("title")
            link_el = item.find("link")
            desc_el = item.find("description")
            if title_el is None or link_el is None or not title_el.text:
                continue

            raw_title = re.sub(r"\s+-\s+[^-]+$", "", title_el.text.strip())
            link = link_el.text.strip()
            if link in existing_urls:
                continue
            if any(bad in raw_title.lower() for bad in parser.NOISE_KEYWORDS):
                continue
            if parser.is_duplicate_topic(raw_title, seen_titles):
                continue

            desc_raw = desc_el.text if (desc_el is not None and desc_el.text) else ""
            clean_desc = BeautifulSoup(desc_raw, "html.parser").get_text(" ", strip=True)
            raw_text = f"{raw_title}\n{clean_desc}".strip()
            if len(raw_text) < 25:
                continue

            seen_titles.insert(0, raw_title)
            items_out.append({
                "category_hint": config.normalize_category(parser.classify_category(raw_title, clean_desc)),
                "raw_title": raw_title,
                "source_url": link,
                "source_name": parser.clean_source_name(feed["source_name"]),
                "raw_text": raw_text[:2200],
                "seed_images": [],
            })
            picked += 1

    return items_out


def evaluate_candidate(client: genai.Client, cand: dict) -> dict | None:
    prompt = f"""
You are the chief assignment editor for HALLYUZINE, targeting English-speaking Gen-Z & Millennial (ages 10-30) K-Culture fans in the US, UK, and global markets.

Score this candidate from 0 to 100 based on genuine global 10-30 fandom appeal.
STRICTLY REJECT (score < 50): Korean domestic variety show banter, local exhibitions, veteran/middle-aged actor personal updates, domestic broadcasting regulations, corporate stock news, or minor local gossip.
PRIORITIZE (score >= 75): Major K-Pop comebacks, Billboard/Spotify milestones, world tours, idol high-fashion campaigns (classify as "kpop"), Netflix/Disney+/global OTT K-Dramas, Korean cinema hits, and global breakout actors (classify as "ott").

Return ONLY valid JSON:
{{
  "score": 85,
  "category": "kpop or ott",
  "entity_keyword": "Primary group name, idol name, drama title, or film title in English/Korean for image search",
  "fact_sheet": [
    "Fact 1: Concrete event, release date, chart number, or platform",
    "Fact 2: Key artists, cast, director, or brand involved",
    "Fact 3: Why global 10-30 fans care right now"
  ]
}}

[SOURCE] {cand['source_name']}
[TITLE] {cand['raw_title']}
[CONTEXT] {cand['raw_text']}
"""
    models_to_try = [config.GEMINI_MODEL, getattr(config, "GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")]
    for model_name in models_to_try:
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.3,
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.LOW
                    ),
                ),
            )
            data = json.loads(resp.text)
            score = int(data.get("score", 0))
            cat = config.normalize_category(data.get("category") or cand.get("category_hint", "kpop"))
            facts = data.get("fact_sheet") or []
            if not isinstance(facts, list):
                facts = []
            return {
                "score": max(0, min(100, score)),
                "category": cat,
                "entity_keyword": str(data.get("entity_keyword") or cand["raw_title"][:40]).strip(),
                "fact_sheet": [str(f).strip() for f in facts[:3] if str(f).strip()],
            }
        except Exception as e:
            print(f"[Scout] 심사 모델 오류 ({model_name}): {e}", flush=True)
    return None


def prune_expired_queue(queue: list[dict], now_kst: datetime) -> list[dict]:
    cutoff = now_kst - timedelta(hours=config.QUEUE_TTL_HOURS)
    fresh = []
    for item in queue:
        ts = item.get("collected_at", "")
        try:
            dt = datetime.fromisoformat(ts)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=KST)
            if dt >= cutoff:
                fresh.append(item)
        except Exception:
            continue
    return fresh


def run_scout() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 환경변수가 설정되지 않았습니다.")

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=25000),
    )
    now_kst = datetime.now(KST)

    posts = []
    if os.path.exists(config.POSTS_META_PATH):
        with open(config.POSTS_META_PATH, "r", encoding="utf-8") as f:
            try:
                posts = json.load(f)
            except json.JSONDecodeError:
                posts = []

    queue = []
    if os.path.exists(config.CURATED_QUEUE_PATH):
        with open(config.CURATED_QUEUE_PATH, "r", encoding="utf-8") as f:
            try:
                queue = json.load(f)
            except json.JSONDecodeError:
                queue = []

    before_prune = len(queue)
    queue = prune_expired_queue(queue, now_kst)
    if before_prune != len(queue):
        print(f"[Scout] 24시간 경과 큐 항목 {before_prune - len(queue)}건 자동 폐기", flush=True)

    existing_urls = {p.get("source_url", "") for p in posts} | {q.get("source_url", "") for q in queue}
    seen_titles = [p.get("raw_title", p.get("title", "")) for p in posts] + [q.get("raw_title", "") for q in queue]

    raw_candidates = []
    raw_candidates.extend(fetch_global_en_candidates(existing_urls, seen_titles))
    raw_candidates.extend(fetch_naver_news_candidates(existing_urls, seen_titles))
    raw_candidates.extend(fetch_global_rss_candidates(existing_urls, seen_titles))
    print(f"[Scout] 1차 수집 후보 총 {len(raw_candidates)}건", flush=True)

    added = 0
    for cand in raw_candidates[:12]:
        verdict = evaluate_candidate(client, cand)
        if not verdict:
            continue
        score = verdict["score"]
        if score < config.MIN_SCOUT_SCORE:
            print(f"[Scout] 탈락 ({score}점): {cand['raw_title']}", flush=True)
            continue

        image_items = resolve_best_images(
            cand["source_url"],
            verdict["category"],
            verdict["entity_keyword"],
            cand.get("seed_images"),
            source_name=cand.get("source_name", ""),
        )
        clean_src = parser.clean_source_name(cand["source_name"])
        queue.append({
            "score": score,
            "category": verdict["category"],
            "raw_title": cand["raw_title"],
            "source_url": cand["source_url"],
            "source_name": clean_src,
            "raw_text": cand["raw_text"],
            "entity_keyword": verdict["entity_keyword"],
            "fact_sheet": verdict["fact_sheet"],
            "image_url": image_items[0]["url"],
            "image_urls": [it["url"] for it in image_items[:3]],
            "image_items": image_items[:3],
            "collected_at": now_kst.isoformat(),
        })
        added += 1
        print(f"[Scout] 통과 ({score}점) [{verdict['category'].upper()}] IMGS({len(image_items)}): {cand['raw_title']}", flush=True)

    queue.sort(key=lambda x: (int(x.get("score", 0)), x.get("collected_at", "")), reverse=True)
    queue = queue[:5]

    with open(config.CURATED_QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, ensure_ascii=False, indent=2)

    print(f"[Scout] 완료! 신규 통과 {added}건 / 현재 큐 대기 {len(queue)}건", flush=True)


if __name__ == "__main__":
    run_scout()
