"""
builder.py - HALLYUZINE 영문 브로드시트 매거진 생성 및 정적 HTML 조립 엔진
"""

import os
import re
import json
import time
import shutil
from datetime import datetime, timezone, timedelta
from google import genai
from google.genai import types
import config
import parser

KST = timezone(timedelta(hours=9))


def load_template(filename: str) -> str:
    path = os.path.join("templates", filename)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def load_json(path: str, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return default


def save_json(path: str, data) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9\s-]", "", text.lower())
    clean = re.sub(r"[\s-]+", "-", clean).strip("-")
    return clean[:65] if clean else f"issue-{int(time.time())}"


def get_balanced_category_order(posts: list[dict]) -> list[str]:
    counts = {cat: 0 for cat in config.CATEGORIES.keys()}
    for p in posts:
        cat = p.get("category")
        if cat in counts:
            counts[cat] += 1
    return sorted(counts.keys(), key=lambda c: counts[c])


def generate_editorial_article(client: genai.Client, candidate: dict) -> dict | None:
    fact_lines = "\n".join([f"- {f}" for f in candidate.get("fact_sheet", [])]) or "- None provided"
    prompt = f"""
You are a senior culture critic and editor at HALLYUZINE, a global digital broadsheet covering K-Pop, Korean cinema, and streaming culture for English-speaking Gen-Z and Millennial readers.

EDITORIAL VOICE & STYLE RULES (STRICT):
- Write in the sharp, authoritative, witty magazine register of Vulture and The New York Times Arts section.
- NEVER use AI cliches or filler phrases: "delve into", "testament to", "game-changer", "make waves", "tapestry", "landscape", "resonates deeply", "in conclusion", "it remains to be seen", "a force to be reckoned with".
- Ground every chapter in concrete numbers, chart positions, box-office figures, release dates, and real international fandom reactions (Reddit/X/global streaming buzz).
- Highlight 1 to 2 of the sharpest, most quotable sentences ONLY in sections AFTER the first <h2> heading by wrapping them in <mark class="hl-reveal">...</mark> tags. NEVER place <mark class="hl-reveal"> in the intro before the first <h2> heading.

First, evaluate if this topic has genuine appeal to global 10-30 K-Pop or K-Drama/Film fans. If it is domestic Korean politics, crime, local variety banter, or off-topic, return ONLY:
{{"skip": true}}

Otherwise, return ONLY a valid JSON object with these exact keys:
{{
  "skip": false,
  "category": "Choose strictly one of: kpop, ott (idol fashion/pictorials -> kpop; global actors/dramas/films -> ott)",
  "title": "Punchy, sophisticated broadsheet headline in English (max 85 chars)",
  "subtitle": "Compelling 1-sentence editorial deck summarizing why this matters globally (max 150 chars)",
  "buzz_score": 92,
  "dossier_facts": [
    "K-Context 1: Essential background for international readers (artist/show pedigree, release date, or platform)",
    "K-Context 2: Concrete milestone, chart number, or industry significance",
    "K-Context 3: Why global 10-30 fans are talking about this right now"
  ],
  "photo_caption": "Concise 1-line English scene description in Western broadsheet style (max 95 chars). Do NOT include dates, nationality/occupation prefixes like 'South Korean actress/singer', or photo credits. Example: 'Jeon Do-yeon on the Blue Dragon Film Awards red carpet.'",
  "poll": {{
    "question": "Punchy 1-line fandom poll question inspired by this article (max 75 chars)",
    "option_a": "Short Option A choice (max 34 chars)",
    "option_b": "Short Option B choice (max 34 chars)"
  }},
  "body_html": "Sharp, dense English magazine feature (550 to 750 words total) adapted from the Korean breaking source—NEVER literal translation. Use short 3-4 line paragraphs and 2 <h2> subheadings, wrapping 1-2 key sentences in <mark class=\"hl-reveal\">...</mark> ONLY after the first <h2>. You MUST end the body with these two mandatory blocks: (1) <h2>SEOUL CULTURAL CONTEXT</h2> (150-200 words explaining local Korean fandom/public reaction and industry background that overseas readers miss); and (2) <h2>KEY TAKEAWAYS</h2> containing a clean HTML <table> summarizing 3-4 key facts, dates, and numbers. Do NOT include <h1>, <html>, or markdown."
}}

Note on buzz_score: Rate global K-culture buzz potential as an integer between 82 and 99.

[SUGGESTED CATEGORY]
{config.normalize_category(candidate.get('category', 'kpop'))}

[SCOUT FACT SHEET]
{fact_lines}

[SOURCE TITLE]
{candidate['raw_title']}

[SOURCE CONTEXT]
{candidate['raw_text']}
"""
    models_to_try = [config.GEMINI_MODEL, getattr(config, "GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")]
    for model_name in models_to_try:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.65,
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.LOW
                    ),
                ),
            )
            data = json.loads(response.text)
            if data.get("skip") is True:
                print(f"[Gemini] 해외 독자 무관 기사 스킵: {candidate['raw_title']}", flush=True)
                return None

            data["category"] = config.normalize_category(data.get("category") or candidate.get("category", "kpop"))

            score = int(data.get("buzz_score", 88))
            data["buzz_score"] = max(80, min(99, score))
            print(f"[Gemini] 생성 성공 ({model_name}) [{data['category'].upper()}] (Buzz {data['buzz_score']}): {data['title']}", flush=True)
            return data
        except Exception as e:
            print(f"[Gemini] 모델 지연/전환 ({model_name}) - {candidate['raw_title']}: {e}", flush=True)
            time.sleep(5)

    return None


def get_biweekly_round_key(now_kst: datetime) -> str:
    """매주 월요일 00:00 KST (R1), 목요일 00:00 KST (R2) 기준 주 2회 라운드 키 생성."""
    iso_year, iso_week, iso_weekday = now_kst.isocalendar()
    half = "R1" if iso_weekday <= 3 else "R2"
    return f"{iso_year}-W{iso_week:02d}-{half}"


def _is_default_img(url: str) -> bool:
    low = (url or "").lower()
    return (not low.startswith("http")) or any(
        bad in low
        for bad in (
            "images.unsplash.com/photo-1514525253161",
            "images.unsplash.com/photo-1489599849927",
            "images.unsplash.com/photo-1470229722913",
            "images.unsplash.com/photo-1493225457124",
            "images.unsplash.com/photo-1501386761578",
            "images.unsplash.com/photo-1517604931442",
            "images.unsplash.com/photo-1478720568477",
            "images.unsplash.com/photo-1536440136628",
        )
    )


def update_weekly_debate(client: genai.Client, posts: list[dict], now_kst: datetime) -> dict:
    round_key = get_biweekly_round_key(now_kst)
    existing = load_json(config.DEBATE_META_PATH, {})
    if (
        existing.get("week_key") == round_key
        and existing.get("option_a_label")
        and existing.get("option_b_label")
        and not _is_default_img(existing.get("option_a_img", ""))
        and not _is_default_img(existing.get("option_b_img", ""))
        and existing.get("option_a_img") != existing.get("option_b_img")
    ):
        return existing

    if not posts:
        return {
            "week_key": round_key,
            "question": "Who owns the global K-Culture spotlight right now?",
            "option_a_label": "K-Pop Stadium World Tours",
            "option_a_sub": "Record-breaking global concert runs",
            "option_a_img": "",
            "option_a_slug": "kpop.html",
            "option_a_pct": 50,
            "option_b_label": "Korean Cinema on Global Lists",
            "option_b_sub": "Acclaimed auteurs & streaming hits",
            "option_b_img": "",
            "option_b_slug": "ott.html",
            "option_b_pct": 50,
        }

    # 반드시 실제 실사 이미지가 검증된 기사들에서만 후보 선정
    valid_posts = [
        p for p in posts
        if p.get("image_url") and not any(
            bad in p["image_url"].lower()
            for bad in (
                "images.unsplash.com/photo-1514525253161",
                "images.unsplash.com/photo-1489599849927",
                "images.unsplash.com/photo-1470229722913",
                "images.unsplash.com/photo-1493225457124",
                "images.unsplash.com/photo-1501386761578",
                "images.unsplash.com/photo-1517604931442",
                "images.unsplash.com/photo-1478720568477",
                "images.unsplash.com/photo-1536440136628",
            )
        )
    ]
    if not valid_posts:
        valid_posts = posts

    # 최근 3일 내 발행된 서로 다른 화제 기사 2건 우선 선정
    cutoff = now_kst - timedelta(days=3)
    recent = []
    for p in valid_posts:
        try:
            dt = datetime.fromisoformat(p.get("published_iso", ""))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=KST)
            if dt >= cutoff:
                recent.append(p)
        except Exception:
            continue
    pool = recent if len(recent) >= 2 else valid_posts

    ranked = sorted(
        pool,
        key=lambda p: (int(p.get("buzz_score", 0)), p.get("published_iso", "")),
        reverse=True,
    )
    top_a = ranked[0]
    top_b = ranked[1] if len(ranked) > 1 else ranked[0]

    for cand in ranked[1:]:
        diff_cat = cand.get("category") != top_a.get("category")
        diff_topic = not parser.is_duplicate_topic(
            cand.get("raw_title", cand["title"]),
            [top_a.get("raw_title", top_a["title"])],
        )
        if diff_cat and diff_topic:
            top_b = cand
            break
    else:
        for cand in ranked[1:]:
            if not parser.is_duplicate_topic(
                cand.get("raw_title", cand["title"]),
                [top_a.get("raw_title", top_a["title"])],
            ):
                top_b = cand
                break

    question = "Who owns the global K-Culture spotlight right now?"
    opt_a_label = top_a["title"][:48]
    opt_a_sub = top_a.get("subtitle", "")[:95]
    opt_b_label = top_b["title"][:48]
    opt_b_sub = top_b.get("subtitle", "")[:95]

    # 새 라운드 전환 시 Gemini로 구체적 양자택일 대결 질문 + 양쪽 후보 동시 생성
    if client is not None and config.ITEMS_PER_RUN > 0:
        prompt = f"""
Create a sharp, concrete bi-weekly "K-Culture Face-Off" A vs B poll for global English-speaking fans based on these two trending stories:
Story A: {top_a['title']} — {top_a.get('subtitle', '')}
Story B: {top_b['title']} — {top_b.get('subtitle', '')}

Return ONLY valid JSON:
{{
  "question": "Direct, punchy either/or question (e.g. 'Who owns the global K-Culture spotlight right now?' or 'Which K-Culture moment hit harder this week?')",
  "option_a_label": "Concrete 4-6 word label naming artist/work/issue for Story A",
  "option_a_sub": "Crisp 1-line summary for Story A (max 85 chars)",
  "option_b_label": "Concrete 4-6 word label naming artist/work/issue for Story B",
  "option_b_sub": "Crisp 1-line summary for Story B (max 85 chars)"
}}
"""
        try:
            resp = client.models.generate_content(
                model=config.GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.6,
                    thinking_config=types.ThinkingConfig(
                        thinking_level=types.ThinkingLevel.LOW
                    ),
                ),
            )
            ai_d = json.loads(resp.text)
            question = str(ai_d.get("question") or question).strip()
            opt_a_label = str(ai_d.get("option_a_label") or opt_a_label).strip()
            opt_a_sub = str(ai_d.get("option_a_sub") or opt_a_sub).strip()
            opt_b_label = str(ai_d.get("option_b_label") or opt_b_label).strip()
            opt_b_sub = str(ai_d.get("option_b_sub") or opt_b_sub).strip()
            print(f"[Face-Off] 새 라운드 생성 완료 ({round_key}): {opt_a_label} vs {opt_b_label}", flush=True)
        except Exception as e:
            print(f"[Face-Off] AI 생성 폴백 ({round_key}): {e}", flush=True)

    debate = {
        "week_key": round_key,
        "question": question,
        "option_a_label": opt_a_label,
        "option_a_sub": opt_a_sub,
        "option_a_img": top_a["image_url"],
        "option_a_slug": top_a["slug"],
        "option_a_pct": 50,
        "option_b_label": opt_b_label,
        "option_b_sub": opt_b_sub,
        "option_b_img": top_b["image_url"],
        "option_b_slug": top_b["slug"],
        "option_b_pct": 50,
    }
    save_json(config.DEBATE_META_PATH, debate)
    return debate


def render_header(
    page_title: str,
    meta_desc: str,
    canonical_url: str,
    og_type: str,
    og_image: str,
    active_nav: str,
    issue_date: str,
    json_ld: str = ""
) -> str:
    tpl = load_template("base_header.html")
    norm_nav = active_nav if active_nav in ("home", "stars") else (config.normalize_category(active_nav) if active_nav else "")
    nav_flags = {
        "<!--{{NAV_HOME_ACTIVE}}-->": "active" if norm_nav == "home" else "",
        "<!--{{NAV_KPOP_ACTIVE}}-->": "active" if norm_nav == "kpop" else "",
        "<!--{{NAV_OTT_ACTIVE}}-->": "active" if norm_nav == "ott" else "",
        "<!--{{NAV_STARS_ACTIVE}}-->": "active" if norm_nav == "stars" else "",
    }
    if os.path.exists(os.path.join("assets", "logo.svg")):
        logo_html = f'<img src="/assets/logo.svg" alt="{config.SITE_NAME}" class="masthead-logo-img" />'
    elif os.path.exists(os.path.join("assets", "logo.png")):
        logo_html = f'<img src="/assets/logo.png" alt="{config.SITE_NAME}" class="masthead-logo-img" />'
    else:
        logo_html = f'<span class="masthead-logo">{config.SITE_NAME}</span>'

    replacements = {
        "<!--{{PAGE_TITLE}}-->": page_title,
        "<!--{{META_DESCRIPTION}}-->": meta_desc,
        "<!--{{CANONICAL_URL}}-->": canonical_url,
        "<!--{{OG_TYPE}}-->": og_type,
        "<!--{{OG_IMAGE}}-->": og_image,
        "<!--{{ISSUE_DATE}}-->": issue_date,
        "<!--{{MASTHEAD_LOGO}}-->": logo_html,
        "<!--{{JSON_LD_SCHEMA}}-->": json_ld,
        **nav_flags
    }
    for marker, val in replacements.items():
        tpl = tpl.replace(marker, val)
    return tpl


def render_footer(current_year: str) -> str:
    tpl = load_template("base_footer.html")
    return tpl.replace("<!--{{CURRENT_YEAR}}-->", current_year)


DOMAIN_CREDIT_MAP = {
    "soompi.com": "Soompi",
    "allkpop.com": "Allkpop",
    "koreaboo.com": "Koreaboo",
    "koreaherald.com": "The Korea Herald",
    "koreatimes.co.kr": "The Korea Times",
    "hankyung.com": "Korea Economic Daily",
    "yna.co.kr": "Yonhap News",
    "netflix.com": "Netflix",
    "tmdb.org": "TMDB",
}


def resolve_credit_label(source_name: str, image_url: str = "") -> str:
    low_src = (source_name or "").lower()
    if image_url:
        low_img = image_url.lower()
        for dom, label in DOMAIN_CREDIT_MAP.items():
            if dom in low_img:
                return label
    if not source_name or "google news" in low_src or "reddit" in low_src:
        return "Press Photo / Archival"
    return parser.clean_source_name(source_name)


def format_photo_caption(scene_caption: str, source_name: str, fallback_credit: str = "", image_url: str = "") -> str:
    clean_src = resolve_credit_label(source_name, image_url)
    if clean_src == "Press Photo / Archival" and fallback_credit:
        m = re.search(r"(?:Photo(?:\s+via|\s*:)?\s*)([^)]+)", fallback_credit, re.IGNORECASE)
        if m:
            cand_src = parser.clean_source_name(m.group(1))
            if cand_src and "google news" not in cand_src.lower():
                clean_src = cand_src

    desc = (scene_caption or "").strip()
    if desc:
        if desc[-1] not in ".!?":
            desc += "."
        return f"{desc} (Photo: {clean_src})"
    return f"(Photo: {clean_src})"


def enforce_hl_after_first_heading(body_html: str) -> str:
    """첫 번째 소제목(<h2>/<h3>) 이전의 형광펜은 제거하고, 이후 섹션에만 1~2곳 적용."""
    if not body_html:
        return body_html

    m = re.search(r"<h[23][^>]*>", body_html, re.IGNORECASE)
    if not m:
        return re.sub(r"</?mark\b[^>]*>", "", body_html, flags=re.IGNORECASE)

    intro = re.sub(r"</?mark\b[^>]*>", "", body_html[:m.start()], flags=re.IGNORECASE)
    rest = body_html[m.start():]

    existing_marks = list(re.finditer(r"<mark\b[^>]*class=[\"'][^\"']*hl-reveal[^\"']*[\"'][^>]*>.*?</mark>", rest, re.IGNORECASE | re.DOTALL))
    if existing_marks:
        # 최대 2개까지만 유지
        if len(existing_marks) > 2:
            for extra in reversed(existing_marks[2:]):
                plain = re.sub(r"</?mark\b[^>]*>", "", extra.group(0), flags=re.IGNORECASE)
                rest = rest[:extra.start()] + plain + rest[extra.end():]
        return intro + rest

    # 기존 기사에 <mark class="hl-reveal">가 없으면 첫 소제목 이후 문단에서 핵심 1~2문장 자동 매핑
    wrapped = 0
    def wrap_sentence(match):
        nonlocal wrapped
        p_tag = match.group(0)
        if wrapped >= 2:
            return p_tag
        inner = match.group(1)
        if "<" in inner:
            return p_tag
        sentences = re.split(r"(?<=[.!?])\s+", inner.strip())
        for s in sentences:
            if 45 <= len(s) <= 170:
                wrapped += 1
                return p_tag.replace(s, f'<mark class="hl-reveal">{s}</mark>', 1)
        return p_tag

    rest = re.sub(r"<p[^>]*>(.*?)</p>", wrap_sentence, rest, flags=re.IGNORECASE | re.DOTALL)
    return intro + rest


def inject_inline_images(body_html: str, inline_images: list[dict], default_caption: str, alt_title: str) -> str:
    """
    images[1] -> 첫 번째 <h2>/<h3> 소제목 직후 강제 삽입
    images[2] -> 두 번째 <h2>/<h3> 소제목(SEOUL CULTURAL CONTEXT 등) 직후 강제 삽입
    """
    if not inline_images:
        return body_html

    def make_fig(item: dict) -> str:
        img_u = item["url"] if isinstance(item, dict) else str(item)
        cap = (item.get("caption") if isinstance(item, dict) else None) or default_caption
        return f"""
        <figure class="article-inline-media">
          <img src="{img_u}" alt="{alt_title}" class="js-zoomable" data-caption="{cap}" loading="lazy" />
          <figcaption><span class="fig-caption-text">{cap}</span></figcaption>
        </figure>
        """

    # <h2>...</h2> 또는 <h3>...</h3> 닫는 태그 직후 위치 탐색
    matches = list(re.finditer(r"</h[23]>", body_html, re.IGNORECASE))
    if not matches:
        return body_html + "".join(make_fig(it) for it in inline_images[:2])

    insert_targets = matches[:len(inline_images[:2])]
    result = body_html
    for match, item in reversed(list(zip(insert_targets, inline_images[:2]))):
        idx = match.end()
        result = result[:idx] + make_fig(item) + result[idx:]
    return result


def render_photo_gallery(gallery_images: list[str], caption: str, alt_title: str) -> str:
    if not gallery_images:
        return ""
    items_html = "\n".join([
        f"""
        <figure class="gallery-item">
          <img src="{img_u}" alt="{alt_title}" class="js-zoomable" data-caption="{caption}" loading="lazy" />
          <figcaption><span class="fig-caption-text">{caption}</span></figcaption>
        </figure>
        """
        for img_u in gallery_images[:2]
    ])
    return f"""
    <section class="article-gallery" aria-label="Photo Gallery">
      <h3 class="article-gallery-title">Photo Gallery</h3>
      <div class="gallery-grid">
        {items_html}
      </div>
    </section>
    """


DEFAULT_POLLS_BY_CATEGORY = {
    "kpop": {
        "question": "How hard does this K-Pop drop hit your playlist?",
        "option_a": "Instant On-Repeat Anthem",
        "option_b": "Growing On Me Slowly",
    },
    "ott": {
        "question": "Is this Korean screen release joining your weekend watchlist?",
        "option_a": "Day-One Binge Watch",
        "option_b": "Waiting For Reviews",
    },
}


def get_post_poll(post: dict) -> dict:
    poll = post.get("poll")
    if isinstance(poll, dict) and poll.get("question") and poll.get("option_a") and poll.get("option_b"):
        return {
            "question": str(poll["question"]).strip(),
            "option_a": str(poll["option_a"]).strip(),
            "option_b": str(poll["option_b"]).strip(),
        }
    norm_cat = config.normalize_category(post.get("category", "kpop"))
    return DEFAULT_POLLS_BY_CATEGORY.get(norm_cat, DEFAULT_POLLS_BY_CATEGORY["kpop"])


STATIC_PAGES = [
    {
        "slug": "about.html",
        "kicker": "MASTHEAD & MISSION",
        "title": "About HALLYUZINE",
        "description": "HALLYUZINE is an independent English-language digital broadsheet covering K-Pop, Korean cinema, and global streaming culture.",
        "body": """
        <p><strong>HALLYUZINE</strong> is an independent English-language digital broadsheet dedicated to K-Pop, Korean cinema, and global streaming culture. Built for international readers across the United States, the United Kingdom, and global fandom communities, we translate fast-moving Seoul cultural moments into sharp, contextual reporting.</p>
        <h2>What We Cover</h2>
        <ul>
          <li><strong>K-POP:</strong> Album comebacks, Billboard and Spotify chart trajectories, stadium world tours, and idol fashion campaigns.</li>
          <li><strong>OTT &amp; FILM:</strong> Netflix, Disney+, and global streaming hits, Korean box-office milestones, festival premieres, and breakout actors.</li>
        </ul>
        <h2>Our Broadsheet Format</h2>
        <p>Every dispatch pairs concise <strong>K-Context</strong> background briefings with data-grounded criticism and live global fandom polls, designed for effortless mobile and desktop reading.</p>
        """
    },
    {
        "slug": "editorial-policy.html",
        "kicker": "STANDARDS & ETHICS",
        "title": "Editorial Policy",
        "description": "How HALLYUZINE sources, fact-checks, curates with AI assistance, and edits K-Pop and Korean cinema coverage.",
        "body": """
        <p>HALLYUZINE is committed to accurate, transparent, and culturally informed journalism for global K-Culture readers across the United States, the United Kingdom, and worldwide fandom communities.</p>
        <h2>Source Attribution &amp; Fact-Checking</h2>
        <p>Every dispatch is grounded in primary press announcements, official chart data (Billboard, Spotify, Korean box office), verified agency statements, and established Korean news desks. We clearly attribute original newsrooms and photo agencies beneath every image and cross-check dates, credits, and figures prior to publication.</p>
        <h2>AI-Assisted Curation &amp; Editorial Oversight</h2>
        <p>To cover fast-moving Seoul cultural moments around the clock, HALLYUZINE utilizes automated trend scouting and AI-assisted drafting tools to synthesize Korean-language sources and global fandom discussions into concise English broadsheet dispatches. All automated workflows operate under strict editorial guardrails—filtering out unverified gossip, enforcing factual briefing sheets, and undergoing ongoing editorial review.</p>
        <h2>Corrections &amp; Updates</h2>
        <p>When factual errors or breaking updates occur—such as revised release dates, chart adjustments, or official agency statements—we update articles promptly. Readers may report corrections through our <a href="/contact.html" style="text-decoration: underline;">Contact</a> page.</p>
        <h2>Editorial Independence</h2>
        <p>Coverage decisions are driven strictly by cultural relevance to international readers. Advertising or affiliate placements never influence our ratings, buzz scores, or editorial commentary.</p>
        """
    },
    {
        "slug": "privacy-policy.html",
        "kicker": "LEGAL & DATA",
        "title": "Privacy Policy",
        "description": "Privacy Policy for HALLYUZINE covering Google AdSense, DoubleClick DART Cookies, GDPR/CCPA rights, and anonymous fandom voting.",
        "body": """
        <p>Your privacy matters to us. This Privacy Policy explains how <strong>HALLYUZINE</strong> (<code>https://hallyuzine.com</code>) collects, uses, and protects information when you visit our website.</p>
        <h2>Google AdSense &amp; DoubleClick DART Cookie</h2>
        <p>We use third-party advertising companies, including <strong>Google AdSense</strong>, to serve ads when you visit our website. Google uses cookies—including the <strong>DoubleClick DART cookie</strong>—to serve ads based on your prior visits to this website or other websites on the Internet. Users may opt out of personalized advertising by visiting <a href="https://adssettings.google.com" target="_blank" rel="noopener noreferrer" style="text-decoration: underline;">Google Ads Settings</a> or <a href="https://www.aboutads.info" target="_blank" rel="noopener noreferrer" style="text-decoration: underline;">aboutads.info</a>.</p>
        <h2>GDPR &amp; CCPA Privacy Rights</h2>
        <p>Depending on your region (including the European Economic Area under <strong>GDPR</strong> and California under <strong>CCPA</strong>), you have the right to request access to, correction of, or deletion of personal data, and to opt out of personalized advertising cookies via your browser settings or consent controls.</p>
        <h2>Anonymous Fandom Voting</h2>
        <p>To prevent duplicate ballot stuffing in our live polls, we store a random anonymous token in your browser's <code>localStorage</code> and combine it with a one-way cryptographic hash (SHA-256) of your connection IP address on Cloudflare Workers KV. Voting records expire automatically after 24 hours and are never used to identify individuals.</p>
        <h2>Contact Regarding Privacy</h2>
        <p>For GDPR/CCPA data inquiries or removal requests, contact us at <code>hallyuzine@gmail.com</code> or via our <a href="/contact.html" style="text-decoration: underline;">Contact Us</a> page.</p>
        """
    },
    {
        "slug": "contact.html",
        "kicker": "NEWSROOM DESK",
        "title": "Contact Us",
        "description": "Contact the HALLYUZINE Seoul Desk for news tips, DMCA/copyright takedown requests, corrections, and press inquiries.",
        "body": """
        <p>We welcome reader news tips, press releases, screening invitations, factual corrections, and partnership inquiries from labels, studios, PR agencies, and global fans.</p>
        <h2>Direct Contact</h2>
        <ul>
          <li><strong>Editorial, Press &amp; Advertising:</strong> <a href="mailto:hallyuzine@gmail.com" style="text-decoration: underline;"><code>hallyuzine@gmail.com</code></a></li>
          <li><strong>Website:</strong> <a href="https://hallyuzine.com" style="text-decoration: underline;">https://hallyuzine.com</a></li>
        </ul>
        <h2>Copyright &amp; Image Takedown (DMCA)</h2>
        <p>HALLYUZINE respects intellectual property rights and credits Wikimedia Commons authors, press agencies, and photographers on every image. If you are a rights holder and believe an image or excerpt requires updated attribution or immediate removal, email <code>hallyuzine@gmail.com</code> with the article URL and proof of ownership—we process verified takedown requests promptly.</p>
        """
    },
]


def render_past_faceoff_archive() -> str:
    seed_past = [
        {
            "round": "2026-W49-R1",
            "question": "Which year-end chart milestone shocked global fans most?",
            "opt_a": "Stray Kids Top Billboard Album Sales",
            "pct_a": 58,
            "opt_b": "ILLIT's YouTube Year-End Dominance",
            "pct_b": 42,
        },
        {
            "round": "2026-W48-R2",
            "question": "Which Seoul headline defined the weekend conversation?",
            "opt_a": "Blue Dragon Film Awards Acting Sweep",
            "pct_a": 54,
            "opt_b": "Aespa Karina's High-Fashion Bob",
            "pct_b": 46,
        },
    ]
    past_items = load_json("past_debates.json", seed_past)[:2]
    if not past_items:
        past_items = seed_past

    blocks = []
    for item in past_items:
        a_win = item["pct_a"] >= item["pct_b"]
        win_a_badge = '<span class="past-winner-badge">WINNER</span>' if a_win else ""
        win_b_badge = '<span class="past-winner-badge">WINNER</span>' if not a_win else ""
        blocks.append(f"""
        <div class="past-round-item">
          <div class="past-round-q">{item['question']}</div>
          <div class="past-opt-row">
            <div class="past-opt-top">
              <span>{item['opt_a']}{win_a_badge}</span>
              <span>{item['pct_a']}%</span>
            </div>
            <div class="past-bar-track"><div class="past-bar-fill {'past-bar-fill--win' if a_win else ''}" style="width: {item['pct_a']}%"></div></div>
          </div>
          <div class="past-opt-row">
            <div class="past-opt-top">
              <span>{item['opt_b']}{win_b_badge}</span>
              <span>{item['pct_b']}%</span>
            </div>
            <div class="past-bar-track"><div class="past-bar-fill {'past-bar-fill--win' if not a_win else ''}" style="width: {item['pct_b']}%"></div></div>
          </div>
        </div>
        """)

    latest = past_items[0]
    top_winner = latest["opt_a"] if latest["pct_a"] >= latest["pct_b"] else latest["opt_b"]
    top_pct = max(latest["pct_a"], latest["pct_b"])

    return f"""
    <section class="past-archive-desktop" aria-label="Past Face-Off Results">
      <div class="past-archive-head">
        <span class="past-archive-kicker">PAST FACE-OFF RESULTS</span>
        <span class="past-archive-sub">ARCHIVE</span>
      </div>
      {''.join(blocks)}
    </section>
    <div class="past-archive-mobile-ticker" aria-label="Last Face-Off Winner">
      <span class="past-winner-badge" style="margin-left:0;">LAST WINNER</span>
      <span class="past-ticker-text">{top_winner} ({top_pct}%)</span>
    </div>
    """


def render_sidebar_editorial_slot(posts: list[dict]) -> str:
    if not posts:
        return ""
    cover = max(posts, key=lambda p: (int(p.get("buzz_score", 0)), p.get("published_iso", "")))
    return f"""
    <div class="sidebar-sticky-slot">
      <!-- ADSENSE_SIDEBAR_SLOT -->
      <a href="{cover['slug']}" class="editorial-cover-card" aria-label="Editor's Cover Story">
        <div class="editorial-cover-media">
          <img src="{cover['image_url']}" alt="{cover['title']}" loading="lazy" />
          <span class="editorial-cover-badge">EDITOR'S COVER STORY</span>
        </div>
        <div class="editorial-cover-body">
          <div class="editorial-cover-meta">{cover['category_label']} &bull; BUZZ {cover.get('buzz_score', 95)}</div>
          <h3 class="editorial-cover-title">{cover['title']}</h3>
          <div class="editorial-cover-cta">READ COVER STORY &rarr;</div>
        </div>
      </a>
    </div>
    """


def render_lead_story(p: dict) -> str:
    return f"""
    <article class="lead-story">
      <div class="lead-text">
        <div class="lead-meta-row">
          <span class="rank-pill">#01 TOP BUZZ</span>
          <span class="cat-tag">{p['category_label']} • <span class="buzz-score">SCORE {p.get('buzz_score', 96)}</span></span>
          <span class="lead-date">{p['published_display']}</span>
        </div>
        <a href="{p['slug']}" class="lead-link">
          <h1 class="lead-title">{p['title']}</h1>
          <p class="lead-deck">{p['subtitle']}</p>
        </a>
      </div>
      <a href="{p['slug']}" class="lead-media-link">
        <div class="lead-media">
          <img src="{p['image_url']}" alt="{p['title']}" class="js-lead-img" />
        </div>
      </a>
    </article>
    """


SEED_STARS_CATALOG = [
    {
        "slug": "bts",
        "name": "BTS",
        "agency": "HYBE / BIGHIT MUSIC",
        "field": "K-POP STARS",
        "keywords": ["bts", "jung kook", "jungkook", "jimin", "suga", "v ", "rm ", "jin ", "j-hope", "arirang"],
        "bio": (
            "<p>BTS is the defining seven-member South Korean boy band under BIGHIT MUSIC (HYBE), widely credited with transforming K-Pop from a regional phenomenon into a permanent pillar of the global music industry. Since debuting in 2013, RM, Jin, Suga, j-hope, Jimin, V, and Jung Kook have shattered Billboard Hot 100 and Billboard 200 records while building one of the most mobilized international fanbases in modern pop history, ARMY.</p>"
            "<p>Across both full-group stadium tours and chart-topping solo eras, BTS has consistently bridged Korean lyricism, hip-hop production, and cinematic world-building. Their global tours—including the record-shattering 'Arirang' run—routinely rank among the highest-grossing live engagements worldwide, turning host cities into immersive cultural festivals.</p>"
            "<p>Beyond music sales and streaming milestones, the group's cultural footprint spans luxury fashion ambassadorships, art collaborations, and international diplomacy. HALLYUZINE's Seoul Desk tracks every chart milestone, solo release, and stadium tour update shaping BTS's ongoing global chapter.</p>"
        ),
    },
    {
        "slug": "seventeen",
        "name": "SEVENTEEN",
        "agency": "HYBE / PLEDIS Entertainment",
        "field": "K-POP STARS",
        "keywords": ["seventeen", "mingyu", "hoshi", "woozi", "scoups", "jeonghan", "wonwoo", "dk ", "seungkwan"],
        "bio": (
            "<p>SEVENTEEN is a 13-member self-producing K-Pop powerhouse under PLEDIS Entertainment (HYBE), organized into three specialized units—Hip-Hop, Vocal, and Performance. Debuting in 2015, the group earned international acclaim for writing, composing, and choreographing their own catalog while maintaining razor-sharp synchronized stagecraft.</p>"
            "<p>In recent years, SEVENTEEN has surged into the upper echelon of global album sellers, setting historic first-week physical sales records and headlining major stadiums across Asia, North America, and Europe. Individual members such as Mingyu, Woozi, and Hoshi have simultaneously expanded the group's reach through solo releases, luxury fashion campaigns, and global festival appearances.</p>"
            "<p>Backed by their dedicated fandom CARAT, SEVENTEEN continues to balance high-energy pop anthems with intimate unit experiments. Explore all HALLYUZINE dispatches covering SEVENTEEN's comebacks, solo projects, and world tour milestones below.</p>"
        ),
    },
    {
        "slug": "blackpink",
        "name": "BLACKPINK",
        "agency": "YG Entertainment / Solo Labels",
        "field": "K-POP STARS",
        "keywords": ["blackpink", "rosé", "rose", "jennie", "lisa", "jisoo", "apt."],
        "bio": (
            "<p>BLACKPINK—comprising Jisoo, Jennie, Rosé, and Lisa—stands as the most globally recognizable K-Pop girl group of the streaming era. Debuting under YG Entertainment in 2016, the quartet pioneered a high-fashion, hip-hop-inflected pop identity that broke YouTube subscriber records and made them the first Korean act to headline Coachella.</p>"
            "<p>While maintaining group activities under YG Entertainment, each member has launched independent solo ventures that dominate Western pop charts, Grammy conversations, and Paris Fashion Week front rows. From Rosé's record-breaking global collaborations to Jennie, Lisa, and Jisoo's solo music and acting expansions, BLACKPINK's influence spans music, cinema, and luxury culture.</p>"
            "<p>HALLYUZINE follows BLACKPINK's group reunions, solo chart breakthroughs, and global fashion milestones from Seoul to Los Angeles and Paris.</p>"
        ),
    },
    {
        "slug": "jeon-do-yeon",
        "name": "Jeon Do-yeon",
        "agency": "Management SOOP",
        "field": "MOVIE & OTT ACTORS",
        "keywords": ["jeon do-yeon", "possible love", "kill boksoon", "blue dragon"],
        "bio": (
            "<p>Jeon Do-yeon is one of South Korea's most revered screen actors, celebrated internationally ever since winning Best Actress at the Cannes Film Festival for Lee Chang-dong's 'Secret Sunshine.' Known in Seoul as the 'Queen of Cannes,' she has spent over three decades anchoring both arthouse landmarks and global streaming hits.</p>"
            "<p>From Netflix's stylized action hit 'Kill Boksoon' to her critically acclaimed reunions with auteur directors—including 'Possible Love' and major Blue Dragon and New York Film Critics Circle honors—Jeon brings unmatched emotional precision to every genre she touches.</p>"
            "<p>As Korean cinema and OTT originals reach wider English-speaking audiences, Jeon Do-yeon remains a vital bridge between Korea's golden auteur tradition and the global streaming age. Browse HALLYUZINE's latest coverage of her awards, premieres, and upcoming projects below.</p>"
        ),
    },
    {
        "slug": "song-hye-kyo",
        "name": "Song Hye-kyo",
        "agency": "UAA (United Artists Agency)",
        "field": "MOVIE & OTT ACTORS",
        "keywords": ["song hye-kyo", "tantara", "the glory", "dark nuns"],
        "bio": (
            "<p>Song Hye-kyo is an iconic South Korean actor whose career has shaped multiple generations of the Korean Wave across Asia and the Western streaming market. After defining classic K-Drama melodrama with 'Autumn in My Heart,' 'Full House,' and 'Descendants of the Sun,' she reinvented her screen persona with Netflix's global smash thriller 'The Glory.'</p>"
            "<p>Her willingness to embrace darker, psychologically complex roles—continuing through high-profile Netflix period drama 'Tantara' alongside Gong Yoo—has cemented her reputation as a prestige powerhouse capable of driving worldwide viewership charts on day one.</p>"
            "<p>Equally influential in global luxury fashion as a longtime house ambassador, Song Hye-kyo remains one of Seoul's most closely watched screen figures. Read all HALLYUZINE features on her streaming releases and red-carpet appearances below.</p>"
        ),
    },
]


def _match_star_posts(star: dict, posts: list[dict]) -> list[dict]:
    kws = [k.lower() for k in star.get("keywords", [star["name"].lower()])]
    matched = []
    for p in posts:
        hay = f"{p.get('title', '')} {p.get('subtitle', '')} {p.get('raw_title', '')}".lower()
        if any(kw in hay for kw in kws):
            matched.append(p)
    return matched


def sync_stars_archive(posts: list[dict], now_kst: datetime, allow_new_stars: bool = False) -> list[dict]:
    """기존 스타 목록 유지 + allow_new_stars=True(매일 09:00 KST 전용 실행)일 때만 하루 최대 2명 신규 생성."""
    today_str = now_kst.strftime("%Y-%m-%d")
    stars = load_json(config.STARS_META_PATH, [])
    existing_slugs = {s["slug"] for s in stars}

    if allow_new_stars or len(stars) == 0:
        created_today = sum(1 for s in stars if s.get("created_date") == today_str)
        is_initial_seed = len(stars) == 0
        limit = 5 if is_initial_seed else config.MAX_NEW_STARS_PER_DAY

        for seed in SEED_STARS_CATALOG:
            if seed["slug"] in existing_slugs:
                continue
            if not is_initial_seed and created_today >= limit:
                break
            rel_posts = _match_star_posts(seed, posts)
            valid_img_post = next((p for p in rel_posts if p.get("image_url") and not _is_default_img(p["image_url"])), None)
            if not valid_img_post:
                continue
            if not is_initial_seed and len(rel_posts) < 2 and int(valid_img_post.get("buzz_score", 0)) < 92:
                continue
            stars.append({
                "slug": seed["slug"],
                "name": seed["name"],
                "agency": seed["agency"],
                "field": seed["field"],
                "keywords": seed["keywords"],
                "bio": seed["bio"],
                "image_url": valid_img_post["image_url"],
                "image_credit": valid_img_post.get("image_credit", "Photo: Editorial Press"),
                "created_date": today_str,
            })
            existing_slugs.add(seed["slug"])
            created_today += 1
            if is_initial_seed and len(stars) >= 5:
                break

    # 모든 스타의 관련 기사에서 검증된 실제 보도사진 최대 3장 자동 보강 (로컬 파일이 있으면 로컬 최우선 유지)
    for s in stars:
        rel_posts = _match_star_posts(s, posts)
        auto_subs = []
        seen_u = {s.get("image_url", "").split("?")[0]}
        for rp in rel_posts:
            u = rp.get("image_url", "")
            if not u or _is_default_img(u):
                continue
            k = u.split("?")[0]
            if k not in seen_u:
                seen_u.add(k)
                auto_subs.append({"url": u, "caption": rp.get("image_credit", "Photo: Editorial Press")})
            if len(auto_subs) >= 3:
                break
        s["auto_sub_images"] = auto_subs

    save_json(config.STARS_META_PATH, stars)
    return stars


STAR_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def find_local_star_image(base_name: str) -> str | None:
    """assets/stars/ 폴더에서 base_name + (.jpg/.jpeg/.png/.webp) 실제 파일 탐색."""
    stars_assets_dir = os.path.join("assets", "stars")
    if not os.path.isdir(stars_assets_dir):
        return None
    for ext in STAR_IMAGE_EXTS:
        fname = f"{base_name}{ext}"
        if os.path.isfile(os.path.join(stars_assets_dir, fname)):
            return f"/assets/stars/{fname}"
    return None


def resolve_star_main_image(star: dict) -> tuple[str, str]:
    """로컬 assets/stars/{slug}.(jpg|png|webp) 최우선, 없으면 stars_meta.json 폴백."""
    local_url = find_local_star_image(star["slug"])
    if local_url:
        return local_url, "Photo: Official Agency Archive"
    return star["image_url"], star.get("image_credit", "Photo: Editorial Press")


def inject_star_sub_images(bio_html: str, slug: str, star_name: str, auto_sub_images: list[dict] | None = None) -> str:
    """
    로컬 assets/stars/{slug}-1 ~ {slug}-5가 있으면 최우선 표출,
    없으면 관련 기사에서 자동 수집한 보도사진(auto_sub_images, 최대 3장)을 단락(</p>) 뒤에 표출.
    """
    auto_list = auto_sub_images or []
    resolved_subs: list[tuple[str, str]] = []
    for idx in range(1, 6):
        found = find_local_star_image(f"{slug}-{idx}")
        if found:
            resolved_subs.append((found, "Photo: Official Agency Archive"))
        elif idx - 1 < len(auto_list):
            item = auto_list[idx - 1]
            resolved_subs.append((item["url"], item.get("caption", "Photo: Editorial Press")))
    if not resolved_subs:
        return bio_html

    def make_sub_fig(img_url: str, caption: str) -> str:
        return (
            f'\n<figure class="article-inline-media">'
            f'<img src="{img_url}" alt="{star_name}" loading="lazy" '
            f'onerror="this.closest(\'figure\').style.display=\'none\'" />'
            f'<figcaption><span class="fig-caption-text">{caption}</span></figcaption>'
            f'</figure>\n'
        )

    p_ends = list(re.finditer(r"</p>", bio_html, re.IGNORECASE))
    in_body_count = min(len(p_ends), len(resolved_subs))
    result = bio_html
    for match, (img_u, cap) in reversed(list(zip(p_ends[:in_body_count], resolved_subs[:in_body_count]))):
        pos = match.end()
        result = result[:pos] + make_sub_fig(img_u, cap) + result[pos:]

    for extra_u, extra_cap in resolved_subs[in_body_count:]:
        result += make_sub_fig(extra_u, extra_cap)

    return result


def render_featured_talent_box(post: dict, stars: list[dict]) -> str:
    hay = f"{post.get('title', '')} {post.get('subtitle', '')} {post.get('raw_title', '')}".lower()
    matched = []
    for s in stars:
        if any(kw.lower() in hay for kw in s.get("keywords", [s["name"]])):
            matched.append(s)
    if not matched:
        return ""
    cards_list = []
    for s in matched[:2]:
        main_img, _ = resolve_star_main_image(s)
        cards_list.append(f"""
        <a href="/stars/{s['slug']}.html" class="featured-talent-card">
          <div class="featured-talent-thumb">
            <img src="{main_img}" alt="{s['name']}" loading="lazy" />
          </div>
          <div>
            <h4 class="featured-talent-name">{s['name']}</h4>
            <div class="featured-talent-meta">{s['agency']} &bull; {s['field']}</div>
          </div>
          <span class="featured-talent-cta">VIEW PROFILE &rarr;</span>
        </a>
        """)
    cards = "\n".join(cards_list)
    return f"""
    <section class="featured-talent-box" aria-label="Featured Talent">
      <div class="featured-talent-kicker">FEATURED TALENT</div>
      <div class="featured-talent-list">
        {cards}
      </div>
    </section>
    """


def build_stars_pages(stars: list[dict], posts: list[dict], issue_date_str: str, current_year: str) -> list[str]:
    stars_dir = os.path.join(config.OUTPUT_DIR, "stars")
    os.makedirs(stars_dir, exist_ok=True)
    sitemap_paths = ["stars/index.html"]

    # 1. 허브 페이지 (/stars/index.html)
    hub_cards = []
    for s in stars:
        rel_cnt = len(_match_star_posts(s, posts))
        main_img, _ = resolve_star_main_image(s)
        hub_cards.append(f"""
        <a href="/stars/{s['slug']}.html" class="star-hub-card">
          <div class="star-hub-thumb">
            <img src="{main_img}" alt="{s['name']}" loading="lazy" />
          </div>
          <div class="star-hub-body">
            <span class="cat-tag">{s['field']}</span>
            <h2 class="cat-card-title" style="margin-top:0.35rem;">{s['name']}</h2>
            <p class="cat-card-excerpt" style="margin-bottom:0.65rem;">{s['agency']}</p>
            <div class="cat-card-date">{rel_cnt} RELATED STORIES &rarr;</div>
          </div>
        </a>
        """)

    first_star_img = resolve_star_main_image(stars[0])[0] if stars else f"{config.SITE_URL}/assets/logo.png"
    hub_header = render_header(
        page_title=f"Stars & Agencies — {config.SITE_NAME}",
        meta_desc="Curated profiles of leading K-Pop stars, global Korean actors, and entertainment agencies.",
        canonical_url=f"{config.SITE_URL}/stars/index.html",
        og_type="website",
        og_image=first_star_img,
        active_nav="stars",
        issue_date=issue_date_str,
    )
    hub_html = f"""{hub_header}
<main class="container">
  <section class="cat-header" style="padding:2rem 1.25rem;border-bottom:var(--border-thick);background:var(--paper-card);">
    <div style="font-size:0.7rem;font-weight:800;letter-spacing:0.14em;color:var(--accent-red);margin-bottom:0.4rem;">TALENT DIRECTORY</div>
    <h1 style="font-family:var(--font-serif);font-size:clamp(1.85rem,4vw,2.75rem);font-weight:900;margin:0 0 0.5rem 0;">STARS &amp; AGENCIES</h1>
    <p style="font-size:0.92rem;color:var(--ink-muted);max-width:640px;margin:0;">Profiles of K-Pop icons, global Korean actors, and major Seoul entertainment houses, updated with every HALLYUZINE dispatch.</p>
  </section>
  <section class="stars-hub-grid">
    {''.join(hub_cards)}
  </section>
</main>
{render_footer(current_year)}
"""
    with open(os.path.join(stars_dir, "index.html"), "w", encoding="utf-8") as f:
        f.write(hub_html)

    # 2. 개별 스타 프로필 페이지 (/stars/{slug}.html)
    for s in stars:
        rel_posts = _match_star_posts(s, posts)
        main_img, main_credit = resolve_star_main_image(s)
        enriched_bio = inject_star_sub_images(s["bio"], s["slug"], s["name"], s.get("auto_sub_images"))
        rel_cards = "\n".join([
            f"""
            <a href="/{p['slug']}" class="rank-row" style="display:grid;grid-template-columns:108px 1fr;gap:1rem;align-items:center;padding:1rem 1.25rem;border-bottom:var(--border-thin);">
              <div style="aspect-ratio:4/3;overflow:hidden;border:var(--border-thin);background:#111;">
                <img src="{p['image_url']}" alt="{p['title']}" style="width:100%;height:100%;object-fit:cover;" loading="lazy" />
              </div>
              <div>
                <div style="font-size:0.68rem;font-weight:800;color:var(--accent-red);letter-spacing:0.08em;margin-bottom:0.25rem;">{p['category_label']} &bull; BUZZ {p.get('buzz_score', 88)} &bull; {p['published_display']}</div>
                <h3 style="font-family:var(--font-serif);font-size:1.08rem;font-weight:700;line-height:1.3;margin:0;">{p['title']}</h3>
              </div>
            </a>
            """
            for p in rel_posts
        ])

        p_header = render_header(
            page_title=f"{s['name']} Profile & News — {config.SITE_NAME}",
            meta_desc=f"{s['name']} ({s['agency']}) profile, career highlights, and latest HALLYUZINE coverage.",
            canonical_url=f"{config.SITE_URL}/stars/{s['slug']}.html",
            og_type="profile",
            og_image=main_img if main_img.startswith("http") else f"{config.SITE_URL}{main_img}",
            active_nav="stars",
            issue_date=issue_date_str,
        )
        profile_html = f"""{p_header}
<main class="container">
  <section class="star-profile-hero">
    <figure class="star-profile-photo">
      <img src="{main_img}" alt="{s['name']}" />
      <figcaption>{main_credit}</figcaption>
    </figure>
    <div class="star-profile-bio">
      <span class="cat-tag">{s['field']} &bull; {s['agency']}</span>
      <h1 style="font-family:var(--font-serif);font-size:clamp(2rem,4vw,3rem);font-weight:900;line-height:1.12;margin:0.4rem 0 1.1rem 0;">{s['name']}</h1>
      {enriched_bio}
    </div>
  </section>
  <section aria-label="Related Stories">
    <div style="padding:0.85rem 1.25rem;border-bottom:var(--border-thin);background:var(--paper-card);display:flex;justify-content:space-between;align-items:center;">
      <h2 style="font-family:var(--font-serif);font-size:1rem;font-weight:900;letter-spacing:0.08em;text-transform:uppercase;margin:0;">RELATED STORIES ({len(rel_posts)})</h2>
      <a href="/stars/index.html" style="font-size:0.7rem;font-weight:800;letter-spacing:0.08em;color:var(--accent-red);">&larr; ALL STARS</a>
    </div>
    {rel_cards}
  </section>
</main>
{render_footer(current_year)}
"""
        with open(os.path.join(stars_dir, f"{s['slug']}.html"), "w", encoding="utf-8") as f:
            f.write(profile_html)
        sitemap_paths.append(f"stars/{s['slug']}.html")

    return sitemap_paths


def build_static_pages(issue_date_str: str, current_year: str, og_image: str) -> list[str]:
    slugs = []
    for sp in STATIC_PAGES:
        canonical = f"{config.SITE_URL}/{sp['slug']}"
        header_html = render_header(
            page_title=f"{sp['title']} — {config.SITE_NAME}",
            meta_desc=sp["description"],
            canonical_url=canonical,
            og_type="website",
            og_image=og_image,
            active_nav="",
            issue_date=issue_date_str,
        )
        footer_html = render_footer(current_year)
        page_html = f"""{header_html}
<main class="container">
  <article class="static-page">
    <div class="static-page-kicker">{sp['kicker']}</div>
    <h1>{sp['title']}</h1>
    {sp['body']}
  </article>
</main>
{footer_html}
"""
        with open(os.path.join(config.OUTPUT_DIR, sp["slug"]), "w", encoding="utf-8") as f:
            f.write(page_html)
        slugs.append(sp["slug"])
    return slugs


def render_clash_widget(debate: dict, variant: str = "main") -> str:
    round_key = debate.get("week_key", "2026-W49-R2")
    poll_id = f"faceoff-{round_key}"
    is_sidebar = variant == "sidebar"
    wrap_cls = "debate-dark-box debate-dark-box--sidebar" if is_sidebar else "debate-dark-box debate-dark-box--main"
    q_esc = debate["question"].replace('"', "&quot;")
    a_esc = debate["option_a_label"].replace('"', "&quot;")
    b_esc = debate["option_b_label"].replace('"', "&quot;")
    return f"""
    <section class="{wrap_cls} js-live-poll" data-poll-id="{poll_id}" data-poll-type="debate" data-question="{q_esc}" aria-label="K-Culture Face-Off">
      <div class="debate-dark-head">
        <div class="debate-dark-meta">
          <span class="debate-dark-kicker">K-CULTURE FACE-OFF</span>
          <span class="debate-dark-week">{round_key}</span>
        </div>
        <span class="clash-neck-badge js-neck-badge" hidden>NECK AND NECK</span>
      </div>
      <div class="debate-schedule-note">BI-WEEKLY FACE-OFF &bull; UPDATES MON &amp; THU</div>
      <h2 class="debate-dark-question">{debate['question']}</h2>
      <div class="debate-dark-grid">
        <div class="debate-dark-card-wrap">
          <button type="button" class="debate-dark-card js-vote-btn" data-choice="A" data-label="{a_esc}">
            <div class="debate-dark-thumb">
              <img src="{debate['option_a_img']}" alt="{a_esc}" loading="lazy" />
              <span class="debate-dark-badge">PICK A</span>
            </div>
            <div class="debate-dark-info">
              <div class="debate-dark-title">{debate['option_a_label']}</div>
              <div class="debate-dark-sub">{debate['option_a_sub']}</div>
              <div class="debate-dark-bar-track"><div class="debate-dark-bar-fill js-bar-a" style="width: 50%"></div></div>
              <div class="debate-dark-pct js-pct-a">50%</div>
            </div>
          </button>
          <a href="{debate.get('option_a_slug', 'index.html')}" class="debate-read-link">Read Story &rarr;</a>
        </div>

        <div class="debate-dark-card-wrap">
          <button type="button" class="debate-dark-card js-vote-btn" data-choice="B" data-label="{b_esc}">
            <div class="debate-dark-thumb">
              <img src="{debate['option_b_img']}" alt="{b_esc}" loading="lazy" />
              <span class="debate-dark-badge">PICK B</span>
            </div>
            <div class="debate-dark-info">
              <div class="debate-dark-title">{debate['option_b_label']}</div>
              <div class="debate-dark-sub">{debate['option_b_sub']}</div>
              <div class="debate-dark-bar-track"><div class="debate-dark-bar-fill js-bar-b" style="width: 50%"></div></div>
              <div class="debate-dark-pct js-pct-b">50%</div>
            </div>
          </button>
          <a href="{debate.get('option_b_slug', 'index.html')}" class="debate-read-link">Read Story &rarr;</a>
        </div>
      </div>
      <div class="debate-dark-foot">
        <span class="js-total-votes">0 LIVE VOTES</span>
        <span class="js-vote-status">TAP TO VOTE</span>
      </div>
      <div class="poll-boost-wrap js-boost-wrap" hidden>
        <button type="button" class="poll-boost-btn js-boost-btn">Copy Share Link (+3 Power Vote)</button>
      </div>
    </section>
    """


def render_article_poll_widget(post: dict) -> str:
    poll = get_post_poll(post)
    poll_id = post["slug"].replace(".html", "")
    q_esc = poll["question"].replace('"', "&quot;")
    a_esc = poll["option_a"].replace('"', "&quot;")
    b_esc = poll["option_b"].replace('"', "&quot;")
    return f"""
    <section class="article-poll-box js-live-poll" data-poll-id="{poll_id}" data-poll-type="article" data-question="{q_esc}" aria-label="Live Fandom Poll">
      <div class="article-poll-head">
        <span class="article-poll-kicker">LIVE FANDOM POLL</span>
        <span class="clash-neck-badge js-neck-badge" hidden>NECK AND NECK</span>
      </div>
      <h3 class="article-poll-question">{poll['question']}</h3>
      <div class="article-poll-options">
        <button type="button" class="poll-choice-btn js-vote-btn" data-choice="A" data-label="{a_esc}">
          <div class="poll-choice-row">
            <span class="poll-choice-label"><span class="poll-letter">A</span> {poll['option_a']}</span>
            <span class="poll-choice-pct js-pct-a"></span>
          </div>
          <div class="poll-gauge-track"><div class="poll-gauge-fill js-bar-a" style="width: 0%"></div></div>
        </button>
        <button type="button" class="poll-choice-btn js-vote-btn" data-choice="B" data-label="{b_esc}">
          <div class="poll-choice-row">
            <span class="poll-choice-label"><span class="poll-letter">B</span> {poll['option_b']}</span>
            <span class="poll-choice-pct js-pct-b"></span>
          </div>
          <div class="poll-gauge-track"><div class="poll-gauge-fill poll-gauge-fill--b js-bar-b" style="width: 0%"></div></div>
        </button>
      </div>
      <div class="article-poll-foot">
        <span class="js-total-votes">0 LIVE VOTES</span>
        <span class="poll-status js-vote-status">CAST YOUR VOTE</span>
      </div>
      <div class="poll-boost-wrap js-boost-wrap" hidden>
        <button type="button" class="poll-boost-btn js-boost-btn">Copy Share Link (+3 Power Vote)</button>
      </div>
    </section>
    """


def download_article_image_locally(url: str, slug_base: str, idx: int = 0) -> str:
    """외부 보도사진을 assets/articles/{slug}.jpg 로 로컬 다운로드 저장해 깨짐·중복 방지."""
    if not url:
        return ""
    if url.startswith("/assets/"):
        return url
    out_dir = os.path.join("assets", "articles")
    os.makedirs(out_dir, exist_ok=True)
    suffix = "" if idx == 0 else f"-{idx + 1}"
    fname = f"{slug_base[:60]}{suffix}.jpg"
    fpath = os.path.join(out_dir, fname)
    try:
        import urllib.request
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT) as resp:
            if getattr(resp, "status", 200) == 200:
                data = resp.read(3_500_000)
                if len(data) >= 8_000:
                    with open(fpath, "wb") as f:
                        f.write(data)
                    return f"/assets/articles/{fname}"
    except Exception as e:
        print(f"[Builder] 로컬 이미지 저장 폴백 ({url[:60]}): {e}", flush=True)
    return url


def localize_images_list(images_list: list[dict], slug_base: str) -> list[dict]:
    localized = []
    for idx, it in enumerate(images_list[:3]):
        u = it["url"] if isinstance(it, dict) else str(it)
        cap = it.get("caption", "Photo: Editorial Press") if isinstance(it, dict) else "Photo: Editorial Press"
        local_u = download_article_image_locally(u, slug_base, idx=idx)
        localized.append({"url": local_u, "caption": cap})
    return localized


def publish_scheduled_columns(posts: list[dict], existing_urls: set, now_kst: datetime) -> int:
    """scheduled_columns/ 내 publish_at <= 현재 시각인 미발행 기획 칼럼을 정식 기사로 자동 발행."""
    sched_dir = "scheduled_columns"
    if not os.path.isdir(sched_dir):
        return 0
    published_cnt = 0
    for fname in sorted(os.listdir(sched_dir)):
        if not fname.endswith(".json"):
            continue
        fpath = os.path.join(sched_dir, fname)
        col = load_json(fpath, {})
        if not col or col.get("published") is True:
            continue
        pub_at_str = col.get("publish_at", "")
        try:
            pub_dt = datetime.fromisoformat(pub_at_str)
            if pub_dt.tzinfo is None:
                pub_dt = pub_dt.replace(tzinfo=KST)
        except Exception:
            continue
        if pub_dt > now_kst:
            continue

        src_url = col.get("source_url", f"https://hallyuzine.com/editorial/{fname}")
        if src_url in existing_urls:
            col["published"] = True
            save_json(fpath, col)
            continue

        cat_key = config.normalize_category(col.get("category", "kpop"))
        cat_info = config.CATEGORIES[cat_key]
        date_prefix = now_kst.strftime("%Y%m%d")
        slug_base = f"{date_prefix}-{slugify(col['title'])}"
        slug = f"{slug_base}.html"
        images_list = localize_images_list(col.get("images") or [], slug_base)
        image_urls = [it["url"] for it in images_list[:3]]
        hero_caption = images_list[0].get("caption", "Photo: HALLYUZINE Editorial Desk") if images_list else ""

        post_record = {
            "slug": slug,
            "category": cat_key,
            "category_label": cat_info["label"],
            "category_slug": cat_info["slug"],
            "raw_title": col["title"],
            "title": col["title"],
            "subtitle": col.get("subtitle", ""),
            "buzz_score": int(col.get("buzz_score", 94)),
            "dossier_facts": col.get("dossier_facts", []),
            "body_html": col["body_html"],
            "images": images_list[:3],
            "image_url": image_urls[0] if image_urls else "",
            "image_urls": image_urls,
            "photo_caption": "",
            "poll": col.get("poll") or get_post_poll({"category": cat_key}),
            "source_name": col.get("source_name", "HALLYUZINE Editorial Desk"),
            "image_credit": hero_caption,
            "source_url": src_url,
            "published_iso": now_kst.isoformat(),
            "published_display": now_kst.strftime("%b %d, %Y").upper(),
        }
        posts.insert(0, post_record)
        existing_urls.add(src_url)
        col["published"] = True
        save_json(fpath, col)
        published_cnt += 1
        print(f"[Scheduled] 기획 칼럼 자동 발행 완료 [{cat_key.upper()}]: {col['title']}", flush=True)

    return published_cnt


def build_site(allow_new_stars: bool = False) -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY 환경변수가 설정되지 않았습니다.")

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=30000),
    )
    posts = load_json(config.POSTS_META_PATH, [])
    # 기존 레거시 카테고리(music/style/culture)를 2대 핵심 카테고리(kpop/ott)로 정규화
    for p in posts:
        norm_cat = config.normalize_category(p.get("category", "kpop"))
        p["category"] = norm_cat
        p["category_label"] = config.CATEGORIES[norm_cat]["label"]
        p["category_slug"] = config.CATEGORIES[norm_cat]["slug"]

    existing_urls = {p["source_url"] for p in posts}
    existing_titles = [p.get("raw_title", p["title"]) for p in posts]

    now_kst = datetime.now(KST)
    issue_date_str = now_kst.strftime("%A, %B %d, %Y").upper()
    current_year = str(now_kst.year)

    preferred_cats = get_balanced_category_order(posts)
    print(f"[Builder] 카테고리 우선순위 (적은 순): {preferred_cats}", flush=True)

    # 예약된 고밀도 기획 칼럼 자동 발행 체크
    sched_published = publish_scheduled_columns(posts, existing_urls, now_kst)

    # curated_queue.json에서 최고 점수 미발행 원석만 소비 (처리된 항목은 큐에서 제거)
    queue = load_json(config.CURATED_QUEUE_PATH, [])
    queue.sort(key=lambda x: (int(x.get("score", 0)), x.get("collected_at", "")), reverse=True)
    print(f"[Builder] curated_queue 대기 원석 수: {len(queue)}건", flush=True)

    created_count = 0
    remaining_queue = []
    for cand in queue:
        if created_count >= config.ITEMS_PER_RUN:
            remaining_queue.append(cand)
            continue

        if cand.get("source_url") in existing_urls or parser.is_duplicate_topic(cand.get("raw_title", ""), existing_titles):
            continue

        clean_src = parser.clean_source_name(cand.get("source_name", ""))
        # 대표 이미지 1장 이상 확보되면 무조건 통과 (로컬 assets/articles/ 저장)
        images_list = cand.get("images") or []
        if not images_list and cand.get("image_urls"):
            images_list = [{"url": u, "caption": format_photo_caption("", clean_src, "", u)} for u in cand["image_urls"][:3]]
        if not images_list and cand.get("image_url"):
            images_list = [{"url": cand["image_url"], "caption": format_photo_caption("", clean_src, "", cand["image_url"])}]
        if len(images_list) < 1:
            print(f"[Builder] 유효 이미지 0장 스킵: {cand['raw_title']}", flush=True)
            continue

        print(f"[Builder] 영문 기사 변환 시도 ({cand.get('score', 0)}점): {cand['raw_title']}", flush=True)
        ai_data = generate_editorial_article(client, cand)
        if not ai_data:
            time.sleep(2)
            continue

        cat_key = config.normalize_category(ai_data["category"])
        cat_info = config.CATEGORIES[cat_key]
        date_prefix = now_kst.strftime("%Y%m%d")
        slug_base = f"{date_prefix}-{slugify(ai_data['title'])}"
        slug = f"{slug_base}.html"

        images_list = localize_images_list(images_list[:3], slug_base)
        image_urls = [it["url"] for it in images_list[:3]]
        hero_credit = images_list[0].get("caption") or format_photo_caption(ai_data.get("photo_caption", ""), clean_src, "", image_urls[0])
        scene_desc = (ai_data.get("photo_caption") or "").strip()
        if scene_desc and not hero_credit.startswith(scene_desc):
            if scene_desc[-1] not in ".!?":
                scene_desc += "."
            photo_caption_full = f"{scene_desc} ({hero_credit})" if not hero_credit.startswith("(") else f"{scene_desc} {hero_credit}"
        else:
            photo_caption_full = hero_credit

        post_record = {
            "slug": slug,
            "category": cat_key,
            "category_label": cat_info["label"],
            "category_slug": cat_info["slug"],
            "raw_title": cand["raw_title"],
            "title": ai_data["title"],
            "subtitle": ai_data["subtitle"],
            "buzz_score": ai_data.get("buzz_score", 90),
            "dossier_facts": ai_data.get("dossier_facts", []),
            "body_html": ai_data["body_html"],
            "images": images_list[:3],
            "image_url": image_urls[0],
            "image_urls": image_urls[:3],
            "photo_caption": ai_data.get("photo_caption", ""),
            "poll": ai_data.get("poll") or get_post_poll({"category": cat_key}),
            "source_name": clean_src,
            "image_credit": photo_caption_full,
            "source_url": cand["source_url"],
            "published_iso": now_kst.isoformat(),
            "published_display": now_kst.strftime("%b %d, %Y").upper()
        }

        posts.insert(0, post_record)
        existing_urls.add(cand["source_url"])
        existing_titles.insert(0, cand["raw_title"])
        created_count += 1
        time.sleep(1)

    save_json(config.CURATED_QUEUE_PATH, remaining_queue)
    posts = posts[:120]
    save_json(config.POSTS_META_PATH, posts)

    if os.path.exists(config.OUTPUT_DIR):
        shutil.rmtree(config.OUTPUT_DIR)
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    if os.path.isdir("assets"):
        shutil.copytree("assets", os.path.join(config.OUTPUT_DIR, "assets"), dirs_exist_ok=True)
        fav_src = os.path.join("assets", "favicon.png")
        if os.path.exists(fav_src):
            ico_dst = os.path.join(config.OUTPUT_DIR, "favicon.ico")
            try:
                from PIL import Image
                with Image.open(fav_src) as im:
                    im.convert("RGBA").save(ico_dst, format="ICO", sizes=[(16, 16), (32, 32), (48, 48)])
            except ImportError:
                # Pillow 미설치 시 PNG 임베드 ICO 생성 + 루트 favicon.png 폴백 복사
                shutil.copyfile(fav_src, os.path.join(config.OUTPUT_DIR, "favicon.png"))
                with open(fav_src, "rb") as f_in:
                    png_bytes = f_in.read()
                ico_header = b"\x00\x00\x01\x00\x01\x00"
                ico_entry = bytes([0, 0, 0, 0, 1, 0, 32, 0]) + len(png_bytes).to_bytes(4, "little") + (22).to_bytes(4, "little")
                with open(ico_dst, "wb") as f_out:
                    f_out.write(ico_header + ico_entry + png_bytes)

    if not posts:
        print("[Builder] 발행할 기사가 없어 빌드를 종료합니다.", flush=True)
        return

    debate = update_weekly_debate(client, posts, now_kst)
    stars = sync_stars_archive(posts, now_kst, allow_new_stars=allow_new_stars)

    # 1. 개별 기사 상세 페이지(article.html) 빌드
    article_tpl = load_template("article.html")
    for idx, post in enumerate(posts):
        next_post = posts[(idx + 1) % len(posts)]
        related_posts = [p for p in posts if p["slug"] != post["slug"]][:5]

        dossier_items = "\n".join([f"<li>{fact}</li>" for fact in post.get("dossier_facts", [])])
        dossier_html = f"<ul>{dossier_items}</ul>"

        next_card_html = f"""
        <a href="{next_post['slug']}" class="next-issue-block">
          <div class="next-issue-thumb">
            <img src="{next_post['image_url']}" alt="{next_post['title']}" loading="lazy" />
          </div>
          <div>
            <div class="next-issue-kicker">NEXT DISPATCH &rarr; {next_post['category_label']}</div>
            <h3 class="next-issue-title">{next_post['title']}</h3>
          </div>
        </a>
        """

        sidebar_html = "\n".join([
            f"""
            <a href="{rp['slug']}" class="sidebar-item">
              <div class="sidebar-thumb">
                <span class="sidebar-rank-badge">{rank_idx:02d}</span>
                <img src="{rp['image_url']}" alt="{rp['title']}" loading="lazy" />
              </div>
              <div class="sidebar-info">
                <span class="cat-tag">{rp['category_label']} • <span class="buzz-score">BUZZ {rp.get('buzz_score', 88)}</span></span>
                <h3 class="sidebar-item-title">{rp['title']}</h3>
              </div>
            </a>
            """
            for rank_idx, rp in enumerate(related_posts, start=1)
        ])

        json_ld = f"""
        <script type="application/ld+json">
        {{
          "@context": "https://schema.org",
          "@type": "NewsArticle",
          "headline": {json.dumps(post['title'])},
          "description": {json.dumps(post['subtitle'])},
          "image": [{json.dumps(post['image_url'])}],
          "datePublished": "{post['published_iso']}",
          "author": {{"@type": "Organization", "name": "{config.SITE_NAME}"}},
          "publisher": {{
            "@type": "Organization",
            "name": "{config.SITE_NAME}",
            "logo": {{
              "@type": "ImageObject",
              "url": "{config.SITE_URL}/assets/logo.png"
            }}
          }}
        }}
        </script>
        """

        canonical = f"{config.SITE_URL}/{post['slug']}"
        header_html = render_header(
            page_title=f"{post['title']} — {config.SITE_NAME}",
            meta_desc=post["subtitle"],
            canonical_url=canonical,
            og_type="article",
            og_image=post["image_url"],
            active_nav=post["category"],
            issue_date=issue_date_str,
            json_ld=json_ld
        )
        footer_html = render_footer(current_year)

        post_images_list = post.get("images") or [
            {"url": u, "caption": post.get("image_credit", "")}
            for u in (post.get("image_urls") or [post["image_url"]])[:3]
        ]
        hero_image = post_images_list[0]["url"]
        inline_images = post_images_list[1:3]
        gallery_images = []
        caption_text = format_photo_caption(
            post.get("photo_caption", ""),
            post.get("source_name", ""),
            post.get("image_credit", ""),
            hero_image,
        )
        processed_body = enforce_hl_after_first_heading(post["body_html"])
        enriched_body_html = inject_inline_images(processed_body, inline_images, caption_text, post["title"])
        gallery_html = render_photo_gallery(gallery_images, caption_text, post["title"])
        article_poll_html = render_article_poll_widget(post)
        featured_talent_html = render_featured_talent_box(post, stars)
        sidebar_clash_html = render_clash_widget(debate, variant="sidebar")

        page_html = article_tpl
        replacements = {
            "<!--{{BASE_HEADER}}-->": header_html,
            "<!--{{BASE_FOOTER}}-->": footer_html,
            "<!--{{CATEGORY_SLUG}}-->": post["category_slug"],
            "<!--{{CATEGORY_LABEL}}-->": post["category_label"],
            "<!--{{ARTICLE_TITLE}}-->": post["title"],
            "<!--{{ARTICLE_SUBTITLE}}-->": post["subtitle"],
            "<!--{{PUBLISHED_DATE}}-->": post["published_display"],
            "<!--{{HERO_IMAGE}}-->": hero_image,
            "<!--{{IMAGE_CREDIT}}-->": caption_text,
            "<!--{{DOSSIER_LIST}}-->": dossier_html,
            "<!--{{ARTICLE_BODY}}-->": enriched_body_html,
            "<!--{{PHOTO_GALLERY}}-->": gallery_html,
            "<!--{{ARTICLE_POLL_BOX}}-->": article_poll_html,
            "<!--{{FEATURED_TALENT_BOX}}-->": featured_talent_html,
            "<!--{{NEXT_ISSUE_CARD}}-->": next_card_html,
            "<!--{{SIDEBAR_CLASH_WIDGET}}-->": sidebar_clash_html,
            "<!--{{SIDEBAR_RELATED}}-->": sidebar_html,
        }
        for marker, val in replacements.items():
            page_html = page_html.replace(marker, val)

        with open(os.path.join(config.OUTPUT_DIR, post["slug"]), "w", encoding="utf-8") as f:
            f.write(page_html)

    # 2. 카테고리별 전용 서브페이지 빌드
    cat_tpl = load_template("category.html")
    for cat_key, cat_info in config.CATEGORIES.items():
        cat_posts = [p for p in posts if p["category"] == cat_key]
        if not cat_posts:
            cat_posts = posts[:6]

        cat_lead_html = render_lead_story(cat_posts[0]) if cat_posts else ""
        grid_posts = cat_posts[1:] if len(cat_posts) > 1 else cat_posts

        cards_html = "\n".join([
            f"""
            <a href="{p['slug']}" class="cat-card">
              <div class="cat-card-thumb">
                <img src="{p['image_url']}" alt="{p['title']}" loading="lazy" />
              </div>
              <div class="cat-card-body">
                <span class="cat-tag">{p['category_label']} • BUZZ {p.get('buzz_score', 88)}</span>
                <h2 class="cat-card-title">{p['title']}</h2>
                <p class="cat-card-excerpt">{p['subtitle']}</p>
                <div class="cat-card-date">{p['published_display']}</div>
              </div>
            </a>
            """
            for p in grid_posts
        ])

        canonical = f"{config.SITE_URL}/{cat_info['slug']}"
        header_html = render_header(
            page_title=f"{cat_info['label']} — {config.SITE_NAME}",
            meta_desc=cat_info["description"],
            canonical_url=canonical,
            og_type="website",
            og_image=cat_posts[0]["image_url"],
            active_nav=cat_key,
            issue_date=issue_date_str
        )
        footer_html = render_footer(current_year)

        page_html = cat_tpl
        page_html = page_html.replace("<!--{{BASE_HEADER}}-->", header_html)
        page_html = page_html.replace("<!--{{BASE_FOOTER}}-->", footer_html)
        page_html = page_html.replace("<!--{{CATEGORY_TITLE}}-->", cat_info["label"])
        page_html = page_html.replace("<!--{{CATEGORY_DESCRIPTION}}-->", cat_info["description"])
        page_html = page_html.replace("<!--{{CATEGORY_LEAD}}-->", cat_lead_html)
        page_html = page_html.replace("<!--{{CATEGORY_ARTICLES}}-->", cards_html)

        with open(os.path.join(config.OUTPUT_DIR, cat_info["slug"]), "w", encoding="utf-8") as f:
            f.write(page_html)

    # 3. 메인 브로드시트 커버 페이지(index.html) 빌드 (#01 ~ #20 랭킹 + 주간 밸런스 게임)
    index_tpl = load_template("index.html")
    ranked_posts = posts[:20]

    # #01 톱기사 (가로형 와이드 / 세로형 PC 2단 자동 전환)
    p1 = ranked_posts[0]
    rank_01_html = render_lead_story(p1)

    # #02 ~ #05 2단 칼럼 랭킹
    rank_02_05_html = "\n".join([
        f"""
        <a href="{p['slug']}" class="sub-rank-card">
          <div class="sub-rank-thumb">
            <img src="{p['image_url']}" alt="{p['title']}" loading="lazy" />
          </div>
          <div class="sub-rank-body">
            <div class="sub-rank-head">
              <span class="rank-num">{idx:02d}</span>
              <span class="cat-tag">{p['category_label']} • BUZZ {p.get('buzz_score', 90)}</span>
            </div>
            <h2 class="sub-rank-title">{p['title']}</h2>
            <p class="sub-rank-deck">{p['subtitle']}</p>
          </div>
        </a>
        """
        for idx, p in enumerate(ranked_posts[1:5], start=2)
    ])

    # 주간 밸런스 게임 (딥 블랙 박스 — 실시간 KV 투표 + NECK AND NECK + Power Vote)
    debate_html = render_clash_widget(debate, variant="main")

    def render_rank_row(idx: int, p: dict) -> str:
        return f"""
        <a href="{p['slug']}" class="rank-row">
          <div class="rank-row-num">{idx:02d}</div>
          <div class="rank-row-thumb">
            <img src="{p['image_url']}" alt="{p['title']}" loading="lazy" />
          </div>
          <div class="rank-row-content">
            <div class="rank-row-meta">
              <span class="cat-tag">{p['category_label']}</span>
              <span class="buzz-score">• BUZZ {p.get('buzz_score', 86)}</span>
              <span>• {p['published_display']}</span>
            </div>
            <h3 class="rank-row-title">{p['title']}</h3>
          </div>
        </a>
        """

    rank_06_10_html = "\n".join([
        render_rank_row(idx, p) for idx, p in enumerate(ranked_posts[5:10], start=6)
    ])

    rank_11_20_items = "\n".join([
        render_rank_row(idx, p) for idx, p in enumerate(ranked_posts[10:20], start=11)
    ])

    rank_11_20_block = ""
    if rank_11_20_items:
        rank_11_20_block = f"""
        <div id="moreRanksBox" class="more-ranks-hidden">
          {rank_11_20_items}
        </div>
        <div class="load-more-wrap">
          <button type="button" id="toggleRanksBtn" class="load-more-btn">LOAD RANKS #11 &ndash; #20 &darr;</button>
        </div>
        """

    header_html = render_header(
        page_title=f"{config.SITE_NAME} — {config.SITE_TAGLINE}",
        meta_desc=config.SITE_TAGLINE,
        canonical_url=f"{config.SITE_URL}/",
        og_type="website",
        og_image=p1["image_url"],
        active_nav="home",
        issue_date=issue_date_str
    )
    footer_html = render_footer(current_year)

    past_archive_html = render_past_faceoff_archive()
    sidebar_editorial_html = render_sidebar_editorial_slot(posts)

    index_html = index_tpl
    index_html = index_html.replace("<!--{{BASE_HEADER}}-->", header_html)
    index_html = index_html.replace("<!--{{BASE_FOOTER}}-->", footer_html)
    index_html = index_html.replace("<!--{{RANK_01_LEAD}}-->", rank_01_html)
    index_html = index_html.replace("<!--{{RANK_02_05_GRID}}-->", rank_02_05_html)
    index_html = index_html.replace("<!--{{WEEKLY_DEBATE_BOX}}-->", debate_html)
    index_html = index_html.replace("<!--{{PAST_FACEOFF_ARCHIVE}}-->", past_archive_html)
    index_html = index_html.replace("<!--{{SIDEBAR_EDITORIAL_SLOT}}-->", sidebar_editorial_html)
    index_html = index_html.replace("<!--{{RANK_06_10_LIST}}-->", rank_06_10_html)
    index_html = index_html.replace("<!--{{RANK_11_20_ACCORDION}}-->", rank_11_20_block)

    with open(os.path.join(config.OUTPUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_html)

    # 4. 구글 서치콘솔·디스커버 필수 정적 페이지 4종 + STARS & AGENCIES 아카이브 생성
    static_slugs = build_static_pages(issue_date_str, current_year, p1["image_url"])
    star_slugs = build_stars_pages(stars, posts, issue_date_str, current_year)

    # 5. SEO용 sitemap.xml 및 robots.txt 자동 생성
    urls = [f"{config.SITE_URL}/"]
    urls += [f"{config.SITE_URL}/{c['slug']}" for c in config.CATEGORIES.values()]
    urls += [f"{config.SITE_URL}/{s}" for s in static_slugs]
    urls += [f"{config.SITE_URL}/{s}" for s in star_slugs]
    urls += [f"{config.SITE_URL}/{p['slug']}" for p in posts]

    sitemap_entries = "\n".join([
        f"  <url><loc>{u}</loc><lastmod>{now_kst.strftime('%Y-%m-%d')}</lastmod></url>"
        for u in urls
    ])
    sitemap_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{sitemap_entries}
</urlset>
"""
    with open(os.path.join(config.OUTPUT_DIR, "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write(sitemap_xml)

    robots_txt = f"User-agent: *\nAllow: /\nSitemap: {config.SITE_URL}/sitemap.xml\n"
    with open(os.path.join(config.OUTPUT_DIR, "robots.txt"), "w", encoding="utf-8") as f:
        f.write(robots_txt)

    ads_txt = "google.com, pub-4793184080983542, DIRECT, f08c47fec0942fa0\n"
    with open(os.path.join(config.OUTPUT_DIR, "ads.txt"), "w", encoding="utf-8") as f:
        f.write(ads_txt)

    print(f"[Builder] 빌드 완료! 총 보유 기사 {len(posts)}건 / 신규 생성 {created_count}건", flush=True)


if __name__ == "__main__":
    import sys
    sync_stars_flag = "--sync-stars" in sys.argv
    if sync_stars_flag:
        config.ITEMS_PER_RUN = 0
    build_site(allow_new_stars=sync_stars_flag)
