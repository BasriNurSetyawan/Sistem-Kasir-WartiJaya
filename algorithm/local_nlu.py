"""Local NLU (Natural Language Understanding) Retail Engine.

Uses TF-IDF Vectorization and Cosine Similarity to classify user intents
and extract product entities from natural language queries in Indonesian,
synthesizing rich data-driven analytical responses without external API keys.
"""

import re
from decimal import Decimal
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


_KEYWORD_ALIASES = {
    'omset': 'omzet', 'utang': 'kasbon', 'hutang': 'kasbon',
    'kadaluarsa': 'kedaluwarsa', 'expired': 'kedaluwarsa', 'exp': 'kedaluwarsa',
    'restock': 'restok', 'profit': 'laba', 'untung': 'laba',
}


def normalize_query(text):
    """Normalize casual shop-owner wording before routing or fuzzy classification."""
    words = re.findall(r'[^\W_]+', (text or '').casefold(), flags=re.UNICODE)
    return ' '.join(_KEYWORD_ALIASES.get(word, word) for word in words)


_KEYWORD_ROUTES = [
    ({'kasbon', 'piutang', 'cicilan'}, 'kasbon'),
    ({'omzet', 'penjualan', 'rekap', 'pemasukan', 'pendapatan'}, 'omzet'),
    ({'laba', 'rugi', 'margin'}, 'laba'),
    ({'biaya', 'operasional', 'pengeluaran', 'belanja'}, 'biaya'),
    ({'stok', 'kritis', 'habis', 'menipis', 'gudang'}, 'stok'),
    ({'laris', 'terlaris', 'laku', 'favorit'}, 'laris'),
    ({'kedaluwarsa'}, 'kedaluwarsa'),
    ({'restok', 'prediksi', 'ramalan', 'ses'}, 'restok'),
    ({'barang', 'produk', 'katalog', 'harga'}, 'katalog'),
    ({'ringkasan', 'halo', 'hai', 'p', 'help', 'bantuan', 'menu'}, 'bantuan'),
]

_QUERY_PREFIXES = {
    'cek', 'berapa', 'harga', 'stok', 'sisa', 'info', 'detail', 'data',
    'cari', 'barang', 'produk', 'tolong', 'dong', 'jual', 'bagaimana',
    'apa', 'apakah', 'ada', 'dari', 'yang', 'lihat', 'milik',
}


INTENT_KNOWLEDGE_BASE = {
    'stok_kritis': [
        "stok apa yang hampir habis",
        "barang rawan habis",
        "stok kritis yang harus segera dibeli",
        "barang apa yang perlu direstok sekarang",
        "apakah ada barang yang kehabisan stok",
        "rekomendasi barang belanja restok darurat",
        "produk dengan sisa stok sedikit",
        "daftar barang kritis hari ini",
    ],
    'omzet_hari_ini': [
        "berapa penjualan hari ini",
        "rekap omzet transaksi kasir hari ini",
        "berapa pemasukan dan total pendapatan hari ini",
        "laporan kasir dan transaksi hari ini",
        "omzet toko hari ini dapat berapa",
        "berapa uang masuk hari ini",
        "ringkasan transaksi harian kasir",
    ],
    'produk_terlaris': [
        "apa produk paling laris di toko",
        "barang terlaris 28 hari terakhir",
        "top seller toko warti jaya",
        "produk favorit yang paling banyak dibeli pelanggan",
        "barang apa yang penjualannya paling kencang",
        "daftar 5 produk paling laku",
        "peringkat barang terlaris",
    ],
    'dead_stock': [
        "barang apa yang tidak laku",
        "produk mengendap atau dead stock",
        "barang yang lama tidak terjual",
        "stok macet yang menumpuk di gudang",
        "barang tanpa transaksi selama sebulan",
        "produk slow moving yang perlu diobral",
        "daftar barang dead stock",
    ],
    'bundling_promo': [
        "ada saran paket promo atau diskon",
        "rekomendasi paket bundling belanja",
        "barang apa yang sering dibeli bersamaan",
        "analisis keranjang belanja kasir market basket",
        "ide promosi paket hemat untuk warung",
        "pasangan produk yang cocok dijual bersama",
    ],
    'clustering_produk': [
        "bagaimana hasil pengelompokan produk k-means",
        "klaster produk fast moving dan slow moving",
        "segmentasi perilaku penjualan barang",
        "kategori produk berdasarkan perputaran stok",
        "tampilkan klaster barang toko",
    ],
    'evaluasi_model': [
        "berapa akurasi model peramalan",
        "nilai mape mae rmse prediksi penjualan",
        "bagaimana performa random forest vs ses",
        "evaluasi akurasi peramalan untuk skripsi",
        "metrik evaluasi akurasi sistem cerdas",
    ],
    'estimasi_anggaran': [
        "berapa modal belanja restok yang dibutuhkan",
        "estimasi biaya pengadaan barang minggu ini",
        "anggaran uang untuk beli stok baru",
        "berapa total uang yang harus disiapkan untuk restok",
        "kebutuhan dana pembelian barang",
    ],
    'anomali_toko': [
        "apakah ada transaksi anomali atau mencurigakan",
        "deteksi kejanggalan stok atau penjualan",
        "laporan anomali toko dan lonjakan penjualan",
        "apakah ada data transaksi yang tidak wajar",
        "penjualan anjlok atau lonjakan drastis",
    ],
    'kasbon': [
        'daftar kasbon belum lunas', 'piutang pelanggan', 'siapa yang masih kasbon',
        'utang pelanggan toko',
    ],
    'kedaluwarsa': [
        'barang mendekati kedaluwarsa', 'produk expired', 'barang segera kadaluarsa',
    ],
    'margin_tertinggi': [
        'barang dengan margin tertinggi', 'produk paling untung', 'margin keuntungan terbesar',
    ],
    'biaya_operasional': [
        'ringkasan biaya operasional bulan ini', 'pengeluaran operasional bulan ini',
        'total biaya listrik transportasi dan plastik',
    ],
    'sapaan_bantuan': [
        "halo",
        "hai",
        "selamat pagi",
        "kamu bisa bantu apa saja",
        "menu bantuan asisten cerdas",
        "apa fitur kecerdasan ai di sistem ini",
        "siapa kamu",
    ],
}


class LocalNLUEngine:
    """Offline NLP Classifier and Analytical Response Generator."""

    def __init__(self):
        self.intent_labels = []
        self.corpus = []
        for intent, examples in INTENT_KNOWLEDGE_BASE.items():
            for ex in examples:
                self.intent_labels.append(intent)
                self.corpus.append(ex.lower())

        self.vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            token_pattern=r'(?u)\b\w+\b',
        )
        self.X_tfidf = self.vectorizer.fit_transform(self.corpus)

    def classify_intent(self, user_query):
        """Classify user query into predefined retail intents using Cosine Similarity.

        Returns:
            tuple: (top_intent, similarity_score)
        """
        clean_q = normalize_query(user_query)
        if not clean_q:
            return 'sapaan_bantuan', 0.0

        q_vec = self.vectorizer.transform([clean_q])
        similarities = cosine_similarity(q_vec, self.X_tfidf)[0]

        best_idx = int(np.argmax(similarities))
        best_score = float(similarities[best_idx])
        top_intent = self.intent_labels[best_idx]

        return top_intent, best_score

    def find_mentioned_product(self, user_query, catalog_items):
        """Return the strongest single catalog match for compatibility callers."""
        matches = self.find_matching_products(user_query, catalog_items)
        return matches[0] if matches else None

    @staticmethod
    def _product_candidate(query):
        words = normalize_query(query).split()
        while words and words[0] in _QUERY_PREFIXES:
            words.pop(0)
        return ' '.join(words)

    def find_matching_products(self, user_query, catalog_items):
        """Find exact names/barcodes first, then case-insensitive partial matches."""
        candidate = self._product_candidate(user_query)
        if not candidate:
            return []
        catalog_items = list(catalog_items or [])

        def values(item):
            name = normalize_query(item.get('nama') or item.get('nama_barang') or '')
            barcode = normalize_query(item.get('kode_barcode') or '')
            return name, barcode

        exact_barcode = [item for item in catalog_items if values(item)[1] == candidate]
        if exact_barcode:
            return exact_barcode
        exact_name = [item for item in catalog_items if values(item)[0] == candidate]
        if exact_name:
            return exact_name

        matches = []
        for item in catalog_items:
            name, barcode = values(item)
            if candidate in name or (barcode and candidate in barcode):
                matches.append(item)
                continue
            candidate_terms = [word for word in candidate.split() if len(word) >= 2]
            name_terms = name.split()
            if candidate_terms and all(
                any(term in name_word for name_word in name_terms)
                for term in candidate_terms
            ):
                matches.append(item)
        return matches

    def generate_response(self, user_query, store_context):
        """Synthesize natural, data-grounded Indonesian response locally."""
        normalized = normalize_query(user_query)
        tokens = set(normalized.split())
        route = None
        for keywords, candidate_route in _KEYWORD_ROUTES:
            if tokens & keywords:
                route = candidate_route
                break

        catalog = (store_context.get('all_items') or store_context.get('semua_barang')
                   or store_context.get('produk_list') or store_context.get('barang_kritis', []))
        products = self.find_matching_products(normalized, catalog)
        if products and (route is None or route in {'stok', 'katalog'}):
            if len(products) == 1:
                return self._build_product_dossier_response(products[0], store_context)
            return self._build_product_matches_response(products)
        if route is not None:
            return self._route_keyword(route, store_context)

        # Otherwise classify intent
        intent, score = self.classify_intent(normalized)

        # Fallback to general assistance if match confidence is too low
        if score < 0.18 and not any(k in user_query.lower() for k in ('halo', 'bantu', 'stok', 'omzet', 'laku', 'restok', 'beli')):
            return self._build_not_found_response(user_query)

        if intent == 'stok_kritis':
            return self._build_critical_stock_response(store_context)
        elif intent == 'omzet_hari_ini':
            return self._build_today_sales_response(store_context)
        elif intent == 'produk_terlaris':
            return self._build_top_seller_response(store_context)
        elif intent == 'dead_stock':
            return self._build_dead_stock_response(store_context)
        elif intent == 'bundling_promo':
            return self._build_bundling_response(store_context)
        elif intent == 'clustering_produk':
            return self._build_clustering_response(store_context)
        elif intent == 'evaluasi_model':
            return self._build_evaluation_metrics_response(store_context)
        elif intent == 'estimasi_anggaran':
            return self._build_budget_response(store_context)
        elif intent == 'anomali_toko':
            return self._build_anomaly_response(store_context)
        elif intent == 'kasbon':
            return self._build_kasbon_response(store_context)
        elif intent == 'kedaluwarsa':
            return self._build_expiry_response(store_context)
        elif intent == 'margin_tertinggi':
            return self._build_margin_response(store_context)
        elif intent == 'biaya_operasional':
            return self._build_operating_cost_response(store_context)
        else:
            return self._build_help_response(store_context)

    def _route_keyword(self, route, ctx):
        if route == 'kasbon':
            return self._build_kasbon_response(ctx)
        if route == 'omzet':
            return self._build_today_sales_response(ctx)
        if route == 'laba':
            return self._build_profit_response(ctx)
        if route == 'biaya':
            return self._build_operating_cost_response(ctx)
        if route == 'stok':
            return self._build_critical_stock_response(ctx)
        if route == 'laris':
            return self._build_top_seller_response(ctx)
        if route == 'kedaluwarsa':
            return self._build_expiry_response(ctx)
        if route == 'restok':
            return self._build_restock_response(ctx)
        if route == 'katalog':
            return self._build_catalog_response(ctx)
        return self._build_summary_response(ctx)

    # -------------------------------------------------------------------------
    # Intent Response Builders (Grounded in Database Context)
    # -------------------------------------------------------------------------

    def _build_product_dossier_response(self, item, ctx):
        name = item.get('nama') or item.get('nama_barang', 'produk ini')
        stock = int(item.get('stok_saat_ini', item.get('stok', 0)) or 0)
        price = Decimal(str(item.get('harga_jual', item.get('harga', 0)) or 0))
        cost = Decimal(str(item.get('harga_modal', item.get('harga_beli', 0)) or 0))
        sold = int(item.get('total_terjual', item.get('total_terjual_28_hari', item.get('terjual', 0))) or 0)
        forecast = item.get('prediksi_7_hari')
        if forecast is None:
            forecast = item.get('prediksi_penjualan_ses')
        if forecast is None:
            forecast = item.get('prediksi_penjualan')
        runout = item.get('estimasi_hari_habis', item.get('hari_habis_stok'))
        restock = item.get('saran_restok', item.get('rekomendasi_restock', 0))
        pack_size = int(item.get('isi_per_dus') or 1)
        stock_text = f'{stock} unit'
        if pack_size > 1:
            boxes, remainder = divmod(stock, pack_size)
            stock_text += f' (setara {boxes} dus dan {remainder} unit)'

        lines = [
            f'Nama Barang: {name}',
            f'Stok Saat Ini: {stock_text}',
            f'Harga Jual: Rp {price:.2f}',
            f'Harga Modal: Rp {cost:.2f}',
        ]
        expiry = item.get('tanggal_kedaluwarsa')
        if expiry:
            lines.append(f'Tanggal Kedaluwarsa: {expiry}')
        if sold == 0:
            lines.append('Total Terjual: 0 unit. Belum ada transaksi penjualan untuk barang ini.')
        else:
            lines.append(f'Total Terjual: {sold} unit dalam 28 hari terakhir.')
            if forecast is not None:
                lines.append(f'Prediksi 7 Hari (SES): {forecast} unit.')
        if item.get('status_data_prediksi'):
            lines.append(f"Status Data Prediksi: {item['status_data_prediksi']}.")
        if runout is not None:
            lines.append(f'Estimasi Hari Habis: {runout} hari.')
        if restock:
            lines.append(f'Saran Restok: {restock} unit.')
        return '\n'.join(lines)

    def _build_product_matches_response(self, items):
        rows = []
        for item in items:
            name = item.get('nama') or item.get('nama_barang', 'Barang')
            stock = item.get('stok_saat_ini', item.get('stok', 0))
            price = Decimal(str(item.get('harga_jual', item.get('harga', 0)) or 0))
            rows.append(f'{name} (stok {stock} unit, harga jual Rp {price:.2f})')
        return 'Saya menemukan beberapa barang yang cocok: ' + '; '.join(rows) + '.'

    def _build_not_found_response(self, query):
        return (
            f'Kata kunci atau barang "{query.strip()}" belum ditemukan di katalog. '
            'Coba ketik kasbon, omzet, stok, laris, laba, kedaluwarsa, restok, atau langsung nama barang.'
        )

    def _build_critical_stock_response(self, ctx):
        critical = ctx.get('barang_kritis', [])
        if not critical:
            return 'Untuk saat ini stok barang masih cukup. Belum ada barang yang diperkirakan habis dalam dua hari.'

        names = []
        for item in critical[:4]:
            name = item.get('nama_barang', 'barang')
            stock = item.get('stok_saat_ini', item.get('stok', 0))
            days = item.get('hari_habis_stok')
            detail = f'{name} dengan sisa {stock} unit'
            if days is not None:
                detail += f', diperkirakan habis dalam {days} hari'
            names.append(detail)
        answer = f'Ada {len(critical)} barang yang perlu segera diperhatikan: {"; ".join(names)}.'
        if len(critical) > len(names):
            answer += f' Masih ada {len(critical) - len(names)} barang kritis lainnya.'
        budget = ctx.get('estimasi_biaya_restok')
        if budget:
            answer += f' Perkiraan biaya untuk memenuhi kebutuhan restok adalah Rp {budget}.'
        return answer

    def _build_today_sales_response(self, ctx):
        date_text = ctx.get('tanggal', 'hari ini')
        transactions = ctx.get('jumlah_transaksi_hari_ini', ctx.get('penjualan_hari_ini_transaksi', 0))
        units = ctx.get('unit_terjual_hari_ini', ctx.get('penjualan_hari_ini_unit', 0))
        revenue = ctx.get('omzet_hari_ini', ctx.get('penjualan_hari_ini_omzet', '0'))
        paid = ctx.get('uang_masuk_hari_ini', '0.00')
        return (
            f'Pada {date_text}, toko mencatat {transactions} transaksi dengan total {units} unit terjual. '
            f'Omzet kotornya Rp {revenue} dan uang masuk yang diterima Rp {paid}.'
        )

    def _build_top_seller_response(self, ctx):
        top_items = ctx.get('top_seller', [])
        if not top_items:
            return 'Belum ada penjualan yang tercatat dalam 28 hari terakhir, jadi saya belum bisa menentukan barang terlaris.'
        names = [
            f"{item.get('nama_barang', 'barang')} sebanyak {item.get('terjual', 0)} unit"
            for item in top_items[:4]
        ]
        return f"Barang yang paling banyak terjual dalam 28 hari terakhir adalah {', '.join(names)}."

    def _build_dead_stock_response(self, ctx):
        dead_items = ctx.get('barang_dead_stock', [])
        if not dead_items:
            return 'Tidak ada barang bersisa stok yang terdeteksi tanpa penjualan selama 28 hari terakhir.'
        names = [
            f"{item.get('nama_barang', 'barang')} dengan stok {item.get('stok_saat_ini', item.get('stok', 0))} unit"
            for item in dead_items[:4]
        ]
        answer = f"Beberapa barang belum terjual selama 28 hari terakhir: {', '.join(names)}."
        answer += ' Coba evaluasi harga, penempatan barang, atau tawarkan bersama barang yang lebih laris.'
        return answer

    def _build_bundling_response(self, ctx):
        pairs = ctx.get('popular_pairs', [])
        if not pairs:
            return 'Belum ada cukup transaksi beberapa barang dalam satu struk untuk melihat pola belanja bersama.'
        pair = pairs[0]
        name_a = pair.get('item_a_nama', 'barang pertama')
        name_b = pair.get('item_b_nama', 'barang kedua')
        frequency = pair.get('frekuensi', 0)
        return (
            f'{name_a} dan {name_b} paling sering tercatat bersama, sebanyak {frequency} kali. '
            'Keduanya bisa dipertimbangkan untuk ditawarkan sebagai paket atau ditempatkan berdekatan.'
        )

    def _build_clustering_response(self, ctx):
        info = ctx.get('clustering_info', {})
        if not info or info.get('status') == 'data_kosong':
            return 'Belum ada data barang yang cukup untuk mengelompokkan produk berdasarkan pergerakan penjualannya.'
        summary = info.get('ringkasan_klaster', {})
        fast = summary.get('FAST_MOVING', {}).get('jumlah_produk', 0)
        stable = summary.get('STABIL', {}).get('jumlah_produk', 0)
        slow = summary.get('SLOW_MOVING', {}).get('jumlah_produk', 0)
        dead = summary.get('DEAD_STOCK', {}).get('jumlah_produk', 0)
        answer = f'Pengelompokan saat ini mencatat {fast} barang laris, {stable} barang dengan penjualan stabil, dan {slow} barang lambat terjual.'
        if dead:
            answer += f' Ada juga {dead} barang tanpa penjualan yang perlu ditinjau.'
        return answer

    def _build_evaluation_metrics_response(self, ctx):
        mape = ctx.get('mape_gabungan')
        mae = ctx.get('mae_gabungan')
        rmse = ctx.get('rmse_gabungan')
        if mape is None and mae is None and rmse is None:
            return 'Data penjualan saat ini belum cukup untuk menghitung hasil evaluasi model peramalan.'
        details = []
        if mape is not None:
            details.append(f'MAPE {mape} persen')
        if mae is not None:
            details.append(f'MAE {mae} unit')
        if rmse is not None:
            details.append(f'RMSE {rmse} unit')
        return f'Hasil evaluasi peramalan yang tersedia adalah {", ".join(details)}.'

    def _build_budget_response(self, ctx):
        budget = ctx.get('estimasi_biaya_restok', '0')
        restock_count = ctx.get('total_barang_restok', 0)
        critical_count = len(ctx.get('barang_kritis', []))
        return (
            f'Perkiraan modal restok saat ini Rp {budget} untuk {restock_count} jenis barang. '
            f'Dari jumlah itu, {critical_count} barang masuk prioritas kritis.'
        )

    def _build_anomaly_response(self, ctx):
        anomalies = ctx.get('anomalies', [])
        if not anomalies:
            return 'Saya belum menemukan perubahan stok atau transaksi yang perlu diperiksa saat ini.'
        descriptions = [
            f"{item.get('nama_barang', 'transaksi')} ({item.get('keparahan', 'informasi')}): {item.get('pesan', 'perlu diperiksa')}"
            for item in anomalies[:3]
        ]
        answer = f'Ada {len(anomalies)} temuan yang perlu diperhatikan. ' + ' '.join(descriptions)
        if len(anomalies) > len(descriptions):
            answer += f' Masih ada {len(anomalies) - len(descriptions)} temuan lainnya.'
        return answer

    def _build_kasbon_response(self, ctx):
        amount = ctx.get('total_piutang_kasbon', '0.00')
        rows = ctx.get('daftar_kasbon', [])
        if not rows:
            return f'Tidak ada kasbon yang belum lunas. Total piutang kasbon saat ini Rp {amount}.'
        details = [
            f"Kode {row.get('kode_transaksi', '-')}, {row.get('nama_pelanggan', 'Pelanggan')}, "
            f"Total Rp {row.get('total_belanja', '0.00')}, DP Rp {row.get('nominal_bayar', '0.00')}, "
            f"Sisa Kasbon Rp {row.get('sisa_piutang', '0.00')}"
            for row in rows[:8]
        ]
        return f'Total piutang kasbon belum lunas Rp {amount}. Rinciannya: ' + '; '.join(details) + '.'

    def _build_profit_response(self, ctx):
        if 'laba_kotor_estimasi' not in ctx and 'estimasi_laba' in ctx:
            amount = ctx.get('estimasi_laba', '0.00')
            method = ctx.get('estimasi_laba_metode', 'harga jual dikurangi harga beli')
            return (f"Estimasi laba {method} dari penjualan tercatat adalah Rp {amount}. "
                    'Angka ini belum termasuk biaya operasional di luar barang.')
        return (
            f"Laba kotor estimasi Rp {ctx.get('laba_kotor_estimasi', '0.00')}; "
            f"total biaya operasional Rp {ctx.get('total_biaya_operasional', '0.00')}; "
            f"Laba Bersih Estimasi Rp {ctx.get('laba_bersih_estimasi', '0.00')}."
        )

    def _build_expiry_response(self, ctx):
        items = ctx.get('barang_kedaluwarsa', ctx.get('barang_mendekati_kedaluwarsa', []))
        if not items:
            return 'Belum ada barang yang kedaluwarsa atau mendekati kedaluwarsa dalam 30 hari.'
        return 'Barang yang perlu diperiksa tanggal kedaluwarsanya: ' + ', '.join(
            f"{item['nama_barang']} ({item['tanggal']})" for item in items[:6]
        ) + '.'

    def _build_margin_response(self, ctx):
        items = ctx.get('margin_tertinggi', [])
        if not items:
            return 'Belum ada data margin barang yang dapat dibandingkan.'
        return 'Barang dengan margin tertinggi: ' + ', '.join(
            f"{item['nama_barang']} Rp {item['margin']}" for item in items[:5]
        ) + '.'

    def _build_operating_cost_response(self, ctx):
        return (f"Total biaya operasional bulan ini Rp {ctx.get('total_biaya_operasional', ctx.get('biaya_operasional_bulan_ini', '0.00'))}; "
                f"nota belanja bulan ini Rp {ctx.get('total_nota_belanja_bulan_ini', '0.00') }.")

    def _build_catalog_response(self, ctx):
        items = ctx.get('all_items', [])
        if not items:
            return 'Katalog barang belum memiliki data.'
        rows = [f"{i.get('nama_barang', 'Barang')} (stok {i.get('stok_saat_ini', i.get('stok', 0))}, harga jual Rp {Decimal(str(i.get('harga_jual', i.get('harga', 0)) or 0)):.2f})"
                for i in items[:10]]
        return 'Katalog barang: ' + '; '.join(rows) + '.'

    def _build_restock_response(self, ctx):
        items = [i for i in ctx.get('all_items', []) if int(i.get('rekomendasi_restock') or 0) > 0]
        if not items:
            return 'Belum ada rekomendasi restok prioritas dari perkiraan SES dan stok saat ini.'
        rows = [f"{i['nama_barang']} tambah {i.get('rekomendasi_restock')} unit (stok {i.get('stok_saat_ini')}, metode {i.get('metode_peramalan', 'SES')})"
                for i in items[:6]]
        return 'Rekomendasi restok prioritas: ' + '; '.join(rows) + '.'

    def _build_summary_response(self, ctx):
        return (f"Ringkasan toko hari ini: omzet Rp {ctx.get('omzet_hari_ini', '0.00')}, "
                f"{ctx.get('jumlah_transaksi_hari_ini', 0)} transaksi, {ctx.get('total_barang', 0)} jenis barang. "
                'Ketik satu kata: kasbon, omzet, stok, laris, laba, kedaluwarsa, atau restok.')

    def _build_help_response(self, ctx):
        count = ctx.get('total_barang', 0)
        revenue = ctx.get('penjualan_hari_ini_omzet', '0')
        return (
            f'Halo, saya bisa membantu memeriksa stok dari {count} jenis barang dan omzet hari ini sebesar Rp {revenue}. '
            'Silakan tanyakan stok barang tertentu, penjualan hari ini, barang terlaris, kebutuhan restok, atau pola belanja pelanggan.'
        )


# Global singleton instance
_nlu_engine = None


def get_local_nlu_engine():
    global _nlu_engine
    if _nlu_engine is None:
        _nlu_engine = LocalNLUEngine()
    return _nlu_engine
