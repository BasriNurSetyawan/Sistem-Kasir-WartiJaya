import hmac
import hashlib
from datetime import datetime, timezone

from flask import current_app, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from app import db
from app.audit import record_audit
from app.models import ApiToken, Pengguna
from app.routes import api_bp
from app.security_tokens import parse_api_tokens


def _audit_auth_failure(operasi, detail):
    try:
        record_audit(operasi, 'api_access', request.path, detail=detail)
        db.session.commit()
    except Exception:
        db.session.rollback()


@api_bp.before_request
def require_api_token():
    authorization = request.headers.get('Authorization', '')
    scheme, separator, supplied = authorization.partition(' ')
    if not separator or scheme.lower() != 'bearer' or not supplied:
        supplied = ''
    try:
        tokens = parse_api_tokens(
            current_app.config.get('API_TOKEN'), current_app.config.get('API_TOKENS')
        )
    except ValueError:
        tokens = {}
    scopes = None
    for active_token, active_scopes in tokens.items():
        if hmac.compare_digest(supplied.encode('utf-8'), active_token.encode('utf-8')):
            scopes = active_scopes
    if scopes is None:
        _audit_auth_failure('api_auth_gagal', {'status': 401})
        response = jsonify({'error': 'Token akses tidak valid atau tidak disertakan.'})
        response.status_code = 401
        response.headers['WWW-Authenticate'] = 'Bearer'
        return response
    required_scope = 'read' if request.method in ('GET', 'HEAD', 'OPTIONS') else 'write'
    if required_scope not in scopes:
        _audit_auth_failure('api_scope_ditolak', {'status': 403, 'scope': required_scope})
        return jsonify({'error': f'Token tidak memiliki scope {required_scope}.'}), 403
    g.api_scopes = scopes
    token_hash = hashlib.sha256(supplied.encode('utf-8')).hexdigest()
    token_row = db.session.query(ApiToken).filter_by(token_hash=token_hash, is_active=True).first()
    if token_row is not None and token_row.expires_at is not None and token_row.expires_at <= datetime.now(timezone.utc):
        _audit_auth_failure('api_token_kedaluwarsa', {'status': 401})
        return jsonify({'error': 'Token API sudah kedaluwarsa.'}), 401
    if token_row is not None:
        g.api_user_id = token_row.user_id
        g.api_role = token_row.role
        g.api_token_id = token_row.id
    else:
        # Compatibility path for env bearer tokens during token-table rollout.
        service_user = db.session.query(Pengguna).filter_by(username='api-service').first()
        if service_user is None:
            service_user = Pengguna(username='api-service', password_hash='!service-token!', role='service', aktif=True)
            db.session.add(service_user)
            try:
                db.session.flush()
            except IntegrityError:
                # Another worker may have created the compatibility principal
                # concurrently. Reuse it instead of surfacing a 500.
                db.session.rollback()
                service_user = db.session.query(Pengguna).filter_by(username='api-service').first()
                if service_user is None:
                    raise
        g.api_user_id = service_user.id
        g.api_role = 'service'
        g.api_token_id = None
    return None
