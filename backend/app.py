from flask import Flask
from flask_cors import CORS
from flask_migrate import Migrate
from sqlalchemy import text
from models import db
from config import Config
from routes import api_blueprint
import json
import os
import re

REQUIRED_ENV_VARS = ("DATABASE_URL", "CORS_ALLOWED_ORIGINS")


def _validate_required_env_vars():
    """Ensure required environment variables are set and non-empty.

    Raises RuntimeError naming the first missing/empty variable so the
    process exits non-zero at startup (Requirement 3.6).
    """
    for name in REQUIRED_ENV_VARS:
        if not os.environ.get(name):
            raise RuntimeError(f"Missing required environment variable: {name}")


def _wildcard_pattern_to_regex(pattern):
    """Convert a `<scheme>://*.<base-domain>`-style wildcard pattern into a
    compiled regex matching that scheme plus any subdomain of base-domain.

    Design choice: the wildcard requires at least one subdomain label, so
    `https://*.vercel.app` matches `https://foo.vercel.app` and
    `https://foo.bar.vercel.app`, but does NOT match the bare
    `https://vercel.app` (that base domain would need to be listed as its
    own exact-match entry in CORS_ALLOWED_ORIGINS if it should be allowed
    too). This mirrors how `*.example.com`-style DNS/cert wildcards are
    conventionally interpreted.
    """
    scheme, _, rest = pattern.partition("://")
    base_domain = rest[2:]  # strip the leading "*."
    return re.compile(
        rf"^{re.escape(scheme)}://([a-zA-Z0-9-]+\.)+{re.escape(base_domain)}$"
    )


def _origin_is_allowed(origin, allowed_patterns):
    """Pure allow-list membership decision (Requirement 3.5, Property 6).

    allowed_patterns is a list of exact origins (e.g.
    "https://example.com") and/or `<scheme>://*.<base-domain>`-style
    wildcard subdomain patterns (e.g. "https://*.vercel.app"). Returns
    True if `origin` matches any pattern in the list, exactly for
    non-wildcard patterns or via suffix match against the wildcard's base
    domain (see `_wildcard_pattern_to_regex`) for wildcard patterns.

    This function has no dependency on Flask/flask_cors so it can be
    exercised directly (e.g. by property-based tests) without a request
    or app context.
    """
    for pattern in allowed_patterns:
        if "*" not in pattern:
            if origin == pattern:
                return True
        elif _wildcard_pattern_to_regex(pattern).match(origin):
            return True
    return False


def _validate_database_file_access(database_uri):
    """Verify the SQLite database file's directory exists and is writable.

    Only applies when database_uri uses the sqlite:/// scheme (e.g. the
    fly.io persistent volume at /data, or the local dev default). Postgres
    (or any other) URIs are skipped since there's no local file to check.

    Raises RuntimeError naming the file path if its directory is missing
    or not writable (Requirement 5.4).
    """
    prefix = "sqlite:///"
    if not database_uri.startswith(prefix):
        return

    path = database_uri[len(prefix):]
    directory = os.path.dirname(path) or "."

    if not os.access(directory, os.W_OK):
        raise RuntimeError(f"Fly_Database file is not accessible: {path}")


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # Load services configuration
    services_path = os.path.join(os.path.dirname(__file__), 'services.json')
    with open(services_path, 'r', encoding='utf-8') as f:
        app.services = json.load(f)

    _validate_required_env_vars()
    _validate_database_file_access(app.config["SQLALCHEMY_DATABASE_URI"])

    db.init_app(app)
    migrate = Migrate(app, db)

    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///"):
        with app.app_context():
            db.session.execute(text("PRAGMA journal_mode=WAL"))

    allowed_patterns = [
        o.strip() for o in os.environ["CORS_ALLOWED_ORIGINS"].split(",")
    ]
    # Flask-CORS matches each entry in `origins` either as an exact string
    # or as a regex (compiled `re.Pattern` objects are matched via
    # `re.match` directly; see flask_cors.core.try_match). Converting each
    # wildcard pattern to a compiled regex here keeps `_origin_is_allowed`
    # above as the single source of truth for the wildcard-matching
    # semantics, while still driving Flask-CORS's actual per-request
    # Origin matching at runtime.
    cors_origins = [
        _wildcard_pattern_to_regex(p) if "*" in p else p for p in allowed_patterns
    ]
    CORS(app, origins=cors_origins)

    app.register_blueprint(api_blueprint)

    return app

if __name__ == "__main__":
    app = create_app()
    app.run(host="0.0.0.0", port=5000)
