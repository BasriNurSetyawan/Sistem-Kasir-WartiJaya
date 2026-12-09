from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import logging
import sqlite3
from unittest.mock import patch

import pytest
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.security import generate_password_hash

from app import create_app, db
from app.models import (
    AuditLog, Barang, DetailTransaksi, IdempotencyRecord, Pengguna,
    StockAdjustment, Transaksi, TransaksiHeader,
)
from app.services import barang_service
from app.services import transaksi_service, belanja_service, stock_service


@pytest.fixture
def store(tmp_path):
    app = create_app({
        'TESTING': True,
        'SECRET_KEY': 'reliability-suite-secret-key-32-bytes',
        'API_TOKEN': 'r' * 40,
        'SQLALCHEMY_DATABASE_URI': f"sqlite:///{tmp_path / 'reliability.db'}",
        'BACKUP_DIRECTORY': str(tmp_path / 'backups'),
        'AI_PROVIDER': 'local',
        'ALLOW_EXTERNAL_AI': False,
    })
    with app.app_context():
        db.create_all()
        admin = Pengguna(username='reliability-admin',
                         password_hash=generate_password_hash('Admin-password-123!'), role='admin')
        item = Barang(nama_barang='Item Reliabilitas', stok=20, harga=Decimal('12.00'))
        db.session.add_all([admin, item])
        db.session.commit()
        ids = {'admin': admin.id, 'item': item.id}
    yield app, ids, tmp_path
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def _api(app, method, path, **kwargs):
    headers = kwargs.pop('headers', {})
    headers['Authorization'] = f"Bearer {'r' * 40}"
    return getattr(app.test_client(), method)(path, headers=headers, **kwargs)


def _admin_login(client):
    page = client.get('/login')
    import re
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
    client.post('/login', data={'csrf_token': csrf, 'username': 'reliability-admin',
                                'password': 'Admin-password-123!'})


def test_idempotency_replay_conflict_failure_cleanup_and_distinct_keys(store):
    app, ids, _ = store
    payload = {'barang_id': ids['item'], 'jumlah_terjual': 3, 'tanggal': date.today().isoformat()}
    first = _api(app, 'post', '/api/transaksi', json=payload, headers={'Idempotency-Key': 'retry-sale-1'})
    replay = _api(app, 'post', '/api/transaksi', json=payload, headers={'Idempotency-Key': 'retry-sale-1'})
    assert first.status_code == replay.status_code == 201
    assert first.json == replay.json
    mismatch = _api(app, 'post', '/api/transaksi', json={**payload, 'jumlah_terjual': 4},
                    headers={'Idempotency-Key': 'retry-sale-1'})
    assert mismatch.status_code == 409
    different = _api(app, 'post', '/api/transaksi', json=payload,
                     headers={'Idempotency-Key': 'retry-sale-2'})
    assert different.status_code == 201
    with app.app_context():
        assert db.session.get(Barang, ids['item']).stok == 14
        assert IdempotencyRecord.query.count() == 2
        assert TransaksiHeader.query.count() == 2

    too_large = {**payload, 'jumlah_terjual': 100}
    failed = _api(app, 'post', '/api/transaksi', json=too_large,
                  headers={'Idempotency-Key': 'retry-after-stock-error'})
    assert failed.status_code == 400
    with app.app_context():
        assert IdempotencyRecord.query.filter_by(idempotency_key='retry-after-stock-error').first() is None
        item = db.session.get(Barang, ids['item'])
        item.stok = 100
        db.session.commit()
    retried = _api(app, 'post', '/api/transaksi', json=too_large,
                   headers={'Idempotency-Key': 'retry-after-stock-error'})
    assert retried.status_code == 201


def test_concurrent_idempotency_key_never_duplicates_sale_or_returns_server_error(store):
    app, ids, _ = store
    payload = {'barang_id': ids['item'], 'jumlah_terjual': 2, 'tanggal': date.today().isoformat()}

    def submit():
        return _api(app, 'post', '/api/transaksi', json=payload,
                    headers={'Idempotency-Key': 'same-concurrent-key'})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: submit(), range(2)))
    assert all(response.status_code in (201, 409) for response in responses)
    replay = submit()
    assert replay.status_code == 201
    with app.app_context():
        assert db.session.get(Barang, ids['item']).stok == 18
        assert IdempotencyRecord.query.filter_by(idempotency_key='same-concurrent-key').count() == 1
        assert TransaksiHeader.query.count() == 1


def test_sqlite_backup_is_valid_readable_and_never_overwrites(store):
    app, ids, temp_path = store
    client = app.test_client()
    _admin_login(client)
    first = client.get('/admin/backup')
    second = client.get('/admin/backup')
    assert first.status_code == second.status_code == 200
    first_name = first.headers['Content-Disposition'].split('filename=')[1].strip('"')
    second_name = second.headers['Content-Disposition'].split('filename=')[1].strip('"')
    assert first_name != second_name
    first_path = temp_path / 'backups' / first_name
    second_path = temp_path / 'backups' / second_name
    assert first_path.exists() and second_path.exists()
    with sqlite3.connect(first_path) as snapshot:
        assert snapshot.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert snapshot.execute('SELECT nama_barang FROM barang WHERE id=?', (ids['item'],)).fetchone()[0] == 'Item Reliabilitas'
    assert first.data.startswith(b'SQLite format 3')


def test_non_sqlite_backup_returns_controlled_json(store):
    app, _, _ = store
    client = app.test_client()
    _admin_login(client)
    with app.app_context():
        with patch.object(db.engine.dialect, 'name', 'postgresql'):
            response = client.get('/admin/backup')
    assert response.status_code == 501
    assert response.is_json


def test_catalog_normalization_soft_delete_and_security_headers(store):
    app, ids, _ = store
    client = app.test_client()
    response = client.get('/login')
    assert response.headers['X-Frame-Options'] == 'DENY'
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    with app.app_context():
        with pytest.raises(ValueError, match='Nama barang sudah terdaftar'):
            barang_service.create_item({'nama_barang': '  ITEM   RELIABILITAS ', 'stok': 2,
                                        'harga': Decimal('2.00')})
        db.session.add(Transaksi(barang_id=ids['item'], jumlah_terjual=1,
                                 harga_satuan=Decimal('12.00'), tanggal=date.today()))
        db.session.commit()
        assert barang_service.delete_item(ids['item'], user_id=ids['admin'])
        archived = db.session.get(Barang, ids['item'])
        assert archived is not None and archived.is_active is False


def test_kasbon_return_offsets_debt_and_pack_sale_and_purchase_note(store):
    app, ids, _ = store
    with app.app_context():
        item = db.session.get(Barang, ids['item'])
        item.isi_per_dus = 4
        item.harga_dus = Decimal('40.00')
        remaining, header_id = transaksi_service.record_sale_batch(
            [{'barang_id': item.id, 'jumlah_terjual': 2, 'satuan': 'dus'}],
            date.today(), return_header=True, status_bayar='kasbon',
            nama_pelanggan='Pelanggan Tetap', nominal_bayar=Decimal('0'),
        )
        assert remaining[item.id] == 12
        assert db.session.get(Barang, item.id).stok == 12
        first = transaksi_service.record_return(
            header_id, item.id, 1, 'refund', 'layak_jual', 'Salah beli',
        )
        header = db.session.get(TransaksiHeader, header_id)
        assert first.piutang_dipotong == Decimal('10.00')
        assert header.sisa_piutang == Decimal('70.00')
        assert header.status_bayar == 'kasbon'
        assert db.session.get(Barang, item.id).stok == 13
        belanja_service.record_purchase_note(
            'Pemasok', date.today(), 'Item Reliabilitas', 3, '8.50',
            item_id=item.id, user_id=ids['admin'],
        )
        item = db.session.get(Barang, item.id)
        assert item.stok == 16 and item.harga_beli == Decimal('8.50')
        stock_service.adjust_stock_count(item.id, 17, 'Stok opname', ids['admin'])
        assert db.session.get(Barang, item.id).stok == 17
        assert AuditLog.query.filter_by(operasi='stok_opname_diperbarui').count() == 1


def test_stock_receipt_cancel_duplicate_negative_guard_and_audit(store):
    app, ids, _ = store
    receipt = _api(app, 'post', '/api/stok/penerimaan', json={
        'barang_id': ids['item'], 'jumlah': 5, 'referensi_id': 'PO-100', 'catatan': 'Penerimaan test',
    })
    assert receipt.status_code == 201
    assert receipt.json['stok_sebelum'] == 20 and receipt.json['stok_sesudah'] == 25
    duplicate = _api(app, 'post', '/api/stok/penerimaan', json={
        'barang_id': ids['item'], 'jumlah': 5, 'referensi_id': 'PO-100',
    })
    assert duplicate.status_code == 409
    canceled = _api(app, 'post', f"/api/stok/penerimaan/{receipt.json['id']}/batalkan", json={})
    assert canceled.status_code == 200 and canceled.json['stok_sesudah'] == 20
    assert _api(app, 'post', f"/api/stok/penerimaan/{receipt.json['id']}/batalkan", json={}).status_code == 409
    with app.app_context():
        assert db.session.get(Barang, ids['item']).stok == 20
        rows = StockAdjustment.query.order_by(StockAdjustment.id).all()
        assert [row.referensi_tipe for row in rows] == ['penerimaan', 'pembatalan']
        assert AuditLog.query.filter(AuditLog.operasi.like('stok_%')).count() == 2


def test_cancel_receipt_rejects_negative_and_database_failure_rolls_back(store):
    app, ids, _ = store
    received = _api(app, 'post', '/api/stok/penerimaan', json={
        'barang_id': ids['item'], 'jumlah': 4, 'referensi_id': 'PO-101',
    })
    assert received.status_code == 201
    assert _api(app, 'post', '/api/transaksi', json={
        'barang_id': ids['item'], 'jumlah_terjual': 22,
    }).status_code == 201
    rejected = _api(app, 'post', f"/api/stok/penerimaan/{received.json['id']}/batalkan", json={})
    assert rejected.status_code == 409
    with app.app_context():
        assert StockAdjustment.query.filter_by(referensi_tipe='pembatalan').count() == 0
        before = db.session.get(Barang, ids['item']).stok
    with patch('app.repositories.stock_repository.db.session.commit', side_effect=SQLAlchemyError('simulated')):
        failed = _api(app, 'post', '/api/stok/penerimaan', json={
            'barang_id': ids['item'], 'jumlah': 1, 'referensi_id': 'PO-rollback',
        })
    assert failed.status_code == 500
    with app.app_context():
        assert db.session.get(Barang, ids['item']).stok == before
        assert StockAdjustment.query.filter_by(referensi_id='PO-rollback').count() == 0


def test_ses_context_parameters_confidence_and_stockout_imputation():
    from algorithm.ses import peramalkan_ses

    short = peramalkan_ses([3, 4], 7)
    assert short['tingkat_kepercayaan'] == 'rendah'
    assert short['prediksi_lead_time'] > 0
    with pytest.raises(ValueError):
        peramalkan_ses([], 7)

    raw = peramalkan_ses([10, 10, 0, 10], 7)
    corrected = peramalkan_ses([10, 10, 0, 10], 7,
                               stockout_days=[False, False, True, False])
    assert corrected['prediksi_periode'] > raw['prediksi_periode']
    promo = peramalkan_ses([10] * 14, 7, promo_multiplier=1.5)
    baseline = peramalkan_ses([10] * 14, 7)
    assert promo['prediksi_periode'] == int(baseline['prediksi_periode'] * 1.5)
    weekdays = list(range(7))
    open_days = peramalkan_ses([1, 2, 3, 4, 5, 100, 100], 7,
                               weekdays=weekdays, closed_weekdays=(5, 6))
    manual = peramalkan_ses([1, 2, 3, 4, 5], 7)
    assert open_days['prediksi_periode'] == manual['prediksi_periode']
    one_day = peramalkan_ses([4, 4, 4], 7, lead_time_days=1)
    five_days = peramalkan_ses([4, 4, 4], 7, lead_time_days=5)
    assert five_days['prediksi_lead_time'] > one_day['prediksi_lead_time']


def test_rotating_tokens_scopes_rate_limit_and_log_redaction(tmp_path, caplog):
    first, second = 'a' * 40, 'b' * 40
    app = create_app({
        'TESTING': True, 'SECRET_KEY': 'rotation-test-secret-key-32-bytes-long',
        'API_TOKEN': None, 'API_TOKENS': [
            {'token': first, 'scopes': ['read']}, {'token': second, 'scopes': ['read', 'write']},
        ],
        'SQLALCHEMY_DATABASE_URI': f"sqlite:///{tmp_path / 'tokens.db'}",
        'API_RATE_LIMIT': 100,
    })
    with app.app_context():
        db.create_all()
    client = app.test_client()
    assert client.get('/api/barang', headers={'Authorization': f'Bearer {first}'}).status_code == 200
    assert client.post('/api/barang', json={}, headers={'Authorization': f'Bearer {first}'}).status_code == 403
    assert client.get('/api/barang', headers={'Authorization': f'Bearer {second}'}).status_code == 200
    app.config['API_TOKENS'] = [{'token': first, 'scopes': ['read']}]
    assert client.get('/api/barang', headers={'Authorization': f'Bearer {second}'}).status_code == 401
    with caplog.at_level(logging.WARNING, logger=app.logger.name), app.app_context():
        app.logger.warning('Authorization: Bearer %s password=%s', first, 'Plain-password-value')
    assert first not in caplog.text and 'Plain-password-value' not in caplog.text
    assert '[REDACTED]' in caplog.text

    limited = create_app({
        'TESTING': True, 'SECRET_KEY': 'rate-limit-test-secret-key-32-bytes-long',
        'API_TOKEN': 'z' * 40, 'SQLALCHEMY_DATABASE_URI': f"sqlite:///{tmp_path / 'limited.db'}",
        'API_RATE_LIMIT': 1, 'RATE_LIMIT_WINDOW_SECONDS': 60,
    })
    with limited.app_context():
        db.create_all()
    limited_client = limited.test_client()
    headers = {'Authorization': f"Bearer {'z' * 40}"}
    assert limited_client.get('/api/barang', headers=headers).status_code == 200
    assert limited_client.get('/api/barang', headers=headers).status_code == 429
    with limited.app_context():
        db.session.remove()
        db.engine.dispose()
    with app.app_context():
        db.session.remove()
        db.engine.dispose()
