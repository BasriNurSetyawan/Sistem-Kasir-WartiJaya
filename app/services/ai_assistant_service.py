"""Orchestration service combining database repositories, ML algorithms, and Local NLU AI."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging

from sqlalchemy import func

from app import db
from app.audit import record_audit
from app.business_time import business_today
from app.models import AIChatMessage, AIInsight, AiChatSession, Barang
import secrets
from app.repositories import barang_repository, belanja_repository, transaksi_repository
from app.services import ai_provider_service, local_nlu_service, prediksi_service, rekap_service
from app.services.ai_response import SYSTEM_INSTRUCTION, clean_response
from algorithm.anomaly_detector import detect_sales_anomalies, detect_transaction_anomalies
from algorithm.market_basket import analyze_market_baskets, get_cross_sell_suggestions

logger = logging.getLogger(__name__)


def estimate_lifetime_profit(all_items=None):
    """Estimate historical gross profit from current purchase prices, or purchase ledgers."""
    from app.models import DetailBelanja, DetailTransaksi, RekapBelanja, Transaksi
    from app.services.biaya_service import total_costs

    all_items = all_items if all_items is not None else barang_repository.list_all_items()
    cost_by_item = {item.id: Decimal(str(item.harga_beli or 0)) for item in all_items}
    sales_rows = db.session.query(DetailTransaksi.barang_id, DetailTransaksi.jumlah_terjual,
                                  DetailTransaksi.harga_satuan).all()
    sales_rows += db.session.query(Transaksi.barang_id, Transaksi.jumlah_terjual,
                                   Transaksi.harga_satuan).all()
    if any(cost_by_item.values()):
        amount = sum((Decimal(str(price)) - cost_by_item.get(item_id, Decimal('0'))) * qty
                     for item_id, qty, price in sales_rows)
        return amount - total_costs(), 'harga_beli per barang'
    revenue = sum((Decimal(str(price)) * qty for _, qty, price in sales_rows), Decimal('0'))
    expenses = db.session.query(func.coalesce(func.sum(RekapBelanja.total), 0)).scalar()
    return revenue - Decimal(str(expenses or 0)) - total_costs(), 'omzet dikurangi nota belanja dan biaya operasional'


def get_product_clustering_data():
    """Cluster store products based on sales velocity, turnover, and revenue using K-Means."""
    from algorithm.product_clustering import cluster_products

    today = business_today()
    plan = prediksi_service.restock_plan(today)
    all_items_map = {item.id: float(item.harga) for item in barang_repository.list_all_items()}

    items_for_clustering = [
        {
            'barang_id': b['barang_id'],
            'nama_barang': b['nama_barang'],
            'stok': b['stok_saat_ini'],
            'harga': all_items_map.get(b['barang_id'], 0.0),
            'total_terjual_28h': b.get('total_terjual_28_hari', 0),
        }
        for b in plan.get('barang', [])
    ]

    return cluster_products(items_for_clustering)


def get_live_store_context():
    """Aggregate a comprehensive context snapshot of Toko Warti Jaya."""
    today = business_today()
    all_items = barang_repository.list_all_items()
    report_today = rekap_service.daily_report(today, today)
    profit, profit_method = estimate_lifetime_profit(all_items)
    from app.models import BiayaOperasional, DetailTransaksi, RekapBelanja, Transaksi, TransaksiHeader
    from app.services.biaya_service import total_costs
    from sqlalchemy.orm import joinedload

    month_start = today.replace(day=1)
    monthly_cost = total_costs(month_start, today)
    receivable = db.session.query(func.coalesce(func.sum(TransaksiHeader.sisa_piutang), 0)).filter(
        TransaksiHeader.status_bayar == 'kasbon', TransaksiHeader.sisa_piutang > 0
    ).scalar()

    kasbon_rows = db.session.query(TransaksiHeader).options(
        joinedload(TransaksiHeader.detail)
    ).filter(
        TransaksiHeader.status_bayar == 'kasbon', TransaksiHeader.sisa_piutang > 0
    ).order_by(TransaksiHeader.tanggal.desc(), TransaksiHeader.id.desc()).all()
    daftar_kasbon = []
    for header in kasbon_rows:
        total = sum((Decimal(str(line.harga_satuan)) * line.jumlah_terjual
                     for line in header.detail), Decimal('0.00'))
        daftar_kasbon.append({
            'kode_transaksi': header.client_key or f'TRX-{header.id}',
            'tanggal': header.tanggal.isoformat(),
            'nama_pelanggan': header.nama_pelanggan or 'Pelanggan',
            'total_belanja': f'{total:.2f}',
            'nominal_bayar': f'{Decimal(str(header.nominal_bayar or 0)):.2f}',
            'sisa_piutang': f'{Decimal(str(header.sisa_piutang or 0)):.2f}',
        })

    expiry = [item for item in all_items if item.tanggal_kedaluwarsa and
              (item.tanggal_kedaluwarsa - today).days <= 30]
    highest_margin = sorted(all_items, key=lambda item: (item.harga or 0) - (item.harga_beli or 0), reverse=True)[:5]

    receipt_cost = db.session.query(func.coalesce(func.sum(RekapBelanja.total), 0)).filter(
        RekapBelanja.tanggal_acuan >= month_start, RekapBelanja.tanggal_acuan <= today
    ).scalar()
    total_receipt_cost = Decimal(str(receipt_cost or 0))
    operational_cost = Decimal(str(monthly_cost))
    gross_profit = Decimal(str(profit)) + total_costs()

    detail_sales = db.session.query(
        DetailTransaksi.barang_id,
        func.sum(DetailTransaksi.jumlah_terjual).label('unit'),
    ).join(TransaksiHeader).filter(
        TransaksiHeader.tanggal >= today - timedelta(days=27),
        TransaksiHeader.tanggal <= today,
    ).group_by(DetailTransaksi.barang_id).all()
    legacy_sales = db.session.query(
        Transaksi.barang_id, func.sum(Transaksi.jumlah_terjual).label('unit')
    ).filter(Transaksi.tanggal >= today - timedelta(days=27), Transaksi.tanggal <= today) \
     .group_by(Transaksi.barang_id).all()
    sold_by_item = {}
    for row in [*detail_sales, *legacy_sales]:
        sold_by_item[row.barang_id] = sold_by_item.get(row.barang_id, 0) + int(row.unit or 0)

    # Restock plan with empirical accuracy metrics
    plan = prediksi_service.restock_plan(today)

    # Top sellers over last 28 days
    top_items = sorted(
        plan.get('barang', []),
        key=lambda b: b.get('total_terjual_28_hari', 0),
        reverse=True,
    )

    forecast_by_id = {row['barang_id']: row for row in plan.get('barang', [])}
    all_item_context = []
    for item in all_items:
        forecast_row = forecast_by_id.get(item.id, {})
        price = float(getattr(item, 'harga_jual', None) or item.harga or 0)
        minimum_stock = getattr(item, 'batas_minimum', None)
        item_context = {
            **forecast_row,
            'id': item.id,
            'barang_id': item.id,
            'nama': item.nama_barang,
            'nama_barang': item.nama_barang,
            'kode_barcode': item.kode_barcode,
            'stok': item.stok,
            'stok_saat_ini': item.stok,
            'harga_jual': price,
            'harga': price,
            'harga_modal': float(item.harga_beli or 0),
            'isi_per_dus': item.isi_per_dus,
            'batas_minimum': minimum_stock,
            'total_terjual_28_hari': sold_by_item.get(item.id, 0),
            'total_terjual': sold_by_item.get(item.id, 0),
            'prediksi_7_hari': (forecast_row.get('prediksi_penjualan_ses_diredam')
                                or forecast_row.get('prediksi_penjualan')),
            'status_data_prediksi': forecast_row.get('status_data_label', 'Data Awal (< 7 hari)'),
            'estimasi_hari_habis': forecast_row.get('hari_habis_stok'),
            'saran_restok': forecast_row.get('rekomendasi_restock'),
            'tanggal_kedaluwarsa': item.tanggal_kedaluwarsa.isoformat() if item.tanggal_kedaluwarsa else None,
        }
        all_item_context.append(item_context)
    critical_items = [
        row for row in all_item_context
        if row['stok_saat_ini'] <= 5 or (
            row.get('batas_minimum') is not None
            and row['stok_saat_ini'] <= row['batas_minimum']
        )
    ]
    top_sellers = sorted(all_item_context, key=lambda row: row['total_terjual_28_hari'], reverse=True)

    # Clustering information
    clustering_data = get_product_clustering_data()

    # Popular pairs
    receipts = transaksi_repository.get_all_receipt_itemsets()
    item_names = {item.id: item.nama_barang for item in all_items}
    basket_results = analyze_market_baskets(receipts, item_names)

    return {
        'tanggal': today.isoformat(),
        'total_barang': len(all_items),
        'penjualan_hari_ini_transaksi': report_today.get('total_transaksi', 0),
        'penjualan_hari_ini_unit': report_today.get('jumlah_terjual', 0),
        'penjualan_hari_ini_omzet': report_today.get('total_penghasilan', '0.00'),
        'omzet_hari_ini': report_today.get('total_penghasilan', '0.00'),
        'uang_masuk_hari_ini': report_today.get('uang_masuk', '0.00'),
        'jumlah_transaksi_hari_ini': report_today.get('total_transaksi', 0),
        'unit_terjual_hari_ini': report_today.get('jumlah_terjual', 0),
        'estimasi_laba': f'{profit:.2f}',
        'estimasi_laba_metode': profit_method,
        'laba_kotor_estimasi': f'{gross_profit:.2f}',
        'total_biaya_operasional': f'{operational_cost:.2f}',
        'total_nota_belanja_bulan_ini': f'{total_receipt_cost:.2f}',
        'laba_bersih_estimasi': f'{(gross_profit - operational_cost):.2f}',
        'total_piutang_kasbon': f'{Decimal(str(receivable)):.2f}',
        'daftar_kasbon': daftar_kasbon,
        'biaya_operasional_bulan_ini': f'{monthly_cost:.2f}',
        'barang_mendekati_kedaluwarsa': [{'nama_barang': item.nama_barang, 'tanggal': item.tanggal_kedaluwarsa.isoformat(), 'harga_jual': float(getattr(item, 'harga_jual', None) or item.harga or 0), 'harga': float(getattr(item, 'harga_jual', None) or item.harga or 0)} for item in expiry[:10]],
        'barang_kedaluwarsa': [{'nama_barang': item.nama_barang, 'tanggal': item.tanggal_kedaluwarsa.isoformat(), 'stok': item.stok, 'harga_jual': float(getattr(item, 'harga_jual', None) or item.harga or 0), 'harga': float(getattr(item, 'harga_jual', None) or item.harga or 0)} for item in expiry],
        'margin_tertinggi': [{'nama_barang': item.nama_barang, 'margin': f'{(item.harga or 0) - (item.harga_beli or 0):.2f}', 'harga_jual': float(getattr(item, 'harga_jual', None) or item.harga or 0), 'harga': float(getattr(item, 'harga_jual', None) or item.harga or 0)} for item in highest_margin],
        'total_barang_restok': plan.get('jumlah_barang_direstok', 0),
        'estimasi_biaya_restok': plan.get('total_anggaran_restok_formatted', '0.00'),
        'barang_kritis': critical_items[:10],
        'stok_kritis': critical_items,
        'barang_dead_stock': [row for row in all_item_context if row['stok_saat_ini'] > 0 and row['total_terjual_28_hari'] == 0][:10],
        'mape_gabungan': plan.get('mape_gabungan'),
        'mae_gabungan': plan.get('mae_gabungan'),
        'rmse_gabungan': plan.get('rmse_gabungan'),
        'jumlah_model_ml_digunakan': plan.get('jumlah_model_ml_digunakan', 0),
        'jumlah_fallback_ses': plan.get('jumlah_fallback_ses', 0),
        'clustering_info': clustering_data,
        'popular_pairs': basket_results.get('pasangan_populer', []),
        'all_items': all_item_context,
        'semua_barang': all_item_context,
        'produk_list': all_item_context,
        'produk_terlaris': top_sellers[:8],
        'status_data_prediksi': [
            {'nama_barang': row['nama_barang'], 'status': row.get('status_data_label')}
            for row in all_item_context
        ],
        'top_seller': [
            {
                'nama_barang': item['nama_barang'],
                'terjual': item['total_terjual_28_hari'],
                'stok': item['stok_saat_ini'],
            }
            for item in top_sellers[:8] if item.get('total_terjual_28_hari', 0) > 0
        ],
    }


def get_or_generate_inventory_insight(force_refresh=False):
    """Retrieve the latest AI inventory insight or generate a new one."""
    if not ai_provider_service.is_ai_enabled():
        raise ai_provider_service.AIProviderDisabledError(
            'Layanan AI dinonaktifkan (AI_PROVIDER=disabled).'
        )

    today = business_today()

    # Check for recent cached insight (within 4 hours) unless forced
    if not force_refresh:
        four_hours_ago = datetime.now(timezone.utc) - timedelta(hours=4)
        recent = (
            db.session.query(AIInsight)
            .filter(AIInsight.tipe == 'restok', AIInsight.dibuat_pada >= four_hours_ago)
            .order_by(AIInsight.dibuat_pada.desc())
            .first()
        )
        if recent:
            return {
                'insight': clean_response(recent.konten),
                'sumber': recent.sumber,
                'dibuat_pada': recent.dibuat_pada.isoformat(),
            }

    plan = prediksi_service.restock_plan(today)
    metrics = {
        'total_barang': len(plan.get('barang', [])),
        'jumlah_barang_direstok': plan.get('jumlah_barang_direstok', 0),
        'total_unit_restock': plan.get('total_unit_restock', 0),
        'total_anggaran_restok_formatted': plan.get('total_anggaran_restok_formatted', '0'),
        'barang_kritis': plan.get('barang_kritis', []),
        'barang_dead_stock': plan.get('barang_dead_stock', []),
        'mape_gabungan': plan.get('mape_gabungan'),
        'jumlah_model_ml_digunakan': plan.get('jumlah_model_ml_digunakan', 0),
        'ringkasan_omzet': f"Penjualan 28 hari: {sum(p['unit'] for p in plan.get('tren_penjualan', []))} unit terjual",
    }

    result = ai_provider_service.generate_inventory_insight(metrics)
    result['insight'] = clean_response(result.get('insight'))

    # Persist insight
    insight_record = AIInsight(
        tipe='restok',
        konten=result['insight'],
        sumber=result['sumber'],
    )
    db.session.add(insight_record)
    db.session.commit()

    return {
        'insight': insight_record.konten,
        'sumber': insight_record.sumber,
        'dibuat_pada': insight_record.dibuat_pada.isoformat(),
    }


def new_chat_session_id():
    """Return a short, unguessable identifier for one Copilot conversation."""
    return secrets.token_urlsafe(32)[:64]


def create_chat_session(user_id, title='Chat Baru'):
    if not user_id:
        raise ValueError('Identitas pengguna wajib tersedia untuk membuat sesi AI.')
    session_id = new_chat_session_id()
    row = AiChatSession(session_id=session_id, user_id=user_id, judul=title[:160])
    db.session.add(row)
    record_audit('ai_chat_session_dibuat', 'ai_chat_session', row.session_id, user_id=user_id)
    db.session.commit()
    return row


def _ensure_chat_session(user_id, session_id):
    if not user_id:
        raise ValueError('Identitas pengguna wajib tersedia untuk percakapan AI.')
    row = db.session.query(AiChatSession).filter_by(session_id=session_id).first()
    if row is None:
        row = AiChatSession(session_id=session_id, user_id=user_id)
        db.session.add(row)
        db.session.flush()
    elif row.user_id != user_id:
        raise PermissionError('Sesi AI bukan milik pengguna ini.')
    return row


def _validated_session_id(session_id):
    if session_id is None:
        return None
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id.strip()) > 64:
        raise ValueError('session_id harus berupa teks sepanjang 1 sampai 64 karakter.')
    return session_id.strip()


def handle_chat_message(user_id, message_text, session_id=None):
    """Process a chat question from the user with context and store the exchange."""
    if not ai_provider_service.is_ai_enabled():
        raise ai_provider_service.AIProviderDisabledError(
            'Layanan AI dinonaktifkan (AI_PROVIDER=disabled).'
        )

    clean_text = message_text.strip()
    if not clean_text:
        return {'error': 'Pesan tidak boleh kosong.'}
    session_id = _validated_session_id(session_id)
    if session_id is None:
        session_id = new_chat_session_id()
    chat_session = _ensure_chat_session(user_id, session_id)

    # Save user message
    user_msg = AIChatMessage(
        pengguna_id=user_id,
        session_id=session_id,
        role='user',
        pesan=clean_text,
        sumber='user',
    )
    db.session.add(user_msg)
    db.session.commit()

    # Load recent conversation history (last 8 messages)
    history_records = (
        db.session.query(AIChatMessage)
        .filter(AIChatMessage.pengguna_id == user_id, AIChatMessage.session_id == session_id)
        .order_by(AIChatMessage.dibuat_pada.desc())
        .limit(8)
        .all()
    )
    history_records.reverse()
    history = [{'role': m.role, 'pesan': m.pesan} for m in history_records if m.id != user_msg.id]

    # Gather live context
    store_context = get_live_store_context()

    # Query configured AI provider (defaults to local NLU engine)
    ai_resp = ai_provider_service.generate_copilot_reply(clean_text, history, store_context)
    ai_resp['reply'] = clean_response(ai_resp.get('reply'))

    # Save assistant response
    assistant_msg = AIChatMessage(
        pengguna_id=user_id,
        session_id=session_id,
        role='assistant',
        pesan=ai_resp['reply'],
        sumber=ai_resp['sumber'],
    )
    db.session.add(assistant_msg)
    chat_session.diperbarui_pada = datetime.now(timezone.utc)
    db.session.commit()

    return {
        'reply': assistant_msg.pesan,
        'source': assistant_msg.sumber,
        'created_at': assistant_msg.dibuat_pada.isoformat(),
        'session_id': session_id,
    }


def get_chat_history(limit=20, user_id=None, session_id=None):
    """Retrieve chat history for the Copilot interface."""
    session_id = _validated_session_id(session_id)
    if not user_id:
        raise ValueError('Identitas pengguna wajib tersedia untuk membaca riwayat AI.')
    if session_id is not None:
        chat_session = db.session.query(AiChatSession).filter_by(session_id=session_id).first()
        if chat_session is not None and chat_session.user_id != user_id:
            raise PermissionError('Sesi AI bukan milik pengguna ini.')
    query = db.session.query(AIChatMessage).filter(AIChatMessage.pengguna_id == user_id)
    if session_id is not None:
        records = query.filter(AIChatMessage.session_id == session_id).order_by(
            AIChatMessage.dibuat_pada.desc()
        ).limit(limit).all()
        # Legacy rows predate session support. Show them until the user starts
        # adding messages to a new session, without changing those rows.
        if not records:
            records = query.filter(AIChatMessage.session_id.is_(None)).order_by(
                AIChatMessage.dibuat_pada.desc()
            ).limit(limit).all()
    else:
        records = query.order_by(AIChatMessage.dibuat_pada.desc()).limit(limit).all()
    records.reverse()
    return [
        {
            'id': r.id,
            'role': r.role,
            'pesan': clean_response(r.pesan) if r.role == 'assistant' else r.pesan,
            'sumber': r.sumber,
            'dibuat_pada': r.dibuat_pada.isoformat(),
        }
        for r in records
    ]


def reset_chat_history(user_id=None, session_id=None, all_history=True):
    """Delete the requested user's chat history atomically."""
    if not user_id:
        raise ValueError('Identitas pengguna wajib tersedia untuk menghapus riwayat AI.')
    session_id = _validated_session_id(session_id)
    query = db.session.query(AIChatMessage).filter(AIChatMessage.pengguna_id == user_id)
    if not all_history and session_id is not None:
        query = query.filter(AIChatMessage.session_id == session_id)
    deleted = query.delete(synchronize_session=False)
    if session_id and not all_history:
        db.session.query(AiChatSession).filter_by(session_id=session_id, user_id=user_id).delete()
    record_audit('ai_chat_reset', 'ai_chat_session', session_id, user_id=user_id,
                 detail={'deleted_messages': deleted, 'all_history': all_history})
    db.session.commit()
    return deleted


def get_market_basket_data():
    """Run market basket analysis and generate bundle promotion advice."""
    receipts = transaksi_repository.get_all_receipt_itemsets()
    all_items = barang_repository.list_all_items()
    item_names = {item.id: item.nama_barang for item in all_items}

    basket_results = analyze_market_baskets(receipts, item_names)
    advice_info = local_nlu_service.generate_market_basket_advice(
        basket_results['pasangan_populer'],
        basket_results['aturan_asosiasi'],
    )

    return {
        **basket_results,
        'ai_rekomendasi_bundling': clean_response(advice_info['advice']),
        'sumber_ai': advice_info['sumber'],
    }


def get_cross_sell_for_cart(cart_item_ids):
    """Get complimentary product recommendations for current cart items."""
    if not cart_item_ids:
        return []
    receipts = transaksi_repository.get_all_receipt_itemsets()
    all_items = barang_repository.list_all_items()
    item_names = {item.id: item.nama_barang for item in all_items}
    basket_results = analyze_market_baskets(receipts, item_names)
    return get_cross_sell_suggestions(cart_item_ids, basket_results['aturan_asosiasi'])


def get_store_anomalies():
    """Detect inventory and sales anomalies using rules and Isolation Forest."""
    today = business_today()
    all_items = barang_repository.list_all_items()
    history_start = today - timedelta(days=28)
    sales = transaksi_repository.daily_sales_for_period(history_start, today)

    daily_sales = {}
    for row in sales:
        daily_sales.setdefault(row.barang_id, {})[row.tanggal] = int(row.total_harian)

    inventory_anomalies = detect_sales_anomalies(all_items, daily_sales, today)

    # Detect cashier transaction anomalies using Isolation Forest
    recent_transactions = transaksi_repository.get_recent_transactions_for_anomaly_detection(limit=100)
    tx_anomalies = detect_transaction_anomalies(recent_transactions)

    return inventory_anomalies + tx_anomalies
