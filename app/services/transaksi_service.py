import hashlib
import json
from decimal import Decimal

from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy import select

from app import db
from app.repositories import transaksi_repository
from app.models import Barang, IdempotencyRecord


class IdempotencyConflict(Exception):
    """An idempotency key is active or was reused for a different request."""


def validate_payment(total_belanja, nominal_bayar=Decimal('0'), status_bayar='lunas',
                     nama_pelanggan=None):
    """Validate payment semantics shared by API, UI, and service callers."""
    total = Decimal(str(total_belanja)).quantize(Decimal('0.01'))
    nominal = Decimal(str(nominal_bayar or 0)).quantize(Decimal('0.01'))
    if nominal < 0:
        raise ValueError('nominal_bayar harus berupa angka non-negatif.')
    if status_bayar == 'transfer':
        status_bayar = 'transfer_qris'
    if status_bayar not in {'lunas', 'transfer_qris', 'kasbon'}:
        raise ValueError('status_bayar harus lunas, transfer_qris, atau kasbon.')
    if nominal > 0 and nominal < total and status_bayar != 'kasbon':
        raise ValueError('Transaksi dengan nominal bayar kurang dari total belanja tidak dapat berstatus Lunas.')
    if status_bayar == 'kasbon' and not (isinstance(nama_pelanggan, str) and nama_pelanggan.strip()):
        raise ValueError('Nama pelanggan wajib diisi untuk transaksi kasbon.')
    outstanding = max(total - nominal, Decimal('0.00')) if status_bayar == 'kasbon' else Decimal('0.00')
    return nominal, outstanding


def _total_for_lines(lines):
    quantities = {}
    for line in lines:
        quantities[line['barang_id']] = quantities.get(line['barang_id'], 0) + line['jumlah_terjual']
    items = db.session.scalars(select(Barang).where(Barang.id.in_(quantities))).all()
    by_id = {item.id: item for item in items}
    return sum((Decimal(str(by_id[item_id].harga)) * quantity
                for item_id, quantity in quantities.items() if item_id in by_id), Decimal('0.00'))


def _existing_idempotency_result(key, endpoint, request_hash):
    record = db.session.query(IdempotencyRecord).filter_by(idempotency_key=key).first()
    if record is None:
        return None
    if record.endpoint != endpoint or record.request_hash != request_hash:
        raise IdempotencyConflict('Idempotency-Key sudah digunakan untuk request lain.')
    if record.status == 'completed' and record.response_payload is not None:
        return record.response_payload, 201
    raise IdempotencyConflict('Request dengan Idempotency-Key ini masih diproses; silakan ulangi.')


def execute_idempotent_transaction(key, endpoint, payload, operation):
    """Commit the claim, sale, audit, and replayable response in one transaction."""
    canonical = json.dumps({'endpoint': endpoint, 'payload': payload}, sort_keys=True,
                           separators=(',', ':'), ensure_ascii=False, default=str)
    request_hash = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
    try:
        result = _existing_idempotency_result(key, endpoint, request_hash)
        if result is not None:
            db.session.rollback()
            return result
        claim = IdempotencyRecord(
            idempotency_key=key, endpoint=endpoint, request_hash=request_hash,
            status='in_progress',
        )
        db.session.add(claim)
        db.session.flush()
        response_payload, transaction_id = operation()
        claim.status = 'completed'
        claim.transaksi_id = transaction_id
        claim.response_payload = response_payload
        db.session.commit()
        return response_payload, 201
    except (IntegrityError, OperationalError) as exc:
        db.session.rollback()
        try:
            result = _existing_idempotency_result(key, endpoint, request_hash)
            if result is not None:
                db.session.rollback()
                return result
        except IdempotencyConflict:
            raise
        except SQLAlchemyError:
            db.session.rollback()
        raise IdempotencyConflict('Request dengan Idempotency-Key yang sama sedang diproses; silakan ulangi.') from exc
    except Exception:
        # The in_progress claim is part of the sale transaction, so rollback also
        # removes it and leaves the same key safe to retry after validation errors.
        db.session.rollback()
        raise


def record_sale(item_id, quantity, sold_on, **kwargs):
    nominal_bayar = kwargs.pop('nominal_bayar', Decimal('0'))
    status_bayar = kwargs.get('status_bayar', 'lunas')
    nama_pelanggan = kwargs.get('nama_pelanggan')
    nominal_bayar, sisa_piutang = validate_payment(
        _total_for_lines([{'barang_id': item_id, 'jumlah_terjual': quantity}]),
        nominal_bayar, status_bayar, nama_pelanggan,
    )
    kwargs.update(nominal_bayar=nominal_bayar, sisa_piutang=sisa_piutang)
    try:
        return transaksi_repository.record_sale(item_id, quantity, sold_on, **kwargs)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def record_sale_batch(lines, sold_on, client_key=None, **kwargs):
    nominal_bayar = kwargs.pop('nominal_bayar', Decimal('0'))
    status_bayar = kwargs.get('status_bayar', 'lunas')
    nama_pelanggan = kwargs.get('nama_pelanggan')
    nominal_bayar, sisa_piutang = validate_payment(
        _total_for_lines(lines), nominal_bayar, status_bayar, nama_pelanggan,
    )
    kwargs.update(nominal_bayar=nominal_bayar, sisa_piutang=sisa_piutang)
    try:
        return transaksi_repository.record_sale_batch(lines, sold_on, client_key=client_key, **kwargs)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def latest_sales(limit=8):
    try:
        return transaksi_repository.latest_sales(limit)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def latest_receipts(limit=50):
    try:
        return transaksi_repository.latest_receipts(limit)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def mark_receipt_paid(header_id, user_id=None):
    try:
        return transaksi_repository.mark_receipt_paid(header_id, user_id=user_id)
    except SQLAlchemyError:
        db.session.rollback()
        raise
