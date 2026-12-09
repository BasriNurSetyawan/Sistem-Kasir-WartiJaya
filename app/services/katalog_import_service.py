import csv
import io
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select

from app import db
from app.audit import record_audit
from app.models import Barang
from app.schemas import new_item


def _read_rows(data, filename):
    extension = (filename or '').rsplit('.', 1)[-1].lower()
    if extension == 'csv':
        text = data.decode('utf-8-sig')
        return list(csv.DictReader(io.StringIO(text)))
    if extension == 'xlsx':
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheet = workbook.active
        values = list(sheet.iter_rows(values_only=True))
        if not values:
            return []
        headings = [str(value or '').strip().lower() for value in values[0]]
        return [dict(zip(headings, row)) for row in values[1:] if any(value is not None for value in row)]
    raise ValueError('Format katalog hanya mendukung .csv atau .xlsx.')


def import_catalog(data, filename, user_id):
    raw_rows = _read_rows(data, filename)
    if not raw_rows:
        raise ValueError('File katalog tidak berisi baris barang.')
    parsed = []
    seen_names = set()
    for index, raw in enumerate(raw_rows, start=2):
        row = {str(key or '').strip().lower(): value for key, value in raw.items()}
        name = row.get('nama_barang') or row.get('nama')
        if isinstance(name, str): name = ' '.join(name.split())
        expiry = row.get('tanggal_kedaluwarsa')
        if expiry is not None and hasattr(expiry, 'isoformat'):
            expiry = expiry.isoformat()[:10]
        try:
            harga_val = Decimal(str(row.get('harga', row.get('harga_jual')) or '').strip())
            harga_beli_val = Decimal(str(row.get('harga_beli', row.get('harga_modal', 0)) or 0).strip())
            harga_dus_val = Decimal(str(row.get('harga_dus', 0) or 0).strip())
        except InvalidOperation as exc:
            raise ValueError(f'Baris {index}: harga harus berupa angka yang valid.') from exc
        normalized = new_item({
            'nama_barang': name,
            'stok': int(row.get('stok', 0) or 0),
            'harga': harga_val,
            'harga_beli': harga_beli_val,
            'harga_dus': harga_dus_val,
            'kode_barcode': str(row.get('kode_barcode', row.get('barcode', '')) or '').strip(),
            'isi_per_dus': int(row.get('isi_per_dus', 1) or 1),
            'tanggal_kedaluwarsa': expiry or None,
        })
        key = normalized['nama_barang'].casefold()
        if key in seen_names:
            raise ValueError(f'Baris {index}: nama barang duplikat di dalam file.')
        seen_names.add(key)
        if normalized['kode_barcode']:
            normalized['kode_barcode'] = normalized['kode_barcode'].upper()
        parsed.append((index, normalized))
    names = [value['nama_barang'].casefold() for _, value in parsed]
    if len(names) != len(set(names)):
        raise ValueError('File berisi nama barang duplikat.')
    created = updated = 0
    try:
        for row_number, values in parsed:
            item = db.session.scalar(select(Barang).where(
                func.lower(func.trim(Barang.nama_barang)) == values['nama_barang'].casefold(),
                Barang.is_active.is_(True),
            ).limit(1))
            barcode_owner = None
            if values['kode_barcode']:
                barcode_owner = db.session.scalar(select(Barang).where(
                    func.lower(Barang.kode_barcode) == values['kode_barcode'].casefold(),
                    Barang.is_active.is_(True),
                ).limit(1))
                if barcode_owner and (item is None or barcode_owner.id != item.id):
                    raise ValueError(f'Baris {row_number}: barcode sudah dimiliki barang lain.')
            if item is None:
                item = Barang(**values)
                db.session.add(item)
                created += 1
                action = 'create'
            else:
                for key, value in values.items(): setattr(item, key, value)
                updated += 1
                action = 'update'
            db.session.flush()
            record_audit('katalog_diimpor', 'barang', item.id, user_id=user_id,
                         detail={'baris': row_number, 'aksi': action,
                                 'nama': item.nama_barang})
        db.session.commit()
        return {'created': created, 'updated': updated, 'total': len(parsed)}
    except Exception:
        db.session.rollback()
        raise
