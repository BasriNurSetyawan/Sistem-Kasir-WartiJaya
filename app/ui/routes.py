from decimal import Decimal, InvalidOperation
import json
import hashlib
import hmac
import secrets
import io
import os
import sqlite3
import tempfile
from datetime import datetime, timezone, timedelta
import time
import secrets
from functools import wraps

from flask import (
    abort, current_app, flash, g, jsonify, redirect, render_template, request, session,
    url_for, send_file,
)
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.audit import record_audit
from app.business_time import business_today
from app.repositories.transaksi_repository import InsufficientStock, ItemNotFound
from app.schemas import integer, new_item, pagination_args, parse_date, payment_args, payment_amount, report_args
from app.services import barang_service, belanja_service, rekap_service, transaksi_service, stock_service
from app.services import pengguna_service, biaya_service
from app.repositories.pengguna_repository import LastActiveAdminError, get_by_id
from app.services.prediksi_service import restock_plan
from app.services.kasir_service import close_day, expected_cash_for_day
from app.services.katalog_import_service import import_catalog
from app.services import ai_assistant_service, ai_provider_service
from app.services.ai_provider_service import AIProviderError
from app.ui import ui_bp


def _csrf_token():
    token = session.get('_csrf_token')
    if token is None:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


@ui_bp.before_request
def protect_ui():
    if request.method == 'POST':
        expected = session.get('_csrf_token', '')
        json_data = request.get_json(silent=True)
        if not isinstance(json_data, dict):
            json_data = {}
        supplied = (
            request.form.get('csrf_token', '')
            or json_data.get('csrf_token', '')
            or request.headers.get('X-CSRF-Token', '')
        )
        if (not expected or not isinstance(supplied, str) or not supplied
                or not hmac.compare_digest(expected, supplied)):
            abort(400)
    if request.endpoint == 'ui.login':
        return None
    if request.endpoint in ('ui.admin_backup', 'ui.admin_export_csv') and not session.get('user_id'):
        abort(401)
    if not session.get('user_id'):
        return redirect(url_for('ui.login'))
    now = time.time()
    last_activity = session.get('_last_activity', now)
    if now - last_activity > 3600:
        session.clear()
        flash('Sesi berakhir setelah tidak aktif selama 60 menit.', 'error')
        return redirect(url_for('ui.login'))
    session['_last_activity'] = now
    user = get_by_id(session['user_id'])
    if user is None or not user.aktif:
        session.clear()
        return redirect(url_for('ui.login'))
    g.current_user = user


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if getattr(g, 'current_user', None) is None or g.current_user.role != 'admin':
            abort(403)
        return view(*args, **kwargs)
    return wrapped


@ui_bp.app_context_processor
def inject_ui_helpers():
    return {
        'csrf_token': _csrf_token,
        'today': business_today,
        'current_user': getattr(g, 'current_user', None),
    }


@ui_bp.route('/login', methods=['GET', 'POST'])
def login():
    attempt_key = (request.remote_addr or 'unknown', request.form.get('username', '').strip().casefold())
    locked_until = getattr(login, '_locked_until', {})
    failures = getattr(login, '_failures', {})
    if request.method == 'POST':
        now = time.time()
        if locked_until.get(attempt_key, 0) > now:
            flash('Terlalu banyak percobaan gagal. Coba lagi dalam beberapa menit.', 'error')
            return render_template('login.html'), 429
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = pengguna_service.authenticate(username, password)
        if user:
            failures.pop(attempt_key, None)
            locked_until.pop(attempt_key, None)
            session.clear()
            session['user_id'] = user.id
            session['_last_activity'] = now
            session.permanent = True
            record_audit('login_berhasil', 'pengguna', user.id, user_id=user.id)
            db.session.commit()
            flash(f'Selamat datang, {user.username}.', 'success')
            return redirect(url_for('ui.dashboard'))
        record_audit('login_gagal', 'pengguna', detail={'username': username})
        db.session.commit()
        count = failures.get(attempt_key, 0) + 1
        failures[attempt_key] = count
        if count >= 5:
            locked_until[attempt_key] = now + 300
            failures.pop(attempt_key, None)
        flash('Nama pengguna atau kata sandi tidak cocok.', 'error')
    login._failures = failures
    login._locked_until = locked_until
    return render_template('login.html')


@ui_bp.post('/logout')
def logout():
    user_id = session.get('user_id')
    if user_id:
        record_audit('logout', 'pengguna', user_id, user_id=user_id)
        db.session.commit()
    session.clear()
    return redirect(url_for('ui.login'))


@ui_bp.route('/')
def dashboard():
    current_day = business_today()
    try:
        report = rekap_service.daily_report(current_day, current_day)
        items = barang_service.list_items(1, 100)
        recent_sales = transaksi_service.latest_sales(7)
        purchase_summaries = belanja_service.list_summaries(1, 5)
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memuat dashboard UI')
        flash('Dashboard gagal dimuat dari database.', 'error')
        report = {
            'total_transaksi': 0, 'jumlah_terjual': 0, 'total_penghasilan': '0.00',
            'uang_masuk': '0.00', 'piutang_kasbon': '0.00', 'harian': [],
        }
        items = None
        recent_sales = []
        purchase_summaries = None
    return render_template(
        'dashboard.html', report=report, item_count=items.total if items else 0,
        recent_sales=recent_sales,
        purchase_summaries=purchase_summaries.items if purchase_summaries else [],
        stock_warnings=[item for item in (items.items if items else []) if item.stok <= 5],
        expiry_warnings=[item for item in (items.items if items else [])
                         if item.tanggal_kedaluwarsa and item.tanggal_kedaluwarsa <= current_day + timedelta(days=30)],
    )


@ui_bp.route('/barang', methods=['GET', 'POST'])
def barang():
    if request.method == 'POST':
        if g.current_user.role != 'admin':
            abort(403)
        try:
            values = new_item({
                'nama_barang': request.form.get('nama_barang'),
                'stok': int(request.form.get('stok', '')),
                'harga': Decimal(request.form.get('harga', '')),
                'harga_beli': Decimal(request.form.get('harga_beli') or '0'),
                'harga_dus': Decimal(request.form.get('harga_dus') or '0'),
                'kode_barcode': request.form.get('kode_barcode', ''),
                'tanggal_kedaluwarsa': request.form.get('tanggal_kedaluwarsa', ''),
                'isi_per_dus': int(request.form.get('isi_per_dus', '1') or '1'),
            })
            barang_service.create_item(values)
            if values['harga'] < values.get('harga_beli', 0):
                flash('Peringatan: harga jual lebih rendah daripada harga modal.', 'warning')
            flash('Barang berhasil ditambahkan.', 'success')
            return redirect(url_for('ui.barang'))
        except (ValueError, TypeError, InvalidOperation) as exc:
            flash(str(exc) or 'Periksa kembali data barang.', 'error')
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Gagal menyimpan barang melalui UI')
            flash('Barang gagal disimpan.', 'error')

    try:
        page, per_page = pagination_args(request.args)
        results = barang_service.list_items(page, per_page)
    except ValueError as exc:
        flash(str(exc), 'error')
        results = barang_service.list_items(1, 20)
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memuat barang melalui UI')
        results = None
    return render_template('barang.html', results=results)


@ui_bp.post('/barang/import')
@admin_required
def impor_katalog_barang():
    upload = request.files.get('catalog_file')
    if upload is None or not upload.filename:
        flash('Pilih file katalog .csv atau .xlsx.', 'error')
    else:
        try:
            result = import_catalog(upload.read(), upload.filename, g.current_user.id)
            flash(f"Impor selesai: {result['created']} barang baru, {result['updated']} diperbarui.", 'success')
        except (ValueError, TypeError, InvalidOperation) as exc:
            flash(str(exc), 'error')
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Impor katalog gagal')
            flash('Impor katalog gagal disimpan.', 'error')
    return redirect(url_for('ui.barang'))


@ui_bp.post('/barang/<int:item_id>/stok-opname')
@admin_required
def stok_opname(item_id):
    try:
        raw_stock = request.form.get('stok_fisik_baru', '')
        if not raw_stock.isdigit():
            raise ValueError('Stok fisik baru harus bilangan bulat non-negatif.')
        item = stock_service.adjust_stock_count(
            item_id, int(raw_stock), request.form.get('alasan', ''), user_id=g.current_user.id,
        )
    except ValueError as exc:
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal mencatat penyesuaian stok')
        flash('Penyesuaian stok gagal disimpan.', 'error')
    else:
        flash('Penyesuaian stok berhasil disimpan.' if item else 'Barang tidak ditemukan.',
              'success' if item else 'error')
    return redirect(url_for('ui.barang'))


def _item_form_values():
    return new_item({
        'nama_barang': request.form.get('nama_barang'),
        'stok': integer(int(request.form.get('stok', '')), 'stok'),
        'harga': Decimal(request.form.get('harga', '')),
        'harga_beli': Decimal(request.form.get('harga_beli') or '0'),
        'harga_dus': Decimal(request.form.get('harga_dus') or '0'),
        'kode_barcode': request.form.get('kode_barcode', ''),
        'tanggal_kedaluwarsa': request.form.get('tanggal_kedaluwarsa', ''),
        'isi_per_dus': int(request.form.get('isi_per_dus', '1') or '1'),
    })


@ui_bp.route('/barang/<int:item_id>/edit', methods=['GET', 'POST'])
@admin_required
def edit_barang(item_id):
    try:
        item = barang_service.get_item(item_id)
    except SQLAlchemyError:
        current_app.logger.exception('Gagal membaca barang untuk diedit')
        abort(500)
    if item is None:
        abort(404)
    if request.method == 'POST':
        try:
            values = _item_form_values()
            barang_service.update_item(item_id, values)
            if values['harga'] < values.get('harga_beli', 0):
                flash('Peringatan: harga jual lebih rendah daripada harga modal.', 'warning')
            flash('Barang berhasil diperbarui.', 'success')
            return redirect(url_for('ui.barang'))
        except (ValueError, TypeError, InvalidOperation) as exc:
            flash(str(exc) or 'Periksa kembali data barang.', 'error')
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Gagal memperbarui barang melalui UI')
            flash('Perubahan barang gagal disimpan.', 'error')
    return render_template('edit_barang.html', item=item)


@ui_bp.post('/barang/<int:item_id>/hapus')
@admin_required
def hapus_barang(item_id):
    try:
        deleted = barang_service.delete_item(item_id, user_id=g.current_user.id)
    except barang_service.ItemHasSales:
        flash('Barang memiliki riwayat penjualan dan tidak dapat dihapus.', 'error')
        return redirect(url_for('ui.barang'))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal menghapus barang melalui UI')
        flash('Barang gagal dihapus.', 'error')
        return redirect(url_for('ui.barang'))
    flash('Barang berhasil dihapus.' if deleted else 'Barang tidak ditemukan.', 'success' if deleted else 'error')
    return redirect(url_for('ui.barang'))


@ui_bp.route('/pengguna', methods=['GET', 'POST'])
def pengguna():
    if request.method == 'POST':
        if g.current_user.role != 'admin':
            abort(403)
        if request.form.get('action') == 'pelanggan':
            from app.models import Pelanggan
            name = ' '.join(request.form.get('nama', '').split())
            try:
                limit = Decimal(request.form.get('limit_kasbon', '0') or '0')
                if not name or len(name) > 100 or not limit.is_finite() or limit < 0:
                    raise ValueError('Nama pelanggan dan limit kasbon harus valid.')
                customer_id = request.form.get('pelanggan_id')
                customer = db.session.get(Pelanggan, int(customer_id)) if customer_id else None
                if customer is None:
                    customer = db.session.scalar(db.select(Pelanggan).where(
                        db.func.lower(Pelanggan.nama) == name.casefold()).limit(1))
                if customer is None:
                    customer = Pelanggan(nama=name)
                    db.session.add(customer)
                customer.nama = name
                customer.telepon = request.form.get('telepon', '').strip() or None
                customer.alamat = request.form.get('alamat', '').strip() or None
                customer.limit_kasbon = limit
                db.session.flush()
                record_audit('profil_pelanggan_diperbarui', 'pelanggan', customer.id,
                             user_id=g.current_user.id,
                             detail={'nama': name, 'limit_kasbon': str(limit)})
                db.session.commit()
                flash('Profil pelanggan tersimpan.', 'success')
            except (ValueError, TypeError, InvalidOperation) as exc:
                db.session.rollback()
                flash(str(exc), 'error')
            return redirect(url_for('ui.pengguna'))
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        role = request.form.get('role', '')
        if (len(username) < 3 or len(username) > 80
                or not all(char.isalnum() or char in '._-' for char in username)):
            flash('Username harus 3–80 karakter dan hanya berisi huruf, angka, titik, garis bawah, atau tanda hubung.', 'error')
        elif len(password) < 12:
            flash('Kata sandi harus minimal 12 karakter.', 'error')
        elif role not in ('admin', 'kasir'):
            flash('Pilih peran admin atau kasir.', 'error')
        else:
            try:
                pengguna_service.create_user(username, password, role, user_id=g.current_user.id)
                flash(f'Akun {username} berhasil dibuat.', 'success')
                return redirect(url_for('ui.pengguna'))
            except SQLAlchemyError:
                current_app.logger.exception('Gagal membuat akun')
                flash('Username sudah digunakan atau akun gagal disimpan.', 'error')
    users = []
    audit_logs = []
    customers = []
    if g.current_user.role == 'admin':
        try:
            users = pengguna_service.list_users()
            audit_logs = pengguna_service.latest_audit_logs(50)
            from app.models import Pelanggan
            customers = db.session.scalars(db.select(Pelanggan).order_by(Pelanggan.nama)).all()
        except SQLAlchemyError:
            current_app.logger.exception('Gagal memuat pengguna/audit log')
    storage = {'available': False, 'size_bytes': 0, 'size_label': 'N/A', 'limit_label': '512 MB'}
    if db.engine.dialect.name == 'sqlite':
        db_path = db.engine.url.database
        if db_path and os.path.exists(db_path):
            size = os.path.getsize(db_path)
            storage.update(available=True, size_bytes=size,
                           size_label=f'{size / (1024 * 1024):.2f} MB')
    return render_template('pengguna.html', users=users, storage=storage,
                           audit_logs=audit_logs, customers=customers)


@ui_bp.post('/pengguna/password')
def ubah_password_sendiri():
    data = request.get_json(silent=True) or request.form
    try:
        user = pengguna_service.change_password(
            g.current_user.id, data.get('password_lama'), data.get('password_baru'),
            data.get('konfirmasi_password'),
        )
        if request.is_json:
            return jsonify({'success': True, 'username': user.username}), 200
        flash('Kata sandi berhasil diubah.', 'success')
    except ValueError as exc:
        if request.is_json:
            return jsonify({'error': str(exc)}), 400
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal mengubah kata sandi akun')
        if request.is_json:
            return jsonify({'error': 'Kata sandi gagal diubah.'}), 500
        flash('Kata sandi gagal diubah.', 'error')
    return redirect(url_for('ui.pengguna'))


@ui_bp.get('/admin/backup')
@admin_required
def admin_backup():
    if request.args.get('format', 'db') == 'csv':
        return redirect(url_for('ui.admin_export_csv'))
    if request.args.get('format', 'db') != 'db':
        abort(400)
    if db.engine.dialect.name != 'sqlite':
        return jsonify({'error': 'Backup langsung belum didukung untuk backend database ini.'}), 501
    backup_dir = current_app.config.get(
        'BACKUP_DIRECTORY', os.path.join(current_app.instance_path, 'backups')
    )
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
    filename = f"backup_warti_jaya_{stamp}_{secrets.token_hex(3)}.db"
    destination = os.path.join(backup_dir, filename)
    file_descriptor, temporary_path = tempfile.mkstemp(prefix='.backup-', suffix='.tmp', dir=backup_dir)
    os.close(file_descriptor)
    raw_source = None
    try:
        raw_source = db.engine.raw_connection()
        source = raw_source.driver_connection
        target = sqlite3.connect(temporary_path)
        try:
            source.backup(target)
            integrity = target.execute('PRAGMA integrity_check').fetchone()
            tables = {row[0] for row in target.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
            required_tables = {'barang', 'transaksi', 'transaksi_header', 'detail_transaksi', 'pengguna'}
            if not integrity or integrity[0] != 'ok' or not required_tables.issubset(tables):
                raise RuntimeError('Snapshot SQLite tidak lolos pemeriksaan integritas atau tabel inti tidak lengkap.')
            target.execute('SELECT COUNT(*) FROM barang').fetchone()
        finally:
            target.close()
        # A hard link is atomic and fails instead of replacing an existing name.
        os.link(temporary_path, destination)
        os.unlink(temporary_path)
        digest = hashlib.sha256()
        with open(destination, 'rb') as backup_file:
            for chunk in iter(lambda: backup_file.read(1024 * 1024), b''):
                digest.update(chunk)
        metadata = {
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'db_backend': db.engine.dialect.name,
            'sha256_checksum': digest.hexdigest(),
            'row_counts': {table: sqlite3.connect(destination).execute(
                f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in required_tables},
        }
        with open(destination + '.json', 'w', encoding='utf-8') as metadata_file:
            json.dump(metadata, metadata_file, ensure_ascii=False, indent=2)
        record_audit('backup_dibuat', 'database', filename, user_id=g.current_user.id,
                     detail={'sha256_checksum': metadata['sha256_checksum']})
        db.session.commit()
    except Exception:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)
        current_app.logger.exception('Backup SQLite gagal pada validasi atau pembuatan snapshot')
        return jsonify({'error': 'Backup database gagal dibuat atau gagal dalam pemeriksaan integritas.'}), 500
    finally:
        if raw_source is not None:
            raw_source.close()
    return send_file(destination, mimetype='application/vnd.sqlite3', as_attachment=True, download_name=filename)


@ui_bp.post('/admin/restore')
@admin_required
def admin_restore():
    upload = request.files.get('database_file')
    if db.engine.dialect.name != 'sqlite' or upload is None or not upload.filename.lower().endswith('.db'):
        flash('Pilih file SQLite .db yang valid.', 'error')
        return redirect(url_for('ui.pengguna'))
    db_path = db.engine.url.database
    if not db_path or db_path == ':memory:':
        flash('Restore file hanya tersedia untuk database SQLite berbasis file.', 'error')
        return redirect(url_for('ui.pengguna'))
    db_path = os.path.abspath(db_path)
    restore_dir = current_app.config.get('BACKUP_DIRECTORY', os.path.join(current_app.instance_path, 'backups'))
    os.makedirs(restore_dir, exist_ok=True)
    fd, staged_path = tempfile.mkstemp(prefix='.restore-', suffix='.db', dir=restore_dir)
    os.close(fd)
    root, extension = os.path.splitext(db_path)
    backup_path = (root if extension.lower() == '.db' else db_path) + '.db.pre_restore'
    try:
        upload.save(staged_path)
        with open(staged_path, 'rb') as source_file:
            if source_file.read(16) != b'SQLite format 3\x00':
                raise ValueError('Header file bukan database SQLite yang valid.')
        candidate = sqlite3.connect(staged_path)
        try:
            check = candidate.execute('PRAGMA integrity_check').fetchone()
            tables = {row[0] for row in candidate.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
            required = {'barang', 'transaksi_header', 'detail_transaksi', 'pengguna'}
            if not check or check[0] != 'ok' or not required.issubset(tables):
                raise ValueError('Database tidak lolos pemeriksaan integritas atau skema wajib tidak lengkap.')
        finally:
            candidate.close()
        source_connection = db.engine.raw_connection()
        backup_connection = sqlite3.connect(backup_path)
        try:
            source_connection.driver_connection.backup(backup_connection)
        finally:
            backup_connection.close()
            source_connection.close()
        db.session.remove()
        db.engine.dispose()
        os.replace(staged_path, db_path)
        record_audit('database_direstore', 'database', os.path.basename(db_path),
                     user_id=g.current_user.id, detail={'backup_sebelum_restore': backup_path})
        db.session.commit()
        flash(f'Database dipulihkan. Backup sebelum restore: {os.path.basename(backup_path)}.', 'success')
    except (OSError, sqlite3.Error, ValueError):
        db.session.rollback()
        if os.path.exists(staged_path):
            os.unlink(staged_path)
        current_app.logger.exception('Restore database gagal; file kandidat tidak diterapkan')
        flash('Restore gagal. Database aktif dipertahankan jika validasi file gagal.', 'error')
    return redirect(url_for('ui.pengguna'))


@ui_bp.get('/admin/rekap.csv')
@admin_required
def admin_export_csv():
    end = parse_date(request.args['sampai'], 'sampai') if 'sampai' in request.args else business_today()
    start = parse_date(request.args['dari'], 'dari') if 'dari' in request.args else end
    start, end = report_args({'dari': start.isoformat(), 'sampai': end.isoformat()}, business_today(), 366)
    report = rekap_service.daily_report(start, end)
    output = io.StringIO(newline='')
    import csv
    writer = csv.writer(output)
    writer.writerow(['tanggal', 'total_transaksi', 'jumlah_terjual', 'total_penghasilan'])
    for row in report['harian']:
        writer.writerow([row['tanggal'], row['total_transaksi'], row['jumlah_terjual'], row['total_penghasilan']])
    return send_file(io.BytesIO(output.getvalue().encode('utf-8-sig')), mimetype='text/csv; charset=utf-8',
                     as_attachment=True, download_name=f'rekap_warti_jaya_{start:%Y%m%d}_{end:%Y%m%d}.csv')


@ui_bp.post('/pengguna/<int:user_id>/aktif')
@admin_required
def ubah_status_pengguna(user_id):
    active = request.form.get('aktif') == 'true'
    users = pengguna_service.list_users()
    target = next((user for user in users if user.id == user_id), None)
    if target is None:
        flash('Akun tidak ditemukan.', 'error')
        return redirect(url_for('ui.pengguna'))
    if not active and target.id == g.current_user.id:
        flash('Anda tidak dapat menonaktifkan akun sendiri.', 'error')
        return redirect(url_for('ui.pengguna'))
    if not active and target.role == 'admin' and sum(u.aktif and u.role == 'admin' for u in users) <= 1:
        flash('Sistem harus memiliki minimal satu admin aktif.', 'error')
        return redirect(url_for('ui.pengguna'))
    try:
        pengguna_service.set_active(user_id, active, actor_id=g.current_user.id)
    except LastActiveAdminError:
        flash('Sistem harus memiliki minimal satu admin aktif.', 'error')
        return redirect(url_for('ui.pengguna'))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal memperbarui status akun')
        flash('Status akun gagal diperbarui.', 'error')
        return redirect(url_for('ui.pengguna'))
    flash('Status akun diperbarui.', 'success')
    return redirect(url_for('ui.pengguna'))


@ui_bp.post('/pengguna/<int:user_id>/peran')
@admin_required
def ubah_peran_pengguna(user_id):
    role = request.form.get('role')
    users = pengguna_service.list_users()
    target = next((user for user in users if user.id == user_id), None)
    if target is None:
        flash('Akun tidak ditemukan.', 'error')
    elif role not in ('admin', 'kasir'):
        flash('Peran tidak valid.', 'error')
    elif target.id == g.current_user.id and role != 'admin':
        flash('Anda tidak dapat mengubah peran akun sendiri.', 'error')
    elif target.role == 'admin' and role == 'kasir' and target.aktif and sum(u.aktif and u.role == 'admin' for u in users) <= 1:
        flash('Sistem harus memiliki minimal satu admin aktif.', 'error')
    else:
        try:
            pengguna_service.set_role(user_id, role, actor_id=g.current_user.id)
        except LastActiveAdminError:
            flash('Sistem harus memiliki minimal satu admin aktif.', 'error')
            return redirect(url_for('ui.pengguna'))
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Gagal memperbarui peran akun')
            flash('Peran akun gagal diperbarui.', 'error')
            return redirect(url_for('ui.pengguna'))
        flash('Peran akun diperbarui.', 'success')
    return redirect(url_for('ui.pengguna'))


@ui_bp.route('/transaksi', methods=['GET', 'POST'])
def transaksi():
    if request.method == 'POST':
        try:
            items_json = request.form.get('items_json', '').strip()
            if items_json:
                submitted_lines = json.loads(items_json)
                if not isinstance(submitted_lines, list) or not submitted_lines or len(submitted_lines) > 100:
                    raise ValueError('Keranjang harus berisi 1 sampai 100 barang.')
                lines = []
                for index, line in enumerate(submitted_lines, 1):
                    if not isinstance(line, dict):
                        raise ValueError(f'Baris keranjang {index} tidak valid.')
                    lines.append({
                        'barang_id': integer(line.get('barang_id'), 'barang_id', minimum=1),
                        'jumlah_terjual': integer(line.get('jumlah_terjual'), 'jumlah_terjual', minimum=1),
                        'satuan': line.get('satuan', 'eceran'),
                    })
                sold_on = parse_date(
                    request.form['tanggal'], 'tanggal'
                ) if request.form.get('tanggal') else business_today()
                if sold_on > business_today():
                    raise ValueError('tanggal tidak boleh berada di masa depan.')
                status_bayar, nama_pelanggan = payment_args(request.form)
                nominal_bayar = payment_amount(request.form)
                diskon = Decimal(request.form.get('diskon_rp', '0') or '0')
                if not diskon.is_finite() or diskon < 0:
                    raise ValueError('Diskon harus berupa angka non-negatif yang valid.')
                remaining = transaksi_service.record_sale_batch(
                    lines, sold_on, user_id=g.current_user.id,
                    status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
                    nominal_bayar=nominal_bayar,
                    diskon=diskon,
                )
                flash(
                    f"Transaksi berhasil untuk {len(remaining)} jenis barang.",
                    'success',
                )
                return redirect(url_for('ui.transaksi'))

            item_id = integer(int(request.form.get('barang_id', '')), 'barang_id', minimum=1)
            selected_name = request.form.get('nama_barang', '').strip()
            item = barang_service.get_item(item_id)
            if item is None or item.nama_barang != selected_name:
                raise ValueError('Pilih barang dari daftar saran yang sesuai.')
            quantity = integer(int(request.form.get('jumlah_terjual', '')), 'jumlah_terjual', minimum=1)
            sold_on = parse_date(request.form['tanggal'], 'tanggal') if request.form.get('tanggal') else business_today()
            if sold_on > business_today():
                raise ValueError('tanggal tidak boleh berada di masa depan.')
            status_bayar, nama_pelanggan = payment_args(request.form)
            nominal_bayar = payment_amount(request.form)
            diskon = Decimal(request.form.get('diskon_rp', '0') or '0')
            if not diskon.is_finite() or diskon < 0:
                raise ValueError('Diskon harus berupa angka non-negatif yang valid.')
            remaining = transaksi_service.record_sale(
                item_id, quantity, sold_on, user_id=g.current_user.id,
                status_bayar=status_bayar, nama_pelanggan=nama_pelanggan,
                nominal_bayar=nominal_bayar,
                diskon=diskon,
            )
            flash(f'Transaksi berhasil. Stok tersisa {remaining}.', 'success')
            return redirect(url_for('ui.transaksi'))
        except (ValueError, TypeError, InvalidOperation) as exc:
            flash(str(exc) or 'Data transaksi tidak valid.', 'error')
        except ItemNotFound:
            flash('Barang tidak ditemukan.', 'error')
        except InsufficientStock as exc:
            flash(f'Stok tidak mencukupi. Sisa stok: {exc.remaining}.', 'error')
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Gagal mencatat transaksi melalui UI')
            flash('Transaksi gagal disimpan.', 'error')

    try:
        items_available = barang_service.list_items(1, 1).total > 0
        recent_sales = transaksi_service.latest_sales(12)
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memuat transaksi melalui UI')
        items_available, recent_sales = False, []
    from app.models import Pelanggan
    customers = db.session.scalars(db.select(Pelanggan).order_by(Pelanggan.nama)).all()
    return render_template('transaksi.html', items_available=items_available,
                           recent_sales=recent_sales, customers=customers)


@ui_bp.post('/transaksi/simpan')
def simpan_transaksi_json():
    data = request.get_json(silent=True) or {}
    try:
        lines = data.get('items')
        if not isinstance(lines, list) or not lines or len(lines) > 100:
            raise ValueError('Keranjang harus berisi 1 sampai 100 barang.')
        parsed = [{
            'barang_id': integer(line.get('barang_id'), 'barang_id', minimum=1),
            'jumlah_terjual': integer(line.get('jumlah_terjual'), 'jumlah_terjual', minimum=1),
            'satuan': line.get('satuan', 'eceran'),
        } for line in lines if isinstance(line, dict)]
        if len(parsed) != len(lines):
            raise ValueError('Baris keranjang tidak valid.')
        sold_on = parse_date(data['tanggal'], 'tanggal') if data.get('tanggal') else business_today()
        if sold_on > business_today():
            raise ValueError('Tanggal tidak boleh berada di masa depan.')
        status_bayar, nama_pelanggan = payment_args(data)
        nominal_bayar = payment_amount(data)
        diskon = Decimal(str(data.get('diskon_rp', 0) or 0))
        if not diskon.is_finite() or diskon < 0:
            raise ValueError('Diskon harus berupa angka non-negatif yang valid.')
        client_key = data.get('client_key')
        if not isinstance(client_key, str) or not 1 <= len(client_key) <= 64:
            raise ValueError('Kunci transaksi client_key tidak valid.')
        from app.models import TransaksiHeader
        def operation():
            _, transaction_id = transaksi_service.record_sale_batch(
                parsed, sold_on, client_key=client_key, commit=False, return_header=True,
                user_id=g.current_user.id, status_bayar=status_bayar,
                nama_pelanggan=nama_pelanggan, nominal_bayar=nominal_bayar,
                diskon=diskon,
            )
            header = db.session.get(TransaksiHeader, transaction_id)
            receipt = {
                'id': header.id, 'kode': f'TRX-{header.id}', 'tanggal': header.dibuat_pada.isoformat(),
                'items': [{'nama_barang': d.barang.nama_barang, 'jumlah_terjual': d.jumlah_terjual,
                           'subtotal': str(d.harga_satuan * d.jumlah_terjual)} for d in header.detail],
                'subtotal': str(sum(d.harga_satuan * d.jumlah_terjual for d in header.detail)),
                'diskon': str(header.diskon),
                'total': str(sum(d.harga_satuan * d.jumlah_terjual for d in header.detail) - header.diskon),
                'status_bayar': header.status_bayar,
                'nama_pelanggan': header.nama_pelanggan,
                'nominal_bayar': str(header.nominal_bayar),
                'sisa_piutang': str(header.sisa_piutang),
            }
            return receipt, transaction_id
        receipt, status = transaksi_service.execute_idempotent_transaction(
            client_key, 'POST /transaksi/simpan',
            {'items': parsed, 'tanggal': sold_on.isoformat(), 'status_bayar': status_bayar,
             'nama_pelanggan': nama_pelanggan, 'nominal_bayar': str(nominal_bayar),
             'diskon_rp': str(diskon)}, operation,
        )
        return jsonify(receipt), status
    except transaksi_service.IdempotencyConflict as exc:
        return jsonify({'error': str(exc)}), 409
    except (ValueError, TypeError) as exc:
        return jsonify({'error': str(exc)}), 400
    except ItemNotFound:
        return jsonify({'error': 'Barang tidak ditemukan.'}), 404
    except InsufficientStock as exc:
        return jsonify({'error': f'Stok tidak mencukupi. Sisa stok: {exc.remaining}'}), 400
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal menyimpan transaksi dari browser')
        return jsonify({'error': 'Transaksi gagal disimpan.'}), 500


@ui_bp.get('/transaksi/saran-barang')
def saran_barang_transaksi():
    query = request.args.get('q', '').strip()
    if len(query) > 100:
        return jsonify({'items': []}), 200
    if not query:
        return jsonify({'items': []}), 200
    try:
        matches = barang_service.search_items(query, limit=10)
    except SQLAlchemyError:
        current_app.logger.exception('Gagal mencari barang untuk transaksi')
        return jsonify({'error': 'Saran barang gagal dimuat.', 'items': []}), 500
    return jsonify({'items': [{
        'id': item.id,
        'nama_barang': item.nama_barang,
        'stok': item.stok,
        'harga': str(item.harga),
        'harga_dus': str(item.harga_dus or 0),
        'isi_per_dus': item.isi_per_dus,
    } for item in matches]}), 200


@ui_bp.route('/rekap', methods=['GET'])
def rekap():
    try:
        end = parse_date(request.args['sampai'], 'sampai') if 'sampai' in request.args else business_today()
        start = parse_date(request.args['dari'], 'dari') if 'dari' in request.args else end
        start, end = report_args({'dari': start.isoformat(), 'sampai': end.isoformat()}, business_today(), 366)
        report = rekap_service.daily_report(start, end)
    except ValueError as exc:
        flash(str(exc), 'error')
        report = None
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memuat rekap melalui UI')
        report = None
    try:
        receipt_page_raw = int(request.args.get('page', '1'))
        if receipt_page_raw < 1: raise ValueError
        receipts, receipt_total, receipt_pages, receipt_page = transaksi_service.search_receipts(
            request.args.get('q', ''), receipt_page_raw, 25,
        )
    except ValueError:
        flash('Nomor halaman rekap tidak valid.', 'error')
        receipts, receipt_total, receipt_pages, receipt_page = transaksi_service.search_receipts('', 1, 25)
    return_items = barang_service.list_items(1, 500).items
    return render_template('rekap.html', report=report, receipts=receipts, return_items=return_items,
                           receipt_total=receipt_total, receipt_pages=receipt_pages,
                           receipt_page=receipt_page, receipt_query=request.args.get('q', ''))


@ui_bp.post('/rekap/transaksi/<int:header_id>/cicil')
def cicil_kasbon(header_id):
    try:
        raw = request.form.get('nominal_cicilan', '')
        header = transaksi_service.apply_kasbon_installment(
            header_id, Decimal(raw), user_id=g.current_user.id,
        )
    except (ValueError, InvalidOperation) as exc:
        flash(str(exc) or 'Nominal cicilan tidak valid.', 'error')
        return redirect(url_for('ui.rekap'))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal mencatat cicilan kasbon')
        flash('Cicilan kasbon gagal disimpan.', 'error')
        return redirect(url_for('ui.rekap'))
    flash('Cicilan berhasil dicatat.' if header else 'Transaksi tidak ditemukan.',
          'success' if header else 'error')
    return redirect(url_for('ui.rekap'))


@ui_bp.post('/rekap/transaksi/<int:header_id>/retur')
@admin_required
def retur_transaksi(header_id):
    try:
        def form_int(key, optional=False):
            value = request.form.get(key, '')
            if optional and not value:
                return None
            parsed = int(value)
            if parsed < 0:
                raise ValueError(f'{key} harus non-negatif.')
            return parsed

        transaksi_service.record_return(
            header_id=header_id,
            barang_asal_id=form_int('barang_asal_id'),
            qty_retur=form_int('qty_retur'),
            jenis_retur=request.form.get('jenis_retur'),
            kondisi_barang=request.form.get('kondisi_barang'),
            alasan=request.form.get('alasan', ''),
            user_id=g.current_user.id,
            tanggal=business_today(),
            barang_pengganti_id=form_int('barang_pengganti_id', optional=True),
            qty_pengganti=form_int('qty_pengganti') or 0,
        )
    except (ValueError, TypeError) as exc:
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal mencatat retur transaksi')
        flash('Retur/tukar barang gagal disimpan.', 'error')
    else:
        flash('Retur/tukar barang berhasil dicatat.', 'success')
    return redirect(url_for('ui.rekap'))


@ui_bp.post('/rekap/transaksi/<int:header_id>/void')
@admin_required
def void_transaksi(header_id):
    try:
        header = transaksi_service.void_receipt(
            header_id, request.form.get('alasan', ''), user_id=g.current_user.id,
        )
    except ValueError as exc:
        flash(str(exc), 'error')
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal membatalkan transaksi')
        flash('Void transaksi gagal disimpan.', 'error')
    else:
        flash('Transaksi berhasil di-void.' if header else 'Transaksi tidak ditemukan.',
              'success' if header else 'error')
    return redirect(url_for('ui.rekap'))


@ui_bp.get('/transaksi/<int:transaction_id>/struk')
def cetak_struk(transaction_id):
    from sqlalchemy.orm import joinedload
    from app.models import DetailTransaksi, TransaksiHeader

    header = db.session.query(TransaksiHeader).options(
        joinedload(TransaksiHeader.detail).joinedload(DetailTransaksi.barang)
    ).filter_by(id=transaction_id).first()
    if header is None:
        abort(404)
    lines = [{
        'nama': detail.barang.nama_barang if detail.barang else 'Barang',
        'qty': detail.jumlah_terjual,
        'harga': Decimal(str(detail.harga_satuan)),
        'subtotal': Decimal(str(detail.harga_satuan)) * detail.jumlah_terjual,
    } for detail in header.detail]
    subtotal = sum((line['subtotal'] for line in lines), Decimal('0.00'))
    discount = Decimal(str(header.diskon or 0))
    total = max(Decimal('0.00'), subtotal - discount)
    paid = Decimal(str(header.nominal_bayar or 0))
    return render_template(
        'struk_thermal.html', header=header, lines=lines, total=total, paid=paid,
        change=max(paid - total, Decimal('0.00')),
        subtotal=subtotal, discount=discount,
        balance=Decimal(str(header.sisa_piutang or 0)),
        auto_print=request.args.get('auto_print') == '1',
        paper='80mm' if request.args.get('width') == '80' else '58mm',
    )


@ui_bp.post('/rekap/transaksi/<int:header_id>/lunas')
def lunasi_kasbon(header_id):
    try:
        header = transaksi_service.mark_receipt_paid(header_id, user_id=g.current_user.id)
    except SQLAlchemyError:
        db.session.rollback()
        flash('Pelunasan kasbon gagal disimpan.', 'error')
        return redirect(url_for('ui.rekap'))
    if header is None:
        flash('Transaksi tidak ditemukan.', 'error')
    else:
        flash('Kasbon berhasil ditandai lunas.', 'success')
    return redirect(url_for('ui.rekap'))


@ui_bp.route('/belanja', methods=['GET', 'POST'])
def belanja():
    if request.method == 'POST':
        try:
            if request.form.get('action') == 'nota':
                item_value = request.form.get('barang_id') or None
                belanja_service.record_purchase_note(
                    request.form.get('outlet', ''),
                    parse_date(request.form.get('tanggal', business_today().isoformat()), 'tanggal'),
                    request.form.get('nama_barang', ''),
                    int(request.form.get('jumlah_masuk', '')),
                    request.form.get('harga_beli_satuan', '0'),
                    item_id=int(item_value) if item_value else None,
                    user_id=g.current_user.id,
                    kategori_arus_kas=request.form.get('kategori_arus_kas', 'Kulakan Barang'),
                )
                flash('Nota belanja tersimpan; stok dan harga modal barang tertaut telah disinkronkan.', 'success')
            else:
                biaya_service.create_cost(
                    parse_date(request.form.get('tanggal', business_today().isoformat()), 'tanggal'),
                    request.form.get('kategori'), request.form.get('keterangan'),
                    request.form.get('nominal'), user_id=g.current_user.id,
                )
                flash('Biaya operasional berhasil dicatat.', 'success')
            return redirect(url_for('ui.belanja'))
        except (ValueError, TypeError) as exc:
            flash(str(exc), 'error')
        except SQLAlchemyError:
            db.session.rollback()
            flash('Biaya operasional gagal disimpan.', 'error')
    try:
        page, per_page = pagination_args(request.args)
        summaries = belanja_service.list_summaries(page, per_page)
        details = belanja_service.list_details(page, per_page)
    except ValueError as exc:
        flash(str(exc), 'error')
        summaries = belanja_service.list_summaries(1, 20)
        details = belanja_service.list_details(1, 20)
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memuat belanja melalui UI')
        summaries, details = None, None
    return render_template('belanja.html', summaries=summaries, details=details,
                           operating_costs=biaya_service.list_costs(limit=50),
                           purchase_items=barang_service.list_items(1, 500).items)


@ui_bp.route('/prediksi', methods=['GET'])
def prediksi():
    try:
        safety_buffer = int(request.args.get('buffer', '10'))
        if not 0 <= safety_buffer <= 50:
            raise ValueError
    except (ValueError, TypeError):
        flash('Buffer safety stock harus antara 0% dan 50%.', 'error')
        safety_buffer = 10
    try:
        plan = restock_plan(business_today(), safety_buffer)
        basket_data = ai_assistant_service.get_market_basket_data()
        anomalies = ai_assistant_service.get_store_anomalies()
        clustering_data = ai_assistant_service.get_product_clustering_data()
    except SQLAlchemyError:
        current_app.logger.exception('Gagal menghitung rekomendasi restok melalui UI')
        plan = None
        basket_data = None
        anomalies = []
        clustering_data = None
        flash('Rekomendasi restok gagal dimuat dari database.', 'error')
    return render_template(
        'prediksi.html',
        plan=plan,
        safety_buffer=safety_buffer,
        basket_data=basket_data,
        anomalies=anomalies,
        clustering_data=clustering_data,
    )


@ui_bp.post('/ai/chat')
def ui_ai_chat():
    data = request.get_json(silent=True) or request.form
    message = data.get('message')
    if not isinstance(message, str) or not message.strip():
        return jsonify({'error': 'Pesan harus berupa teks dan tidak boleh kosong.'}), 400
    message = message.strip()
    if len(message) > 2000:
        return jsonify({'error': 'Pesan maksimal 2000 karakter.'}), 400
    session_id = data.get('session_id') or session.get('ai_chat_session_id')
    if session_id is None:
        session_id = ai_assistant_service.new_chat_session_id()
        session['ai_chat_session_id'] = session_id
    try:
        response = ai_assistant_service.handle_chat_message(
            user_id=session.get('user_id'), message_text=message, session_id=session_id,
        )
        return jsonify(response), 200
    except AIProviderError as exc:
        return jsonify({'error': str(exc), 'ai_provider': ai_provider_service.get_ai_provider()}), 503
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except PermissionError as exc:
        return jsonify({'error': str(exc)}), 403
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memproses pesan AI chat UI')
        return jsonify({'error': 'Percakapan AI gagal diproses.'}), 500


@ui_bp.get('/ai/chat/history')
def ui_ai_chat_history():
    try:
        session_id = request.args.get('session_id') or session.get('ai_chat_session_id')
        if session_id is None:
            session_id = ai_assistant_service.new_chat_session_id()
            session['ai_chat_session_id'] = session_id
        history = ai_assistant_service.get_chat_history(
            user_id=session.get('user_id'), session_id=session_id,
        )
        return jsonify({'messages': history, 'session_id': session_id}), 200
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memuat riwayat AI chat UI')
        return jsonify({'error': 'Riwayat chat gagal dimuat.'}), 500


@ui_bp.post('/ai/chat/new')
def ui_ai_chat_new():
    row = ai_assistant_service.create_chat_session(g.current_user.id)
    session['ai_chat_session_id'] = row.session_id
    return jsonify({'success': True, 'session_id': session['ai_chat_session_id']}), 201


@ui_bp.delete('/ai/chat/history')
def ui_ai_chat_reset():
    try:
        deleted = ai_assistant_service.reset_chat_history(user_id=g.current_user.id)
        return jsonify({'success': True, 'deleted': deleted}), 200
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Gagal menghapus riwayat AI chat UI')
        return jsonify({'error': 'Riwayat chat gagal dihapus.'}), 500


@ui_bp.post('/ai/cross-sell')
def ui_ai_cross_sell():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Body harus berupa objek JSON.'}), 400
    cart_item_ids = data.get('cart_item_ids', [])
    if (not isinstance(cart_item_ids, list) or len(cart_item_ids) > 100
            or any(isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 1
                   for item_id in cart_item_ids)):
        return jsonify({'error': 'cart_item_ids harus berisi maksimal 100 ID bilangan bulat positif.'}), 400
    try:
        suggestions = ai_assistant_service.get_cross_sell_for_cart(cart_item_ids)
        return jsonify({'suggestions': suggestions}), 200
    except SQLAlchemyError:
        current_app.logger.exception('Gagal memuat saran cross-sell UI')
        return jsonify({'error': 'Saran cross-sell gagal dimuat.'}), 500


@ui_bp.route('/tutup-kasir', methods=['GET', 'POST'])
@admin_required
def tutup_kasir():
    from app.models import TutupKasir
    day = business_today()
    if request.method == 'POST':
        try:
            day = parse_date(request.form.get('tanggal', day.isoformat()), 'tanggal')
            opening = Decimal(request.form.get('modal_awal', '0') or '0')
            drawer = Decimal(request.form.get('uang_fisik_laci', ''))
            row = close_day(day, opening, drawer, request.form.get('catatan', ''),
                            g.current_user.id)
            flash(f'Tutup kasir tersimpan. Selisih Rp {row.selisih:.2f}.', 'success')
            return redirect(url_for('ui.tutup_kasir', tanggal=day.isoformat()))
        except (ValueError, TypeError, InvalidOperation) as exc:
            flash(str(exc), 'error')
    elif request.args.get('tanggal'):
        try:
            day = parse_date(request.args['tanggal'], 'tanggal')
        except ValueError as exc:
            flash(str(exc), 'error')
    closing = db.session.query(TutupKasir).filter_by(tanggal=day).first()
    opening = closing.modal_awal if closing else Decimal('0.00')
    expected = closing.uang_tunai_sistem if closing else expected_cash_for_day(day, opening)
    return render_template('tutup_kasir.html', day=day, closing=closing,
                           opening=opening, expected=expected)


@ui_bp.get('/admin/laba-rugi.xlsx')
@admin_required
def admin_export_profit_xlsx():
    from openpyxl import Workbook
    from sqlalchemy.orm import joinedload
    from app.models import BiayaOperasional, RekapBelanja, ReturTransaksi, Transaksi, TransaksiHeader
    end = parse_date(request.args['sampai'], 'sampai') if 'sampai' in request.args else business_today()
    start = parse_date(request.args['dari'], 'dari') if 'dari' in request.args else end
    start, end = report_args({'dari': start.isoformat(), 'sampai': end.isoformat()}, business_today(), 366)
    headers = db.session.query(TransaksiHeader).options(joinedload(TransaksiHeader.detail)).filter(
        TransaksiHeader.tanggal.between(start, end)).all()
    gross = discounts = hpp = Decimal('0.00')
    details = []
    for header in headers:
        raw = sum((Decimal(str(line.harga_satuan)) * line.jumlah_terjual for line in header.detail), Decimal('0'))
        cost = sum((Decimal(str(line.harga_modal or 0)) * line.jumlah_terjual for line in header.detail), Decimal('0'))
        discount = Decimal(str(header.diskon or 0))
        if header.status_bayar != 'void':
            gross += raw; discounts += discount; hpp += cost
        details.append((f'TRX-{header.id}', header.tanggal.isoformat(), header.nama_pelanggan or '',
                        raw, discount, raw - discount, cost, header.status_bayar, header.void_alasan or ''))
    for sale in db.session.query(Transaksi).filter(Transaksi.tanggal.between(start, end)).all():
        total = Decimal(str(sale.harga_satuan)) * sale.jumlah_terjual
        cost = Decimal(str(sale.barang.harga_beli or 0)) * sale.jumlah_terjual if sale.barang else Decimal('0')
        if sale.status_bayar != 'void': gross += total; hpp += cost
        details.append((f'LEG-{sale.id}', sale.tanggal.isoformat(), sale.nama_pelanggan or '',
                        total, Decimal('0'), total, cost, sale.status_bayar, ''))
    returns = Decimal(str(db.session.query(db.func.coalesce(db.func.sum(ReturTransaksi.selisih_uang), 0)).filter(
        ReturTransaksi.tanggal.between(start, end)).scalar() or 0))
    cost_rows = db.session.query(BiayaOperasional.kategori, db.func.sum(BiayaOperasional.nominal)).filter(
        BiayaOperasional.tanggal.between(start, end)).group_by(BiayaOperasional.kategori).all()
    cost_map = {key: Decimal(str(value or 0)) for key, value in cost_rows}
    operating = sum((v for k, v in cost_map.items()
                     if k not in {'Penarikan Pemilik (Prive)', 'Kulakan Barang'}), Decimal('0'))
    prive = cost_map.get('Penarikan Pemilik (Prive)', Decimal('0'))
    purchases = cost_map.get('Kulakan Barang', Decimal('0')) + Decimal(str(db.session.query(db.func.coalesce(db.func.sum(RekapBelanja.total), 0)).filter(
        RekapBelanja.tanggal_acuan.between(start, end),
        RekapBelanja.kategori_arus_kas == 'Kulakan Barang').scalar() or 0))
    profit = gross - discounts + returns - hpp - operating
    book = Workbook(); summary = book.active; summary.title = 'Laba Rugi'
    for row in [('Periode', start.isoformat(), end.isoformat()), ('Omzet Kotor', float(gross)),
                ('Diskon', float(discounts)), ('Retur / Penyesuaian', float(returns)),
                ('HPP / Modal Terjual', float(hpp)), ('Kulakan Barang', float(purchases)),
                ('Biaya Operasional', float(operating)), ('Laba Bersih', float(profit)),
                ('Penarikan Pemilik (Prive)', float(prive)),
                ('Kas setelah prive (indikatif)', float(profit - prive))]:
        summary.append(row)
    sheet = book.create_sheet('Rincian Transaksi')
    sheet.append(['Kode', 'Tanggal', 'Pelanggan', 'Subtotal', 'Diskon', 'Total Bersih', 'HPP', 'Status', 'Alasan Void'])
    for row in details: sheet.append([*row[:3], *(float(x) for x in row[3:7]), *row[7:]])
    stream = io.BytesIO(); book.save(stream); stream.seek(0)
    return send_file(stream, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     as_attachment=True, download_name=f'laba_rugi_{start}_{end}.xlsx')
