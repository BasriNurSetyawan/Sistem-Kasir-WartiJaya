"""Helpers for appending audit records inside the caller's database transaction."""

from app import db
from app.models import AuditLog


def record_audit(operasi, entitas, entitas_id=None, *, user_id=None, detail=None):
    db.session.add(AuditLog(
        user_id=user_id,
        operasi=operasi,
        entitas=entitas,
        entitas_id=str(entitas_id) if entitas_id is not None else None,
        detail=detail or {},
    ))
