from datetime import date
from decimal import Decimal, InvalidOperation

from flask import request

# SQLAlchemy Integer maps to signed 32-bit INTEGER in MySQL. Keep accepted
# values within the common SQLite/MySQL storage range for identical behavior.
MAX_INTEGER = 2_147_483_647
MAX_PRICE = Decimal('999999999999.99')
PAYMENT_STATUSES = {'lunas', 'transfer_qris', 'kasbon'}


def json_object():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError('Body harus berupa objek JSON.')
    return data


def integer(value, field, *, minimum=0):
    if (isinstance(value, bool) or not isinstance(value, int)
            or value < minimum or value > MAX_INTEGER):
        raise ValueError(f'{field} harus berupa bilangan bulat >= {minimum}.')
    return value


def parse_date(value, field):
    if not isinstance(value, str):
        raise ValueError(f'{field} harus berformat YYYY-MM-DD.')
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f'{field} harus berformat YYYY-MM-DD yang valid.') from exc
    if parsed.isoformat() != value:
        raise ValueError(f'{field} harus berformat YYYY-MM-DD yang valid.')
    return parsed


def price(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError('harga harus berupa angka finite yang tidak negatif.')
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > MAX_PRICE:
            raise ValueError
        rounded = amount.quantize(Decimal('0.01'))
        if rounded != amount or rounded > MAX_PRICE:
            raise ValueError
        return rounded
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('harga harus berupa angka finite dengan maksimal 2 desimal.') from exc


def new_item(data):
    name = data.get('nama_barang')
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        raise ValueError('nama_barang wajib berupa teks sepanjang 1 sampai 100 karakter.')
    barcode = data.get('kode_barcode') or ''
    if not isinstance(barcode, str) or len(barcode.strip()) > 100:
        raise ValueError('kode_barcode harus berupa teks maksimal 100 karakter.')
    return {
        'nama_barang': name.strip(),
        'stok': integer(data.get('stok'), 'stok'),
        'harga': price(data.get('harga')),
        'harga_beli': price(data.get('harga_beli', 0) or 0),
        'harga_dus': price(data.get('harga_dus', 0) or 0),
        'kode_barcode': barcode.strip() or None,
        'tanggal_kedaluwarsa': parse_date(data['tanggal_kedaluwarsa'], 'tanggal_kedaluwarsa') if data.get('tanggal_kedaluwarsa') else None,
        'isi_per_dus': integer(data.get('isi_per_dus', 1), 'isi_per_dus', minimum=1),
    }


def payment_args(data):
    status = data.get('status_bayar', 'lunas')
    if status == 'transfer':
        status = 'transfer_qris'
    if status not in PAYMENT_STATUSES:
        raise ValueError('status_bayar harus lunas, transfer_qris, atau kasbon.')
    customer = data.get('nama_pelanggan')
    if customer is not None and not isinstance(customer, str):
        raise ValueError('nama_pelanggan harus berupa teks.')
    customer = customer.strip() if isinstance(customer, str) else None
    if status == 'kasbon' and not customer:
        raise ValueError('Nama pelanggan wajib diisi untuk transaksi kasbon.')
    if customer and len(customer) > 100:
        raise ValueError('nama_pelanggan maksimal 100 karakter.')
    return status, customer or None


def payment_amount(data):
    """Read the payment amount while accepting the legacy ``bayar`` field."""
    raw = data.get('nominal_bayar', data.get('bayar', ''))
    if raw in (None, ''):
        return Decimal('0')
    if isinstance(raw, bool):
        raise ValueError('nominal_bayar harus berupa angka non-negatif.')
    try:
        amount = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('nominal_bayar harus berupa angka non-negatif.') from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError('nominal_bayar harus berupa angka non-negatif.')
    return amount.quantize(Decimal('0.01'))


def pagination_args(args):
    try:
        page = integer(int(args.get('page', '1')), 'page', minimum=1)
        per_page = integer(int(args.get('per_page', '20')), 'per_page', minimum=1)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    if per_page > 100:
        raise ValueError('per_page maksimal 100.')
    return page, per_page


def sale_args(data, today):
    item_id = integer(data.get('barang_id'), 'barang_id', minimum=1)
    quantity = integer(data.get('jumlah_terjual'), 'jumlah_terjual', minimum=1)
    sold_on = parse_date(data['tanggal'], 'tanggal') if 'tanggal' in data else today
    if sold_on > today:
        raise ValueError('tanggal tidak boleh berada di masa depan.')
    return item_id, quantity, sold_on


def sale_batch_args(data, today):
    lines = data.get('items')
    if not isinstance(lines, list) or not lines or len(lines) > 100:
        raise ValueError('items wajib berupa daftar berisi 1 sampai 100 barang.')
    parsed = []
    for index, line in enumerate(lines, 1):
        if not isinstance(line, dict):
            raise ValueError(f'items[{index}] harus berupa objek.')
        parsed.append({
            'barang_id': integer(line.get('barang_id'), f'items[{index}].barang_id', minimum=1),
            'jumlah_terjual': integer(line.get('jumlah_terjual'), f'items[{index}].jumlah_terjual', minimum=1),
            'satuan': line.get('satuan', 'eceran'),
        })
        if parsed[-1]['satuan'] not in {'eceran', 'dus'}:
            raise ValueError(f'items[{index}].satuan harus eceran atau dus.')
    sold_on = parse_date(data['tanggal'], 'tanggal') if 'tanggal' in data else today
    if sold_on > today:
        raise ValueError('tanggal tidak boleh berada di masa depan.')
    return parsed, sold_on


def report_args(args, today, max_days):
    until = parse_date(args['sampai'], 'sampai') if 'sampai' in args else today
    start = parse_date(args['dari'], 'dari') if 'dari' in args else until
    if start > until:
        raise ValueError('dari tidak boleh melewati sampai.')
    if until > today:
        raise ValueError('tanggal rekap tidak boleh berada di masa depan.')
    if (until - start).days + 1 > max_days:
        raise ValueError(f'Rentang rekap maksimal {max_days} hari.')
    return start, until
