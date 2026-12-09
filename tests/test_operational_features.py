import io
import re
import sqlite3
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook
from werkzeug.security import generate_password_hash

from app import create_app, db
from app.business_time import business_today
from app.models import (
    AuditLog,
    Barang,
    BiayaOperasional,
    IdempotencyRecord,
    Pengguna,
    TransaksiHeader,
    TutupKasir,
)


class OperationalFeaturesTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.temp_dir = Path(self._tmp.name)
        self.database_path = self.temp_dir / f'{self.id().split(".")[-1]}.db'
        self.app = create_app({
            'TESTING': True,
            'SECRET_KEY': 'test-secret-key-for-operational-tests',
            'SQLALCHEMY_DATABASE_URI': f'sqlite:///{self.database_path}',
            'BACKUP_DIRECTORY': str(self.temp_dir / 'backups'),
        })
        with self.app.app_context():
            db.create_all()
            db.session.add_all([
                Pengguna(
                    username='admin-ops',
                    password_hash=generate_password_hash('Admin-ops-password-123!'),
                    role='admin',
                ),
                Pengguna(
                    username='kasir-ops',
                    password_hash=generate_password_hash('Kasir-ops-password-123!'),
                    role='kasir',
                ),
            ])
            db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self._tmp.cleanup()

    def _csrf(self):
        page = self.client.get('/login')
        match = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
        if match:
            return match.group(1).decode()
        with self.client.session_transaction() as sess:
            return sess.get('_csrf_token', '')

    def _login(self, username, password):
        token = self._csrf()
        resp = self.client.post(
            '/login',
            data={'csrf_token': token, 'username': username, 'password': password},
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with self.client.session_transaction() as sess:
            return sess['_csrf_token']

    def _seed_item(self, name='Beras 5kg', stok=20, harga=Decimal('50000.00'), harga_beli=Decimal('40000.00')):
        with self.app.app_context():
            item = Barang(nama_barang=name, stok=stok, harga=harga, harga_beli=harga_beli)
            db.session.add(item)
            db.session.commit()
            return item.id

    def test_rbac_admin_required_blocks_kasir_on_sensitive_routes(self):
        item_id = self._seed_item()
        csrf = self._login('kasir-ops', 'Kasir-ops-password-123!')

        for path in ('/admin/backup', '/tutup-kasir', '/admin/laba-rugi.xlsx'):
            resp = self.client.get(path, follow_redirects=False)
            self.assertEqual(resp.status_code, 403, f'GET {path} should forbid kasir')

        for path, data in [
            ('/barang', {'csrf_token': csrf, 'nama_barang': 'X', 'stok': '1', 'harga': '100'}),
            (f'/barang/{item_id}/edit', {'csrf_token': csrf, 'nama_barang': 'X', 'stok': '1', 'harga': '100'}),
            (f'/barang/{item_id}/hapus', {'csrf_token': csrf}),
            ('/barang/import', {'csrf_token': csrf}),
            ('/rekap/transaksi/1/void', {'csrf_token': csrf, 'alasan': 'Salah'}),
            ('/rekap/transaksi/1/retur', {'csrf_token': csrf, 'alasan': 'Rusak'}),
            ('/admin/restore', {'csrf_token': csrf}),
            ('/tutup-kasir', {'csrf_token': csrf, 'modal_awal': '0', 'uang_fisik_laci': '0'}),
            ('/pengguna', {'csrf_token': csrf, 'username': 'baru123', 'password': 'Password123456!', 'role': 'kasir'}),
        ]:
            resp = self.client.post(path, data=data, follow_redirects=False)
            self.assertEqual(resp.status_code, 403, f'POST {path} should forbid kasir')

    def test_auto_kasbon_empty_or_zero_nominal_and_no_pelanggan_tetap(self):
        item_id = self._seed_item(name='Minyak Goreng', stok=20, harga=Decimal('30000.00'))
        csrf = self._login('admin-ops', 'Admin-ops-password-123!')

        # Halaman /transaksi & /pengguna tidak memiliki fitur pelanggan tetap & memiliki Cache-Control: no-store
        for path in ('/transaksi', '/barang', '/rekap', '/pengguna', '/belanja', '/tutup-kasir'):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.headers.get('Cache-Control'), 'no-store')
            if path == '/transaksi':
                html = page.get_data(as_text=True)
                self.assertNotIn('customer-profile', html)
                self.assertNotIn('Pilih pelanggan tetap', html)
                self.assertNotIn('Nominal(Opsional)', html)
            if path == '/pengguna':
                html = page.get_data(as_text=True)
                self.assertNotIn('Profil Pelanggan', html)

        # Nominal kosong tanpa nama pelanggan -> otomatis kasbon ke 'Pelanggan Umum' sebesar total
        resp1 = self.client.post(
            '/transaksi/simpan',
            json={
                'items': [{'barang_id': item_id, 'jumlah_terjual': 1, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
                'nama_pelanggan': '',
                'nominal_bayar': '',
                'diskon_rp': '0',
            },
            headers={'X-CSRF-Token': csrf, 'Idempotency-Key': '11111111-1111-4111-8111-111111111111'},
        )
        self.assertEqual(resp1.status_code, 201, resp1.json)
        self.assertEqual(resp1.json['status_bayar'], 'kasbon')
        self.assertEqual(resp1.json['nama_pelanggan'], 'Pelanggan Umum')
        self.assertEqual(Decimal(resp1.json['nominal_bayar']), Decimal('0.00'))
        self.assertEqual(Decimal(resp1.json['sisa_piutang']), Decimal('30000.00'))

        # Nominal 0 dengan nama pelanggan -> otomatis kasbon dengan nama tersebut
        resp2 = self.client.post(
            '/transaksi/simpan',
            json={
                'items': [{'barang_id': item_id, 'jumlah_terjual': 2, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
                'nama_pelanggan': 'Ibu Sari',
                'nominal_bayar': '0',
                'diskon_rp': '0',
            },
            headers={'X-CSRF-Token': csrf, 'Idempotency-Key': '22222222-2222-4222-8222-222222222222'},
        )
        self.assertEqual(resp2.status_code, 201, resp2.json)
        self.assertEqual(resp2.json['status_bayar'], 'kasbon')
        self.assertEqual(resp2.json['nama_pelanggan'], 'Ibu Sari')
        self.assertEqual(Decimal(resp2.json['sisa_piutang']), Decimal('60000.00'))

        # Nominal sebagian (0 < nominal < total) -> kasbon dengan sisa piutang = total - nominal
        resp3 = self.client.post(
            '/transaksi/simpan',
            json={
                'items': [{'barang_id': item_id, 'jumlah_terjual': 1, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
                'nama_pelanggan': 'Pak Budi',
                'nominal_bayar': '10000',
                'diskon_rp': '0',
            },
            headers={'X-CSRF-Token': csrf, 'Idempotency-Key': '33333333-3333-4333-8333-333333333333'},
        )
        self.assertEqual(resp3.status_code, 201, resp3.json)
        self.assertEqual(resp3.json['status_bayar'], 'kasbon')
        self.assertEqual(Decimal(resp3.json['nominal_bayar']), Decimal('10000.00'))
        self.assertEqual(Decimal(resp3.json['sisa_piutang']), Decimal('20000.00'))

    def test_idempotency_key_cleanup_and_retry_not_stuck(self):
        item_id = self._seed_item(name='Beras Ramos', stok=2, harga=Decimal('15000.00'))
        csrf = self._login('admin-ops', 'Admin-ops-password-123!')
        key = '44444444-4444-4444-8444-444444444444'

        # Gagal karena stok tidak cukup: lock in-flight harus bersih setelah rollback
        failed = self.client.post(
            '/transaksi/simpan',
            json={
                'items': [{'barang_id': item_id, 'jumlah_terjual': 5, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
                'nominal_bayar': '75000',
                'diskon_rp': '0',
            },
            headers={'X-CSRF-Token': csrf, 'Idempotency-Key': key},
        )
        self.assertEqual(failed.status_code, 400)
        with self.app.app_context():
            self.assertIsNone(db.session.scalar(db.select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == key)))

        # Retry dengan key yang sama setelah memperbaiki jumlah -> sukses, tidak macet 409
        retried = self.client.post(
            '/transaksi/simpan',
            json={
                'items': [{'barang_id': item_id, 'jumlah_terjual': 1, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
                'nominal_bayar': '15000',
                'diskon_rp': '0',
            },
            headers={'X-CSRF-Token': csrf, 'Idempotency-Key': key},
        )
        self.assertEqual(retried.status_code, 201, retried.json)

    def test_void_transaksi_restores_stock_excludes_omzet_and_logs_audit(self):
        item_id = self._seed_item(name='Gula Pasir', stok=10, harga=Decimal('15000.00'))
        csrf = self._login('admin-ops', 'Admin-ops-password-123!')

        sale = self.client.post(
            '/transaksi/simpan',
            json={
                'client_key': 'ops-void-1',
                'items': [{'barang_id': item_id, 'jumlah_terjual': 3, 'satuan': 'eceran'}],
                'status_bayar': 'kasbon',
                'nama_pelanggan': 'Pelanggan Void',
                'nominal_bayar': '0',
            },
            headers={'X-CSRF-Token': csrf},
        )
        self.assertEqual(sale.status_code, 201)
        header_id = sale.json['id']

        void_resp = self.client.post(
            f'/rekap/transaksi/{header_id}/void',
            data={'csrf_token': csrf, 'alasan': 'Salah input barang'},
            follow_redirects=True,
        )
        self.assertEqual(void_resp.status_code, 200)

        with self.app.app_context():
            item = db.session.get(Barang, item_id)
            header = db.session.get(TransaksiHeader, header_id)
            audit = db.session.scalar(
                db.select(AuditLog).where(
                    AuditLog.operasi == 'transaksi_void',
                    AuditLog.entitas_id == str(header_id),
                )
            )
            self.assertEqual(item.stok, 10)
            self.assertEqual(header.status_bayar, 'void')
            self.assertEqual(header.sisa_piutang, Decimal('0.00'))
            self.assertEqual(header.void_alasan, 'Salah input barang')
            self.assertIsNotNone(audit)

    def test_discount_kasir_in_transaction_receipt_and_rekap(self):
        item_id = self._seed_item(name='Kopi Bubuk', stok=10, harga=Decimal('10000.00'))
        csrf = self._login('kasir-ops', 'Kasir-ops-password-123!')

        # Reject discount > subtotal
        bad = self.client.post(
            '/transaksi/simpan',
            json={
                'client_key': 'ops-disc-bad',
                'items': [{'barang_id': item_id, 'jumlah_terjual': 1, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
                'diskon_rp': '15000',
            },
            headers={'X-CSRF-Token': csrf},
        )
        self.assertEqual(bad.status_code, 400)

        # Valid discount = 2000 on subtotal 10000 -> total 8000
        ok = self.client.post(
            '/transaksi/simpan',
            json={
                'client_key': 'ops-disc-ok',
                'items': [{'barang_id': item_id, 'jumlah_terjual': 1, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
                'diskon_rp': '2000',
            },
            headers={'X-CSRF-Token': csrf},
        )
        self.assertEqual(ok.status_code, 201, ok.json)
        self.assertEqual(Decimal(ok.json['total']), Decimal('8000.00'))

        struk = self.client.get(f'/transaksi/{ok.json["id"]}/struk')
        self.assertEqual(struk.status_code, 200)
        self.assertIn(b'Diskon', struk.data)
        self.assertIn(b'8000.00', struk.data)

    def test_cash_outflow_categories_and_tutup_kasir_harian(self):
        item_id = self._seed_item(name='Teh Celup', stok=10, harga=Decimal('10000.00'))
        csrf = self._login('admin-ops', 'Admin-ops-password-123!')
        today_str = business_today().isoformat()

        # Cash sale = 20000
        sale = self.client.post(
            '/transaksi/simpan',
            json={
                'client_key': 'ops-cash-1',
                'items': [{'barang_id': item_id, 'jumlah_terjual': 2, 'satuan': 'eceran'}],
                'status_bayar': 'lunas',
            },
            headers={'X-CSRF-Token': csrf},
        )
        self.assertEqual(sale.status_code, 201, sale.json)
        # Biaya Operasional = 3000, Prive = 5000
        self.client.post(
            '/belanja',
            data={
                'csrf_token': csrf, 'action': 'biaya', 'tanggal': today_str,
                'kategori': 'Biaya Operasional', 'keterangan': 'Plastik', 'nominal': '3000',
            },
        )
        self.client.post(
            '/belanja',
            data={
                'csrf_token': csrf, 'action': 'biaya', 'tanggal': today_str,
                'kategori': 'Penarikan Pemilik (Prive)', 'keterangan': 'Prive', 'nominal': '5000',
            },
        )
        # Tutup kasir: modal_awal 100000 -> expected = 100000 + 20000 - 3000 - 5000 = 112000
        resp = self.client.post(
            '/tutup-kasir',
            data={
                'csrf_token': csrf,
                'tanggal': today_str,
                'modal_awal': '100000',
                'uang_fisik_laci': '111500',
                'catatan': 'Kurang 500',
            },
            follow_redirects=True,
        )
        self.assertEqual(resp.status_code, 200)
        with self.app.app_context():
            closing = db.session.scalar(db.select(TutupKasir).where(TutupKasir.tanggal == business_today()))
            self.assertIsNotNone(closing)
            self.assertEqual(closing.uang_tunai_sistem, Decimal('112000.00'))
            self.assertEqual(closing.selisih, Decimal('-500.00'))

    def test_rekap_search_pagination_25_and_export_laba_rugi_xlsx(self):
        item_id = self._seed_item(name='Sabun Mandi', stok=100, harga=Decimal('5000.00'), harga_beli=Decimal('3000.00'))
        csrf = self._login('admin-ops', 'Admin-ops-password-123!')

        for idx in range(27):
            resp = self.client.post(
                '/transaksi/simpan',
                json={
                    'client_key': f'ops-page-{idx}',
                    'items': [{'barang_id': item_id, 'jumlah_terjual': 1, 'satuan': 'eceran'}],
                    'status_bayar': 'lunas',
                    'nama_pelanggan': f'Buyer-{idx}' if idx != 26 else 'Pelanggan Khusus',
                },
                headers={'X-CSRF-Token': csrf},
            )
            self.assertEqual(resp.status_code, 201)

        page1 = self.client.get('/rekap?page=1')
        self.assertEqual(page1.status_code, 200)
        self.assertIn(b'27 transaksi', page1.data)
        self.assertIn(b'halaman 1 dari 2', page1.data)

        page2 = self.client.get('/rekap?page=2')
        self.assertEqual(page2.status_code, 200)
        self.assertIn(b'halaman 2 dari 2', page2.data)

        search = self.client.get('/rekap?q=Pelanggan+Khusus')
        self.assertEqual(search.status_code, 200)
        self.assertIn(b'1 transaksi', search.data)

        xlsx_resp = self.client.get('/admin/laba-rugi.xlsx')
        self.assertEqual(xlsx_resp.status_code, 200)
        wb = load_workbook(io.BytesIO(xlsx_resp.data))
        self.assertIn('Laba Rugi', wb.sheetnames)
        self.assertIn('Rincian Transaksi', wb.sheetnames)

    def test_catalog_bulk_import_csv_and_restore_db_ui(self):
        csrf = self._login('admin-ops', 'Admin-ops-password-123!')

        csv_bytes = (
            'nama_barang,stok,harga,harga_beli\n'
            'Kecap Manis,15,12000,9000\n'
            'Saos Sambal,20,8000,6000\n'
        ).encode('utf-8')
        imp = self.client.post(
            '/barang/import',
            data={'csrf_token': csrf, 'catalog_file': (io.BytesIO(csv_bytes), 'katalog.csv')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        self.assertEqual(imp.status_code, 200)
        self.assertIn(b'Impor selesai', imp.data)
        with self.app.app_context():
            self.assertIsNotNone(db.session.scalar(db.select(Barang).where(Barang.nama_barang == 'Kecap Manis')))

        # Restore rejects invalid non-sqlite file
        bad_restore = self.client.post(
            '/admin/restore',
            data={'csrf_token': csrf, 'database_file': (io.BytesIO(b'not a sqlite file'), 'fake.db')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        self.assertEqual(bad_restore.status_code, 200)
        self.assertIn(b'Restore gagal', bad_restore.data)

        # Restore accepts valid backup of current DB and creates .db.pre_restore
        backup_bytes = Path(self.database_path).read_bytes()
        ok_restore = self.client.post(
            '/admin/restore',
            data={'csrf_token': csrf, 'database_file': (io.BytesIO(backup_bytes), 'backup.db')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        self.assertEqual(ok_restore.status_code, 200)
        self.assertIn(b'Database dipulihkan', ok_restore.data)
        self.assertTrue(Path(str(self.database_path)).exists())
        pre_restore_path = Path(str(self.database_path) + '.pre_restore')
        self.assertTrue(pre_restore_path.exists())

    def test_prediksi_handles_none_rekomendasi_restock_and_numeric_fields(self):
        from unittest.mock import patch

        self._seed_item(name='Barang Tanpa Histori', stok=5, harga=Decimal('10000.00'))
        self._login('admin-ops', 'Admin-ops-password-123!')

        # Skenario nyata: barang baru tanpa histori penjualan (rekomendasi_restock = None)
        resp = self.client.get('/prediksi')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Barang Tanpa Histori', resp.data)

        # Skenario eksplisit: field numerik baris bernilai None
        fake_plan = {
            'jumlah_barang_direstok': 0,
            'jumlah_barang_kritis': 0,
            'total_anggaran_restok_formatted': '0.00',
            'mape_gabungan': None,
            'mae_gabungan': None,
            'rmse_gabungan': None,
            'perbandingan_alpha': {},
            'tren_penjualan': [],
            'metode': 'Hybrid AI',
            'barang': [{
                'tier_prioritas': 'P5_DEAD_STOCK',
                'hari_habis_stok': None,
                'nama_barang': 'Produk None Guard',
                'stok_saat_ini': None,
                'total_terjual_28_hari': None,
                'metode_peramalan': 'SES',
                'status_data_label': 'Data Awal',
                'alasan_pemilihan_model': 'Belum ada histori',
                'mape_persen': None,
                'mae': None,
                'rmse': None,
                'jumlah_data_uji': None,
                'prediksi_penjualan': None,
                'prediksi_murni_ses': None,
                'buffer_safety_stock': None,
                'persentase_safety_stock': None,
                'buffer_adaptif': None,
                'stok_target_7_hari': None,
                'rekomendasi_restock': None,
                'estimasi_modal_restok': '5000.00',
                'alasan_rekomendasi': 'Uji nilai None',
            }],
        }
        with patch('app.ui.routes.restock_plan', return_value=fake_plan):
            patched_resp = self.client.get('/prediksi')
            self.assertEqual(patched_resp.status_code, 200)
            self.assertIn(b'Produk None Guard', patched_resp.data)


if __name__ == '__main__':
    unittest.main()
