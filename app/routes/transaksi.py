import json

from flask import current_app, jsonify, request
from sqlalchemy.exc import SQLAlchemyError

from app.business_time import business_today
from app.repositories.transaksi_repository import InsufficientStock, ItemNotFound
from app.routes import api_bp
from app.schemas import sale_args, sale_batch_args
from app.services.transaksi_service import (
    IdempotencyConflict, execute_idempotent_transaction, record_sale, record_sale_batch,
)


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
        key = _idempotency_key(data)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    try:
        if key:
            def operation():
                remaining, transaction_id = record_sale(
                    item_id, quantity, sold_on, commit=False,
                    client_key=key if len(key) <= 64 else None,
                    return_header=True,
                )
                return {'pesan': 'Transaksi berhasil', 'sisa_stok': remaining}, transaction_id
            payload, status = execute_idempotent_transaction(
                key, 'POST /api/transaksi',
                {'barang_id': item_id, 'jumlah_terjual': quantity, 'tanggal': sold_on.isoformat()},
                operation,
            )
            return jsonify(payload), status
        remaining = record_sale(item_id, quantity, sold_on)
    except IdempotencyConflict as exc:
        return jsonify({'error': str(exc)}), 409
    except ItemNotFound:
        return jsonify({'error': 'Barang tidak ditemukan.'}), 404
    except InsufficientStock as exc:
        return jsonify({'error': f'Stok tidak mencukupi. Sisa stok: {exc.remaining}'}), 400
    except SQLAlchemyError:
        current_app.logger.exception('Gagal menyimpan transaksi')
        return jsonify({'error': 'Transaksi gagal disimpan.'}), 500
    return jsonify({'pesan': 'Transaksi berhasil', 'sisa_stok': remaining}), 201


@api_bp.route('/transaksi/cart', methods=['POST'])
def catat_transaksi_keranjang():
    try:
        data = _transaction_body()
        lines, sold_on = sale_batch_args(data, business_today())
        key = _idempotency_key(data)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    try:
        if key:
            def operation():
                remaining, transaction_id = record_sale_batch(
                    lines, sold_on, client_key=key if len(key) <= 64 else None,
                    commit=False, return_header=True,
                )
                return {
                    'pesan': 'Transaksi berhasil', 'sisa_stok': remaining,
                    'jumlah_baris': len(lines),
                }, transaction_id
            payload, status = execute_idempotent_transaction(
                key, 'POST /api/transaksi/cart',
                {'items': lines, 'tanggal': sold_on.isoformat()}, operation,
            )
            return jsonify(payload), status
        remaining = record_sale_batch(lines, sold_on)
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
    except SQLAlchemyError:
        current_app.logger.exception('Gagal menyimpan transaksi keranjang')
        return jsonify({'error': 'Transaksi gagal disimpan.'}), 500
    return jsonify({
        'pesan': 'Transaksi berhasil',
        'sisa_stok': remaining,
        'jumlah_baris': len(lines),
    }), 201
