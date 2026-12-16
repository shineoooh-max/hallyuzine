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

# 4. 한국 1급 연예·문화 매체 직통 RSS 풀 (8개 검증 완료)
KR_BREAKING_RSS_FEEDS = [
    {
        "url": "https://www.yna.co.kr/rss/entertainment.xml",
        "source_name": "Yonhap News"
    },
    {
        "url": "https://www.hankyung.com/feed/entertainment",
        "source_name": "Korea Economic Daily"
    },
    {
        "url": "https://www.mk.co.kr/rss/30000023/",
        "source_name": "Maeil Business Star Today"
    },
    {
        "url": "https://www.chosun.com/arc/outboundfeeds/rss/category/entertainments/?outputType=xml",
        "source_name": "Chosun Ilbo"
    },
    {
        "url": "https://rss.donga.com/entertainment.xml",
        "source_name": "Donga Ilbo"
    },
    {
        "url": "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=14&plink=RSSREADER",
        "source_name": "SBS Entertainment"
    },
    {
        "url": "https://fs.jtbc.co.kr/RSS/entertainment.xml",
        "source_name": "JTBC Entertainment"
    },
    {
        "url": "https://www.mbn.co.kr/rss/enter/",
        "source_name": "MBN Entertainment"
    },
]

# 5. 엔터 공식 YouTube 채널 RSS 풀 (티저·MV·트레일러 속보)
YOUTUBE_OFFICIAL_FEEDS = [
    {
        "category_hint": "kpop",
        "channel_id": "UC3IZKseVpdzPSBaWxBxundA",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC3IZKseVpdzPSBaWxBxundA",
        "source_name": "HYBE LABELS"
    },
    {
        "category_hint": "kpop",
        "channel_id": "UCEf_Bc-KVd7onSeifS3py9g",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCEf_Bc-KVd7onSeifS3py9g",
        "source_name": "SMTOWN"
    },
    {
        "category_hint": "kpop",
        "channel_id": "UCaO6TYtlC8U5ttz62hTrZgg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCaO6TYtlC8U5ttz62hTrZgg",
        "source_name": "JYP Entertainment"
    },
    {
        "category_hint": "kpop",
        "channel_id": "UCQi67q4kGdmnJaRzXhl1uMg",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCQi67q4kGdmnJaRzXhl1uMg",
        "source_name": "YG Entertainment"
    },
    {
        "category_hint": "ott",
        "channel_id": "UCiEEF51uRAeZeCo8CJFhGWw",
        "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCiEEF51uRAeZeCo8CJFhGWw",
        "source_name": "Netflix Korea"
    },
]

# 6. 스카우트 및 HTTP 안전장치 설정 (대표 보도사진 1장 이상 확보 시 무조건 통과)
HTTP_TIMEOUT = 8
MIN_SCOUT_SCORE = 55
QUEUE_TTL_HOURS = 24
MIN_IMAGE_WIDTH = 360
MIN_IMAGE_HEIGHT = 200
MIN_IMAGE_BYTES = 5 * 1024

# 7. 구글 애드센스 설정
ADSENSE_CLIENT = "ca-pub-4793184080983542"
ADSENSE_SLOT_FACTBOX_BELOW = "1234567890"
ADSENSE_SLOT_SIDEBAR_FIXED = "2345678901"
ADSENSE_SLOT_MULTIPLEX_END = "3456789012"

# 8. 발행 및 빌드 제어
ITEMS_PER_RUN = 1
MAX_NEW_STARS_PER_DAY = 2
CURATED_QUEUE_PATH = "curated_queue.json"
POSTS_META_PATH = "posts_meta.json"
DEBATE_META_PATH = "weekly_debate.json"
STARS_META_PATH = "stars_meta.json"
OUTPUT_DIR = "dist"


def normalize_category(cat: str) -> str:
    return LEGACY_CATEGORY_MAP.get((cat or "").strip().lower(), "kpop")
