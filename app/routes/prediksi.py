from flask import current_app, jsonify, request
from datetime import date
from sqlalchemy.exc import SQLAlchemyError

from app.business_time import business_today
from app.routes import api_bp
from app.services.prediksi_service import (
    ItemNotFound,
    forecast,
    restock_plan,
)


def _forecast_context_args():
    raw_lead = request.args.get('lead_time_days', '1')
    raw_closed = request.args.get('closed_weekdays', '')
    raw_stockouts = request.args.get('stockout_days', '')
    try:
        lead_time = int(raw_lead)
        closed = tuple(int(value) for value in raw_closed.split(',') if value.strip())
        stockouts = tuple(date.fromisoformat(value.strip()) for value in raw_stockouts.split(',') if value.strip())
        promo = float(request.args.get('promo_multiplier', '1.0'))
    except (TypeError, ValueError) as exc:
        raise ValueError('Parameter konteks prediksi tidak valid.') from exc
    return {
        'lead_time_days': lead_time,
        'closed_weekdays': closed,
        'stockout_dates': stockouts,
        'promo_multiplier': promo,
    }


@api_bp.route('/prediksi/restok', methods=['GET'])
def rekomendasi_restock():
    try:
        raw_buffer = request.args.get('buffer', '0')
        if not raw_buffer.isdigit():
            raise ValueError('Buffer safety stock harus berupa bilangan bulat 0 sampai 50.')
        result = restock_plan(business_today(), int(raw_buffer), **_forecast_context_args())
        return jsonify(result), 200
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except SQLAlchemyError:
        current_app.logger.exception('Gagal membuat rekomendasi restok')
        return jsonify({'error': 'Rekomendasi restok gagal dibuat.'}), 500


@api_bp.route('/prediksi/<int:barang_id>', methods=['GET'])
def prediksi_stok(barang_id):
    try:
        result = forecast(barang_id, business_today(), **_forecast_context_args())
    except ItemNotFound:
        return jsonify({'error': 'Barang tidak ditemukan.'}), 404
    except SQLAlchemyError:
        current_app.logger.exception('Gagal membuat prediksi penjualan')
        return jsonify({'error': 'Prediksi penjualan gagal dibuat.'}), 500
    return jsonify(result), 200
