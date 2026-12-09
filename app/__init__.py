from flask import Flask, jsonify, send_from_directory, request, current_app, has_app_context, g
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re
import threading
import time
import uuid
from config import Config

# Inisialisasi ekstensi
db = SQLAlchemy()
migrate = Migrate()


class SensitiveLogFilter:
    """Redact known secrets and credential-like fields before a log is emitted."""
    _credential = re.compile(r'(?i)(authorization|password|passwd|api[_-]?key|token)\s*[:=]\s*(?:bearer\s+)?([^\s,;]+)')
    _bearer = re.compile(r'(?i)bearer\s+[A-Za-z0-9._~+/-]+=*')

    def filter(self, record):
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        rendered = self._credential.sub(r'\1=[REDACTED]', rendered)
        rendered = self._bearer.sub('Bearer [REDACTED]', rendered)
        if has_app_context():
            for config_key in ('API_TOKEN', 'AI_API_KEY', 'SECRET_KEY'):
                secret = current_app.config.get(config_key)
                if isinstance(secret, str) and len(secret) >= 8:
                    rendered = rendered.replace(secret, '[REDACTED]')
            tokens = current_app.config.get('API_TOKENS')
            if isinstance(tokens, str):
                for entry in re.split(r'[;,]', tokens):
                    token = entry.split('|', 1)[0].strip()
                    if len(token) >= 8:
                        rendered = rendered.replace(token, '[REDACTED]')
        record.msg = rendered
        record.args = ()
        return True

def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)
    if app.config.get('MAX_CONTENT_LENGTH') is None:
        app.config['MAX_CONTENT_LENGTH'] = 1_048_576
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        PERMANENT_SESSION_LIFETIME=3_600,
    )
    secret_key = app.config.get('SECRET_KEY')
    if not isinstance(secret_key, str) or len(secret_key) < 32:
        raise RuntimeError('SECRET_KEY wajib disetel dengan minimal 32 karakter.')
    token = app.config.get('API_TOKEN')
    configured_tokens = app.config.get('API_TOKENS')
    from app.security_tokens import parse_api_tokens
    if token and (not isinstance(token, str) or len(token) < 32 or not token.isascii()):
        raise RuntimeError('API_TOKEN harus ASCII dan minimal 32 karakter.')
    try:
        active_tokens = parse_api_tokens(token, configured_tokens)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    if not active_tokens:
        raise RuntimeError('API_TOKEN atau API_TOKENS wajib disetel dengan token minimal 32 karakter.')
    try:
        ZoneInfo(app.config.get('BUSINESS_TIMEZONE', 'Asia/Jakarta'))
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise RuntimeError('BUSINESS_TIMEZONE harus berupa nama zona waktu IANA yang valid.') from exc

    db.init_app(app)
    migrate.init_app(app, db)

    log_filter = SensitiveLogFilter()
    app.logger.addFilter(log_filter)
    for handler in app.logger.handlers:
        handler.addFilter(log_filter)

    rate_state = {}
    rate_lock = threading.Lock()

    @app.before_request
    def assign_request_id():
        incoming = request.headers.get('X-Request-ID', '').strip()
        g.request_id = incoming[:64] if incoming else uuid.uuid4().hex

    @app.after_request
    def expose_request_id(response):
        response.headers['X-Request-ID'] = getattr(g, 'request_id', uuid.uuid4().hex)
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    @app.before_request
    def apply_light_rate_limit():
        endpoint = request.endpoint or request.path
        is_auth = endpoint == 'ui.login'
        if not is_auth and not endpoint.startswith('api.'):
            return None
        limit = app.config.get('AUTH_RATE_LIMIT', 20) if is_auth else app.config.get('API_RATE_LIMIT', 300)
        window = app.config.get('RATE_LIMIT_WINDOW_SECONDS', 60)
        bucket = (id(app), request.remote_addr or 'unknown', 'auth' if is_auth else 'api')
        now = time.monotonic()
        with rate_lock:
            start, count = rate_state.get(bucket, (now, 0))
            if now - start >= window:
                start, count = now, 0
            if count >= limit:
                return jsonify({'error': 'Terlalu banyak permintaan; silakan coba lagi nanti.'}), 429
            rate_state[bucket] = (start, count + 1)

    @app.get('/healthz')
    def health_check():
        try:
            db.session.execute(text('SELECT 1'))
            return jsonify({'status': 'ok', 'database': 'ok'}), 200
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception('Health check database gagal')
            return jsonify({'status': 'error', 'database': 'unavailable'}), 503

    @app.get('/health')
    def health_alias():
        return health_check()

    @app.get('/ready')
    def readiness_check():
        try:
            db.session.execute(text('SELECT 1'))
            return jsonify({'status': 'ready', 'database': 'ok'}), 200
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify({'status': 'not_ready', 'database': 'unavailable'}), 503

    @app.get('/manifest.json')
    def pwa_manifest():
        return send_from_directory(
            app.static_folder, 'manifest.json', mimetype='application/manifest+json',
        )

    @app.get('/sw.js')
    def pwa_service_worker():
        response = send_from_directory(
            app.static_folder, 'sw.js', mimetype='application/javascript',
        )
        response.headers['Service-Worker-Allowed'] = '/'
        response.headers['Cache-Control'] = 'no-cache'
        return response

    # Registrasi Blueprint untuk Routes
    from app.routes import api_bp
    app.register_blueprint(api_bp, url_prefix='/api')

    from app.ui import ui_bp
    app.register_blueprint(ui_bp)

    @app.cli.command('bootstrap-admin')
    def bootstrap_admin():
        """Create the configured first admin account when no admin exists."""
        from app.models import Pengguna

        username = app.config.get('BOOTSTRAP_ADMIN_USERNAME')
        password = app.config.get('BOOTSTRAP_ADMIN_PASSWORD')
        if not username or not password or len(password) < 12:
            raise RuntimeError('BOOTSTRAP_ADMIN_USERNAME/PASSWORD wajib disetel; password minimal 12 karakter.')
        existing = db.session.query(Pengguna).filter_by(role='admin', aktif=True).first()
        if existing:
            print(f'Admin aktif sudah tersedia: {existing.username}')
            return
        user = Pengguna(
            username=username,
            password_hash=generate_password_hash(password),
            role='admin',
            aktif=True,
        )
        db.session.add(user)
        db.session.commit()
        print(f'Admin awal dibuat: {username}')

    return app
