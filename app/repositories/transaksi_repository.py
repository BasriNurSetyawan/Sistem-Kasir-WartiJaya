from collections import defaultdict
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import func, select, update
from sqlalchemy.orm import joinedload

from app import db
from app.models import Barang, DetailTransaksi, ReturTransaksi, StockAdjustment, Transaksi, TransaksiHeader
from app.audit import record_audit


class ItemNotFound(Exception):
    pass


class InsufficientStock(Exception):
    def __init__(self, remaining, item_id=None):
        self.remaining = remaining
        self.item_id = item_id


def record_sale_batch(lines, sold_on, client_key=None, *, commit=True, return_header=False,
                      user_id=None, status_bayar='lunas', nama_pelanggan=None,
                      nominal_bayar=0, sisa_piutang=0, diskon=0, pelanggan_id=None):
    """Reserve every line atomically, then persist one header and its details."""
    quantities = defaultdict(int)
    for line in lines:
        item_id, quantity = line['barang_id'], line['jumlah_terjual']
        if (not isinstance(item_id, int) or isinstance(item_id, bool) or item_id <= 0
                or not isinstance(quantity, int) or isinstance(quantity, bool)
                or quantity <= 0):
            raise ValueError('ID barang dan jumlah transaksi harus berupa bilangan bulat positif.')
        quantities[item_id] += quantity
    if not quantities:
        raise ValueError('Minimal satu barang harus dipilih.')

    items = {
        item.id: item for item in db.session.scalars(
            select(Barang).where(Barang.id.in_(quantities), Barang.is_active.is_(True))
        ).all()
    }
    missing = set(quantities) - set(items)
    if missing:
        raise ItemNotFound

    remaining_stock = {}
    try:
        for item_id, quantity in quantities.items():
            result = db.session.execute(
                update(Barang).where(
                    Barang.id == item_id,
                    Barang.stok >= quantity,
                ).values(stok=Barang.stok - quantity)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                db.session.rollback()
                current = db.session.get(Barang, item_id)
                raise InsufficientStock(current.stok if current else 0, item_id)
            # Re-read the value written by the conditional UPDATE. The ORM
            # object was loaded before reservation and may be stale if another
            # cashier committed a sale between that read and this update.
            remaining_stock[item_id] = db.session.scalar(
                select(Barang.stok).where(Barang.id == item_id)
            )

        header = TransaksiHeader(tanggal=sold_on, client_key=client_key,
                                 status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
                                 nominal_bayar=nominal_bayar, sisa_piutang=sisa_piutang,
                                 diskon=diskon, pelanggan_id=pelanggan_id)
        db.session.add(header)
        db.session.flush()
        db.session.add_all([
            DetailTransaksi(
                transaksi_id=header.id,
                barang_id=line['barang_id'],
                jumlah_terjual=line['jumlah_terjual'],
                harga_satuan=line.get('harga_satuan_override', items[line['barang_id']].harga),
                harga_modal=items[line['barang_id']].harga_beli or 0,
            )
            for line in lines
        ])
        db.session.flush()
        for item_id, quantity in quantities.items():
            db.session.add(StockAdjustment(
                barang_id=item_id, referensi_tipe='penjualan',
                referensi_id=f'{header.id}:{item_id}', delta_qty=-quantity,
                stok_sebelum=remaining_stock[item_id] + quantity,
                stok_sesudah=remaining_stock[item_id], user_id=user_id,
                catatan=f'Penjualan TRX-{header.id}',
            ))
        record_audit('transaksi_dibuat', 'transaksi_header', header.id, user_id=user_id,
                     detail={'jumlah_baris': len(quantities), 'jumlah_unit': sum(quantities.values())})
        if commit:
            db.session.commit()
        return (remaining_stock, header.id) if return_header else remaining_stock
    except Exception:
        db.session.rollback()
        raise


def record_sale(item_id, quantity, sold_on, *, commit=True, client_key=None,
                return_header=False, user_id=None, status_bayar='lunas', nama_pelanggan=None,
                nominal_bayar=0, sisa_piutang=0):
    remaining = record_sale_batch(
        [{'barang_id': item_id, 'jumlah_terjual': quantity}], sold_on,
        client_key=client_key, commit=commit, return_header=return_header, user_id=user_id,
        status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
        nominal_bayar=nominal_bayar, sisa_piutang=sisa_piutang,
    )
    if return_header:
        remaining, header_id = remaining
        return remaining[item_id], header_id
    return remaining[item_id]


def mark_receipt_paid(header_id, user_id=None):
    header = db.session.scalar(select(TransaksiHeader).where(TransaksiHeader.id == header_id).with_for_update())
    if header is None:
        return None
    if header.status_bayar == 'kasbon':
        total = max(Decimal('0.00'), sum((Decimal(str(detail.harga_satuan)) * detail.jumlah_terjual
                     for detail in header.detail), Decimal('0.00')) - Decimal(str(header.diskon or 0)))
        header.status_bayar = 'lunas'
        header.nominal_bayar = min(
            total,
            Decimal(str(header.nominal_bayar or 0)) + Decimal(str(header.sisa_piutang or 0)),
        )
        header.sisa_piutang = Decimal('0.00')
        record_audit('kasbon_dilunasi', 'transaksi_header', header.id, user_id=user_id,
                     detail={'nama_pelanggan': header.nama_pelanggan, 'total_belanja': str(total)})
        db.session.commit()
    return header


def _daily_legacy(start, until):
    return db.session.query(
        Transaksi.tanggal,
        func.count(Transaksi.id).label('total_transaksi'),
        func.coalesce(func.sum(Transaksi.jumlah_terjual), 0).label('jumlah_terjual'),
        func.coalesce(
            func.sum(Transaksi.jumlah_terjual * Transaksi.harga_satuan), 0
        ).label('total_penghasilan'),
    ).filter(Transaksi.tanggal.between(start, until), Transaksi.status_bayar != 'void') \
     .group_by(Transaksi.tanggal).all()


def _daily_header(start, until):
    per_receipt = db.session.query(
        TransaksiHeader.id.label('id'), TransaksiHeader.tanggal.label('tanggal'),
        TransaksiHeader.diskon.label('diskon'),
        func.sum(DetailTransaksi.jumlah_terjual).label('jumlah_terjual'),
        func.sum(DetailTransaksi.jumlah_terjual * DetailTransaksi.harga_satuan).label('gross'),
    ).join(DetailTransaksi).filter(
        TransaksiHeader.tanggal.between(start, until), TransaksiHeader.status_bayar != 'void',
    ).group_by(TransaksiHeader.id, TransaksiHeader.tanggal, TransaksiHeader.diskon).subquery()
    rows = db.session.query(
        per_receipt.c.tanggal,
        func.count(per_receipt.c.id).label('total_transaksi'),
        func.sum(per_receipt.c.jumlah_terjual).label('jumlah_terjual'),
        func.sum(per_receipt.c.gross - per_receipt.c.diskon).label('total_penghasilan'),
    ).group_by(per_receipt.c.tanggal).all()
    return rows


def daily_rows(start, until):
    totals = {}
    for row in [*_daily_legacy(start, until), *_daily_header(start, until)]:
        day = totals.setdefault(row.tanggal, {
            'tanggal': row.tanggal,
            'total_transaksi': 0,
            'jumlah_terjual': 0,
            'total_penghasilan': 0,
        })
        day['total_transaksi'] += int(row.total_transaksi)
        day['jumlah_terjual'] += int(row.jumlah_terjual)
        day['total_penghasilan'] += row.total_penghasilan
    return_rows = db.session.query(
        ReturTransaksi.tanggal,
        func.coalesce(func.sum(ReturTransaksi.selisih_uang), 0).label('total_penghasilan'),
    ).filter(ReturTransaksi.tanggal.between(start, until)).group_by(ReturTransaksi.tanggal).all()
    for row in return_rows:
        day = totals.setdefault(row.tanggal, {
            'tanggal': row.tanggal, 'total_transaksi': 0,
            'jumlah_terjual': 0, 'total_penghasilan': 0,
        })
        day['total_penghasilan'] += row.total_penghasilan
    return [
        SimpleNamespace(**totals[day])
        for day in sorted(totals)
    ]


def payment_totals(start, until):
    """Return paid-in and outstanding kasbon totals for a period."""
    paid = Decimal('0')
    receivable = Decimal('0')
    headers = db.session.query(TransaksiHeader).options(
        joinedload(TransaksiHeader.detail)
    ).filter(TransaksiHeader.tanggal.between(start, until), TransaksiHeader.status_bayar != 'void').all()
    return_offsets = dict(db.session.query(
        ReturTransaksi.transaksi_asal_id,
        func.coalesce(func.sum(ReturTransaksi.piutang_dipotong), 0),
    ).group_by(ReturTransaksi.transaksi_asal_id).all())
    for header in headers:
        total = max(Decimal('0'), sum((Decimal(str(detail.harga_satuan)) * detail.jumlah_terjual
                     for detail in header.detail), Decimal('0')) - Decimal(str(header.diskon or 0)))
        if header.status_bayar == 'kasbon':
            paid += min(max(Decimal(str(header.nominal_bayar or 0)), Decimal('0')), total)
            stored_receivable = header.sisa_piutang
            receivable += (Decimal(str(stored_receivable)) if stored_receivable is not None
                           else max(total - Decimal(str(header.nominal_bayar or 0)), Decimal('0')))
        elif Decimal(str(return_offsets.get(header.id, 0))) > 0:
            paid += min(max(Decimal(str(header.nominal_bayar or 0)), Decimal('0')), total)
        else:
            paid += total
    for sale in db.session.query(Transaksi).filter(
        Transaksi.tanggal.between(start, until), Transaksi.status_bayar != 'void',
    ).all():
        total = Decimal(str(sale.harga_satuan)) * sale.jumlah_terjual
        if sale.status_bayar == 'kasbon':
            paid += min(max(Decimal(str(sale.nominal_bayar or 0)), Decimal('0')), total)
            stored_receivable = sale.sisa_piutang
            receivable += (Decimal(str(stored_receivable)) if stored_receivable is not None
                           else max(total - Decimal(str(sale.nominal_bayar or 0)), Decimal('0')))
        else:
            paid += total
    cash_adjustments = db.session.query(func.coalesce(func.sum(ReturTransaksi.selisih_uang), 0)).filter(
        ReturTransaksi.tanggal.between(start, until)
    ).scalar()
    paid += Decimal(str(cash_adjustments or 0))
    return {'uang_masuk': paid, 'piutang_kasbon': receivable}


def daily_sales_for_period(start, until):
    totals = defaultdict(int)
    legacy = db.session.query(
        Transaksi.barang_id,
        Transaksi.tanggal,
        func.sum(Transaksi.jumlah_terjual).label('total_harian'),
    ).filter(Transaksi.tanggal.between(start, until)) \
     .group_by(Transaksi.barang_id, Transaksi.tanggal).all()
    details = db.session.query(
        DetailTransaksi.barang_id,
        TransaksiHeader.tanggal,
        func.sum(DetailTransaksi.jumlah_terjual).label('total_harian'),
    ).join(TransaksiHeader).filter(TransaksiHeader.tanggal.between(start, until), TransaksiHeader.status_bayar != 'void') \
     .group_by(DetailTransaksi.barang_id, TransaksiHeader.tanggal).all()
    for row in [*legacy, *details]:
        totals[(row.barang_id, row.tanggal)] += int(row.total_harian)
    return [
        SimpleNamespace(barang_id=item_id, tanggal=day, total_harian=quantity)
        for (item_id, day), quantity in sorted(totals.items())
    ]


def latest_sales(limit=8):
    legacy = db.session.scalars(
        select(Transaksi).options(joinedload(Transaksi.barang))
        .order_by(Transaksi.tanggal.desc(), Transaksi.id.desc()).limit(limit)
    ).all()
    details = db.session.scalars(
        select(DetailTransaksi).options(
            joinedload(DetailTransaksi.barang),
            joinedload(DetailTransaksi.transaksi),
        ).join(TransaksiHeader)
        .order_by(TransaksiHeader.tanggal.desc(), DetailTransaksi.id.desc()).limit(limit)
    ).all()
    entries = [
        (sale.tanggal, sale.id, 0, sale) for sale in legacy
    ] + [
        (sale.transaksi.tanggal, sale.transaksi_id, sale.id, sale) for sale in details
    ]
    entries.sort(key=lambda entry: entry[:3], reverse=True)
    return [entry[3] for entry in entries[:limit]]


def latest_receipts(limit=50):
    headers = (db.session.query(TransaksiHeader).options(joinedload(TransaksiHeader.detail).joinedload(DetailTransaksi.barang))
               .order_by(TransaksiHeader.tanggal.desc(), TransaksiHeader.id.desc()).limit(limit).all())
    receipts = []
    for header in headers:
        lines = [{'barang_id': line.barang_id, 'nama_barang': line.barang.nama_barang, 'jumlah_terjual': line.jumlah_terjual,
                  'subtotal': str(line.harga_satuan * line.jumlah_terjual)} for line in header.detail]
        gross = sum((Decimal(line['subtotal']) for line in lines), Decimal('0.00'))
        discount = Decimal(str(header.diskon or 0))
        total = max(Decimal('0.00'), gross - discount)
        paid = min(max(Decimal(str(header.nominal_bayar or 0)), Decimal('0')), total)
        receivable = (Decimal(str(header.sisa_piutang)) if header.sisa_piutang is not None
                      else max(total - paid, Decimal('0.00')))
        receipts.append({'id': header.id, 'kode': f'TRX-{header.id}', 'tanggal': header.dibuat_pada.isoformat(),
                         'items': lines, 'subtotal': str(gross), 'diskon': str(discount),
                         'total': str(total), 'status_bayar': header.status_bayar,
                         'void_alasan': header.void_alasan,
                         'nama_pelanggan': header.nama_pelanggan, 'nominal_bayar': str(paid),
                         'sisa_piutang': str(receivable)})
    legacy = db.session.query(Transaksi).options(joinedload(Transaksi.barang)).order_by(
        Transaksi.tanggal.desc(), Transaksi.id.desc()).limit(limit).all()
    for sale in legacy:
        subtotal = Decimal(str(sale.harga_satuan)) * sale.jumlah_terjual
        receipts.append({'id': sale.id, 'kode': f'LEG-{sale.id}', 'tanggal': sale.tanggal.isoformat(),
                         'items': [{'barang_id': sale.barang_id, 'nama_barang': sale.barang.nama_barang if sale.barang else 'Barang',
                                    'jumlah_terjual': sale.jumlah_terjual, 'subtotal': str(subtotal)}],
                         'total': str(subtotal), 'status_bayar': sale.status_bayar,
                         'nama_pelanggan': sale.nama_pelanggan,
                         'nominal_bayar': str(min(max(Decimal(str(sale.nominal_bayar or 0)), Decimal('0')), subtotal)),
                         'sisa_piutang': str(sale.sisa_piutang if sale.sisa_piutang is not None
                                             else max(subtotal - Decimal(str(sale.nominal_bayar or 0)), Decimal('0')) )
                         if sale.status_bayar == 'kasbon' else '0.00'})
    return sorted(receipts, key=lambda row: (row['tanggal'], row['id']), reverse=True)[:limit]


def get_all_receipt_itemsets():
    """Return a list of item_id sets representing transactions."""
    receipts_map = defaultdict(set)
    details = db.session.query(DetailTransaksi.transaksi_id, DetailTransaksi.barang_id).join(
        TransaksiHeader
    ).filter(TransaksiHeader.status_bayar != 'void').all()
    for tx_id, item_id in details:
        receipts_map[f"h_{tx_id}"].add(item_id)

    # Legacy rows do not share a receipt identifier, so treat each as a
    # separate single-item transaction rather than inventing daily baskets.
    # Include them regardless of modern receipt volume so the analysis does
    # not silently omit historical sales from its denominator.
    legacy = db.session.query(Transaksi.id, Transaksi.barang_id).all()
    for transaction_id, item_id in legacy:
        receipts_map[f"legacy_{transaction_id}"].add(item_id)

    return list(receipts_map.values())


def get_recent_transactions_for_anomaly_detection(limit=100):
    """Retrieve recent transaction summaries for Isolation Forest anomaly detection."""
    headers = (
        db.session.query(TransaksiHeader)
        .options(joinedload(TransaksiHeader.detail))
        .order_by(TransaksiHeader.tanggal.desc(), TransaksiHeader.id.desc())
        .limit(limit)
        .all()
    )
    result = []
    for h in headers:
        total_harga = float(sum(d.harga_satuan * d.jumlah_terjual for d in h.detail))
        total_item = len(h.detail)
        total_unit = sum(d.jumlah_terjual for d in h.detail)
        result.append({
            'transaksi_id': f"TRX-{h.id}",
            'tanggal': h.tanggal.isoformat(),
            'total_harga': total_harga,
            'total_item': total_item,
            'total_unit': total_unit,
        })
    if len(result) < 5:
        legacy = (
            db.session.query(Transaksi)
            .order_by(Transaksi.tanggal.desc(), Transaksi.id.desc())
            .limit(limit)
            .all()
        )
        for t in legacy:
            price = float(t.harga_satuan or (t.barang.harga if t.barang else 0))
            result.append({
                'transaksi_id': f"LEG-{t.id}",
                'tanggal': t.tanggal.isoformat(),
                'total_harga': price * t.jumlah_terjual,
                'total_item': 1,
                'total_unit': t.jumlah_terjual,
            })
    return result

