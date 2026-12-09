from app import db
from app.models import Barang, DetailTransaksi, Transaksi
from app.audit import record_audit


def create_item(values):
    name = ' '.join(str(values.get('nama_barang', '')).split())
    barcode = ' '.join(str(values.get('kode_barcode') or '').split()).upper() or None
    duplicate_name = db.session.scalar(db.select(Barang.id).where(
        db.func.lower(db.func.trim(Barang.nama_barang)) == name.casefold(),
        Barang.is_active.is_(True),
    ).limit(1))
    duplicate_barcode = db.session.scalar(db.select(Barang.id).where(
        db.func.lower(Barang.kode_barcode) == barcode.casefold(), Barang.is_active.is_(True),
    ).limit(1)) if barcode else None
    if duplicate_name:
        raise ValueError('Nama barang sudah terdaftar (pencocokan tidak membedakan huruf besar/kecil).')
    if duplicate_barcode:
        raise ValueError('Kode barcode sudah terdaftar.')
    values = dict(values, nama_barang=name, kode_barcode=barcode)
    item = Barang(**values)
    db.session.add(item)
    db.session.commit()
    return item


def get_item(item_id):
    return db.session.get(Barang, item_id)


class ItemHasSales(Exception):
    pass


def list_items(page, per_page):
    return db.paginate(
        db.select(Barang).where(Barang.is_active.is_(True)).order_by(Barang.id), page=page, per_page=per_page,
        error_out=False,
    )


def list_all_items():
    return db.session.scalars(db.select(Barang).where(Barang.is_active.is_(True)).order_by(Barang.nama_barang)).all()


def search_items(query, limit=10):
    escaped_query = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return db.session.scalars(
        db.select(Barang)
        .where(Barang.is_active.is_(True), db.or_(Barang.nama_barang.ilike(f'%{escaped_query}%', escape='\\'),
                      Barang.kode_barcode == query.strip()))
        .order_by(Barang.nama_barang, Barang.id)
        .limit(limit)
    ).all()


def update_item(item_id, values):
    item = db.session.get(Barang, item_id)
    if item is None:
        return None
    if 'nama_barang' in values:
        normalized = ' '.join(str(values['nama_barang']).split())
        duplicate = db.session.scalar(db.select(Barang.id).where(
            db.func.lower(db.func.trim(Barang.nama_barang)) == normalized.casefold(),
            Barang.id != item_id, Barang.is_active.is_(True),
        ).limit(1))
        if duplicate:
            raise ValueError('Nama barang sudah terdaftar.')
        values['nama_barang'] = normalized
    if values.get('kode_barcode'):
        values['kode_barcode'] = ' '.join(str(values['kode_barcode']).split()).upper()
        duplicate = db.session.scalar(db.select(Barang.id).where(
            db.func.lower(Barang.kode_barcode) == values['kode_barcode'].casefold(), Barang.id != item_id,
            Barang.is_active.is_(True),
        ).limit(1))
        if duplicate:
            raise ValueError('Kode barcode sudah terdaftar.')
    for field, value in values.items():
        setattr(item, field, value)
    db.session.commit()
    return item


def delete_item(item_id, user_id=None):
    item = db.session.get(Barang, item_id)
    if item is None:
        return False
    if (db.session.query(Transaksi.id).filter_by(barang_id=item_id).first()
            or db.session.query(DetailTransaksi.id).filter_by(barang_id=item_id).first()):
        item.is_active = False
        record_audit('barang_diarsipkan', 'barang', item.id, user_id=user_id,
                     detail={'nama_barang': item.nama_barang})
        db.session.commit()
        return True
    record_audit('barang_dihapus', 'barang', item.id, user_id=user_id)
    db.session.delete(item)
    db.session.commit()
    return True
