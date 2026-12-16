"""
scout_agent.py - 한국 1차 속보 RSS + 공식 YouTube RSS 수집, 원문 전체 본문 + 다중 보도사진(최소 2장) 게이트키퍼
(외부 인물 검색 및 디폴트 이미지 폴백 완전 제거)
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

BLOCKED_IMG_TOKENS = (
    "logo", "icon", "banner", "ad_", "/ads/", "btn_",
    ".svg", ".gif", ".ico", "default", "placeholder",
    "illustration", "vector", "clipart", "avatar", "sprite",
    "blank", "pixel", "1x1", "noimage", "loading"
)


def _img_dedupe_key(url: str) -> tuple[str, str]:
    clean = (url or "").split("?")[0].strip().lower()
    fname = os.path.basename(urlsplit(clean).path)
    # YouTube 동일 영상의 다른 해상도 썸네일 중복 방지
    m_yt = re.search(r"img\.youtube\.com/vi/([a-z0-9_-]{11})/", clean)
    if m_yt:
        return (f"yt:{m_yt.group(1)}", f"yt:{m_yt.group(1)}")
    return (clean, fname)


def is_valid_press_img_candidate(url: str, cls_or_alt: str = "") -> bool:
    if not url or not url.startswith("http"):
        return False
    low = f"{url} {cls_or_alt}".lower()
    return not any(tok in low for tok in BLOCKED_IMG_TOKENS)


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


def validate_image_url(url: str, min_width: int = config.MIN_IMAGE_WIDTH) -> bool:
    """200 OK, 비실사/로고 제외, 용량 >= 12KB, 가로 >= 500px 검증."""
    if not is_valid_press_img_candidate(url):
        return False
    try:
        status, data = http_get_bytes(url, headers=WEB_HEADERS, max_bytes=3_000_000)
        if status != 200 or len(data) < config.MIN_IMAGE_BYTES:
            return False
        w, h = get_image_dimensions(data)
        return w >= min_width and h >= config.MIN_IMAGE_HEIGHT
    except Exception:
        return False


def get_youtube_thumbnail(video_id: str, channel_name: str) -> dict | None:
    """YouTube 공식 채널 영상 썸네일 (maxresdefault -> hqdefault)."""
    if not video_id:
        return None
    for variant in ("maxresdefault.jpg", "hqdefault.jpg"):
        u = f"https://img.youtube.com/vi/{video_id}/{variant}"
        try:
            status, data = http_get_bytes(u, headers=WEB_HEADERS, max_bytes=1_500_000)
            if status == 200 and len(data) >= 8_000:
                return {
                    "url": u,
                    "caption": f"Photo: {channel_name} / YouTube Official",
                }
        except Exception:
            continue
    return None


def extract_full_article_and_images(article_url: str, source_name: str, max_images: int = 3) -> tuple[str, list[dict]]:
    """
    [A. 한국 언론사 RSS 기사]
    원문 HTML을 직접 파싱해 (1) 한국어 전체 본문 텍스트와 (2) og:image + 본문 보도사진 최대 3장 추출.
    """
    full_text = ""
    images: list[dict] = []
    seen_urls: set[str] = set()
    seen_files: set[str] = set()
    clean_src = parser.clean_source_name(source_name) or "Press Desk"

    def try_add(raw_url: str, meta_hint: str = "") -> None:
        if len(images) >= max_images:
            return
        u = (raw_url or "").strip()
        if u.startswith("//"):
            u = "https:" + u
        if not is_valid_press_img_candidate(u, meta_hint):
            return
        u_key, f_key = _img_dedupe_key(u)
        if u_key in seen_urls or (f_key and f_key in seen_files):
            return
        if validate_image_url(u):
            seen_urls.add(u_key)
            if f_key:
                seen_files.add(f_key)
            images.append({
                "url": u,
                "caption": f"Photo: {clean_src} (Editorial Press)",
            })

    if not article_url:
        return full_text, images

    try:
        status, raw = http_get_bytes(article_url, headers=parser.HEADERS, max_bytes=900_000)
        if status != 200:
            return full_text, images
        html = raw.decode("utf-8", errors="ignore")
        soup = BeautifulSoup(html, "html.parser")

        # 1) og:image (1번 대표 이미지)
        for attr_name, attr_val in [("property", "og:image"), ("name", "twitter:image")]:
            meta = soup.find("meta", attrs={attr_name: attr_val})
            if meta and meta.get("content"):
                try_add(meta["content"])

        # 2) 한국 언론사 본문 컨테이너 탐색 -> 전체 텍스트 + 본문 내 보도사진(워터마크 허용, 450px+) 순차 추출
        body_selectors = [
            "#dic_area", ".article_body", ".news_end", "#articletxt", ".article-body",
            ".article_txt", ".story-news", ".news_cnt_detail_wrap", ".view_con", ".news-view", "article", "main"
        ]
        container = None
        for sel in body_selectors:
            el = soup.select_one(sel)
            if el is not None:
                container = el
                break
        if container is None:
            container = soup.body or soup

        # 본문 텍스트 추출 (script/style 제거)
        for bad in container.select("script, style, nav, footer, aside"):
            bad.decompose()
        paragraphs = [p.get_text(" ", strip=True) for p in container.find_all("p") if len(p.get_text(strip=True)) >= 15]
        full_text = "\n".join(paragraphs)[:3500] if paragraphs else container.get_text(" ", strip=True)[:3500]

        # 본문 <img> 순차 추출
        for img in container.find_all("img"):
            if len(images) >= max_images:
                break
            src = img.get("data-src") or img.get("data-original") or img.get("src") or ""
            cls_str = " ".join(img.get("class") or [])
            alt_str = img.get("alt") or ""
            try_add(src, f"{cls_str} {alt_str}")
    except Exception as e:
        print(f"[Scout] 원문 파싱 오류 ({article_url}): {e}", flush=True)

    return full_text, images


def search_tmdb_backdrops(keyword: str, max_count: int = 3) -> list[dict]:
    """[C. OTT/드라마/영화] TMDB_API_KEY 존재 시 공식 backdrops 스틸컷 최대 3장 확보."""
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
        for item in payload.get("results", [])[:3]:
            media_type = item.get("media_type")
            item_id = item.get("id")
            if media_type in ("tv", "movie") and item_id:
                img_api = f"https://api.themoviedb.org/3/{media_type}/{item_id}/images?api_key={quote(api_key)}"
                st2, raw2 = http_get_bytes(img_api, headers=WEB_HEADERS, max_bytes=250_000)
                if st2 == 200:
                    img_data = json.loads(raw2.decode("utf-8", errors="ignore"))
                    for bd in img_data.get("backdrops", [])[:max_count]:
                        fp = bd.get("file_path")
                        if fp:
                            u = f"https://image.tmdb.org/t/p/w1280{fp}"
                            if validate_image_url(u):
                                results.append({"url": u, "caption": "Photo: TMDB Official Still (Editorial Press)"})
                                if len(results) >= max_count:
                                    return results
    except Exception as e:
        print(f"[Scout] TMDB 검색 스킵 ({keyword}): {e}", flush=True)
    return results


def fetch_kr_breaking_candidates(existing_urls: set) -> list[dict]:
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
            clean_desc = BeautifulSoup(desc_raw, "html.parser").get_text(" ", strip=True)
            items_out.append({
                "category_hint": config.normalize_category(parser.classify_category(raw_title, clean_desc)),
                "raw_title": raw_title,
                "source_url": link,
                "source_name": source_name,
                "raw_text": f"{raw_title}\n{clean_desc}".strip()[:2200],
                "video_id": "",
                "peer_video_ids": [],
                "cluster_count": 1,
            })
            picked += 1

    return items_out


def fetch_youtube_official_candidates(existing_urls: set) -> list[dict]:
    """엔터 공식 YouTube 채널 RSS 수집 (같은 피드 내 관련 영상 ID 함께 보존)."""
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

        entries = root.findall("atom:entry", ns)[:8]
        all_vids = []
        for e in entries:
            v_el = e.find("yt:videoId", ns)
            t_el = e.find("atom:title", ns)
            if v_el is not None and v_el.text and t_el is not None and t_el.text:
                all_vids.append((v_el.text.strip(), t_el.text.strip()))

        picked = 0
        for entry in entries[:5]:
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

            # 같은 피드 내 동일 아티스트/작품의 티저·관련 영상 ID 탐색
            peers = [
                vid for vid, ttl in all_vids
                if vid != video_id and parser.is_duplicate_topic(raw_title, [ttl])
            ]
            items_out.append({
                "category_hint": feed["category_hint"],
                "raw_title": f"[{source_name}] {raw_title}",
                "source_url": link,
                "source_name": source_name,
                "raw_text": f"Official release from {source_name}: {raw_title}",
                "video_id": video_id,
                "peer_video_ids": peers[:2],
                "cluster_count": 1,
            })
            picked += 1

    return items_out


def cluster_candidates(raw_candidates: list[dict], existing_titles: list[str]) -> list[dict]:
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
  "entity_keyword": "Primary group name, drama title, or film title in English for TMDB lookup",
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
        imgs = item.get("images") or []
        if len(imgs) < 1:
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


def collect_used_images(posts: list[dict], queue: list[dict]) -> tuple[set[str], set[str]]:
    """전체 기사 DB와 큐에 이미 사용된 모든 이미지 URL/파일명 수집 (전역 중복 차단 필터)."""
    used_u: set[str] = set()
    used_f: set[str] = set()
    for rec in list(posts) + list(queue):
        urls = []
        if rec.get("image_url"):
            urls.append(rec["image_url"])
        for u in rec.get("image_urls") or []:
            urls.append(u)
        for it in rec.get("images") or []:
            if isinstance(it, dict) and it.get("url"):
                urls.append(it["url"])
        for u in urls:
            uk, fk = _img_dedupe_key(u)
            if uk:
                used_u.add(uk)
            if fk:
                used_f.add(fk)
    return used_u, used_f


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
    global_used_u, global_used_f = collect_used_images(posts, queue)

    kr_raw = fetch_kr_breaking_candidates(existing_urls)
    yt_raw = fetch_youtube_official_candidates(existing_urls)
    raw_all = kr_raw + yt_raw
    clustered = cluster_candidates(raw_all, existing_titles)
    print(f"[Scout] 1차 수집 {len(raw_all)}건 (국문 {len(kr_raw)} + YT {len(yt_raw)}) -> 클러스터링 후 {len(clustered)}건", flush=True)

    added = 0
    for cand in clustered[:20]:
        if added >= 8:
            break
        images: list[dict] = []
        seen_u: set[str] = set(global_used_u)
        seen_f: set[str] = set(global_used_f)

        def append_unique(item: dict | None) -> None:
            if not item or len(images) >= 3:
                return
            uk, fk = _img_dedupe_key(item["url"])
            if uk in seen_u or (fk and fk in seen_f):
                return
            seen_u.add(uk)
            if fk:
                seen_f.add(fk)
            images.append(item)

        if cand.get("video_id"):
            append_unique(get_youtube_thumbnail(cand["video_id"], cand["source_name"]))
            # 같은 이슈 한국 언론사 피드에서 실제 보도사진 1~2장 추가 매칭
            for kr_c in kr_raw:
                if len(images) >= 3:
                    break
                if parser.is_duplicate_topic(cand["raw_title"], [kr_c["raw_title"]]):
                    _, kr_imgs = extract_full_article_and_images(kr_c["source_url"], kr_c["source_name"], max_images=2)
                    for ki in kr_imgs:
                        append_unique(ki)
            # 그래도 2장 미만이면 같은 공식 채널 내 다른 관련 영상 썸네일 보강
            for peer_vid in cand.get("peer_video_ids", []):
                if len(images) >= 3:
                    break
                append_unique(get_youtube_thumbnail(peer_vid, cand["source_name"]))
        else:
            full_text, art_imgs = extract_full_article_and_images(cand["source_url"], cand["source_name"], max_images=3)
            if full_text and len(full_text) > len(cand["raw_text"]):
                cand["raw_text"] = full_text
            for ai in art_imgs:
                append_unique(ai)

        # OTT/드라마의 경우 TMDB 공식 스틸컷 추가 확보
        if cand.get("category_hint") == "ott" and len(images) < 2:
            for bd in search_tmdb_backdrops(cand["raw_title"][:40], max_count=3 - len(images)):
                append_unique(bd)

        # [발행 게이트키퍼]: 검증 통과한 실제 보도사진이 최소 1장 이상(권장 2~3장) 없으면 Skip!
        if len(images) < 1:
            print(f"[Scout] 검증된 실제 이미지 0장 스킵: {cand['raw_title']}", flush=True)
            continue

        verdict = evaluate_candidate(client, cand)
        if not verdict:
            continue
        score = verdict["score"]
        if score < config.MIN_SCOUT_SCORE:
            print(f"[Scout] 탈락 ({score}점): {cand['raw_title']}", flush=True)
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
            "images": images[:3],
            "image_url": images[0]["url"],
            "image_urls": [it["url"] for it in images[:3]],
            "collected_at": now_kst.isoformat(),
        })
        for it in images[:3]:
            uk, fk = _img_dedupe_key(it["url"])
            global_used_u.add(uk)
            if fk:
                global_used_f.add(fk)
        added += 1
        print(f"[Scout] 통과 ({score}점, 클러스터 {cand.get('cluster_count', 1)}) [{verdict['category'].upper()}] IMGS({len(images)}): {cand['raw_title']}", flush=True)

    queue.sort(key=lambda x: (int(x.get("score", 0)), x.get("collected_at", "")), reverse=True)
    queue = queue[:10]

    with open(config.CURATED_QUEUE_PATH, "w", encoding="utf-8") as f:
        json.dump(queue, f, ensure_ascii=False, indent=2)

    print(f"[Scout] 완료! 신규 통과 {added}건 / 현재 큐 대기 {len(queue)}건", flush=True)


if __name__ == "__main__":
    run_scout()
