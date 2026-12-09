import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app import create_app, db
from app.models import AIChatMessage, AIInsight, Barang, DetailTransaksi, Pengguna, TransaksiHeader
from algorithm.anomaly_detector import detect_sales_anomalies, detect_transaction_anomalies
from algorithm.local_nlu import LocalNLUEngine, get_local_nlu_engine
from algorithm.market_basket import analyze_market_baskets, get_cross_sell_suggestions
from algorithm.product_clustering import cluster_products
from algorithm.retail_optimizer import calculate_restock_priority
from algorithm.ses import peramalkan_ses
from algorithm.ml_forecast import peramalkan_random_forest
from app.services import ai_assistant_service, local_nlu_service
from app.services.ai_response import SYSTEM_INSTRUCTION, clean_response
from app.importers.rekap_belanja_xlsx import _amount


class RetailAlgorithmsTestCase(unittest.TestCase):
    def test_excel_import_amount_must_fit_database_precision(self):
        self.assertEqual(_amount('12.30', 'Sheet!A1'), Decimal('12.30'))
        for value in ('NaN', '-1', '1000000000000.00', '1.001'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                _amount(value, 'Sheet!A1')

    def test_anomaly_detector_rejects_nonpositive_lookback(self):
        with self.assertRaisesRegex(ValueError, 'lookback_days'):
            detect_sales_anomalies([], {}, date(2026, 11, 19), lookback_days=0)

    def test_anomaly_detector_scales_recent_average_to_short_lookback(self):
        today = date(2026, 11, 19)
        item = {'id': 1, 'nama_barang': 'Susu', 'stok': 1, 'harga': Decimal('5000.00')}
        anomalies = detect_sales_anomalies(
            [item], {1: {today: 1}}, today, lookback_days=1
        )
        stockout = next(row for row in anomalies if row['tipe'] == 'rawan_habis')
        self.assertEqual(stockout['metrik']['sisa_hari'], 1.0)

    def test_anomaly_detector_identifies_stockout_and_dead_stock(self):
        today = date(2026, 11, 19)
        items = [
            {'id': 1, 'nama_barang': 'Kopi ABC', 'stok': 2, 'harga': Decimal('15000.00')},
            {'id': 2, 'nama_barang': 'Teh Celup', 'stok': 50, 'harga': Decimal('8000.00')},
            {'id': 3, 'nama_barang': 'Biskuit Kaleng', 'stok': 20, 'harga': Decimal('45000.00')},
        ]
        # Kopi ABC sells 4 units/day (stok 2 -> habis dalam 0.5 hari)
        daily_sales = {
            1: {today - timedelta(days=i): 4 for i in range(7)},
            2: {today - timedelta(days=i): 10 for i in range(7)},  # Spike
            3: {},  # Dead stock: stok 20, terjual 0
        }
        anomalies = detect_sales_anomalies(items, daily_sales, today)
        types = [a['tipe'] for a in anomalies]
        self.assertIn('rawan_habis', types)
        self.assertIn('dead_stock', types)

        rawan = next(a for a in anomalies if a['tipe'] == 'rawan_habis')
        self.assertEqual(rawan['barang_id'], 1)
        self.assertLessEqual(rawan['metrik']['sisa_hari'], 1.0)

        dead = next(a for a in anomalies if a['tipe'] == 'dead_stock')
        self.assertEqual(dead['barang_id'], 3)

    def test_isolation_forest_transaction_anomalies(self):
        # 10 regular transactions + 1 extreme bulk purchase anomaly
        transactions = [
            {'transaksi_id': f'TRX-{i}', 'tanggal': '2026-11-19', 'total_harga': 25000.0, 'total_item': 2, 'total_unit': 3}
            for i in range(1, 12)
        ]
        # Outlier
        transactions.append({
            'transaksi_id': 'TRX-OUTLIER',
            'tanggal': '2026-11-19',
            'total_harga': 2500000.0,
            'total_item': 20,
            'total_unit': 300,
        })
        anomalies = detect_transaction_anomalies(transactions)
        self.assertTrue(len(anomalies) > 0)
        outlier = next((a for a in anomalies if a['transaksi_id'] == 'TRX-OUTLIER'), None)
        self.assertIsNotNone(outlier)
        self.assertEqual(outlier['tipe'], 'transaksi_anomali_isolation_forest')

    def test_market_basket_and_cross_sell(self):
        # Receipts with Kopi (1) and Gula (2) frequently co-purchased
        receipts = [
            [1, 2], [1, 2], [1, 2], [1, 2],
            [1], [2], [3], [1, 3],
        ]
        names = {1: 'Kopi', 2: 'Gula', 3: 'Roti'}
        result = analyze_market_baskets(receipts, names, min_support_count=2)

        self.assertEqual(result['status'], 'analisis_tersedia')
        pairs = result['pasangan_populer']
        self.assertTrue(any(p['item_a_nama'] in ('Kopi', 'Gula') and p['item_b_nama'] in ('Kopi', 'Gula') for p in pairs))

        # Test cross sell suggestions for cart [1] (Kopi) -> should suggest Gula (2)
        suggestions = get_cross_sell_suggestions([1], result['aturan_asosiasi'])
        suggested_ids = [s['barang_id'] for s in suggestions]
        self.assertIn(2, suggested_ids)

    def test_product_clustering_kmeans(self):
        products = [
            {'barang_id': 1, 'nama_barang': 'Beras Super', 'stok': 10, 'harga': 75000, 'total_terjual_28h': 120},
            {'barang_id': 2, 'nama_barang': 'Minyak Goreng', 'stok': 15, 'harga': 34000, 'total_terjual_28h': 90},
            {'barang_id': 3, 'nama_barang': 'Gula Pasir', 'stok': 20, 'harga': 16000, 'total_terjual_28h': 40},
            {'barang_id': 4, 'nama_barang': 'Kecap Manis', 'stok': 25, 'harga': 12000, 'total_terjual_28h': 15},
            {'barang_id': 5, 'nama_barang': 'Piring Keramik', 'stok': 30, 'harga': 45000, 'total_terjual_28h': 0},
        ]
        res = cluster_products(products)
        self.assertEqual(res['status'], 'sukses_kmeans')
        self.assertEqual(res['total_produk'], 5)
        self.assertIn('FAST_MOVING', res['ringkasan_klaster'])
        self.assertIn('SLOW_MOVING', res['ringkasan_klaster'])

        # Dead stock item should be labeled
        piring = next(it for it in res['klaster'] if it['barang_id'] == 5)
        self.assertEqual(piring['klaster_tag'], 'DEAD_STOCK')

    def test_retail_optimizer_priority_and_budget(self):
        # Case 1: Stock 0 with active daily demand -> P1_KRITIS
        crit = calculate_restock_priority(stok=0, prediksi_harian=5.0, rekomendasi_restok=35, harga=10000, total_terjual_28h=140)
        self.assertEqual(crit['tier_prioritas'], 'P1_KRITIS')
        self.assertGreaterEqual(crit['skor_prioritas'], 90)
        self.assertEqual(crit['estimasi_modal_restok'], Decimal('350000.00'))

        # Case 2: Stock ample (50) for 1/day -> P4_CUKUP
        safe = calculate_restock_priority(stok=50, prediksi_harian=1.0, rekomendasi_restok=0, harga=5000, total_terjual_28h=28)
        self.assertEqual(safe['tier_prioritas'], 'P4_CUKUP')
        self.assertEqual(safe['estimasi_modal_restok'], Decimal('0.00'))

    def test_empirical_evaluation_metrics_forecast(self):
        # Test SES computes MAPE, MAE, and RMSE
        history = [5, 6, 7, 5, 6, 8, 7, 6, 5, 7, 8, 6, 7, 6, 5, 8, 7, 6, 7, 8, 6]
        res = peramalkan_ses(history, 7)
        self.assertIn('mape_persen', res)
        self.assertIn('mae', res)
        self.assertIn('rmse', res)
        self.assertIsNotNone(res['mape_persen'])
        self.assertIsNotNone(res['mae'])
        self.assertIsNotNone(res['rmse'])


class LocalNLUServiceAndAiTestCase(unittest.TestCase):
    def test_response_cleaner_removes_markdown_and_decorative_emoji(self):
        cleaned = clean_response('### Halo **Pak** 👋 ©️\n\n- Silakan lihat `stok` __hari ini__.')
        self.assertEqual(cleaned, 'Halo Pak\n\nSilakan lihat stok hari ini.')
        self.assertNotRegex(cleaned, r'[#*_`]|--')
        self.assertIn('bahasa Indonesia', SYSTEM_INSTRUCTION)

    @classmethod
    def setUpClass(cls):
        cls.temp_dir = Path(__file__).resolve().parents[1] / '.test_ai_tmp'
        cls.temp_dir.mkdir(exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.rmdir()

    def setUp(self):
        self.database_path = self.temp_dir / f'{self.id().split(".")[-1]}.db'
        self.app = create_app({
            'TESTING': True,
            'SECRET_KEY': 'test-ai-secret-key-for-regression-tests-only',
            'API_TOKEN': 'a' * 40,
            'SQLALCHEMY_DATABASE_URI': f'sqlite:///{self.database_path}',
        })
        with self.app.app_context():
            db.create_all()
            b1 = Barang(nama_barang='Beras Premium 5kg', stok=3, harga=Decimal('75000.00'))
            b2 = Barang(nama_barang='Minyak Goreng 2L', stok=20, harga=Decimal('34000.00'))
            db.session.add_all([b1, b2])
            db.session.commit()
            self.b1_id = b1.id
            self.b2_id = b2.id

        self.client = self.app.test_client()
        self.headers = {'Authorization': f'Bearer {"a" * 40}'}

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        if self.database_path.exists():
            self.database_path.unlink()

    def test_local_nlu_classification_and_response(self):
        engine = get_local_nlu_engine()

        # Test intent classification
        intent_stock, score_stock = engine.classify_intent("Barang apa yang stoknya hampir habis?")
        self.assertEqual(intent_stock, 'stok_kritis')
        self.assertGreater(score_stock, 0.2)

        intent_omzet, score_omzet = engine.classify_intent("Berapa omzet transaksi kasir hari ini?")
        self.assertEqual(intent_omzet, 'omzet_hari_ini')
        self.assertGreater(score_omzet, 0.2)

        # Test entity extraction and response generation
        ctx = {
            'all_items': [{'nama_barang': 'Beras Premium 5kg', 'stok_saat_ini': 3, 'harga': 75000, 'total_terjual_28_hari': 45}],
            'penjualan_hari_ini_omzet': '350,000.00',
            'total_barang': 2,
        }
        resp = engine.generate_response("Bagaimana stok Beras Premium 5kg?", ctx)
        self.assertIn('Beras Premium 5kg', resp)
        self.assertIn('3 unit', resp)
        self.assertNotRegex(resp, r'[#*_`]|--')

    def test_ai_api_insights_restok_endpoint(self):
        response = self.client.get('/api/ai/insights/restok', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('insight', response.json)
        self.assertEqual(response.json['sumber'], 'local_ml')
        self.assertNotRegex(response.json['insight'], r'[#*_`]|--')

    def test_ai_api_chat_endpoint(self):
        response = self.client.post('/api/ai/chat', headers=self.headers, json={
            'message': 'Barang apa yang stoknya paling sedikit?'
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('reply', response.json)
        self.assertEqual(response.json['source'], 'local_nlu')
        self.assertNotRegex(response.json['reply'], r'[#*_`]|--')

        # Verify chat history endpoint returns stored message
        hist_resp = self.client.get('/api/ai/chat/history', headers=self.headers)
        self.assertEqual(hist_resp.status_code, 200)
        messages = hist_resp.json['messages']
        self.assertGreaterEqual(len(messages), 2)  # 1 user + 1 assistant

    def test_multi_kasbon_context_and_copilot_chat_sum_receivables(self):
        amounts = [Decimal('12500.00'), Decimal('23750.00'), Decimal('41000.00')]
        with self.app.app_context():
            db.session.add_all([
                TransaksiHeader(status_bayar='kasbon', sisa_piutang=amount)
                for amount in amounts
            ])
            db.session.commit()

            context = ai_assistant_service.get_live_store_context()
            self.assertEqual(context['total_piutang_kasbon'], '77250.00')

        response = self.client.post('/api/ai/chat', headers=self.headers, json={
            'message': 'data kasbon',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('77250.00', response.json['reply'])

    def test_ai_copilot_single_word_operational_routes_and_barcode_price(self):
        with self.app.app_context():
            item = Barang(
                nama_barang='Sumber Baru', kode_barcode='SB', stok=9,
                harga=Decimal('14000.00'), harga_beli=Decimal('11000.00'),
            )
            kopi_hit = Barang(
                nama_barang='Kopi Hitam', kode_barcode='KH-1', stok=12,
                harga=Decimal('8000.00'), harga_beli=Decimal('5000.00'),
            )
            kopi_susu = Barang(
                nama_barang='Kopi Susu', kode_barcode='KS-1', stok=7,
                harga=Decimal('9500.00'), harga_beli=Decimal('6000.00'),
            )
            db.session.add_all([item, kopi_hit, kopi_susu])
            db.session.commit()
            product_id = item.id
            context = ai_assistant_service.get_live_store_context()
            product_context = next(
                row for row in context['produk_list'] if row['id'] == product_id
            )
            for field in (
                'id', 'nama', 'kode_barcode', 'stok', 'harga_jual', 'harga_modal',
                'isi_per_dus', 'tanggal_kedaluwarsa', 'total_terjual',
                'prediksi_7_hari', 'estimasi_hari_habis', 'saran_restok',
            ):
                self.assertIn(field, product_context)
            self.assertEqual(product_context['harga_jual'], 14000.0)

        expected = {
            'kasbon': 'piutang kasbon',
            'omzet': 'Omzet kotornya',
            'stok': 'barang yang perlu segera diperhatikan',
            'laris': 'penjualan',
            'laba': 'Laba Bersih Estimasi',
            'biaya': 'biaya operasional',
            'kedaluwarsa': 'kedaluwarsa',
            'restok': 'restok',
            'barang': 'Katalog barang',
        }
        for keyword, marker in expected.items():
            with self.subTest(keyword=keyword):
                response = self.client.post('/api/ai/chat', headers=self.headers, json={
                    'message': keyword,
                })
                self.assertEqual(response.status_code, 200, response.json)
                self.assertIn(marker.casefold(), response.json['reply'].casefold())

        for phrase in ('SB', 'Sumber Baru', 'harga SB', 'stok Sumber Baru'):
            with self.subTest(product_query=phrase):
                response = self.client.post('/api/ai/chat', headers=self.headers, json={
                    'message': phrase,
                })
                self.assertEqual(response.status_code, 200, response.json)
                self.assertIn('Sumber Baru', response.json['reply'])
                self.assertIn('14000.00', response.json['reply'])
                self.assertIn('Harga Modal: Rp 11000.00', response.json['reply'])

        variants = self.client.post('/api/ai/chat', headers=self.headers, json={
            'message': 'kopi',
        })
        self.assertEqual(variants.status_code, 200)
        self.assertIn('Kopi Hitam', variants.json['reply'])
        self.assertIn('8000.00', variants.json['reply'])
        self.assertIn('Kopi Susu', variants.json['reply'])
        self.assertIn('9500.00', variants.json['reply'])

    def test_ai_chat_new_session_separates_history_without_deleting_old_messages(self):
        first = self.client.post('/api/ai/chat/new', headers=self.headers)
        self.assertEqual(first.status_code, 201)
        first_session = first.json['session_id']
        sent = self.client.post('/api/ai/chat', headers=self.headers, json={
            'message': 'Sesi pertama', 'session_id': first_session,
        })
        self.assertEqual(sent.status_code, 200)

        second = self.client.post('/api/ai/chat/new', headers=self.headers)
        self.assertEqual(second.status_code, 201)
        second_session = second.json['session_id']
        self.assertNotEqual(first_session, second_session)
        old_history = self.client.get(
            f'/api/ai/chat/history?session_id={first_session}', headers=self.headers,
        )
        new_history = self.client.get(
            f'/api/ai/chat/history?session_id={second_session}', headers=self.headers,
        )
        self.assertGreaterEqual(len(old_history.json['messages']), 2)
        self.assertEqual(new_history.json['messages'], [])

    def test_ai_chat_reset_deletes_history_and_returns_success(self):
        session_id = self.client.post('/api/ai/chat/new', headers=self.headers).json['session_id']
        sent = self.client.post('/api/ai/chat', headers=self.headers, json={
            'message': 'Pesan yang akan dihapus', 'session_id': session_id,
        })
        self.assertEqual(sent.status_code, 200)
        reset = self.client.delete('/api/ai/chat/history', headers=self.headers, json={
            'all_history': True,
        })
        self.assertEqual(reset.status_code, 200)
        self.assertTrue(reset.json['success'])
        self.assertGreaterEqual(reset.json['deleted'], 2)
        history = self.client.get(
            f'/api/ai/chat/history?session_id={session_id}', headers=self.headers,
        )
        self.assertEqual(history.json['messages'], [])

    def test_ai_copilot_chat_actions_are_present_in_base_template(self):
        template = (Path(__file__).resolve().parents[1] / 'app' / 'templates' / 'base.html').read_text(encoding='utf-8')
        for marker in (
            'id="aiChatActionsBtn"',
            'id="aiNewChatBtn"',
            'Chat Baru',
            'id="aiResetChatBtn"',
            'Reset Riwayat Chat',
            "fetch('/ai/chat/new'",
            "method: 'DELETE'",
        ):
            self.assertIn(marker, template)

    def test_ai_copilot_is_viewport_fixed_and_outside_app_shell(self):
        root = Path(__file__).resolve().parents[1]
        template = (root / 'app' / 'templates' / 'base.html').read_text(encoding='utf-8')
        css = (root / 'app' / 'static' / 'app.css').read_text(encoding='utf-8')
        widget_start = template.index('<!-- Floating AI Copilot Trigger -->')
        shell_end = template.index('</div>\n\n<!-- Floating AI Copilot Trigger -->')
        self.assertGreater(widget_start, shell_end)
        self.assertIn('id="aiCopilotFab"', template)
        self.assertIn('id="aiCopilotModal"', template)
        for declaration in (
            '.ai-fab-btn',
            'position: fixed !important;',
            'right: 20px;',
            'bottom: calc(20px + env(safe-area-inset-bottom, 0px));',
            'z-index: 9999;',
            '.ai-drawer',
            'bottom: calc(80px + env(safe-area-inset-bottom, 0px));',
            'padding-bottom: 92px;',
            '@media (max-width: 640px)',
            'max-height: 75vh;',
        ):
            self.assertIn(declaration, css)

    def test_ai_chat_endpoint_sanitizes_provider_output(self):
        with patch(
            'app.routes.ai.ai_assistant_service.handle_chat_message',
            return_value={'reply': '### Halo **Pak** 👋\n\n- Cek `stok` __hari ini__.', 'source': 'local_nlu'},
        ):
            response = self.client.post('/api/ai/chat', headers=self.headers, json={'message': 'Halo'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['reply'], 'Halo Pak\n\nCek stok hari ini.')

    def test_ai_api_basket_and_anomali_endpoints(self):
        # Basket analysis
        basket_resp = self.client.get('/api/ai/basket-analysis', headers=self.headers)
        self.assertEqual(basket_resp.status_code, 200)
        self.assertIn('aturan_asosiasi', basket_resp.json)
        self.assertNotRegex(basket_resp.json['ai_rekomendasi_bundling'], r'[#*_`]|--')

        # Cross sell
        cs_resp = self.client.post('/api/ai/cross-sell', headers=self.headers, json={
            'cart_item_ids': [self.b1_id]
        })
        self.assertEqual(cs_resp.status_code, 200)
        self.assertIn('suggestions', cs_resp.json)

        # Anomali
        anom_resp = self.client.get('/api/ai/anomali', headers=self.headers)
        self.assertEqual(anom_resp.status_code, 200)
        self.assertIn('anomali', anom_resp.json)

    def test_ai_api_clustering_endpoint(self):
        clust_resp = self.client.get('/api/ai/clustering', headers=self.headers)
        self.assertEqual(clust_resp.status_code, 200)
        self.assertIn('klaster', clust_resp.json)
        self.assertIn('total_produk', clust_resp.json)

    def test_ai_disabled_returns_controlled_error_without_affecting_pos(self):
        self.app.config['AI_PROVIDER'] = 'disabled'

        # Core health and POS inventory endpoints still work normally
        health_resp = self.client.get('/healthz')
        self.assertEqual(health_resp.status_code, 200)
        items_resp = self.client.get('/api/barang', headers=self.headers)
        self.assertEqual(items_resp.status_code, 200)

        # AI chat and insight endpoints return controlled 503 error
        chat_resp = self.client.post('/api/ai/chat', headers=self.headers, json={'message': 'Halo'})
        self.assertEqual(chat_resp.status_code, 503)
        self.assertEqual(chat_resp.json.get('ai_provider'), 'disabled')
        self.assertIn('error', chat_resp.json)

        insight_resp = self.client.get('/api/ai/insights/restok', headers=self.headers)
        self.assertEqual(insight_resp.status_code, 503)
        self.assertEqual(insight_resp.json.get('ai_provider'), 'disabled')

    def test_external_ai_provider_uses_mock_and_handles_failure_gracefully(self):
        self.app.config.update({
            'AI_PROVIDER': 'openai_compatible',
            'ALLOW_EXTERNAL_AI': True,
            'AI_API_KEY': 'test-external-key',
            'AI_MODEL': 'gpt-4o-mini',
            'AI_TIMEOUT': 5,
        })

        fake_body = json.dumps({
            'choices': [{'message': {'content': 'Stok beras perlu dipantau hari ini.'}}]
        }).encode('utf-8')

        class _FakeHTTPResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return fake_body

        with patch('app.services.ai_provider_service.urllib.request.urlopen', return_value=_FakeHTTPResponse()) as mock_open:
            ok_resp = self.client.post('/api/ai/chat', headers=self.headers, json={'message': 'Cek stok'})
        self.assertEqual(ok_resp.status_code, 200)
        self.assertEqual(ok_resp.json['source'], 'openai_compatible')
        self.assertIn('Stok beras', ok_resp.json['reply'])
        self.assertEqual(mock_open.call_args.kwargs.get('timeout'), 5)

        # Simulate external provider timeout/network error
        with patch(
            'app.services.ai_provider_service.urllib.request.urlopen',
            side_effect=urllib.error.URLError('timeout'),
        ):
            err_resp = self.client.post('/api/ai/chat', headers=self.headers, json={'message': 'Cek stok'})
        self.assertEqual(err_resp.status_code, 200)
        self.assertEqual(err_resp.json['source'], 'local_nlu')

    def test_external_ai_defaults_to_local_and_does_not_send_sensitive_content(self):
        self.app.config.update({
            'AI_PROVIDER': 'openai_compatible',
            'ALLOW_EXTERNAL_AI': False,
            'AI_API_KEY': 'test-external-key',
        })
        with patch('app.services.ai_provider_service.urllib.request.urlopen') as mock_open:
            blocked = self.client.post('/api/ai/chat', headers=self.headers,
                                       json={'message': 'WA pelanggan Siti 081234567890'})
        self.assertEqual(blocked.status_code, 200)
        self.assertEqual(blocked.json['source'], 'local_nlu')
        mock_open.assert_not_called()

        self.app.config['ALLOW_EXTERNAL_AI'] = True
        fake = json.dumps({'choices': [{'message': {'content': 'Ringkasan anonim.'}}]}).encode()
        class _Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return fake
        with patch('app.services.ai_provider_service.urllib.request.urlopen', return_value=_Response()) as mock_open:
            sent = self.client.post('/api/ai/chat', headers=self.headers,
                                    json={'message': 'WA pelanggan Siti 081234567890'})
        self.assertEqual(sent.status_code, 200)
        outbound = mock_open.call_args.args[0].data
        for secret in (b'081234567890', b'Siti', b'Beras Premium 5kg', b'Minyak Goreng 2L'):
            self.assertNotIn(secret, outbound)


if __name__ == '__main__':
    unittest.main()
