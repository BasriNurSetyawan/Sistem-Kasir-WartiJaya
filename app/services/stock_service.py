from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.repositories import stock_repository


def receive_stock(item_id, quantity, reference_id, note=None, user_id=None, satuan='pcs'):
    try:
        return stock_repository.receive_stock(item_id, quantity, reference_id, note, user_id, satuan=satuan)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def cancel_receipt(adjustment_id, user_id=None):
    try:
        return stock_repository.cancel_receipt(adjustment_id, user_id)
    except SQLAlchemyError:
        db.session.rollback()
        raise
