import json
from decimal import Decimal, InvalidOperation

from flask import current_app, g, jsonify, request
from sqlalchemy.exc import SQLAlchemyError

from app.business_time import business_today
from app.repositories.transaksi_repository import InsufficientStock, ItemNotFound
from app.routes import api_bp
from app.schemas import payment_args, payment_amount, sale_args, sale_batch_args
from app.services.transaksi_service import (
    IdempotencyConflict, execute_idempotent_transaction, record_sale, record_sale_batch,
)
from app.services import transaksi_service


def _transaction_body():
    data = request.get_json(silent=True)
    if isinstance(data, dict):
        return data
    if request.form:
        data = request.form.to_dict()
        for field in ('barang_id', 'jumlah_terjual'):
            if field in data and data[field].isdigit():
                data[field] = int(data[field])
        if isinstance(data.get('items'), str):
            try:
                data['items'] = json.loads(data['items'])
            except json.JSONDecodeError:
                pass
        return data
    raise ValueError('Body harus berupa objek JSON atau form.')


def _idempotency_key(data):
    key = request.headers.get('Idempotency-Key') or data.get('client_key')
    if key is None or key == '':
        return None
    if not isinstance(key, str) or not key.strip() or len(key.strip()) > 128:
        raise ValueError('Idempotency-Key harus berupa teks maksimal 128 karakter.')
    return key.strip()


@api_bp.route('/transaksi', methods=['POST'])
def catat_transaksi():
    try:
        data = _transaction_body()
        item_id, quantity, sold_on = sale_args(data, business_today())
        status_bayar, nama_pelanggan = payment_args(data)
        nominal_bayar = payment_amount(data)
        has_nominal = 'nominal_bayar' in data or 'bayar' in data
        diskon = Decimal(str(data.get('diskon_rp', 0) or 0))
        if not diskon.is_finite() or diskon < 0:
            raise ValueError('Diskon harus berupa angka non-negatif yang valid.')
        key = _idempotency_key(data)
    except (ValueError, InvalidOperation) as exc:
        return jsonify({'error': str(exc)}), 400

    try:
        if key:
            def operation():
                remaining, transaction_id = record_sale(
                    item_id, quantity, sold_on, commit=False,
                    client_key=key if len(key) <= 64 else None,
                    return_header=True, user_id=getattr(g, 'api_user_id', None),
                    status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
                    nominal_bayar=nominal_bayar, diskon=diskon,
                    auto_kasbon_on_empty=has_nominal,
                )
                return {'pesan': 'Transaksi berhasil', 'sisa_stok': remaining}, transaction_id
            payload, status = execute_idempotent_transaction(
                key, 'POST /api/transaksi',
                {'barang_id': item_id, 'jumlah_terjual': quantity, 'tanggal': sold_on.isoformat(),
                 'status_bayar': status_bayar, 'nama_pelanggan': nama_pelanggan,
                 'nominal_bayar': str(nominal_bayar)},
                operation,
            )
            return jsonify(payload), status
        remaining = record_sale(item_id, quantity, sold_on, user_id=getattr(g, 'api_user_id', None),
                                status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
                                nominal_bayar=nominal_bayar,
                                auto_kasbon_on_empty=has_nominal)
    except IdempotencyConflict as exc:
        return jsonify({'error': str(exc)}), 409
    except ItemNotFound:
        return jsonify({'error': 'Barang tidak ditemukan.'}), 404
    except InsufficientStock as exc:
        return jsonify({'error': f'Stok tidak mencukupi. Sisa stok: {exc.remaining}'}), 400
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except SQLAlchemyError:
        current_app.logger.exception('Gagal menyimpan transaksi')
        return jsonify({'error': 'Transaksi gagal disimpan.'}), 500
    return jsonify({'pesan': 'Transaksi berhasil', 'sisa_stok': remaining}), 201


@api_bp.route('/transaksi/cart', methods=['POST'])
def catat_transaksi_keranjang():
    try:
        data = _transaction_body()
        lines, sold_on = sale_batch_args(data, business_today())
        status_bayar, nama_pelanggan = payment_args(data)
        nominal_bayar = payment_amount(data)
        has_nominal = 'nominal_bayar' in data or 'bayar' in data
        diskon = Decimal(str(data.get('diskon_rp', 0) or 0))
        if not diskon.is_finite() or diskon < 0:
            raise ValueError('Diskon harus berupa angka non-negatif yang valid.')
        key = _idempotency_key(data)
    except (ValueError, InvalidOperation) as exc:
        return jsonify({'error': str(exc)}), 400
    try:
        if key:
            def operation():
                remaining, transaction_id = record_sale_batch(
                    lines, sold_on, client_key=key if len(key) <= 64 else None,
                    commit=False, return_header=True, user_id=getattr(g, 'api_user_id', None),
                    status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
                    nominal_bayar=nominal_bayar, diskon=diskon,
                    auto_kasbon_on_empty=has_nominal,
                )
                return {
                    'pesan': 'Transaksi berhasil', 'sisa_stok': remaining,
                    'jumlah_baris': len(lines),
                }, transaction_id
            payload, status = execute_idempotent_transaction(
                key, 'POST /api/transaksi/cart',
                {'items': lines, 'tanggal': sold_on.isoformat(), 'status_bayar': status_bayar,
                 'nama_pelanggan': nama_pelanggan, 'nominal_bayar': str(nominal_bayar),
                 'diskon_rp': str(diskon)}, operation,
            )
            return jsonify(payload), status
        remaining = record_sale_batch(lines, sold_on, user_id=getattr(g, 'api_user_id', None),
                                      status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
                                      nominal_bayar=nominal_bayar, diskon=diskon,
                                      auto_kasbon_on_empty=has_nominal)
    except IdempotencyConflict as exc:
        return jsonify({'error': str(exc)}), 409
    except ItemNotFound:
        return jsonify({'error': 'Salah satu barang tidak ditemukan.'}), 404
    except InsufficientStock as exc:
        return jsonify({
            'error': f'Stok barang {exc.item_id} tidak mencukupi. Sisa stok: {exc.remaining}',
            'barang_id': exc.item_id,
            'sisa_stok': exc.remaining,
        }), 400
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except SQLAlchemyError:
        current_app.logger.exception('Gagal menyimpan transaksi keranjang')
        return jsonify({'error': 'Transaksi gagal disimpan.'}), 500
    return jsonify({
        'pesan': 'Transaksi berhasil',
        'sisa_stok': remaining,
        'jumlah_baris': len(lines),
    }), 201


@api_bp.post('/transaksi/<int:header_id>/lunas')
def lunasi_kasbon(header_id):
    try:
        header = transaksi_service.mark_receipt_paid(header_id, user_id=getattr(g, 'api_user_id', None))
    except SQLAlchemyError:
        return jsonify({'error': 'Pelunasan kasbon gagal disimpan.'}), 500
    if header is None:
        return jsonify({'error': 'Transaksi tidak ditemukan.'}), 404
    return jsonify({'id': header.id, 'status_bayar': header.status_bayar}), 200
