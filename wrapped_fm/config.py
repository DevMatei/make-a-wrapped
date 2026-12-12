"""Application configuration and environment-derived settings."""

from __future__ import annotations

import logging
import os
import re
import socket
from pathlib import Path


def _env_bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


SITE_URL = os.getenv("SITE_URL", "https://wrapped.devmatei.com").rstrip("/")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

# usernames and keys ride along in upstream urls (/user/NAME/, ?user=NAME, subsonic's u=),
# and error messages and tracebacks repeat those urls, so blank them before anything is written
_REDACTIONS = (
    (re.compile(r"(/(?:user|users)/)[^/\s?#'\"]+", re.IGNORECASE), r"\1<user>"),
    (re.compile(r"([?&;](?:user|username|u|p|t|s|actor|userid|api_key|apikey|token|sk)=)[^&\s'\"#]+", re.IGNORECASE), r"\1<redacted>"),
)


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        record.msg, record.args = redact(message), ()
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


for _handler in logging.getLogger().handlers:
    _handler.addFilter(_RedactFilter())

LISTENBRAINZ_API = os.getenv("LISTENBRAINZ_API", "https://api.listenbrainz.org/1")
ROCKSKY_API = os.getenv("ROCKSKY_API", "https://api.rocksky.app/xrpc").rstrip("/")
SONOSPHERE_API = os.getenv("SONOSPHERE_API", "https://sonosphere.fm/1").rstrip("/")
# sonosphere allows 100 requests per 10s per address
SONOSPHERE_MIN_INTERVAL = float(os.getenv("SONOSPHERE_MIN_INTERVAL", "0.12"))
MUSICBRAINZ_API = os.getenv("MUSICBRAINZ_API", "https://musicbrainz.org/ws/2")
COVER_ART_API = os.getenv("COVER_ART_API", "https://coverartarchive.org/release")
DEEZER_API = os.getenv("DEEZER_API", "https://api.deezer.com")
LISTEN_RANGE = os.getenv("LISTENBRAINZ_RANGE", "this_year")
AVERAGE_TRACK_LENGTH_MINUTES = float(os.getenv("AVERAGE_TRACK_LENGTH_MINUTES", "3.5"))
# HTTP_TIMEOUT split: 5s connect, 5s read (per retry); default bumped for slower APIs
HTTP_TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "10"))
COVER_ART_LOOKUP_LIMIT = int(os.getenv("COVER_ART_LOOKUP_LIMIT", "15"))
AVERAGE_TRACK_SAMPLE_LIMIT = int(os.getenv("AVERAGE_TRACK_SAMPLE_LIMIT", "50"))
MAX_TOP_RESULTS = int(os.getenv("APP_MAX_TOP_RESULTS", "15"))
TEMP_ARTWORK_TTL_SECONDS = int(os.getenv("TEMP_ARTWORK_TTL_SECONDS", "3600"))
TEMP_ARTWORK_MAX_BYTES = int(os.getenv("TEMP_ARTWORK_MAX_BYTES", str(6 * 1024 * 1024)))
TEMP_ARTWORK_DIR = Path(os.getenv("TEMP_ARTWORK_DIR", "data/tmp-artwork"))
IMAGE_CONCURRENCY = int(os.getenv("APP_IMAGE_CONCURRENCY", "4"))
IMAGE_QUEUE_LIMIT = int(os.getenv("APP_IMAGE_QUEUE_LIMIT", "20"))
IMAGE_QUEUE_TIMEOUT = float(os.getenv("APP_IMAGE_QUEUE_TIMEOUT", "15"))
API_RENDER_CONCURRENCY = max(1, int(os.getenv("APP_API_RENDER_CONCURRENCY", "2")))
API_RENDER_QUEUE_LIMIT = max(0, int(os.getenv("APP_API_RENDER_QUEUE_LIMIT", "16")))
API_RENDER_QUEUE_TIMEOUT = max(0.0, float(os.getenv("APP_API_RENDER_QUEUE_TIMEOUT", "30")))
HTTP_POOL_MAXSIZE = int(os.getenv("HTTP_POOL_MAXSIZE", "40"))
WIKIDATA_ENTITY_API = os.getenv(
    "WIKIDATA_ENTITY_API",
    "https://www.wikidata.org/wiki/Special:EntityData",
)
LISTENBRAINZ_CACHE_TTL = int(os.getenv("LISTENBRAINZ_CACHE_TTL", "60"))
LISTENBRAINZ_CACHE_SIZE = int(os.getenv("LISTENBRAINZ_CACHE_SIZE", "256"))
BADGE_CACHE_TTL = int(os.getenv("BADGE_CACHE_TTL", "21600"))
BADGE_CACHE_SIZE = int(os.getenv("BADGE_CACHE_SIZE", "512"))
IMAGE_CACHE_TTL = int(os.getenv("IMAGE_CACHE_TTL", "3600"))
IMAGE_CACHE_MAX_BYTES = int(os.getenv("IMAGE_CACHE_MAX_BYTES", str(24 * 1024 * 1024)))
ART_CACHE_DIR = Path(os.getenv("ART_CACHE_DIR", "data/art-cache"))
ART_CACHE_MAX_BYTES = int(os.getenv("ART_CACHE_MAX_BYTES", str(256 * 1024 * 1024)))
ART_CACHE_TTL = int(os.getenv("ART_CACHE_TTL", str(14 * 24 * 3600)))
BADGE_SNAPSHOT_DIR = os.getenv("BADGE_SNAPSHOT_DIR", "data/badges")
BADGE_SNAPSHOT_TTL_SECONDS = int(os.getenv("BADGE_SNAPSHOT_TTL_SECONDS", str(60 * 24 * 3600)))
BADGE_SNAPSHOT_MAX_COUNT = int(os.getenv("BADGE_SNAPSHOT_MAX_COUNT", "20000"))
LASTFM_API = os.getenv("LASTFM_API", "https://ws.audioscrobbler.com/2.0/")
LASTFM_API_KEY = os.getenv("LASTFM_API_KEY")
LASTFM_USER_AGENT = os.getenv(
    "LASTFM_USER_AGENT",
    "make-a-wrapped/1.0 (+https://github.com/devmatei/make-a-wrapped)",
)
LIBREFM_API = os.getenv("LIBREFM_API", "https://libre.fm/2.0/")
LIBREFM_API_KEY = os.getenv(
    "LIBREFM_API_KEY",
    "17f000cbcbe6ff46d06b98ab3581160c",
)
LIBREFM_API_SECRET = os.getenv(
    "LIBREFM_API_SECRET",
    "",
)
LIBREFM_USER_AGENT = os.getenv(
    "LIBREFM_USER_AGENT",
    "make-a-wrapped/1.0 (+https://github.com/devmatei/make-a-wrapped)",
)
# libre.fm throttles hard per IP (burst of a few requests then a cooldown), so we
# pace upstream calls and keep the per-wrapped fan-out tiny. tune if self-hosting.
LIBREFM_MIN_INTERVAL = float(os.getenv("LIBREFM_MIN_INTERVAL", "2.0"))
# last.fm asks for about 5 requests a second per ip, shared by every worker on this box
LASTFM_MIN_INTERVAL = float(os.getenv("LASTFM_MIN_INTERVAL", "0.2"))
# last.fm asks for 5 calls a second averaged over 5 minutes, so short bursts are fine
LASTFM_BURST = max(1, int(os.getenv("LASTFM_BURST", "8")))
LIBREFM_DURATION_LOOKUP_LIMIT = int(os.getenv("LIBREFM_DURATION_LOOKUP_LIMIT", "3"))
DEFAULT_RATE_LIMIT = os.getenv("APP_RATE_LIMIT", "90 per minute")
STATS_RATE_LIMIT = os.getenv("APP_STATS_RATE_LIMIT", "45 per minute")
IMAGE_RATE_LIMIT = os.getenv("APP_IMAGE_RATE_LIMIT", "15 per minute")
# poster art gets asked for again on every template or range change, so it gets more room
ARTWORK_RATE_LIMIT = os.getenv("APP_ARTWORK_RATE_LIMIT", "30 per minute")
CATALOG_RATE_LIMIT = os.getenv("APP_CATALOG_RATE_LIMIT", "120 per minute")
PREVIEW_RATE_LIMIT = os.getenv("APP_PREVIEW_RATE_LIMIT", "240 per minute")
RATE_LIMIT_STORAGE = os.getenv("RATE_LIMIT_STORAGE", "memory://")
RATE_LIMIT_SALT = os.getenv("APP_RATE_LIMIT_SALT", "")
TRUST_PROXY_HEADERS = _env_bool("APP_TRUST_PROXY_HEADERS", "false")
WRAPPED_COUNT_FILE = Path(os.getenv("WRAPPED_COUNT_FILE", "data/wrapped-count.txt"))
COUNTER_DB = Path(os.getenv("COUNTER_DB", "data/counters.db"))
TRACK_LENGTH_DB = Path(os.getenv("TRACK_LENGTH_DB", "data/track_lengths.db"))
TRACK_LENGTH_MAX_ROWS = int(os.getenv("TRACK_LENGTH_MAX_ROWS", "200000"))
# running more than one server: every node gets its own NODE_ID, the other
# nodes' base urls in CLUSTER_PEERS and the same CLUSTER_SECRET. replicas also
# set CLUSTER_PRIMARY to the node that owns template submissions and review.
NODE_ID = (os.getenv("NODE_ID") or socket.gethostname() or "local").strip()[:64]
CLUSTER_PEERS = [peer.strip().rstrip("/") for peer in os.getenv("CLUSTER_PEERS", "").split(",") if peer.strip()]
CLUSTER_PRIMARY = os.getenv("CLUSTER_PRIMARY", "").strip().rstrip("/")
CLUSTER_SECRET = os.getenv("CLUSTER_SECRET", "")
CLUSTER_SYNC_INTERVAL = max(5.0, float(os.getenv("CLUSTER_SYNC_INTERVAL", "60")))
CLUSTER_TIMEOUT = float(os.getenv("CLUSTER_TIMEOUT", "5"))
CLUSTER_STATE_DIR = Path(os.getenv("CLUSTER_STATE_DIR", "data/cluster"))
TEMPLATE_LIBRARY_DIR = Path(os.getenv("TEMPLATE_LIBRARY_DIR", "data/templates"))
TEMPLATE_SUBMISSION_DIR = Path(os.getenv("TEMPLATE_SUBMISSION_DIR", "data/template-submissions"))
TEMPLATE_CREATOR_DIR = Path(os.getenv("TEMPLATE_CREATOR_DIR", "data/template-creators"))
TEMPLATE_ASSET_DIR = Path(os.getenv("TEMPLATE_ASSET_DIR", "data/template-assets"))
TEMPLATE_PREVIEW_DIR = Path(os.getenv("TEMPLATE_PREVIEW_DIR", "data/template-previews"))
TEMPLATE_CATALOG_TTL = max(0.0, float(os.getenv("TEMPLATE_CATALOG_TTL", "30")))
TEMPLATE_OFFICIAL_DIR = Path(__file__).resolve().parent.parent / "static" / "templates"
TEMPLATE_ASSET_MAX_BYTES = int(os.getenv("TEMPLATE_ASSET_MAX_BYTES", str(10 * 1024 * 1024)))
TEMPLATE_REVIEW_KEY = os.getenv("TEMPLATE_REVIEW_KEY")
DISCORD_WEBHOOK_URL = (os.getenv("DISCORD_WEBHOOK_URL") or "").strip()
DISCORD_MENTION = os.getenv("DISCORD_MENTION", "@here").strip()
API_STATS_CLIENTS = frozenset(
    value.strip().lower()
    for value in os.getenv("APP_STATS_API_CLIENTS", "").split(",")
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", value.strip().lower())
) | {"playground"}
TURNSTILE_SITE_KEY = os.getenv("TURNSTILE_SITE_KEY")
TURNSTILE_SECRET_KEY = os.getenv("TURNSTILE_SECRET_KEY")
TURNSTILE_VERIFY_URL = os.getenv(
    "TURNSTILE_VERIFY_URL",
    "https://challenges.cloudflare.com/turnstile/v0/siteverify",
)
TURNSTILE_CACHE_TTL = int(os.getenv("TURNSTILE_CACHE_TTL", "120"))
TURNSTILE_TIMEOUT = float(os.getenv("TURNSTILE_TIMEOUT", "5"))
TURNSTILE_ENABLED = bool(TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY)

# maloja servers are fetched server side, so private addresses are blocked unless you self-host
MALOJA_ALLOW_PRIVATE = _env_bool("MALOJA_ALLOW_PRIVATE", "false")

# header mode: this app sits behind the same auth proxy as navidrome and passes the user header on
NAVIDROME_AUTH_MODE = os.getenv("NAVIDROME_AUTH_MODE", "").strip().lower()
NAVIDROME_URL = os.getenv("NAVIDROME_URL", "").strip().rstrip("/")
TRUSTED_USER_HEADER = os.getenv("TRUSTED_USER_HEADER", "Remote-User").strip() or "Remote-User"
NAVIDROME_TRUSTED_PROXIES = [
    value.strip() for value in os.getenv("NAVIDROME_TRUSTED_PROXIES", "").split(",") if value.strip()
]
NAVIDROME_PROXY_RATE_LIMIT = os.getenv("NAVIDROME_PROXY_RATE_LIMIT", "1200 per minute")
NAVIDROME_HEADER_AUTH = NAVIDROME_AUTH_MODE == "header" and bool(NAVIDROME_URL)

# optional user token from listenbrainz.org/settings, gets higher api rate limits
LISTENBRAINZ_TOKEN = os.getenv("LISTENBRAINZ_TOKEN", "").strip()
LISTENBRAINZ_USER_AGENT = os.getenv(
    "LISTENBRAINZ_USER_AGENT",
    "make-a-wrapped/1.0 (+https://github.com/devmatei/make-a-wrapped)",
)
MUSICBRAINZ_USER_AGENT = os.getenv(
    "MUSICBRAINZ_USER_AGENT",
    "make-a-wrapped/1.0 (+https://github.com/devmatei/make-a-wrapped)",
)
WRAPPED_COUNT_SINCE = os.getenv("WRAPPED_COUNT_SINCE", "2025-10-26")

IGNORED_TAGS = {"seen live", "favorites", "favourites", "favorite", "ireland"}
POPULAR_GENRES = {
    "pop",
    "rock",
    "hip hop",
    "rap",
    "electronic",
    "edm",
    "indie",
    "metal",
    "jazz",
    "folk",
    "country",
    "r&b",
    "soul",
    "classical",
    "blues",
    "house",
    "techno",
    "ambient",
    "punk",
    "k-pop",
    "latin",
    "dance",
    "lo-fi",
    "hyperpop",
    "drum and bass",
    "dubstep",
    "trance",
    "progressive rock",
    "progressive metal",
    "experimental",
    "emo",
    "shoegaze",
    "grunge",
    "phonk",
    "vaporwave",
    "synthwave",
    "city pop",
    "j-pop",
    "c-pop",
    "funk",
    "disco",
    "ska",
    "reggae",
    "world",
    "afrobeat",
    "afrobeats",
    "afropop",
    "gospel",
    "industrial",
    "trip hop",
    "drill",
    "trap",
    "post-punk",
    "post-hardcore",
    "post-rock",
    "math rock",
    "dream pop",
    "indie pop",
    "indie folk",
    "alt rock",
    "alt pop",
    "britpop",
    "garage rock",
    "hardcore",
    "metalcore",
    "death metal",
    "black metal",
    "grindcore",
    "nu metal",
    "noise",
    "psychedelic rock",
    "psytrance",
    "salsa",
    "bachata",
    "reggaeton",
    "cumbia",
    "bossa nova",
    "flamenco",
    "soca",
    "highlife",
    "pagode",
    "art pop",
    "chillhop",
    "lounge",
    "jazz fusion",
    "jungle",
    "breakcore",
    "grime",
    "uk drill",
    "regional mexican",
    "corridos tumbados",
    "mandopop",
    "emo rap",
}
LASTFM_PLACEHOLDER_HASHES = {"2a96cbd8b46e442fc41c2b86b821562f"}
