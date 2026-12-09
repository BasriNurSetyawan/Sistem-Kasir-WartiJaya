from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import secrets

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.audit import record_audit
from app.models import Barang, DetailBelanja, RekapBelanja, StockAdjustment
from app.repositories import belanja_repository


def list_summaries(page, per_page):
    try:
        return belanja_repository.list_summaries(page, per_page)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def list_details(page, per_page):
    try:
        return belanja_repository.list_details(page, per_page)
    except SQLAlchemyError:
        db.session.rollback()
        raise


def record_purchase_note(outlet, purchased_on, nama_barang, jumlah, harga_beli_satuan,
                         item_id=None, user_id=None, kategori_arus_kas='Kulakan Barang'):
    if not isinstance(outlet, str) or not outlet.strip():
        raise ValueError('Nama outlet/pemasok wajib diisi.')
    if not isinstance(nama_barang, str) or not nama_barang.strip():
        raise ValueError('Nama barang pada nota wajib diisi.')
    if isinstance(jumlah, bool) or not isinstance(jumlah, int) or jumlah <= 0:
        raise ValueError('Jumlah barang masuk harus bilangan bulat positif.')
    try:
        unit_cost = Decimal(str(harga_beli_satuan or 0)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('Harga beli satuan tidak valid.') from exc
    if not unit_cost.is_finite() or unit_cost < 0:
        raise ValueError('Harga beli satuan harus non-negatif.')
    if not isinstance(purchased_on, date):
        raise ValueError('Tanggal nota tidak valid.')
    try:
        item = None
        if item_id is not None:
            item = db.session.scalar(select(Barang).where(Barang.id == item_id).with_for_update())
            if item is None:
                raise ValueError('Barang katalog tidak ditemukan.')
        total = unit_cost * jumlah
        source_hash = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
        summary = RekapBelanja(
            outlet=outlet.strip(), tanggal_acuan=purchased_on, tanggal_selesai=None,
            cakupan='tanggal', keterangan_tanggal=purchased_on.isoformat(), total=total,
            source_file='nota_manual', source_sha256=source_hash,
            source_sheet='input_manual', source_row=1,
            kategori_arus_kas=kategori_arus_kas,
        )
        detail = DetailBelanja(
            outlet=outlet.strip(), tanggal=purchased_on, nama_barang=nama_barang.strip(),
            jumlah_asli=str(jumlah), harga_total=total, kemungkinan_duplikat=False,
            source_file='nota_manual', source_sha256=source_hash,
            source_sheet='input_manual', source_row=1,
        )
        db.session.add_all([summary, detail])
        if item:
            old_stock = item.stok
            old_cost = Decimal(str(item.harga_beli or 0))
            item.stok += jumlah
            if unit_cost > 0:
                item.harga_beli = unit_cost
            db.session.flush()
            db.session.add(StockAdjustment(
                barang_id=item.id, referensi_tipe='penerimaan',
                referensi_id=f'manual-{summary.id}', delta_qty=jumlah,
                stok_sebelum=old_stock, stok_sesudah=item.stok, user_id=user_id,
                catatan=f'Nota belanja {outlet.strip()}'[:500],
            ))
            record_audit(
                'nota_belanja_ditautkan_ke_barang', 'barang', item.id, user_id=user_id,
                detail={
                    'nota_id': summary.id, 'qty_masuk': jumlah,
                    'stok_lama': old_stock, 'stok_baru': item.stok,
                    'harga_modal_lama': f'{old_cost:.2f}',
                    'harga_modal_baru': f'{Decimal(str(item.harga_beli or 0)):.2f}',
                },
            )
        db.session.commit()
        return summary, detail
    except Exception:
        db.session.rollback()
        raise
