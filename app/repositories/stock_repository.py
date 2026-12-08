from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app import db
from app.audit import record_audit
from app.models import Barang, StockAdjustment


class StockItemNotFound(Exception):
    pass


class DuplicateStockReference(Exception):
    pass


class InvalidStockAdjustment(Exception):
    pass


def _commit_adjustment(adjustment):
    try:
        db.session.add(adjustment)
        db.session.flush()
        db.session.commit()
        return adjustment
    except IntegrityError as exc:
        db.session.rollback()
        raise DuplicateStockReference from exc
    except Exception:
        db.session.rollback()
        raise


def receive_stock(item_id, quantity, reference_id, note=None, user_id=None, satuan='pcs'):
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise InvalidStockAdjustment('Jumlah penerimaan harus bilangan bulat positif.')
    existing = db.session.scalar(select(StockAdjustment.id).where(
        StockAdjustment.referensi_tipe == 'penerimaan',
        StockAdjustment.referensi_id == reference_id,
    ))
    if existing:
        raise DuplicateStockReference
    item = db.session.scalar(select(Barang).where(Barang.id == item_id).with_for_update())
    if item is None:
        raise StockItemNotFound
    before = item.stok
    if satuan not in ('pcs', 'eceran', 'dus', 'kemasan'):
        raise InvalidStockAdjustment('Satuan penerimaan harus pcs/eceran atau dus/kemasan.')
    multiplier = item.isi_per_dus if satuan in ('dus', 'kemasan') else 1
    quantity = quantity * multiplier
    try:
        result = db.session.execute(update(Barang).where(
            Barang.id == item_id, Barang.stok == before,
        ).values(stok=Barang.stok + quantity))
        if result.rowcount != 1:
            raise InvalidStockAdjustment('Stok berubah bersamaan; silakan ulangi penerimaan.')
        adjustment = StockAdjustment(
            barang_id=item_id, referensi_tipe='penerimaan', referensi_id=reference_id,
            delta_qty=quantity, stok_sebelum=before, stok_sesudah=before + quantity,
            catatan=note or f'Penerimaan {satuan}', user_id=user_id,
        )
        db.session.add(adjustment)
        db.session.flush()
        record_audit('stok_diterima', 'stock_adjustment', adjustment.id, user_id=user_id,
                     detail={'barang_id': item_id, 'delta_qty': quantity, 'reference_id': reference_id})
        db.session.commit()
        return adjustment
    except IntegrityError as exc:
        db.session.rollback()
        raise DuplicateStockReference from exc
    except Exception:
        db.session.rollback()
        raise


def cancel_receipt(adjustment_id, user_id=None):
    receipt = db.session.scalar(select(StockAdjustment).where(
        StockAdjustment.id == adjustment_id,
        StockAdjustment.referensi_tipe == 'penerimaan',
    ).with_for_update())
    if receipt is None:
        raise StockItemNotFound
    duplicate = db.session.scalar(select(StockAdjustment.id).where(
        StockAdjustment.referensi_tipe == 'pembatalan',
        StockAdjustment.referensi_id == receipt.referensi_id,
    ))
    if duplicate:
        raise DuplicateStockReference
    item = db.session.scalar(select(Barang).where(Barang.id == receipt.barang_id).with_for_update())
    if item is None:
        raise StockItemNotFound
    before = item.stok
    quantity = receipt.delta_qty
    try:
        result = db.session.execute(update(Barang).where(
            Barang.id == receipt.barang_id,
            Barang.stok == before,
            Barang.stok >= quantity,
        ).values(stok=Barang.stok - quantity))
        if result.rowcount != 1:
            raise InvalidStockAdjustment('Pembatalan ditolak karena stok saat ini tidak mencukupi.')
        cancellation = StockAdjustment(
            barang_id=receipt.barang_id, referensi_tipe='pembatalan',
            referensi_id=receipt.referensi_id, delta_qty=-quantity,
            stok_sebelum=before, stok_sesudah=before - quantity,
            catatan=f'Pembatalan penerimaan #{receipt.id}', user_id=user_id,
        )
        db.session.add(cancellation)
        db.session.flush()
        record_audit('stok_penerimaan_dibatalkan', 'stock_adjustment', cancellation.id,
                     user_id=user_id, detail={'barang_id': receipt.barang_id, 'delta_qty': -quantity,
                                              'referensi_penerimaan': receipt.id})
        db.session.commit()
        return cancellation
    except IntegrityError as exc:
        db.session.rollback()
        raise DuplicateStockReference from exc
    except Exception:
        db.session.rollback()
        raise
