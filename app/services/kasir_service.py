from decimal import Decimal

from sqlalchemy.orm import joinedload

from app import db
from app.models import (BiayaOperasional, DetailTransaksi, RekapBelanja,
                        Transaksi, TransaksiHeader, ReturTransaksi, TutupKasir)


def expected_cash_for_day(day, opening=0):
    expected = Decimal(str(opening or 0))
    headers = db.session.query(TransaksiHeader).options(
        joinedload(TransaksiHeader.detail),
    ).filter(TransaksiHeader.tanggal == day, TransaksiHeader.status_bayar != 'void').all()
    for header in headers:
        total = max(Decimal('0'), sum((Decimal(str(line.harga_satuan)) * line.jumlah_terjual
                                      for line in header.detail), Decimal('0'))
                    - Decimal(str(header.diskon or 0)))
        if header.status_bayar == 'kasbon':
            expected += min(total, Decimal(str(header.nominal_bayar or 0)))
        elif header.status_bayar != 'transfer_qris':
            expected += total
    for sale in db.session.query(Transaksi).filter(
        Transaksi.tanggal == day, Transaksi.status_bayar != 'void',
    ).all():
        total = Decimal(str(sale.harga_satuan)) * sale.jumlah_terjual
        if sale.status_bayar == 'kasbon':
            expected += min(total, Decimal(str(sale.nominal_bayar or 0)))
        elif sale.status_bayar != 'transfer_qris':
            expected += total
    refunds = db.session.query(db.func.coalesce(db.func.sum(ReturTransaksi.selisih_uang), 0)).filter(
        ReturTransaksi.tanggal == day,
    ).scalar()
    expected += Decimal(str(refunds or 0))
    expenses = db.session.query(db.func.coalesce(db.func.sum(BiayaOperasional.nominal), 0)).filter(
        BiayaOperasional.tanggal == day,
    ).scalar()
    purchases = db.session.query(db.func.coalesce(db.func.sum(RekapBelanja.total), 0)).filter(
        RekapBelanja.tanggal_acuan == day,
        RekapBelanja.kategori_arus_kas == 'Kulakan Barang',
    ).scalar()
    expected -= Decimal(str(expenses or 0)) + Decimal(str(purchases or 0))
    return expected.quantize(Decimal('0.01'))


def close_day(day, opening, drawer, note, user_id):
    opening = Decimal(str(opening or 0))
    drawer = Decimal(str(drawer))
    if not opening.is_finite() or not drawer.is_finite() or opening < 0 or drawer < 0:
        raise ValueError('Modal awal dan uang fisik harus berupa nominal non-negatif yang valid.')
    system_cash = expected_cash_for_day(day, opening)
    row = db.session.query(TutupKasir).filter_by(tanggal=day).with_for_update().first()
    if row is None:
        row = TutupKasir(tanggal=day, user_id=user_id)
        db.session.add(row)
    row.modal_awal = opening
    row.uang_tunai_sistem = system_cash
    row.uang_fisik_laci = drawer
    row.selisih = drawer - system_cash
    row.catatan = (note or '').strip() or None
    row.user_id = user_id
    db.session.commit()
    return row
