"""Parsing and validation for legacy and rotating API bearer tokens."""


ALLOWED_SCOPES = {'read', 'write'}


def parse_api_tokens(legacy_token=None, configured=None):
    active = {}

    def add(token, scopes):
        if not isinstance(token, str) or len(token) < 32 or not token.isascii():
            raise ValueError('Setiap API token harus ASCII dan minimal 32 karakter.')
        if isinstance(scopes, str):
            scopes = {part.strip().lower() for part in scopes.replace(',', '+').split('+') if part.strip()}
        else:
            scopes = {str(part).strip().lower() for part in (scopes or [])}
        if not scopes or not scopes.issubset(ALLOWED_SCOPES):
            raise ValueError('Scope API token hanya boleh read dan/atau write.')
        active[token] = active.get(token, set()) | scopes

    if legacy_token:
        add(legacy_token, ALLOWED_SCOPES)

    if isinstance(configured, dict):
        for token, scopes in configured.items():
            add(token, scopes)
    elif isinstance(configured, (list, tuple, set)):
        for item in configured:
            if isinstance(item, dict):
                add(item.get('token'), item.get('scopes', ALLOWED_SCOPES))
            elif isinstance(item, str):
                token, separator, scopes = item.partition('|')
                add(token.strip(), scopes if separator else ALLOWED_SCOPES)
            else:
                raise ValueError('Format API_TOKENS tidak valid.')
    elif isinstance(configured, str) and configured.strip():
        delimiter = ';' if ';' in configured else ','
        for entry in configured.split(delimiter):
            token, separator, scopes = entry.strip().partition('|')
            if not separator and ':' in entry:
                candidate, colon, candidate_scopes = entry.rpartition(':')
                if set(candidate_scopes.replace(',', '+').split('+')).issubset(ALLOWED_SCOPES):
                    token, scopes, separator = candidate, candidate_scopes, colon
            add(token.strip(), scopes if separator else ALLOWED_SCOPES)
    elif configured not in (None, ''):
        raise ValueError('Format API_TOKENS tidak valid.')

    return active
