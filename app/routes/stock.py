from flask import current_app, g, jsonify
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.routes import api_bp
from app.schemas import integer, json_object
from app.repositories.stock_repository import (
    DuplicateStockReference, InvalidStockAdjustment, StockItemNotFound,
)
from app.services import stock_service


@api_bp.post('/stok/penerimaan')
def catat_penerimaan_stok():
    try:
        data = json_object()
        item_id = integer(data.get('barang_id'), 'barang_id', minimum=1)
        quantity = integer(data.get('jumlah'), 'jumlah', minimum=1)
        reference_id = data.get('referensi_id')
        if not isinstance(reference_id, (str, int)) or isinstance(reference_id, bool) or not str(reference_id).strip() or len(str(reference_id)) > 128:
            raise ValueError('referensi_id wajib berupa teks maksimal 128 karakter.')
        note = data.get('catatan')
        if note is not None and (not isinstance(note, str) or len(note) > 500):
            raise ValueError('catatan maksimal 500 karakter.')
        satuan = data.get('satuan', 'pcs')
        if satuan not in ('pcs', 'eceran', 'dus', 'kemasan'):
            raise ValueError('satuan harus pcs/eceran atau dus/kemasan.')
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    try:
        row = stock_service.receive_stock(item_id, quantity, str(reference_id), note,
                                          user_id=getattr(g, 'api_user_id', None), satuan=satuan)
        return jsonify({'id': row.id, 'barang_id': row.barang_id, 'stok_sebelum': row.stok_sebelum,
                        'stok_sesudah': row.stok_sesudah, 'delta_qty': row.delta_qty}), 201
    except DuplicateStockReference:
        return jsonify({'error': 'Referensi penerimaan sudah pernah diproses.'}), 409
    except StockItemNotFound:
        return jsonify({'error': 'Barang tidak ditemukan.'}), 404
    except InvalidStockAdjustment as exc:
        return jsonify({'error': str(exc)}), 409
    except OperationalError:
        return jsonify({'error': 'Stok sedang diperbarui bersamaan; silakan ulangi.'}), 409
    except SQLAlchemyError:
        current_app.logger.exception('Gagal mencatat penerimaan stok')
        return jsonify({'error': 'Penerimaan stok gagal disimpan.'}), 500


@api_bp.post('/stok/penerimaan/<int:adjustment_id>/batalkan')
def batalkan_penerimaan_stok(adjustment_id):
    try:
        row = stock_service.cancel_receipt(adjustment_id, user_id=getattr(g, 'api_user_id', None))
        return jsonify({'id': row.id, 'barang_id': row.barang_id, 'stok_sebelum': row.stok_sebelum,
                        'stok_sesudah': row.stok_sesudah, 'delta_qty': row.delta_qty}), 200
    except DuplicateStockReference:
        return jsonify({'error': 'Penerimaan ini sudah pernah dibatalkan.'}), 409
    except StockItemNotFound:
        return jsonify({'error': 'Penerimaan tidak ditemukan.'}), 404
    except InvalidStockAdjustment as exc:
        return jsonify({'error': str(exc)}), 409
    except OperationalError:
        return jsonify({'error': 'Stok sedang diperbarui bersamaan; silakan ulangi.'}), 409
    except SQLAlchemyError:
        current_app.logger.exception('Gagal membatalkan penerimaan stok')
        return jsonify({'error': 'Pembatalan stok gagal disimpan.'}), 500
