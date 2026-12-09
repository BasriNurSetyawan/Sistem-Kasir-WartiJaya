from datetime import timedelta
import math
from decimal import Decimal

from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.repositories import barang_repository, transaksi_repository
from algorithm.ml_forecast import MIN_ML_HISTORY_DAYS, peramalkan_random_forest
from algorithm.ses import compare_alpha_candidates
from algorithm.retail_optimizer import calculate_restock_priority
from app.services.peramalan_penjualan import (
    MIN_ALPHA_TUNING_DAYS,
    MIN_BACKTEST_TRAINING_DAYS,
    MIN_BUFFER_BACKTEST_WINDOWS,
    peramalkan_ses,
)

HISTORY_WINDOW_DAYS = 120
FORECAST_HORIZON_DAYS = 7
SES_BACKTEST_WINDOWS = 15


class ItemNotFound(Exception):
    pass


def _item_forecast(item, daily_sales, history_start, today, safety_buffer_percent=0,
                   lead_time_days=1, closed_weekdays=(), promo_multiplier=1.0,
                   stockout_dates=()):
    if not daily_sales:
        return {
            'barang_id': item.id,
            'nama_barang': item.nama_barang,
            'stok_saat_ini': item.stok,
            'total_terjual_28_hari': 0,
            'total_terjual_120_hari': 0,
            'hari_histori': 0,
            'rata_rata_harian': None,
            'prediksi_harian_ses': None,
            'prediksi_penjualan_ses': None,
            'prediksi_penjualan_ml': None,
            'prediksi_penjualan': None,
            'metode_peramalan': 'Belum ada model; tinjau manual',
            'status_ml': 'tanpa_histori',
            'alasan_pemilihan_model': 'Tidak ada penjualan dalam 120 hari terakhir.',
            'alpha': None,
            'mape_persen': None,
            'mae': None,
            'rmse': None,
            'mape_ses_persen': None,
            'mape_ml_persen': None,
            'jumlah_data_latih': 0,
            'jumlah_data_uji': 0,
            'jumlah_data_uji_mape': 0,
            'jumlah_data_uji_nol': 0,
            'jumlah_data_uji_ses': 0,
            'buffer_adaptif': 0,
            'buffer_safety_stock': 0,
            'persentase_safety_stock': safety_buffer_percent,
            'prediksi_murni_ses': None,
            'lead_time_days': lead_time_days,
            'lead_time_demand': 0,
            'reorder_point': 0,
            'tingkat_kepercayaan': 'rendah',
            'status_buffer': 'tidak_ada_histori',
            'status_alpha': 'data_tidak_tersedia',
            'tanggal_awal_histori': None,
            'tanggal_akhir_histori': None,
            'tanggal_mulai_uji': None,
            'tanggal_akhir_uji': None,
            'rekomendasi_restock': None,
            'stok_target_7_hari': None,
            'cakupan_stok_hari': None,
            'tingkat_risiko': 'tinjau_manual',
            'skor_prioritas': 5 if item.stok > 0 else 0,
            'tier_prioritas': 'P5_DEAD_STOCK' if item.stok > 0 else 'P4_CUKUP',
            'label_prioritas': 'Dead Stock (Mengendap)' if item.stok > 0 else 'Stok Cukup',
            'hari_habis_stok': None,
            'estimasi_modal_restok': '0.00',
            '_estimasi_modal_raw': Decimal('0.00'),
            'status_data': 'tanpa_histori',
            'status_data_label': 'Data Awal (< 7 hari)',
            'alasan_rekomendasi': 'Tidak ada penjualan dalam 120 hari; periksa pencatatan dan barang secara manual.',
            'histori_terbatas': True,
            'status': 'tanpa_data_terbaru',
        }

    observed_start = max(history_start, min(daily_sales))
    calendar_dates = [observed_start + timedelta(days=offset)
                      for offset in range((today - observed_start).days + 1)]
    closed = set(closed_weekdays)
    open_dates = [day for day in calendar_dates if day.weekday() not in closed]
    if not open_dates:
        open_dates = calendar_dates
    days_observed = len(open_dates)
    daily_values = [daily_sales.get(day, 0) for day in open_dates]
    stockout_date_set = set(stockout_dates or ())
    stockout_flags = [day in stockout_date_set for day in open_dates]
    ses = peramalkan_ses(
        daily_values,
        FORECAST_HORIZON_DAYS,
        max_backtest_windows=SES_BACKTEST_WINDOWS,
        lead_time_days=lead_time_days,
        promo_multiplier=promo_multiplier,
        stockout_days=stockout_flags,
    )
    adjustments_requested = bool(closed or stockout_date_set or promo_multiplier != 1.0)
    try:
        ml = ({'tersedia': False, 'status': 'ses_penyesuaian_konteks',
               'alasan': 'Penyesuaian hari tutup, stockout, atau promosi menggunakan baseline SES.'}
              if adjustments_requested else peramalkan_random_forest(daily_values, FORECAST_HORIZON_DAYS))
    except Exception:
        current_app.logger.exception('Kandidat ML gagal; rekomendasi memakai fallback SES')
        ml = {
            'tersedia': False,
            'status': 'model_ml_gagal',
            'alasan': 'Kandidat ML mengalami kegagalan; sistem memakai SES dan mencatat detail pada log aplikasi.',
        }
    selected = ml if ml['tersedia'] else ses
    age_since_first_sale = max((today - observed_start).days + 1, 1)
    cold_start = age_since_first_sale < 7
    dampening = Decimal(min(age_since_first_sale, 7)) / Decimal(7) if cold_start else Decimal('1')
    forecast_units = math.ceil(Decimal(selected['prediksi_periode']) * dampening)
    forecast_daily = selected['prediksi_harian'] * dampening
    buffer_units = math.ceil(selected['buffer_adaptif'] * dampening)
    safety_units = math.ceil(forecast_units * safety_buffer_percent / 100)
    lead_time_demand = math.ceil(Decimal(ses['prediksi_lead_time']) * dampening)
    reorder_point = lead_time_demand + buffer_units + safety_units
    target_stock = max(forecast_units + buffer_units + safety_units, reorder_point)
    restock_units = max(0, target_stock - item.stok)

    if item.stok < forecast_units:
        risk = 'risiko_tinggi'
    elif item.stok < target_stock:
        risk = 'risiko_sedang'
    else:
        risk = 'risiko_rendah'

    if days_observed < MIN_ALPHA_TUNING_DAYS:
        data_status = 'histori_tuning_terbatas'
    elif ses['jumlah_data_uji'] < MIN_BACKTEST_TRAINING_DAYS:
        data_status = 'jendela_backtest_terbatas'
    else:
        data_status = 'backtest_tersedia'

    model_label = (
        'Random Forest Regressor (fitur lag)' if ml['tersedia']
        else 'Single Exponential Smoothing (SES)'
    )
    if data_status != 'backtest_tersedia':
        decision_reason = (
            f"Estimasi {model_label} sekitar {forecast_units} unit untuk tujuh hari dan "
            f"{lead_time_demand} unit selama lead time {lead_time_days} hari; "
            'histori evaluasi terbatas, jadi tinjau rekomendasi secara manual.'
        )
    elif restock_units:
        decision_reason = (
            f"{model_label}: target 7 hari {forecast_units} unit + buffer adaptif "
            f"{buffer_units} unit = {target_stock} unit; stok {item.stok} unit, "
            f"sehingga disarankan restok {restock_units} unit."
        )
    else:
        decision_reason = (
            f"{model_label}: stok {item.stok} unit memenuhi target 7 hari "
            f"{target_stock} unit (ramalan {forecast_units} + buffer {buffer_units})."
        )

    stock_cover = (
        Decimal(item.stok) / Decimal(str(forecast_daily))
        if forecast_daily > 0 else None
    )
    total_28_days = sum(
        quantity for sale_date, quantity in daily_sales.items()
        if sale_date >= today - timedelta(days=27)
    )
    has_ml_validation = ml.get('jumlah_data_uji', 0) > 0
    chosen_mape = (
        selected.get('mape_persen') if ml['tersedia']
        else ml.get('mape_ses_persen') if has_ml_validation
        else ses.get('mape_persen')
    )
    chosen_mae = (
        selected.get('mae') if ml['tersedia']
        else ml.get('mae_ses') if has_ml_validation
        else ses.get('mae')
    )
    chosen_rmse = (
        selected.get('rmse') if ml['tersedia']
        else ml.get('rmse_ses') if has_ml_validation
        else ses.get('rmse')
    )
    evaluation_windows = (
        ml['jumlah_data_uji'] if has_ml_validation else selected['jumlah_data_uji']
    )
    evaluation_valid_windows = (
        ml['jumlah_data_uji_mape'] if has_ml_validation
        else selected['jumlah_data_uji_mape']
    )
    evaluation_zero_windows = (
        ml['jumlah_data_uji_nol'] if has_ml_validation
        else selected['jumlah_data_uji_nol']
    )
    validation_start_offset = (
        ml.get('offset_uji_awal') if has_ml_validation
        else MIN_BACKTEST_TRAINING_DAYS
    )
    priority_info = calculate_restock_priority(
        item.stok,
        forecast_daily,
        restock_units,
        item.harga_beli if Decimal(str(item.harga_beli or 0)) > 0 else item.harga,
        total_28_days,
    )
    return {
        'barang_id': item.id,
        'nama_barang': item.nama_barang,
        'stok_saat_ini': item.stok,
        'total_terjual_28_hari': total_28_days,
        'total_terjual_120_hari': sum(daily_sales.values()),
        'hari_histori': days_observed,
        'hari_sejak_transaksi_pertama': age_since_first_sale,
        'faktor_redaman_cold_start': f'{dampening:.2f}',
        'rata_rata_harian': f"{Decimal(sum(daily_values)) / Decimal(len(daily_values)):.2f}",
        'prediksi_harian_ses': f"{ses['prediksi_harian']:.2f}",
        'prediksi_penjualan_ses': ses['prediksi_periode'],
        'prediksi_penjualan_ses_diredam': math.ceil(ses['prediksi_periode'] * dampening),
        'prediksi_penjualan_ml': ml.get('prediksi_periode') if ml['tersedia'] else None,
        'prediksi_penjualan': forecast_units,
        'metode_peramalan': model_label,
        'status_ml': ml['status'],
        'alasan_pemilihan_model': ml['alasan'],
        'alpha': f"{ses['alpha']:.2f}",
        'mape_persen': f'{chosen_mape:.2f}' if chosen_mape is not None else None,
        'mape_ses_persen': (
            f"{ml['mape_ses_persen']:.2f}"
            if ml.get('mape_ses_persen') is not None
            else f"{ses['mape_persen']:.2f}"
            if ses['mape_persen'] is not None else None
        ),
        'mape_ses_rolling_persen': (
            f"{ses['mape_persen']:.2f}" if ses['mape_persen'] is not None else None
        ),
        'mape_ml_persen': (
            f"{ml['mape_persen']:.2f}" if ml.get('mape_persen') is not None else None
        ),
        '_mape_persen_raw': str(chosen_mape) if chosen_mape is not None else None,
        'mae': f"{chosen_mae:.2f}" if chosen_mae is not None else None,
        'rmse': f"{chosen_rmse:.2f}" if chosen_rmse is not None else None,
        '_mae_raw': str(chosen_mae) if chosen_mae is not None else None,
        '_rmse_raw': str(chosen_rmse) if chosen_rmse is not None else None,
        'jumlah_data_latih': ses['jumlah_data_latih'],
        'jumlah_data_uji': evaluation_windows,
        'jumlah_data_uji_mape': evaluation_valid_windows,
        'jumlah_data_uji_nol': evaluation_zero_windows,
        'jumlah_data_uji_ses': ses['jumlah_data_uji'],
        'status_alpha': ses['status_alpha'],
        'tanggal_awal_histori': observed_start.isoformat(),
        'tanggal_akhir_histori': today.isoformat(),
        'tanggal_mulai_uji': (
            (
                observed_start + timedelta(days=validation_start_offset)
            ).isoformat() if selected['jumlah_data_uji'] else None
        ),
        'tanggal_akhir_uji': today.isoformat() if selected['jumlah_data_uji'] else None,
        'rekomendasi_restock': restock_units,
        'buffer_adaptif': buffer_units,
        'buffer_safety_stock': safety_units,
        'persentase_safety_stock': safety_buffer_percent,
        'prediksi_murni_ses': ses['prediksi_periode'],
        'lead_time_days': lead_time_days,
        'lead_time_demand': lead_time_demand,
        'reorder_point': reorder_point,
        'tingkat_kepercayaan': ses['tingkat_kepercayaan'],
        'status_buffer': selected['status_buffer'],
        'stok_target_7_hari': target_stock,
        'cakupan_stok_hari': f'{stock_cover:.2f}' if stock_cover is not None else None,
        'tingkat_risiko': risk,
        'skor_prioritas': priority_info['skor_prioritas'],
        'tier_prioritas': priority_info['tier_prioritas'],
        'label_prioritas': priority_info['label_prioritas'],
        'hari_habis_stok': priority_info['hari_habis_stok'],
        'estimasi_modal_restok': f"{priority_info['estimasi_modal_restok']:.2f}",
        '_estimasi_modal_raw': priority_info['estimasi_modal_restok'],
        'status_data': data_status,
        'status_data_label': 'Data Awal (< 7 hari)' if cold_start else 'Data Stabil (>= 7 hari)',
        'alasan_rekomendasi': decision_reason,
        'histori_terbatas': data_status != 'backtest_tersedia',
        'status': 'perlu_restock' if restock_units > 0 else 'stok_cukup',
    }


def _validate_forecast_context(lead_time_days, closed_weekdays, promo_multiplier, stockout_dates):
    if isinstance(lead_time_days, bool) or not isinstance(lead_time_days, int) or not 1 <= lead_time_days <= 365:
        raise ValueError('lead_time_days harus bilangan bulat 1 sampai 365.')
    if any(isinstance(day, bool) or not isinstance(day, int) or day not in range(7)
           for day in closed_weekdays):
        raise ValueError('closed_weekdays harus berisi indeks hari 0 sampai 6.')
    try:
        multiplier = float(promo_multiplier)
    except (TypeError, ValueError) as exc:
        raise ValueError('promo_multiplier harus angka positif finite.') from exc
    if not math.isfinite(multiplier) or not 0 < multiplier <= 10:
        raise ValueError('promo_multiplier harus lebih besar dari 0 dan maksimal 10.')
    if any(not hasattr(day, 'weekday') for day in stockout_dates):
        raise ValueError('stockout_dates harus berisi tanggal yang valid.')
    return multiplier


def restock_plan(today, safety_buffer_percent=0, *, lead_time_days=1,
                 closed_weekdays=(), promo_multiplier=1.0, stockout_dates=()):
    if isinstance(safety_buffer_percent, bool) or not isinstance(safety_buffer_percent, int) or not 0 <= safety_buffer_percent <= 50:
        raise ValueError('Buffer safety stock harus berupa bilangan bulat 0 sampai 50.')
    closed_weekdays = tuple(closed_weekdays)
    stockout_dates = tuple(stockout_dates)
    promo_multiplier = _validate_forecast_context(
        lead_time_days, closed_weekdays, promo_multiplier, stockout_dates,
    )
    history_start = today - timedelta(days=HISTORY_WINDOW_DAYS - 1)
    try:
        items = barang_repository.list_all_items()
        sales = transaksi_repository.daily_sales_for_period(history_start, today)
    except SQLAlchemyError:
        db.session.rollback()
        raise

    daily_by_item = {}
    daily_totals = {}
    for row in sales:
        daily_by_item.setdefault(row.barang_id, {})[row.tanggal] = int(row.total_harian)
        daily_totals[row.tanggal] = daily_totals.get(row.tanggal, 0) + int(row.total_harian)

    recommendations = [
        _item_forecast(
            item, daily_by_item.get(item.id, {}), history_start, today,
            safety_buffer_percent, lead_time_days, closed_weekdays,
            promo_multiplier, stockout_dates,
        )
        for item in items
    ]
    alpha_comparison = {}
    for alpha in ('0.2', '0.5', '0.8'):
        rows = [compare_alpha_candidates(list(values.values()))[alpha]
                for values in daily_by_item.values() if len(values) >= MIN_BACKTEST_TRAINING_DAYS + FORECAST_HORIZON_DAYS]
        for metric in ('MAPE', 'MAE', 'RMSE'):
            numbers = [Decimal(row[metric]) for row in rows if row[metric] is not None]
            alpha_comparison.setdefault(alpha, {})[metric] = (
                f'{sum(numbers) / len(numbers):.2f}' if numbers else None
            )
        alpha_comparison[alpha]['produk_diuji'] = len(rows)
    def _sort_key(row):
        tier = row.get('tier_prioritas', '')
        tier_rank = 0 if tier == 'P1_KRITIS' else 1 if tier == 'P2_TINGGI' else 2 if tier == 'P3_SEDANG' else 4 if tier == 'P5_DEAD_STOCK' else 3
        return (
            tier_rank,
            -int(row.get('skor_prioritas', 0)),
            -int(row['rekomendasi_restock'] or 0),
            row['nama_barang'].casefold(),
        )

    recommendations.sort(key=_sort_key)
    mape_samples = sum(row.get('jumlah_data_uji_mape', 0) for row in recommendations)
    zero_actual_samples = sum(row.get('jumlah_data_uji_nol', 0) for row in recommendations)
    weighted_mape = sum(
        Decimal(row['_mape_persen_raw']) * row['jumlah_data_uji_mape']
        for row in recommendations if row.get('mape_persen') is not None
    )
    ml_count = sum(row['status_ml'] == 'random_forest_mengungguli_ses' for row in recommendations)
    total_anggaran_restok = sum(
        row.get('_estimasi_modal_raw', Decimal('0.00'))
        for row in recommendations
        if row.get('status') == 'perlu_restock'
    )
    barang_kritis = [row for row in recommendations if row.get('tier_prioritas') == 'P1_KRITIS']
    barang_dead_stock = [row for row in recommendations if row.get('tier_prioritas') == 'P5_DEAD_STOCK']

    valid_mae_rows = [row for row in recommendations if row.get('_mae_raw') is not None]
    valid_rmse_rows = [row for row in recommendations if row.get('_rmse_raw') is not None]
    mae_gabungan = (
        f"{sum(Decimal(r['_mae_raw']) for r in valid_mae_rows) / Decimal(len(valid_mae_rows)):.2f}"
        if valid_mae_rows else None
    )
    rmse_gabungan = (
        f"{sum(Decimal(r['_rmse_raw']) for r in valid_rmse_rows) / Decimal(len(valid_rmse_rows)):.2f}"
        if valid_rmse_rows else None
    )

    for row in recommendations:
        row.pop('_mape_persen_raw', None)
        row.pop('_mae_raw', None)
        row.pop('_rmse_raw', None)
        row.pop('_estimasi_modal_raw', None)
    trend_points = []
    trend_days = [today - timedelta(days=offset) for offset in range(27, -1, -1)]
    trend_values = [daily_totals.get(day, 0) for day in trend_days]
    level = Decimal(trend_values[0]) if trend_values else Decimal('0')
    alpha = Decimal('0.30')
    for index, (day, actual) in enumerate(zip(trend_days, trend_values)):
        predicted = level if index else Decimal(actual)
        trend_points.append({
            'tanggal': day.isoformat(), 'unit': actual,
            'prediksi_ses': float(predicted),
        })
        level = alpha * Decimal(actual) + (Decimal('1') - alpha) * level
    return {
        'metode': 'Random Forest Regressor dibandingkan dengan SES melalui backtest berurutan waktu; SES digunakan bila ML tidak cukup data atau tidak lebih baik',
        'persentase_safety_stock': safety_buffer_percent,
        'metode_detail': {
            'model_ml': 'Random Forest Regressor dengan fitur lag 1, 2, 3, 7, 14, 21, 28 hari dan rerata bergerak 7, 14, 28 hari',
            'minimum_histori_ml_hari': MIN_ML_HISTORY_DAYS,
            'validasi_ml': 'Jendela uji mingguan kronologis tanpa pengacakan; ML dipilih hanya bila MAPE lebih rendah pada jendela yang sama',
            'metode_fallback': 'SES menjadi baseline/fallback jika histori ML terbatas atau hasil ML tidak lebih baik',
            'nama': 'Single Exponential Smoothing (SES)',
            'pemilihan_alpha': 'MAPE terkecil pada data latih, dengan kandidat alpha 0.01 sampai 1.00',
            'evaluasi_ses': 'MAPE total permintaan 7 hari pada backtest rolling-origin; jendela aktual total nol dilaporkan tetapi tidak masuk penyebut MAPE',
            'minimum_histori_backtest_hari': MIN_BACKTEST_TRAINING_DAYS + FORECAST_HORIZON_DAYS,
            'minimum_histori_tuning_alpha_hari': MIN_ALPHA_TUNING_DAYS,
            'minimum_jendela_buffer': MIN_BUFFER_BACKTEST_WINDOWS,
            'maksimum_jendela_backtest_ses': SES_BACKTEST_WINDOWS,
            'aturan_keputusan': 'risiko tinggi bila stok di bawah ramalan 7 hari; risiko sedang bila stok di bawah target setelah buffer; risiko rendah bila stok memenuhi target; tanpa histori ditinjau manual',
            'buffer_adaptif': 'Buffer dibentuk dari galat underforecast model terpilih jika jendela cukup; hasilnya heuristik, bukan jaminan service level',
            'horizon_hari': FORECAST_HORIZON_DAYS,
            'histori_model_hari': HISTORY_WINDOW_DAYS,
        },
        'periode': {
            'mulai': (today + timedelta(days=1)).isoformat(),
            'sampai': (today + timedelta(days=FORECAST_HORIZON_DAYS)).isoformat(),
            'jumlah_hari': FORECAST_HORIZON_DAYS,
        },
        'jumlah_barang_direstok': sum(row['status'] == 'perlu_restock' for row in recommendations),
        'total_anggaran_restok': f'{total_anggaran_restok:.2f}',
        'total_anggaran_restok_formatted': f'{total_anggaran_restok:,.2f}',
        'jumlah_barang_kritis': len(barang_kritis),
        'jumlah_barang_dead_stock': len(barang_dead_stock),
        'barang_kritis': barang_kritis,
        'barang_dead_stock': barang_dead_stock,
        'jumlah_risiko_tinggi': sum(row['tingkat_risiko'] == 'risiko_tinggi' for row in recommendations),
        'jumlah_risiko_sedang': sum(row['tingkat_risiko'] == 'risiko_sedang' for row in recommendations),
        'jumlah_tinjau_manual': sum(row['tingkat_risiko'] == 'tinjau_manual' for row in recommendations),
        'jumlah_model_ml_digunakan': ml_count,
        'jumlah_fallback_ses': len(recommendations) - ml_count,
        'mape_gabungan': f'{weighted_mape / Decimal(mape_samples):.2f}' if mape_samples else None,
        'mae_gabungan': mae_gabungan,
        'rmse_gabungan': rmse_gabungan,
        'jumlah_sampel_mape': mape_samples,
        'jumlah_data_uji_nol': zero_actual_samples,
        'perbandingan_alpha': alpha_comparison,
        'tren_penjualan': trend_points,
        'total_prediksi_penjualan': sum(int(row['prediksi_penjualan'] or 0) for row in recommendations),
        'total_unit_restock': sum(int(row['rekomendasi_restock'] or 0) for row in recommendations),
        'barang': recommendations,
    }


def forecast(item_id, today, *, lead_time_days=1, closed_weekdays=(),
             promo_multiplier=1.0, stockout_dates=()):
    closed_weekdays = tuple(closed_weekdays)
    stockout_dates = tuple(stockout_dates)
    promo_multiplier = _validate_forecast_context(
        lead_time_days, closed_weekdays, promo_multiplier, stockout_dates,
    )
    item = barang_repository.get_item(item_id)
    if item is None:
        raise ItemNotFound
    history_start = today - timedelta(days=HISTORY_WINDOW_DAYS - 1)
    sales = transaksi_repository.daily_sales_for_period(history_start, today)
    daily_sales = {row.tanggal: int(row.total_harian) for row in sales if row.barang_id == item_id}
    res = _item_forecast(item, daily_sales, history_start, today, 0,
                         lead_time_days, closed_weekdays, promo_multiplier, stockout_dates)
    res.pop('_mape_persen_raw', None)
    res.pop('_mae_raw', None)
    res.pop('_rmse_raw', None)
    res.pop('_estimasi_modal_raw', None)
    return {
        'metode': 'Random Forest Regressor dibandingkan dengan SES melalui backtest berurutan waktu; SES digunakan bila ML tidak cukup data atau tidak lebih baik',
        'periode': {
            'mulai': (today + timedelta(days=1)).isoformat(),
            'sampai': (today + timedelta(days=FORECAST_HORIZON_DAYS)).isoformat(),
            'jumlah_hari': FORECAST_HORIZON_DAYS,
        },
        **res,
    }

