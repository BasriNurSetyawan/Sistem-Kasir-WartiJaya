import hashlib
import re
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy.exc import SQLAlchemyError

from algorithm.anomaly_detector import detect_sales_anomalies
from algorithm.market_basket import analyze_market_baskets, get_cross_sell_suggestions
from algorithm.product_clustering import cluster_products
from algorithm.retail_optimizer import calculate_restock_priority
from algorithm.ses import peramalkan_ses, proyeksikan_permintaan
from app import create_app, db
from app.importers.rekap_belanja_xlsx import read_workbook
from app.models import ApiToken, Barang, DetailTransaksi, Pengguna, RekapBelanja, TransaksiHeader
from app.services.impor_belanja_service import import_workbook
from werkzeug.security import generate_password_hash


def _write_workbook(path):
    workbook = '''<?xml version="1.0" encoding="UTF-8"?>
    <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
      xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <sheets><sheet name="Ringkasan" sheetId="1" r:id="rId1"/>
      <sheet name="Detail Belanja" sheetId="2" r:id="rId2"/></sheets></workbook>'''
    rels = '''<?xml version="1.0" encoding="UTF-8"?>
    <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
      <Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="worksheet"/>
      <Relationship Id="rId2" Target="worksheets/sheet2.xml" Type="worksheet"/>
    </Relationships>'''
    def sheet(rows):
        return ('<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData>' + rows + '</sheetData></worksheet>')
    summary = sheet(
        '<row r="1">' + ''.join(
            f'<c r="{col}1" t="inlineStr"><is><t>{value}</t></is></c>'
            for col, value in zip('ABCD', ('No', 'Nama Outlet / Keterangan', 'Tanggal', 'Total (Rp)'))
        ) + '</row><row r="2">'
        '<c r="A2"><v>1</v></c><c r="B2" t="inlineStr"><is><t>Outlet A</t></is></c>'
        '<c r="C2" t="inlineStr"><is><t>07-12-2026</t></is></c><c r="D2"><v>100.00</v></c></row>'
    )
    detail = sheet(
        '<row r="1">' + ''.join(
            f'<c r="{col}1" t="inlineStr"><is><t>{value}</t></is></c>'
            for col, value in zip('ABCDE', ('Outlet', 'Tanggal', 'Nama Barang', 'Jumlah / Satuan', 'Harga / Total (Rp)'))
        ) + '</row><row r="2">'
        '<c r="A2" t="inlineStr"><is><t>Outlet A</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>2026-12-07</t></is></c>'
        '<c r="C2" t="inlineStr"><is><t>Beras</t></is></c>'
        '<c r="D2" t="inlineStr"><is><t>2 kg</t></is></c><c r="E2"><v>100.00</v></c></row>'
    )
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('xl/workbook.xml', workbook)
        archive.writestr('xl/_rels/workbook.xml.rels', rels)
        archive.writestr('xl/worksheets/sheet1.xml', summary)
        archive.writestr('xl/worksheets/sheet2.xml', detail)


class WhiteBoxAlgorithmTestCase(unittest.TestCase):
    def test_ses_empty_zero_short_and_invalid_boundaries(self):
        with self.assertRaises(ValueError):
            peramalkan_ses([], 7)
        self.assertEqual(peramalkan_ses([0], 7)['prediksi_periode'], 0)
        self.assertIsNone(peramalkan_ses([0] * 14, 7)['mape_persen'])
        self.assertEqual(proyeksikan_permintaan([1, 2], 1), (Decimal('1.5'), 2))
        for series in ([1, -1], [True], [1.0]):
            with self.subTest(series=series), self.assertRaises(ValueError):
                peramalkan_ses(series, 7)

    def test_market_basket_boundary_and_duplicate_items(self):
        self.assertEqual(analyze_market_baskets([], {})['status'], 'data_transaksi_terbatas')
        result = analyze_market_baskets([[1, 1, 2], [1, 2]], {1: 'A', 2: 'B'})
        pair = result['pasangan_populer'][0]
        self.assertEqual(pair['frekuensi'], 2)
        self.assertEqual(pair['support_persen'], 100.0)
        for value in (0, -1, True, 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                analyze_market_baskets([[1, 2]], {}, min_support_count=value)
        with self.assertRaises(ValueError):
            get_cross_sell_suggestions([], [], limit=-1)

    def test_optimizer_rejects_invalid_numeric_inputs_and_handles_zero_demand(self):
        result = calculate_restock_priority(4, 0, 0, 0, 0)
        self.assertIsNone(result['hari_habis_stok'])
        self.assertEqual(result['estimasi_modal_restok'], Decimal('0'))
        for kwargs in (
            {'stok': -1}, {'rekomendasi_restok': -1}, {'total_terjual_28h': -1},
            {'prediksi_harian': float('nan')}, {'harga': Decimal('Infinity')},
        ):
            params = dict(stok=1, prediksi_harian=1, rekomendasi_restok=1,
                          harga=Decimal('1'), total_terjual_28h=1)
            params.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                calculate_restock_priority(**params)

    def test_clustering_and_anomaly_empty_inputs(self):
        self.assertEqual(cluster_products([])['status'], 'data_kosong')
        self.assertEqual(cluster_products([{
            'barang_id': 1, 'nama_barang': 'A', 'stok': 0,
            'harga': 0, 'total_terjual_28h': 0,
        }])['klaster'][0]['klaster_tag'], 'SLOW_MOVING')
        self.assertEqual(detect_sales_anomalies([], {}, date(2026, 12, 7)), [])


class BlackBoxRegressionTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / 'test.db'
        self.app = create_app({
            'TESTING': True,
            'SECRET_KEY': 'white-black-box-test-secret-key-0001',
            'API_TOKEN': 'w' * 40,
            'SQLALCHEMY_DATABASE_URI': f'sqlite:///{self.database_path}',
            'AI_PROVIDER': 'disabled',
        })
        with self.app.app_context():
            db.create_all()
            admin = Pengguna(
                username='admin', password_hash=generate_password_hash('Admin-password-123!'),
                role='admin',
            )
            db.session.add(admin)
            db.session.flush()
            db.session.add(ApiToken(
                token_hash=hashlib.sha256(('w' * 40).encode()).hexdigest(),
                user_id=admin.id, role='admin', scopes='read,write',
            ))
            db.session.commit()
        self.client = self.app.test_client()
        self.headers = {'Authorization': f'Bearer {"w" * 40}'}

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.temp_dir.cleanup()

    def _create_item(self, name, stock):
        response = self.client.post('/api/barang', json={
            'nama_barang': name, 'stok': stock, 'harga': 10,
        }, headers=self.headers)
        self.assertEqual(response.status_code, 201, response.json)
        return response.json['id']

    def test_login_bad_credentials_protected_ui_and_empty_feature_responses(self):
        self.assertEqual(self.client.get('/barang').status_code, 302)
        login_page = self.client.get('/login')
        token = re.search(rb'name="csrf_token" value="([^"]+)"', login_page.data).group(1).decode()
        bad_login = self.client.post('/login', data={
            'csrf_token': token, 'username': 'admin', 'password': 'wrong-password',
        }, follow_redirects=True)
        self.assertEqual(bad_login.status_code, 200)
        self.assertIn('Nama pengguna atau kata sandi tidak cocok.'.encode(), bad_login.data)
        for path in ('/api/prediksi/restok', '/api/rekap/harian', '/api/ai/basket-analysis',
                     '/api/ai/anomali', '/api/ai/clustering', '/healthz'):
            response = self.client.get(path, headers=self.headers)
            self.assertEqual(response.status_code, 200, (path, response.get_data(as_text=True)))

    def test_item_validation_and_sale_boundaries_preserve_stock(self):
        for payload in (
            {'nama_barang': '', 'stok': 0, 'harga': 0},
            {'nama_barang': 'X', 'stok': -1, 'harga': 0},
            {'nama_barang': 'X', 'stok': 0, 'harga': -1},
        ):
            response = self.client.post('/api/barang', json=payload, headers=self.headers)
            self.assertEqual(response.status_code, 400)
        item_id = self._create_item('Barang Uji', 2)
        for quantity in (0, -1, 3):
            response = self.client.post('/api/transaksi', json={
                'barang_id': item_id, 'jumlah_terjual': quantity,
            }, headers=self.headers)
            self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertEqual(db.session.get(Barang, item_id).stok, 2)
        self.assertEqual(self.client.get('/api/prediksi/999', headers=self.headers).status_code, 404)

    def test_cart_storage_failure_rolls_back_every_stock_change(self):
        first = self._create_item('A', 5)
        second = self._create_item('B', 4)
        with patch('app.repositories.transaksi_repository.db.session.commit',
                   side_effect=SQLAlchemyError('simulated commit failure')):
            response = self.client.post('/api/transaksi/cart', json={'items': [
                {'barang_id': first, 'jumlah_terjual': 2},
                {'barang_id': second, 'jumlah_terjual': 3},
            ]}, headers=self.headers)
        self.assertEqual(response.status_code, 500)
        with self.app.app_context():
            self.assertEqual(db.session.get(Barang, first).stok, 5)
            self.assertEqual(db.session.get(Barang, second).stok, 4)
            self.assertEqual(TransaksiHeader.query.count(), 0)
            self.assertEqual(DetailTransaksi.query.count(), 0)

    def test_xlsx_valid_import_is_idempotent_and_corrupt_file_is_controlled(self):
        path = Path(self.temp_dir.name) / 'valid.xlsx'
        _write_workbook(path)
        summaries, details = read_workbook(path)
        self.assertEqual(summaries[0]['total'], Decimal('100.00'))
        self.assertEqual(details[0]['nama_barang'], 'Beras')
        with self.app.app_context():
            first = import_workbook(path)
            second = import_workbook(path)
            self.assertTrue(first['imported'])
            self.assertFalse(second['imported'])
            self.assertEqual(RekapBelanja.query.count(), 1)
        corrupt = Path(self.temp_dir.name) / 'corrupt.xlsx'
        corrupt.write_bytes(b'not a zip workbook')
        with self.assertRaisesRegex(ValueError, 'workbook XLSX'):
            read_workbook(corrupt)


if __name__ == '__main__':
    unittest.main()
