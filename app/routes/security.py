import hmac

from flask import current_app, g, jsonify, request

from app.routes import api_bp
from app.security_tokens import parse_api_tokens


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
        response = jsonify({'error': 'Token akses tidak valid atau tidak disertakan.'})
        response.status_code = 401
        response.headers['WWW-Authenticate'] = 'Bearer'
        return response
    required_scope = 'read' if request.method in ('GET', 'HEAD', 'OPTIONS') else 'write'
    if required_scope not in scopes:
        return jsonify({'error': f'Token tidak memiliki scope {required_scope}.'}), 403
    g.api_scopes = scopes
    return None
