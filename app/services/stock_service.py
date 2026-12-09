from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import select
from decimal import Decimal
import secrets

from app import db
from app.audit import record_audit
from app.models import Barang, StockAdjustment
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


def adjust_stock_count(item_id, new_stock, reason, user_id=None):
    if isinstance(new_stock, bool) or not isinstance(new_stock, int) or new_stock < 0:
        raise ValueError('Stok fisik baru harus bilangan bulat non-negatif.')
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('Catatan alasan wajib diisi.')
    try:
        item = db.session.scalar(select(Barang).where(Barang.id == item_id).with_for_update())
        if item is None:
            return None
        old_stock = item.stok
        delta = new_stock - old_stock
        item.stok = new_stock
        if delta:
            db.session.add(StockAdjustment(
                barang_id=item.id, referensi_tipe='stock_opname',
                referensi_id=f'opname-{secrets.token_hex(8)}', delta_qty=delta,
                stok_sebelum=old_stock, stok_sesudah=new_stock, user_id=user_id,
                catatan=reason.strip()[:500],
            ))
        record_audit('stok_opname_diperbarui', 'barang', item.id, user_id=user_id,
                     detail={'stok_lama': old_stock, 'stok_baru': new_stock,
                             'selisih': delta, 'alasan': reason.strip()})
        db.session.commit()
        return item
    except Exception:
        db.session.rollback()
        raise
