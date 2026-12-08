"""Helpers for appending audit records inside the caller's database transaction."""

from app import db
from app.models import AuditLog
from datetime import datetime, timezone
from flask import has_request_context, request, g


def record_audit(operasi, entitas, entitas_id=None, *, user_id=None, detail=None):
    request_id = getattr(g, 'request_id', None) if has_request_context() else None
    db.session.add(AuditLog(
        user_id=user_id,
        operasi=operasi,
        entitas=entitas,
        entitas_id=str(entitas_id) if entitas_id is not None else None,
        detail=detail or {},
        detail_json=detail or {},
        request_id=request_id,
        ip_address=(request.remote_addr if has_request_context() else None),
        user_agent=(request.headers.get('User-Agent', '')[:512] if has_request_context() else None),
        endpoint=(request.endpoint or request.path if has_request_context() else None),
        timestamp_utc=datetime.now(timezone.utc),
    ))
