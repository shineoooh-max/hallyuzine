"""
config.py - HALLYUZINE 핵심 환경설정 및 메타데이터
"""

# 1. 사이트 기본 정보
SITE_NAME = "HALLYUZINE"
SITE_TAGLINE = "The Global Broadsheet for K-Pop, Korean Cinema & Streaming Culture"
SITE_URL = "https://hallyuzine.com"
LANGUAGE = "en"

# 2. Gemini 모델 설정 (메인 모델 + 503 과부하 시 자동 폴백 모델)
GEMINI_MODEL = "gemini-4-hydrogen"
GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"

# 3. 2대 핵심 카테고리 (ALL | K-POP | OTT & FILM)
CATEGORIES = {
    "kpop": {
        "label": "K-POP",
        "slug": "kpop.html",
        "description": "K-Pop comebacks, Billboard & Spotify chart breakdowns, world tours, and idol fashion."
    },
    "ott": {
        "label": "OTT & FILM",
        "slug": "ott.html",
        "description": "Netflix & global OTT rankings, K-Drama casting, global actors, and Korean cinema insights."
    }
}

# 기존 카테고리 슬러그 호환 매핑
LEGACY_CATEGORY_MAP = {
    "music": "kpop",
    "style": "kpop",
    "kpop": "kpop",
    "ott": "ott",
    "culture": "ott",
}

# 4. 3순위 최후 안전장치: 카테고리별 고해상도 에디토리얼 기본 커버 이미지 풀 (작가 출처 포함)
DEFAULT_CATEGORY_IMAGE_ITEMS = {
    "kpop": [
        {"url": "https://images.unsplash.com/photo-1514525253161-7a46d19cd819?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Aditya Chinchure on Unsplash"},
        {"url": "https://images.unsplash.com/photo-1470229722913-7c0e2dbbafd3?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Vishnu R Nair on Unsplash"},
        {"url": "https://images.unsplash.com/photo-1493225457124-a3eb161ffa5f?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Anthony DELANOIX on Unsplash"},
        {"url": "https://images.unsplash.com/photo-1501386761578-eac5c94b800a?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Danny Howe on Unsplash"},
    ],
    "ott": [
        {"url": "https://images.unsplash.com/photo-1489599849927-2ee91cede3ba?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Felix Mooneeram on Unsplash"},
        {"url": "https://images.unsplash.com/photo-1517604931442-7e0c8ed2963c?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Krists Luhaers on Unsplash"},
        {"url": "https://images.unsplash.com/photo-1478720568477-152d9b164e26?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Denise Jans on Unsplash"},
        {"url": "https://images.unsplash.com/photo-1536440136628-849c177e76a1?auto=format&fit=crop&w=1600&q=85", "credit": "Photo by Jakob Owens on Unsplash"},
    ],
}

DEFAULT_CATEGORY_IMAGE_POOLS = {
    cat: [item["url"] for item in items]
    for cat, items in DEFAULT_CATEGORY_IMAGE_ITEMS.items()
}

DEFAULT_CATEGORY_IMAGES = {
    "kpop": DEFAULT_CATEGORY_IMAGE_POOLS["kpop"][0],
    "ott": DEFAULT_CATEGORY_IMAGE_POOLS["ott"][0],
}

# 5. 영미권 타겟 글로벌 소스 (영문 K-Culture 전문 RSS + 한국 공식 연예/문화 RSS)
GLOBAL_EN_FEEDS = [
    {
        "category_hint": "kpop",
        "url": "https://www.soompi.com/feed",
        "source_name": "Soompi"
    },
    {
        "category_hint": "kpop",
        "url": "https://news.google.com/rss/search?q=K-Pop+OR+BTS+OR+BLACKPINK+when:1d&hl=en-US&gl=US&ceid=US:en",
        "source_name": "Google News K-Pop"
    },
    {
        "category_hint": "ott",
        "url": "https://news.google.com/rss/search?q=K-Drama+OR+%22Korean+drama%22+OR+%22Korean+movie%22+when:1d&hl=en-US&gl=US&ceid=US:en",
        "source_name": "Google News K-Drama & Film"
    },
]

RSS_FEEDS = [
    {
        "url": "https://www.hankyung.com/feed/entertainment",
        "source_name": "Korea Economic Daily"
    },
    {
        "url": "https://feed.koreatimes.co.kr/k/entertainment.xml",
        "source_name": "The Korea Times"
    },
    {
        "url": "https://feed.koreatimes.co.kr/k/lifestyle.xml",
        "source_name": "The Korea Times"
    },
]

# 6. 스카우트 및 HTTP 안전장치 설정
HTTP_TIMEOUT = 8
MIN_SCOUT_SCORE = 75
QUEUE_TTL_HOURS = 24
MIN_IMAGE_WIDTH = 500
MIN_IMAGE_HEIGHT = 280
MIN_IMAGE_BYTES = 12 * 1024

# 7. 구글 애드센스 설정
ADSENSE_CLIENT = "ca-pub-4793184080983542"
ADSENSE_SLOT_FACTBOX_BELOW = "1234567890"
ADSENSE_SLOT_SIDEBAR_FIXED = "2345678901"
ADSENSE_SLOT_MULTIPLEX_END = "3456789012"

# 8. 발행 및 빌드 제어
ITEMS_PER_RUN = 1
CURATED_QUEUE_PATH = "curated_queue.json"
POSTS_META_PATH = "posts_meta.json"
DEBATE_META_PATH = "weekly_debate.json"
OUTPUT_DIR = "dist"


def normalize_category(cat: str) -> str:
    return LEGACY_CATEGORY_MAP.get((cat or "").strip().lower(), "kpop")
