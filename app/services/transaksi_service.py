import hashlib
import json
import secrets
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy import func, select, update

from app import db
from app.business_time import business_today
from app.repositories import transaksi_repository
from app.models import (
    Barang, DetailTransaksi, IdempotencyRecord, Pelanggan, ReturTransaksi, StockAdjustment,
    TransaksiHeader,
)
from app.audit import record_audit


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
    item_ids = {line['barang_id'] for line in lines}
    items = db.session.scalars(select(Barang).where(Barang.id.in_(item_ids))).all()
    by_id = {item.id: item for item in items}
    return sum((Decimal(str(line.get('harga_satuan_override', by_id[line['barang_id']].harga)))
                * line['jumlah_terjual'] for line in lines if line['barang_id'] in by_id), Decimal('0.00'))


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
    return_header = kwargs.get('return_header', False)
    remaining = record_sale_batch(
        [{'barang_id': item_id, 'jumlah_terjual': quantity}], sold_on, **kwargs,
    )
    if return_header:
        stock, header_id = remaining
        return stock[item_id], header_id
    return remaining[item_id]


def record_sale_batch(lines, sold_on, client_key=None, **kwargs):
    normalized_lines = []
    for line in lines:
        normalized = dict(line)
        if normalized.get('satuan') == 'dus':
            item = db.session.get(Barang, normalized['barang_id'])
            if item is None:
                raise ValueError('Barang tidak ditemukan.')
            pack_size = int(item.isi_per_dus or 1)
            if pack_size <= 1:
                raise ValueError('Barang ini tidak dapat dijual per dus.')
            pack_price = Decimal(str(item.harga_dus or 0))
            if pack_price <= 0:
                pack_price = Decimal(str(item.harga)) * pack_size
            normalized['jumlah_terjual'] *= pack_size
            normalized['harga_satuan_override'] = pack_price / Decimal(pack_size)
            normalized['satuan'] = 'eceran'
        normalized_lines.append(normalized)
    lines = normalized_lines
    try:
        discount = Decimal(str(kwargs.pop('diskon', 0) or 0))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('Diskon harus berupa angka yang valid.') from exc
    if not discount.is_finite():
        raise ValueError('Diskon harus berupa angka yang valid.')
    discount = discount.quantize(Decimal('0.01'))
    gross = _total_for_lines(lines)
    if discount < 0 or discount > gross:
        raise ValueError('Diskon harus antara Rp 0.00 dan subtotal transaksi.')
    discount = discount.quantize(Decimal('0.01'))
    status_bayar = kwargs.get('status_bayar', 'lunas')
    nama_pelanggan = kwargs.get('nama_pelanggan')
    customer_id = kwargs.pop('pelanggan_id', None)
    if status_bayar == 'kasbon' and nama_pelanggan:
        nama_pelanggan = ' '.join(nama_pelanggan.split())
        kwargs['nama_pelanggan'] = nama_pelanggan
        customer = db.session.scalar(select(Pelanggan).where(
            func.lower(Pelanggan.nama) == nama_pelanggan.strip().casefold()
        ).limit(1).with_for_update())
        if customer is None:
            customer = Pelanggan(nama=' '.join(nama_pelanggan.split()))
            db.session.add(customer)
            db.session.flush()
        customer_id = customer.id
    nominal_bayar = kwargs.pop('nominal_bayar', Decimal('0'))
    nominal_bayar, sisa_piutang = validate_payment(
        gross - discount, nominal_bayar, status_bayar, nama_pelanggan,
    )
    if status_bayar == 'kasbon' and customer_id:
        customer = db.session.get(Pelanggan, customer_id)
        if customer and customer.limit_kasbon and customer.limit_kasbon > 0:
            current = db.session.query(func.coalesce(func.sum(TransaksiHeader.sisa_piutang), 0)).filter(
                TransaksiHeader.status_bayar == 'kasbon',
                (TransaksiHeader.pelanggan_id == customer_id)
                | (func.lower(TransaksiHeader.nama_pelanggan) == customer.nama.casefold()),
            ).scalar()
            if Decimal(str(current or 0)) + sisa_piutang > Decimal(str(customer.limit_kasbon)):
                raise ValueError('Transaksi ditolak: limit kasbon pelanggan akan terlampaui.')
    kwargs.update(nominal_bayar=nominal_bayar, sisa_piutang=sisa_piutang)
    try:
        return transaksi_repository.record_sale_batch(
            lines, sold_on, client_key=client_key, diskon=discount,
            pelanggan_id=customer_id, **kwargs,
        )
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


def search_receipts(query='', page=1, per_page=25):
    rows = transaksi_repository.latest_receipts(5000)
    needle = (query or '').strip().casefold()
    if needle:
        rows = [row for row in rows if needle in row['kode'].casefold()
                or needle in (row.get('nama_pelanggan') or '').casefold()]
    total = len(rows)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(page, 1), pages)
    return rows[(page - 1) * per_page:page * per_page], total, pages, page


def mark_receipt_paid(header_id, user_id=None):
    try:
        return transaksi_repository.mark_receipt_paid(header_id, user_id=user_id)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def void_receipt(header_id, reason, user_id=None):
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('Alasan void wajib diisi.')
    try:
        header = db.session.scalar(select(TransaksiHeader).where(
            TransaksiHeader.id == header_id,
        ).with_for_update())
        if header is None:
            return None
        if header.status_bayar == 'void':
            raise ValueError('Transaksi ini sudah di-void.')
        if db.session.scalar(select(ReturTransaksi.id).where(
            ReturTransaksi.transaksi_asal_id == header_id,
        ).limit(1)):
            raise ValueError('Transaksi yang sudah memiliki retur tidak dapat di-void.')
        for detail in header.detail:
            item = db.session.scalar(select(Barang).where(
                Barang.id == detail.barang_id,
            ).with_for_update())
            if item is None:
                continue
            before = item.stok
            item.stok += detail.jumlah_terjual
            db.session.add(StockAdjustment(
                barang_id=item.id, referensi_tipe='pembatalan',
                referensi_id=f'void-{header.id}-{detail.id}',
                delta_qty=detail.jumlah_terjual, stok_sebelum=before,
                stok_sesudah=item.stok, user_id=user_id,
                catatan=f'Void TRX-{header.id}: {reason.strip()[:400]}',
            ))
        old_status = header.status_bayar
        header.status_bayar = 'void'
        header.sisa_piutang = Decimal('0.00')
        header.void_alasan = reason.strip()[:500]
        record_audit('transaksi_void', 'transaksi_header', header.id, user_id=user_id,
                     detail={'status_sebelumnya': old_status, 'alasan': header.void_alasan,
                             'stok_dikembalikan': sum(d.jumlah_terjual for d in header.detail)})
        db.session.commit()
        return header
    except Exception:
        db.session.rollback()
        raise


def apply_kasbon_installment(header_id, amount, user_id=None):
    """Apply one partial or final payment to a kasbon receipt atomically."""
    payment = Decimal(str(amount)).quantize(Decimal('0.01'))
    if payment <= 0:
        raise ValueError('Nominal cicilan harus lebih dari Rp 0.00.')
    try:
        header = db.session.scalar(
            select(TransaksiHeader).where(TransaksiHeader.id == header_id).with_for_update()
        )
        if header is None:
            return None
        if header.status_bayar != 'kasbon' or Decimal(str(header.sisa_piutang or 0)) <= 0:
            raise ValueError('Transaksi ini tidak memiliki sisa kasbon.')
        outstanding = Decimal(str(header.sisa_piutang))
        if payment > outstanding:
            raise ValueError('Nominal cicilan tidak boleh melebihi sisa kasbon.')
        remaining = outstanding - payment
        header.nominal_bayar = Decimal(str(header.nominal_bayar or 0)) + payment
        header.sisa_piutang = remaining
        if remaining == 0:
            header.status_bayar = 'lunas'
        record_audit(
            'kasbon_dicicil', 'transaksi_header', header.id, user_id=user_id,
            detail={
                'nominal_cicilan': f'{payment:.2f}',
                'sisa_piutang': f'{remaining:.2f}',
                'status_bayar': header.status_bayar,
            },
        )
        db.session.commit()
        return header
    except Exception:
        db.session.rollback()
        raise


def record_return(header_id, barang_asal_id, qty_retur, jenis_retur,
                  kondisi_barang, alasan, user_id=None, tanggal=None,
                  barang_pengganti_id=None, qty_pengganti=0):
    """Record a return/exchange with stock and audit changes in one transaction."""
    if isinstance(qty_retur, bool) or not isinstance(qty_retur, int) or qty_retur <= 0:
        raise ValueError('Jumlah barang retur harus bilangan bulat positif.')
    if isinstance(qty_pengganti, bool) or not isinstance(qty_pengganti, int) or qty_pengganti < 0:
        raise ValueError('Jumlah barang pengganti tidak valid.')
    if jenis_retur not in {'refund', 'tukar_barang_lain', 'tukar_barang_sama'}:
        raise ValueError('Jenis retur tidak valid.')
    if kondisi_barang not in {'layak_jual', 'rusak'}:
        raise ValueError('Kondisi barang tidak valid.')
    if not isinstance(alasan, str) or not alasan.strip():
        raise ValueError('Alasan retur wajib diisi.')

    is_exchange = jenis_retur != 'refund'
    if is_exchange and (not barang_pengganti_id or qty_pengganti <= 0):
        raise ValueError('Barang pengganti dan jumlahnya wajib diisi untuk penukaran.')
    if not is_exchange and (barang_pengganti_id is not None or qty_pengganti != 0):
        raise ValueError('Retur refund tidak boleh memiliki barang pengganti.')
    if jenis_retur == 'tukar_barang_sama' and barang_pengganti_id != barang_asal_id:
        raise ValueError('Penukaran barang sama harus memilih barang asal sebagai pengganti.')

    try:
        header = db.session.scalar(
            select(TransaksiHeader).where(TransaksiHeader.id == header_id).with_for_update()
        )
        if header is None:
            return None
        if header.status_bayar == 'void':
            raise ValueError('Transaksi yang sudah di-void tidak dapat diretur.')
        details = db.session.query(DetailTransaksi).filter_by(
            transaksi_id=header_id, barang_id=barang_asal_id,
        ).all()
        if not details:
            raise ValueError('Barang asal tidak tercatat pada struk ini.')
        sold_qty = sum(row.jumlah_terjual for row in details)
        already_returned = db.session.query(func.coalesce(func.sum(ReturTransaksi.qty_retur), 0)).filter(
            ReturTransaksi.transaksi_asal_id == header_id,
            ReturTransaksi.barang_asal_id == barang_asal_id,
        ).scalar()
        if qty_retur > sold_qty - int(already_returned or 0):
            raise ValueError('Jumlah retur melebihi sisa barang pada struk.')
        source_value = sum(
            (Decimal(str(row.harga_satuan)) * row.jumlah_terjual for row in details),
            Decimal('0.00'),
        )
        source_unit_price = (source_value / Decimal(sold_qty)).quantize(Decimal('0.01'))
        source = db.session.scalar(
            select(Barang).where(Barang.id == barang_asal_id).with_for_update()
        )
        if source is None:
            raise ValueError('Barang asal tidak ditemukan.')

        replacement = None
        if is_exchange:
            replacement = db.session.scalar(
                select(Barang).where(Barang.id == barang_pengganti_id).with_for_update()
            )
            if replacement is None:
                raise ValueError('Barang pengganti tidak ditemukan.')
            if replacement.stok < qty_pengganti:
                raise ValueError(f'Stok barang pengganti tidak mencukupi. Sisa stok: {replacement.stok}.')

        replacement_value = (
            Decimal(str(replacement.harga)) * qty_pengganti if replacement else Decimal('0.00')
        )
        return_value = (source_unit_price * qty_retur).quantize(Decimal('0.01'))
        raw_difference = (replacement_value - return_value).quantize(Decimal('0.01'))
        difference = raw_difference
        applied_to_debt = Decimal('0.00')
        if header.status_bayar == 'kasbon' and Decimal(str(header.sisa_piutang or 0)) > 0:
            outstanding = Decimal(str(header.sisa_piutang))
            refund_value = max(Decimal('0.00'), -raw_difference)
            applied_to_debt = min(refund_value, outstanding)
            header.sisa_piutang = outstanding - applied_to_debt
            if header.sisa_piutang == 0:
                header.status_bayar = 'lunas'
            difference = raw_difference + applied_to_debt
        row = ReturTransaksi(
            kode_retur=f'RET-{secrets.token_hex(8).upper()}',
            transaksi_asal_id=header_id,
            tanggal=tanggal or business_today(),
            jenis_retur=jenis_retur,
            kondisi_barang=kondisi_barang,
            barang_asal_id=barang_asal_id,
            qty_retur=qty_retur,
            barang_pengganti_id=barang_pengganti_id,
            qty_pengganti=qty_pengganti,
            selisih_uang=difference,
            piutang_dipotong=applied_to_debt,
            alasan=alasan.strip(),
            user_id=user_id,
        )
        db.session.add(row)
        db.session.flush()

        if kondisi_barang == 'layak_jual':
            source.stok += qty_retur
            db.session.add(StockAdjustment(
                barang_id=source.id, referensi_tipe='koreksi', referensi_id=f'{row.id}:asal',
                delta_qty=qty_retur, stok_sebelum=source.stok - qty_retur,
                stok_sesudah=source.stok, user_id=user_id,
                catatan=f'Retur layak jual {row.kode_retur}',
            ))
        if replacement:
            before = replacement.stok
            replacement.stok -= qty_pengganti
            db.session.add(StockAdjustment(
                barang_id=replacement.id, referensi_tipe='koreksi', referensi_id=f'{row.id}:pengganti',
                delta_qty=-qty_pengganti, stok_sebelum=before,
                stok_sesudah=replacement.stok, user_id=user_id,
                catatan=f'Barang pengganti {row.kode_retur}',
            ))
        record_audit(
            'retur_transaksi_dicatat', 'retur_transaksi', row.id, user_id=user_id,
            detail={
                'kode_retur': row.kode_retur, 'transaksi_asal_id': header_id,
                'barang_asal_id': barang_asal_id, 'qty_retur': qty_retur,
                'kondisi_barang': kondisi_barang, 'barang_pengganti_id': barang_pengganti_id,
                'qty_pengganti': qty_pengganti, 'selisih_uang': f'{difference:.2f}',
                'alasan': alasan.strip(),
                'kerugian_barang_rusak': qty_retur if kondisi_barang == 'rusak' else 0,
                'pengurang_piutang_kasbon': f'{applied_to_debt:.2f}',
            },
        )
        db.session.commit()
        return row
    except Exception:
        db.session.rollback()
        raise
