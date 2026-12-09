from werkzeug.security import check_password_hash, generate_password_hash
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.repositories import pengguna_repository
from app.repositories.pengguna_repository import LastActiveAdminError
from app.models import AuditLog, Pengguna
from app.audit import record_audit
from sqlalchemy import select


def authenticate(username, password):
    user = pengguna_repository.get_by_username(username)
    if user is None or not user.aktif or not check_password_hash(user.password_hash, password):
        return None
    return user


def create_user(username, password, role, user_id=None):
    try:
        return pengguna_repository.create_user(
            username, generate_password_hash(password), role, user_id=user_id
        )
    except SQLAlchemyError:
        db.session.rollback()
        raise


def list_users():
    try:
        return pengguna_repository.list_users()
    except SQLAlchemyError:
        db.session.rollback()
        raise


def set_active(user_id, active, actor_id=None):
    try:
        return pengguna_repository.set_active(user_id, active, actor_id=actor_id)
    except LastActiveAdminError:
        db.session.rollback()
        raise
    except SQLAlchemyError:
        db.session.rollback()
        raise


def set_role(user_id, role, actor_id=None):
    try:
        return pengguna_repository.set_role(user_id, role, actor_id=actor_id)
    except LastActiveAdminError:
        db.session.rollback()
        raise


def change_password(user_id, old_password, new_password, confirmation):
    if not isinstance(new_password, str) or len(new_password) < 6:
        raise ValueError('Kata sandi baru minimal 6 karakter.')
    if new_password != confirmation:
        raise ValueError('Konfirmasi kata sandi baru tidak cocok.')
    try:
        user = db.session.scalar(select(Pengguna).where(Pengguna.id == user_id).with_for_update())
        if user is None or not check_password_hash(user.password_hash, old_password or ''):
            raise ValueError('Kata sandi lama tidak sesuai.')
        user.password_hash = generate_password_hash(new_password)
        record_audit('password_diubah', 'pengguna', user.id, user_id=user.id)
        db.session.commit()
        return user
    except Exception:
        db.session.rollback()
        raise


def latest_audit_logs(limit=50):
    return db.session.query(AuditLog, Pengguna.username).outerjoin(
        Pengguna, Pengguna.id == AuditLog.user_id,
    ).order_by(AuditLog.timestamp_utc.desc(), AuditLog.id.desc()).limit(limit).all()
