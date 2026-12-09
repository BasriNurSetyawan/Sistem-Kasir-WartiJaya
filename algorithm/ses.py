"""Single Exponential Smoothing and matching-horizon evaluation."""

import math
from statistics import median
from decimal import Decimal, ROUND_CEILING


ALPHA_CANDIDATES = tuple(Decimal(value) / Decimal(100) for value in range(1, 101))
MIN_BACKTEST_TRAINING_DAYS = 7
MIN_ALPHA_TUNING_DAYS = 7
MIN_BUFFER_BACKTEST_WINDOWS = 7
UNDERFORECAST_BUFFER_PERCENTILE = Decimal('0.75')
DEFAULT_ALPHA = Decimal('0.30')
THESIS_ALPHA_CANDIDATES = (Decimal('0.2'), Decimal('0.5'), Decimal('0.8'))


def compare_alpha_candidates(series, horizon=7):
    """Rolling-origin comparison for the three fixed thesis alpha values."""
    _validate_series(series)
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon <= 0:
        raise ValueError('horizon harus berupa bilangan bulat positif.')
    result = {}
    for alpha in THESIS_ALPHA_CANDIDATES:
        errors = []
        for origin in range(MIN_BACKTEST_TRAINING_DAYS, len(series) - horizon + 1):
            level = _fit_level(series[:origin], alpha)
            actual = sum(series[origin:origin + horizon])
            errors.append((actual, level * horizon))
        if errors:
            mae = sum(abs(Decimal(actual) - pred) for actual, pred in errors) / len(errors)
            mse = sum((Decimal(actual) - pred) ** 2 for actual, pred in errors) / len(errors)
            mape, _ = _mape_percent(errors)
            result[str(alpha)] = {
                'MAPE': f'{mape:.2f}' if mape is not None else None,
                'MAE': f'{mae:.2f}',
                'RMSE': f'{Decimal(str(round(math.sqrt(float(mse)), 4))):.2f}',
                'jendela_uji': len(errors),
            }
        else:
            result[str(alpha)] = {'MAPE': None, 'MAE': None, 'RMSE': None, 'jendela_uji': 0}
    return result


def proyeksikan_permintaan(penjualan_harian, jumlah_hari):
    """Keep the average-based projection for existing callers."""
    if (not isinstance(jumlah_hari, int) or isinstance(jumlah_hari, bool)
            or jumlah_hari <= 0):
        raise ValueError('jumlah_hari harus berupa bilangan bulat positif.')
    _validate_series(penjualan_harian)
    average = Decimal(sum(penjualan_harian)) / Decimal(len(penjualan_harian))
    projected = average * jumlah_hari
    return average, int(projected.to_integral_value(rounding=ROUND_CEILING))


def _validate_series(penjualan_harian):
    if not penjualan_harian:
        raise ValueError('Minimal satu hari histori penjualan diperlukan.')
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0
           for value in penjualan_harian):
        raise ValueError('Penjualan harian harus berupa bilangan bulat tidak negatif.')


def _ses_step(level, actual, alpha):
    return alpha * Decimal(actual) + (Decimal(1) - alpha) * level


def _fit_level(series, alpha):
    level = Decimal(series[0])
    for actual in series[1:]:
        level = _ses_step(level, actual, alpha)
    return level


def _mape_percent(errors):
    valid = [(actual, forecast) for actual, forecast in errors if actual > 0]
    if not valid:
        return None, 0
    value = sum(
        (abs(Decimal(actual) - forecast) / Decimal(actual) for actual, forecast in valid),
        Decimal(0),
    ) / Decimal(len(valid)) * Decimal(100)
    return value, len(valid)


def _adaptive_underforecast_buffer(error_pairs, window_count):
    if window_count < MIN_BUFFER_BACKTEST_WINDOWS:
        return 0, 'histori_backtest_terbatas'
    recent_errors = error_pairs[-MIN_BUFFER_BACKTEST_WINDOWS:]
    underforecast_units = sorted(
        max(Decimal(0), Decimal(actual) - forecast)
        for actual, forecast in recent_errors
    )
    if not underforecast_units:
        return 0, 'galat_backtest_tidak_tersedia'
    rank = int(
        (UNDERFORECAST_BUFFER_PERCENTILE * len(underforecast_units))
        .to_integral_value(rounding=ROUND_CEILING)
    )
    selected_error = underforecast_units[max(0, rank - 1)]
    buffer_units = int(selected_error.to_integral_value(rounding=ROUND_CEILING))
    return buffer_units, 'berbasis_persentil_galat_75'


def _select_alpha(training):
    if len(training) < MIN_ALPHA_TUNING_DAYS or not any(training):
        return DEFAULT_ALPHA, (
            'default_histori_terbatas' if len(training) < MIN_ALPHA_TUNING_DAYS
            else 'default_data_latih_nol'
        )

    candidates = []
    for candidate in ALPHA_CANDIDATES:
        level = Decimal(training[0])
        errors = []
        for actual in training[1:]:
            errors.append((actual, level))
            level = _ses_step(level, actual, candidate)
        score, _ = _mape_percent(errors)
        if score is not None:
            candidates.append((score, candidate))

    if not candidates:
        return DEFAULT_ALPHA, 'default_mape_tidak_tersedia'
    return min(candidates, key=lambda pair: (pair[0], pair[1]))[1], 'terpilih_mape_data_latih'


def _rolling_horizon_backtest(series, horizon, max_windows=None):
    mape_errors = []
    error_pairs = []
    zero_actual_windows = 0
    forecast_windows = 0
    last_origin = len(series) - horizon

    origins = list(range(MIN_BACKTEST_TRAINING_DAYS, last_origin + 1))
    if max_windows is not None:
        origins = origins[-max_windows:]
    for origin in origins:
        training = series[:origin]
        alpha, _ = _select_alpha(training)
        level = _fit_level(training, alpha)
        actual_total = sum(series[origin:origin + horizon])
        predicted_total = level * horizon
        forecast_windows += 1
        error_pairs.append((actual_total, predicted_total))
        if actual_total > 0:
            mape_errors.append((actual_total, predicted_total))
        else:
            zero_actual_windows += 1

    mape, valid_windows = _mape_percent(mape_errors)
    mae = None
    rmse = None
    if error_pairs:
        mae = sum(
            abs(Decimal(actual) - forecast) for actual, forecast in error_pairs
        ) / Decimal(len(error_pairs))
        mse = sum(
            (Decimal(actual) - forecast) ** 2 for actual, forecast in error_pairs
        ) / Decimal(len(error_pairs))
        rmse = Decimal(str(round(math.sqrt(float(mse)), 4)))

    buffer_units, buffer_status = _adaptive_underforecast_buffer(
        error_pairs, forecast_windows
    )
    return mape, mae, rmse, forecast_windows, valid_windows, zero_actual_windows, buffer_units, buffer_status


def peramalkan_ses(
    penjualan_harian, jumlah_hari, *, max_backtest_windows=None,
    lead_time_days=1, closed_weekdays=(), weekdays=None,
    promo_multiplier=1.0, stockout_days=None,
):
    """Forecast with SES and evaluate matching-horizon rolling-origin windows."""
    _validate_series(penjualan_harian)
    if (not isinstance(jumlah_hari, int) or isinstance(jumlah_hari, bool)
            or jumlah_hari <= 0):
        raise ValueError('jumlah_hari harus berupa bilangan bulat positif.')
    if (max_backtest_windows is not None
            and (not isinstance(max_backtest_windows, int)
                 or isinstance(max_backtest_windows, bool)
                 or max_backtest_windows <= 0)):
        raise ValueError('max_backtest_windows harus berupa bilangan bulat positif.')

    if (not isinstance(lead_time_days, int) or isinstance(lead_time_days, bool)
            or not 1 <= lead_time_days <= 365):
        raise ValueError('lead_time_days harus berupa bilangan bulat 1 sampai 365.')
    try:
        promo_multiplier = float(promo_multiplier)
    except (TypeError, ValueError) as exc:
        raise ValueError('promo_multiplier harus berupa angka positif finite.') from exc
    if not math.isfinite(promo_multiplier) or not 0 < promo_multiplier <= 10:
        raise ValueError('promo_multiplier harus lebih besar dari 0 dan maksimal 10.')

    closed = set(closed_weekdays or ())
    if any(isinstance(day, bool) or not isinstance(day, int) or day not in range(7) for day in closed):
        raise ValueError('closed_weekdays harus berisi indeks hari 0 sampai 6.')
    values = list(penjualan_harian)
    if weekdays is not None:
        if len(weekdays) != len(values) or any(day not in range(7) for day in weekdays):
            raise ValueError('weekdays harus sejajar dengan histori dan berisi indeks 0 sampai 6.')
        values = [value for value, weekday in zip(values, weekdays) if weekday not in closed]
        if not values:
            raise ValueError('Histori tidak memiliki hari buka setelah closed_weekdays diterapkan.')

    if stockout_days is not None:
        flags = list(stockout_days)
        if len(flags) != len(values) or any(not isinstance(flag, bool) for flag in flags):
            raise ValueError('stockout_days harus berupa daftar penanda boolean sejajar histori.')
        observed = [value for value, flagged in zip(values, flags) if not flagged]
        replacement = int(median(observed)) if observed else 0
        values = [replacement if flagged else value for value, flagged in zip(values, flags)]
    _validate_series(values)

    alpha, alpha_status = _select_alpha(values)
    level = _fit_level(values, alpha)
    projected = int(
        (level * jumlah_hari * Decimal(str(promo_multiplier))).to_integral_value(rounding=ROUND_CEILING)
    )
    (mape, mae, rmse, forecast_windows, valid_windows, zero_actual_windows,
     buffer_units, buffer_status) = _rolling_horizon_backtest(
        values, jumlah_hari, max_backtest_windows
    )
    confidence = 'rendah' if len(values) < 7 else 'sedang' if len(values) < 28 else 'tinggi'
    return {
        'alpha': alpha,
        'level_terakhir': level,
        'prediksi_harian': level,
        'prediksi_periode': projected,
        'mape_persen': mape,
        'mae': mae,
        'rmse': rmse,
        'jumlah_data_latih': len(values),
        'jumlah_data_uji': forecast_windows,
        'jumlah_data_uji_mape': valid_windows,
        'jumlah_data_uji_nol': zero_actual_windows,
        'buffer_adaptif': buffer_units,
        'status_buffer': buffer_status,
        'status_alpha': alpha_status,
        'prediksi_lead_time': int((level * lead_time_days * Decimal(str(promo_multiplier))).to_integral_value(rounding=ROUND_CEILING)),
        'lead_time_days': lead_time_days,
        'promo_multiplier': promo_multiplier,
        'tingkat_kepercayaan': confidence,
    }
