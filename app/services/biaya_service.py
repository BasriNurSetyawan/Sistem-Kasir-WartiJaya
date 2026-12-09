from decimal import Decimal

from sqlalchemy import func

from app import db
from app.audit import record_audit
from app.models import BiayaOperasional


def create_cost(tanggal, kategori, keterangan, nominal, user_id=None):
    allowed = {'Listrik', 'Plastik', 'Transportasi', 'Lainnya', 'Kulakan Barang',
               'Biaya Operasional', 'Penarikan Pemilik (Prive)'}
    if kategori not in allowed:
        raise ValueError('Kategori biaya operasional tidak valid.')
    amount = Decimal(str(nominal))
    if not amount.is_finite() or amount < 0:
        raise ValueError('Nominal biaya harus berupa angka tidak negatif.')
    row = BiayaOperasional(tanggal=tanggal, kategori=kategori,
                           keterangan=(keterangan or '').strip() or None,
                           nominal=amount, user_id=user_id)
    db.session.add(row)
    db.session.flush()
    record_audit('biaya_operasional_dibuat', 'biaya_operasional', row.id, user_id=user_id,
                 detail={'kategori': kategori, 'nominal': str(amount)})
    db.session.commit()
    return row


def list_costs(start=None, until=None, limit=100):
    query = db.select(BiayaOperasional).order_by(
        BiayaOperasional.tanggal.desc(), BiayaOperasional.id.desc()
    )
    if start is not None:
        query = query.where(BiayaOperasional.tanggal >= start)
    if until is not None:
        query = query.where(BiayaOperasional.tanggal <= until)
    return db.session.scalars(query.limit(limit)).all()


def total_costs(start=None, until=None):
    query = db.session.query(func.coalesce(func.sum(BiayaOperasional.nominal), 0)).filter(
        BiayaOperasional.kategori.notin_(['Penarikan Pemilik (Prive)', 'Kulakan Barang']),
    )
    if start is not None:
        query = query.filter(BiayaOperasional.tanggal >= start)
    if until is not None:
        query = query.filter(BiayaOperasional.tanggal <= until)
    return Decimal(str(query.scalar() or 0))
