"""
scout_agent.py - 한국 1차 속보 RSS + 공식 YouTube RSS 수집, 다중 매체 클러스터링 & 디폴트 이미지 제로(0) 게이트키퍼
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
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

WIKI_HEADERS = {
    "User-Agent": "HallyuzineEditorialBot/2.0 (https://hallyuzine.com; hallyuzine@gmail.com)",
    "Accept": "application/json",
}

KNOWN_DEFAULT_IMAGE_PATTERNS = (
    "images.unsplash.com/photo-1514525253161",
    "images.unsplash.com/photo-1489599849927",
    "images.unsplash.com/photo-1470229722913",
    "images.unsplash.com/photo-1493225457124",
    "images.unsplash.com/photo-1501386761578",
    "images.unsplash.com/photo-1517604931442",
    "images.unsplash.com/photo-1478720568477",
    "images.unsplash.com/photo-1536440136628",
)


def is_default_or_invalid_image(url: str) -> bool:
    if not url or not url.startswith("http"):
        return True
    low = url.lower()
    if any(p in low for p in KNOWN_DEFAULT_IMAGE_PATTERNS):
        return True
    return not parser._is_valid_press_image(url)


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
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return w, h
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
    """200 OK, 비실사/디폴트 제외, 용량 >= 12KB, 가로 >= 500px, 세로 >= 280px 검증."""
    if is_default_or_invalid_image(url):
        return False
    hdr = WIKI_HEADERS if "wikimedia.org" in url.lower() else WEB_HEADERS
    try:
        status, data = http_get_bytes(url, headers=hdr, max_bytes=3_000_000)
        if status != 200 or len(data) < config.MIN_IMAGE_BYTES:
            return False
        w, h = get_image_dimensions(data)
        return w >= config.MIN_IMAGE_WIDTH and h >= config.MIN_IMAGE_HEIGHT
    except Exception:
        return False


def get_youtube_thumbnail_item(video_id: str, channel_name: str) -> dict | None:
    """유튜브 RSS 썸네일 절대 우선: maxresdefault.jpg -> hqdefault.jpg (외부 검색 금지)."""
    if not video_id:
        return None
    for variant in ("maxresdefault.jpg", "hqdefault.jpg"):
        u = f"https://img.youtube.com/vi/{video_id}/{variant}"
        try:
            status, data = http_get_bytes(u, headers=WEB_HEADERS, max_bytes=1_500_000)
            if status == 200 and len(data) >= 8_000:
                return {
                    "url": u,
                    "credit": f"Photo: {channel_name} / YouTube Official",
                }
        except Exception:
            continue
    return None


WIKI_BLOCKED_META_KEYWORDS = (
    "sport", "tennis", "football", "soccer", "baseball", "basketball",
    "volleyball", "golf", "olympic", "politician", "athlete", "championship",
    "tournament", "badminton", "swimming", "boxing", "wrestling", "cycling",
    "hockey", "marathon", "stadium", "parliament", "minister", "senator"
)


def search_wikimedia_commons_images(keyword: str, max_count: int = 2, category: str = "kpop") -> list[dict]:
    """3순위: Wikimedia Commons API (동명이인 스포츠/정치 차단 + K-pop/South Korean 키워드 결합)."""
    if not keyword:
        return []
    kw_low = keyword.lower()
    if not any(t in kw_low for t in ("k-pop", "kpop", "singer", "actor", "actress", "drama", "film", "bts", "seventeen", "blackpink")):
        suffix = "K-pop OR South Korean singer" if category == "kpop" else "South Korean actor"
        search_q = f"{keyword} {suffix}"
    else:
        search_q = keyword

    url = (
        "https://commons.wikimedia.org/w/api.php?action=query&generator=search"
        f"&gsrnamespace=6&gsrlimit=12&gsrsearch={quote(search_q)}"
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
            page_title = page.get("title", "")
            if not parser._is_valid_press_image(img_url, page_title):
                continue
            meta = info.get("extmetadata") or {}
            # 동명이인 스포츠·정치인 이미지 원천 차단
            meta_blob = " ".join([
                page_title,
                str((meta.get("ImageDescription") or {}).get("value", "")),
                str((meta.get("Categories") or {}).get("value", "")),
                str((meta.get("ObjectName") or {}).get("value", "")),
            ]).lower()
            if any(bad in meta_blob for bad in WIKI_BLOCKED_META_KEYWORDS):
                continue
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
    """3순위: TMDB_API_KEY 존재 시 드라마/영화 공식 스틸컷 검색."""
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
                        "credit": "Photo: TMDB (Editorial Press)",
                    })
    except Exception as e:
        print(f"[Scout] TMDB 검색 스킵 ({keyword}): {e}", flush=True)
    return results


def resolve_verified_images(
    article_url: str,
    source_name: str,
    entity_keyword: str = "",
    video_id: str = "",
    seed_images: list[str] | None = None,
) -> list[dict]:
    """
    디폴트 이미지 제로(0) 게이트키퍼 (최대 2장: 대표 1장 + 본문 중간 1장):
    1순위: 국문 원문 기사 og:image 또는 본문 고화질 <img>
    2순위: YouTube 공식 채널 썸네일 (maxresdefault -> hqdefault)
    3순위: Wikimedia Commons API (CC BY / CC BY-SA / PD) 또는 TMDB API
    1~3순위 모두 실패 시 빈 리스트([]) 반환 -> 해당 기사 발행 Skip!
    """
    verified: list[dict] = []
    seen: set[str] = set()
    clean_src = parser.clean_source_name(source_name) or "Press Desk"

    def add_item(u: str, credit: str) -> None:
        if len(verified) >= 2:
            return
        key = (u or "").split("?")[0]
        if key and key not in seen:
            seen.add(key)
            verified.append({"url": u, "credit": credit})

    # 유튜브 공식 채널 RSS 항목(watch & shorts): 외부 검색 절대 금지, yt:videoId 썸네일만 강제 사용
    if not video_id and article_url and "youtube.com/" in article_url:
        m_vid = re.search(r"(?:[?&]v=|/shorts/)([A-Za-z0-9_-]{11})", article_url)
        if m_vid:
            video_id = m_vid.group(1)

    if video_id:
        yt_item = get_youtube_thumbnail_item(video_id, clean_src)
        return [yt_item] if yt_item else []

    # 1순위: 국문 원문 기사 og:image / 본문 고화질 <img> 최우선
    raw_pool: list[str] = []
    for u in (seed_images or []):
        if u and u not in raw_pool:
            raw_pool.append(u)
    if article_url:
        for u in parser.extract_article_images(article_url, max_images=5, timeout=TIMEOUT):
            if u not in raw_pool:
                raw_pool.append(u)
    for u in raw_pool:
        if len(verified) >= 2:
            break
        if validate_image_url(u):
            add_item(u, f"Photo: {clean_src} (Editorial Press)")

    # 3순위: Wikimedia Commons / TMDB (국문 원문 이미지가 전혀 없을 때만)
    if len(verified) == 0 and entity_keyword:
        for item in search_wikimedia_commons_images(entity_keyword, max_count=2):
            add_item(item["url"], item["credit"])
        if len(verified) < 2:
            for item in search_tmdb_images(entity_keyword, max_count=2 - len(verified)):
                add_item(item["url"], item["credit"])

    return verified


def fetch_kr_breaking_candidates(existing_urls: set, seen_titles: list[str]) -> list[dict]:
    """한국 1차 속보 RSS 풀 수집."""
    items_out: list[dict] = []
    for feed in config.KR_BREAKING_RSS_FEEDS:
        source_name = feed["source_name"]
        try:
            status, raw = http_get_bytes(feed["url"], headers=parser.HEADERS)
            if status != 200:
                continue
            root = ET.fromstring(raw.decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[Scout] 국문 RSS 오류 ({source_name}): {e}", flush=True)
            continue

        picked = 0
        for item in root.findall(".//item")[:15]:
            if picked >= 5:
                break
            title_el = item.find("title")
            link_el = item.find("link")
            desc_el = item.find("description")
            if title_el is None or link_el is None or not title_el.text or not link_el.text:
                continue

            raw_title = re.sub(r"\s+-\s+[^-]+$", "", title_el.text.strip())
            link = link_el.text.strip()
            if link in existing_urls:
                continue
            if any(bad in raw_title.lower() for bad in parser.NOISE_KEYWORDS):
                continue

            desc_raw = desc_el.text if (desc_el is not None and desc_el.text) else ""
            soup = BeautifulSoup(desc_raw, "html.parser")
            clean_desc = soup.get_text(" ", strip=True)
            raw_text = f"{raw_title}\n{clean_desc}".strip()
            if len(raw_text) < 20:
                continue

            seed_imgs = []
            for elem in item.iter():
                tag = elem.tag.lower()
                if tag.endswith("content") or tag.endswith("thumbnail") or tag.endswith("enclosure"):
                    u = elem.attrib.get("url", "").strip()
                    if u.startswith("http"):
                        seed_imgs.append(u)

            items_out.append({
                "category_hint": config.normalize_category(parser.classify_category(raw_title, clean_desc)),
                "raw_title": raw_title,
                "source_url": link,
                "source_name": source_name,
                "raw_text": raw_text[:2200],
                "video_id": "",
                "seed_images": seed_imgs[:3],
                "cluster_count": 1,
            })
            picked += 1

    return items_out


def fetch_youtube_official_candidates(existing_urls: set) -> list[dict]:
    """엔터 공식 YouTube 채널 RSS 수집."""
    items_out: list[dict] = []
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
    }
    for feed in config.YOUTUBE_OFFICIAL_FEEDS:
        source_name = feed["source_name"]
        try:
            status, raw = http_get_bytes(feed["url"], headers=WEB_HEADERS)
            if status != 200:
                continue
            root = ET.fromstring(raw.decode("utf-8", errors="ignore"))
        except Exception as e:
            print(f"[Scout] YouTube RSS 오류 ({source_name}): {e}", flush=True)
            continue

        picked = 0
        for entry in root.findall("atom:entry", ns)[:5]:
            if picked >= 2:
                break
            title_el = entry.find("atom:title", ns)
            link_el = entry.find("atom:link", ns)
            vid_el = entry.find("yt:videoId", ns)
            if title_el is None or not title_el.text or vid_el is None or not vid_el.text:
                continue

            raw_title = title_el.text.strip()
            video_id = vid_el.text.strip()
            link = (link_el.attrib.get("href", "") if link_el is not None else f"https://www.youtube.com/watch?v={video_id}").strip()
            if link in existing_urls:
                continue

            items_out.append({
                "category_hint": feed["category_hint"],
                "raw_title": f"[{source_name}] {raw_title}",
                "source_url": link,
                "source_name": source_name,
                "raw_text": f"Official release from {source_name}: {raw_title}",
                "video_id": video_id,
                "seed_images": [],
                "cluster_count": 1,
            })
            picked += 1

    return items_out


def cluster_candidates(raw_candidates: list[dict], existing_titles: list[str]) -> list[dict]:
    """다중 매체 동시 보도 이슈를 클러스터링해 cluster_count(버즈 가산) 산정."""
    clustered: list[dict] = []
    for cand in raw_candidates:
        if parser.is_duplicate_topic(cand["raw_title"], existing_titles):
            continue
        matched = None
        for rep in clustered:
            if parser.is_duplicate_topic(cand["raw_title"], [rep["raw_title"]]):
                matched = rep
                break
        if matched:
            matched["cluster_count"] += 1
        else:
            clustered.append(cand)
    clustered.sort(key=lambda c: c["cluster_count"], reverse=True)
    return clustered


def evaluate_candidate(client: genai.Client, cand: dict) -> dict | None:
    prompt = f"""
You are the chief assignment editor for HALLYUZINE, targeting English-speaking Gen-Z & Millennial (ages 10-30) K-Culture fans in the US, UK, and global markets.

Score this breaking Korean entertainment/YouTube item from 0 to 100 based on genuine global 10-30 fandom appeal.
STRICTLY REJECT (score < 50): Korean domestic variety show banter, local exhibitions, veteran actor personal updates, domestic politics/crime, or minor local gossip.
PRIORITIZE (score >= 75): Major K-Pop comebacks, official MV/teaser drops, Billboard/Spotify milestones, world tours, idol high-fashion (classify as "kpop"), Netflix/Disney+/global OTT K-Dramas, Korean cinema hits, and global breakout actors (classify as "ott").

Return ONLY valid JSON:
{{
  "score": 85,
  "category": "kpop or ott",
  "entity_keyword": "Primary group name, idol name, drama title, or film title in English for Wikimedia/TMDB photo lookup",
  "fact_sheet": [
    "Fact 1: Concrete event, release date, chart number, or platform",
    "Fact 2: Key artists, cast, director, or agency involved",
    "Fact 3: Why global 10-30 fans care right now"
  ]
}}

[SOURCE] {cand['source_name']} (Co-reported by {cand.get('cluster_count', 1)} outlets)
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
            base_score = int(data.get("score", 0))
            buzz_boost = min(12, max(0, cand.get("cluster_count", 1) - 1) * 6)
            final_score = max(0, min(100, base_score + buzz_boost))
            cat = config.normalize_category(data.get("category") or cand.get("category_hint", "kpop"))
            facts = data.get("fact_sheet") or []
            return {
                "score": final_score,
                "category": cat,
                "entity_keyword": str(data.get("entity_keyword") or cand["raw_title"][:40]).strip(),
                "fact_sheet": [str(f).strip() for f in facts[:3] if str(f).strip()] if isinstance(facts, list) else [],
            }
        except Exception as e:
            print(f"[Scout] 심사 모델 오류 ({model_name}): {e}", flush=True)
    return None


def prune_expired_queue(queue: list[dict], now_kst: datetime) -> list[dict]:
    cutoff = now_kst - timedelta(hours=config.QUEUE_TTL_HOURS)
    fresh = []
    for item in queue:
        if not item.get("image_url") or is_default_or_invalid_image(item.get("image_url", "")):
            continue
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

    queue = prune_expired_queue(queue, now_kst)
    existing_urls = {p.get("source_url", "") for p in posts} | {q.get("source_url", "") for q in queue}
    existing_titles = [p.get("raw_title", p.get("title", "")) for p in posts] + [q.get("raw_title", "") for q in queue]

    raw_all = []
    raw_all.extend(fetch_kr_breaking_candidates(existing_urls, existing_titles))
    raw_all.extend(fetch_youtube_official_candidates(existing_urls))
    clustered = cluster_candidates(raw_all, existing_titles)
    print(f"[Scout] 1차 수집 {len(raw_all)}건 -> 클러스터링 후 {len(clustered)}건", flush=True)

    added = 0
    for cand in clustered[:12]:
        # LLM 호출 전 1·2순위 이미지 선(先)확보 시도
        pre_images = resolve_verified_images(
            cand["source_url"],
            cand["source_name"],
            entity_keyword="",
            video_id=cand.get("video_id", ""),
            seed_images=cand.get("seed_images"),
        )

        verdict = evaluate_candidate(client, cand)
        if not verdict:
            continue
        score = verdict["score"]
        if score < config.MIN_SCOUT_SCORE:
            print(f"[Scout] 탈락 ({score}점): {cand['raw_title']}", flush=True)
            continue

        # 1·2순위 이미지가 없었으면 3순위(Wikimedia / TMDB)로 최종 확보 시도
        image_items = pre_images or resolve_verified_images(
            cand["source_url"],
            cand["source_name"],
            entity_keyword=verdict["entity_keyword"],
            video_id=cand.get("video_id", ""),
            seed_images=cand.get("seed_images"),
        )
        if not image_items:
            print(f"[Scout] 이미지 확보 실패로 스킵 (디폴트 이미지 제로 원칙): {cand['raw_title']}", flush=True)
            continue

        clean_src = parser.clean_source_name(cand["source_name"])
        queue.append({
            "score": score,
            "cluster_count": cand.get("cluster_count", 1),
            "category": verdict["category"],
            "raw_title": cand["raw_title"],
            "source_url": cand["source_url"],
            "source_name": clean_src,
            "raw_text": cand["raw_text"],
            "entity_keyword": verdict["entity_keyword"],
            "fact_sheet": verdict["fact_sheet"],
            "image_url": image_items[0]["url"],
            "image_urls": [it["url"] for it in image_items[:2]],
            "image_items": image_items[:2],
            "collected_at": now_kst.isoformat(),
        })
        added += 1
        print(f"[Scout] 통과 ({score}점, 클러스터 {cand.get('cluster_count', 1)}) [{verdict['category'].upper()}] IMGS({len(image_items)}): {cand['raw_title']}", flush=True)

    queue.sort(key=lambda x: (int(x.get("score", 0)), x.get("collected_at", "")), reverse=True)
    queue = queue[:5]

    with open(config.CURATED_QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, ensure_ascii=False, indent=2)

    print(f"[Scout] 완료! 신규 통과 {added}건 / 현재 큐 대기 {len(queue)}건", flush=True)


if __name__ == "__main__":
    run_scout()
