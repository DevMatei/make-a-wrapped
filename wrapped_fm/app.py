"""Application factory."""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from flask import Flask, redirect, request
from werkzeug.exceptions import HTTPException

from .config import TEMP_ARTWORK_MAX_BYTES
from .rate_limiter import apply_registered_limits, init_rate_limiter
from .api import api_http_error_response, bp as api_v1_bp
from .routes import bp as routes_bp

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
PAGES = {
    "index": "/",
    "templates": "/templates",
    "stats": "/stats",
    "marketplace": "/marketplace",
    "editor": "/editor",
    "lastfm-wrapped": "/lastfm-wrapped",
    "navidrome-wrapped": "/navidrome-wrapped",
    "spotify-wrapped-alternative": "/spotify-wrapped-alternative",
}
PAGE_PATHS = set(PAGES.values())


def _canonical_page_path(path: str):
    if path.endswith(".html"):
        return PAGES.get(path[1:-5])
    stripped = path.rstrip("/")
    if stripped != path and stripped in PAGE_PATHS:
        return stripped
    return None


def create_app() -> Flask:
    app = Flask(__name__, static_url_path="", static_folder=str(STATIC_DIR))
    app.config["MAX_CONTENT_LENGTH"] = max(TEMP_ARTWORK_MAX_BYTES + (1024 * 1024), 12 * 1024 * 1024)
    app.register_blueprint(routes_bp)
    app.register_blueprint(api_v1_bp)
    init_rate_limiter(app)
    apply_registered_limits(app)

    @app.before_request
    def redirect_duplicate_pages():
        if request.method not in ("GET", "HEAD"):
            return None
        target = _canonical_page_path(request.path)
        if target is None:
            return None
        query = request.query_string.decode("latin-1")
        return redirect(f"{target}?{query}" if query else target, code=301)

    @app.errorhandler(404)
    def page_not_found(e):
        if request.path.startswith("/api/v1/"):
            return api_http_error_response(e)
        return app.send_static_file('404.html'), 404

    @app.errorhandler(HTTPException)
    def handle_api_http_error(e):
        if request.path.startswith("/api/v1/"):
            return api_http_error_response(e)
        return e.get_response()

    return app
