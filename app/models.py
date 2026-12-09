from app import db
from app.business_time import business_now, business_today
from datetime import datetime, timezone

class Barang(db.Model):
    __tablename__ = 'barang'
    id = db.Column(db.Integer, primary_key=True)
    nama_barang = db.Column(db.String(100), nullable=False)
    stok = db.Column(db.Integer, nullable=False, default=0)
    harga = db.Column(db.Numeric(14, 2), nullable=False)
    harga_beli = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    harga_dus = db.Column(db.Numeric(14, 2), nullable=True, default=0, server_default='0')
    kode_barcode = db.Column(db.String(100), unique=True, nullable=True)
    tanggal_kedaluwarsa = db.Column(db.Date, nullable=True)
    isi_per_dus = db.Column(db.Integer, nullable=False, default=1, server_default='1')
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    __table_args__ = (
        db.CheckConstraint('stok >= 0', name='ck_barang_stok_nonnegative'),
        db.CheckConstraint('harga >= 0', name='ck_barang_harga_nonnegative'),
        db.CheckConstraint('isi_per_dus > 0', name='ck_barang_isi_per_dus_positive'),
    )
    
    # Relasi ke tabel transaksi
    transaksi = db.relationship('Transaksi', backref='barang', lazy=True)

class Transaksi(db.Model):
    __tablename__ = 'transaksi'
    id = db.Column(db.Integer, primary_key=True)
    barang_id = db.Column(db.Integer, db.ForeignKey('barang.id'), nullable=False)
    jumlah_terjual = db.Column(db.Integer, nullable=False)
    harga_satuan = db.Column(db.Numeric(14, 2), nullable=False)
    # Gunakan tanggal (date) murni tanpa jam untuk mempermudah agregasi deret waktu
    tanggal = db.Column(db.Date, nullable=False, default=business_today)
    status_bayar = db.Column(db.String(20), nullable=False, default='lunas', server_default='lunas')
    nama_pelanggan = db.Column(db.String(100), nullable=True)
    nominal_bayar = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    sisa_piutang = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    __table_args__ = (
        db.CheckConstraint('jumlah_terjual > 0', name='ck_transaksi_jumlah_positive'),
        db.CheckConstraint('harga_satuan >= 0', name='ck_transaksi_harga_nonnegative'),
        db.Index('ix_transaksi_tanggal_barang', 'tanggal', 'barang_id'),
    )


class TransaksiHeader(db.Model):
    """A cashier checkout that can contain multiple sold products."""
    __tablename__ = 'transaksi_header'
    id = db.Column(db.Integer, primary_key=True)
    tanggal = db.Column(db.Date, nullable=False, default=business_today)
    dibuat_pada = db.Column(
        db.DateTime(timezone=True), nullable=False,
        default=business_now,
    )
    client_key = db.Column(db.String(64), nullable=True, unique=True)
    status_bayar = db.Column(db.String(20), nullable=False, default='lunas', server_default='lunas')
    nama_pelanggan = db.Column(db.String(100), nullable=True)
    nominal_bayar = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    sisa_piutang = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    diskon = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    pelanggan_id = db.Column(db.Integer, db.ForeignKey('pelanggan.id'), nullable=True, index=True)
    void_alasan = db.Column(db.String(500), nullable=True)
    detail = db.relationship(
        'DetailTransaksi', back_populates='transaksi', cascade='all, delete-orphan',
        lazy=True,
    )


class DetailTransaksi(db.Model):
    """Immutable product/price snapshot for a checkout line."""
    __tablename__ = 'detail_transaksi'
    id = db.Column(db.Integer, primary_key=True)
    transaksi_id = db.Column(
        db.Integer, db.ForeignKey('transaksi_header.id', ondelete='CASCADE'),
        nullable=False,
    )
    barang_id = db.Column(db.Integer, db.ForeignKey('barang.id'), nullable=False)
    jumlah_terjual = db.Column(db.Integer, nullable=False)
    harga_satuan = db.Column(db.Numeric(14, 2), nullable=False)
    harga_modal = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    __table_args__ = (
        db.CheckConstraint('jumlah_terjual > 0', name='ck_detail_transaksi_jumlah_positive'),
        db.CheckConstraint('harga_satuan >= 0', name='ck_detail_transaksi_harga_nonnegative'),
        db.Index('ix_detail_transaksi_barang', 'barang_id'),
    )

    transaksi = db.relationship('TransaksiHeader', back_populates='detail')
    barang = db.relationship('Barang', lazy=True)

    @property
    def tanggal(self):
        return self.transaksi.tanggal


class RekapBelanja(db.Model):
    __tablename__ = 'rekap_belanja'
    __table_args__ = (
        db.UniqueConstraint('source_sha256', 'source_sheet', 'source_row', name='uq_rekap_belanja_source_row'),
        db.CheckConstraint('total >= 0', name='ck_rekap_belanja_total_nonnegative'),
    )

    id = db.Column(db.Integer, primary_key=True)
    outlet = db.Column(db.String(150), nullable=False)
    tanggal_acuan = db.Column(db.Date, nullable=False)
    tanggal_selesai = db.Column(db.Date, nullable=True)
    cakupan = db.Column(db.String(30), nullable=False)
    keterangan_tanggal = db.Column(db.String(150), nullable=False)
    total = db.Column(db.Numeric(14, 2), nullable=False)
    source_file = db.Column(db.String(255), nullable=False)
    source_sha256 = db.Column(db.String(64), nullable=False)
    kategori_arus_kas = db.Column(db.String(50), nullable=False, default='Kulakan Barang', server_default='Kulakan Barang')
    source_sheet = db.Column(db.String(100), nullable=False)
    source_row = db.Column(db.Integer, nullable=False)


class DetailBelanja(db.Model):
    __tablename__ = 'detail_belanja'
    __table_args__ = (
        db.UniqueConstraint('source_sha256', 'source_sheet', 'source_row', name='uq_detail_belanja_source_row'),
        db.CheckConstraint('harga_total >= 0', name='ck_detail_belanja_harga_nonnegative'),
    )

    id = db.Column(db.Integer, primary_key=True)
    outlet = db.Column(db.String(150), nullable=False)
    tanggal = db.Column(db.Date, nullable=False)
    nama_barang = db.Column(db.String(150), nullable=False)
    jumlah_asli = db.Column(db.String(100), nullable=False)
    harga_total = db.Column(db.Numeric(14, 2), nullable=False)
    kemungkinan_duplikat = db.Column(db.Boolean, nullable=False, default=False)
    source_file = db.Column(db.String(255), nullable=False)
    source_sha256 = db.Column(db.String(64), nullable=False)
    source_sheet = db.Column(db.String(100), nullable=False)
    source_row = db.Column(db.Integer, nullable=False)


class Pengguna(db.Model):
    __tablename__ = 'pengguna'
    __table_args__ = (
        db.CheckConstraint("role IN ('admin', 'kasir', 'supervisor', 'service')", name='ck_pengguna_role_valid'),
    )

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False, unique=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    aktif = db.Column(db.Boolean, nullable=False, default=True)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class Pelanggan(db.Model):
    __tablename__ = 'pelanggan'
    id = db.Column(db.Integer, primary_key=True)
    nama = db.Column(db.String(100), nullable=False, index=True)
    telepon = db.Column(db.String(40), nullable=True)
    alamat = db.Column(db.String(255), nullable=True)
    limit_kasbon = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    __table_args__ = (db.CheckConstraint('limit_kasbon >= 0', name='ck_pelanggan_limit_nonnegative'),)


class TutupKasir(db.Model):
    __tablename__ = 'tutup_kasir'
    id = db.Column(db.Integer, primary_key=True)
    tanggal = db.Column(db.Date, nullable=False, index=True)
    modal_awal = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    uang_tunai_sistem = db.Column(db.Numeric(14, 2), nullable=False)
    uang_fisik_laci = db.Column(db.Numeric(14, 2), nullable=False)
    selisih = db.Column(db.Numeric(14, 2), nullable=False)
    catatan = db.Column(db.String(500), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=False)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=business_now)
    __table_args__ = (db.UniqueConstraint('tanggal', name='uq_tutup_kasir_tanggal'),)


class AIInsight(db.Model):
    __tablename__ = 'ai_insight'
    id = db.Column(db.Integer, primary_key=True)
    tipe = db.Column(db.String(50), nullable=False)  # 'restok', 'penjualan', 'market_basket', 'anomali'
    konten = db.Column(db.Text, nullable=False)
    sumber = db.Column(db.String(50), nullable=False, default='gemini')  # 'gemini' atau 'rule_engine'
    dibuat_pada = db.Column(
        db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class AIChatMessage(db.Model):
    __tablename__ = 'ai_chat_message'
    id = db.Column(db.Integer, primary_key=True)
    pengguna_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=True)
    session_id = db.Column(db.String(64), nullable=True, index=True)
    role = db.Column(db.String(20), nullable=False)  # 'user' atau 'assistant'
    pesan = db.Column(db.Text, nullable=False)
    sumber = db.Column(db.String(50), nullable=False, default='gemini')
    dibuat_pada = db.Column(
        db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )

    pengguna = db.relationship('Pengguna', lazy=True)


class AiChatSession(db.Model):
    __tablename__ = 'ai_chat_session'
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.String(64), nullable=False, unique=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=False, index=True)
    judul = db.Column(db.String(160), nullable=False, default='Chat Baru', server_default='Chat Baru')
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    diperbarui_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    pengguna = db.relationship('Pengguna', lazy=True)


class IdempotencyRecord(db.Model):
    __tablename__ = 'idempotency_record'
    id = db.Column(db.Integer, primary_key=True)
    idempotency_key = db.Column(db.String(128), nullable=False, unique=True)
    endpoint = db.Column(db.String(100), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    transaksi_id = db.Column(db.Integer, nullable=True)
    response_payload = db.Column(db.JSON, nullable=True)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (
        db.CheckConstraint("status IN ('in_progress', 'completed', 'failed')", name='ck_idempotency_status'),
    )


class StockAdjustment(db.Model):
    __tablename__ = 'stock_adjustment'
    __table_args__ = (
        db.UniqueConstraint('referensi_tipe', 'referensi_id', name='uq_stock_adjustment_reference'),
        db.CheckConstraint("referensi_tipe IN ('penerimaan', 'penjualan', 'retur', 'pembatalan', 'koreksi', 'kerusakan', 'stock_opname')", name='ck_stock_adjustment_type'),
        db.CheckConstraint('delta_qty != 0', name='ck_stock_adjustment_delta_nonzero'),
        db.CheckConstraint('stok_sebelum >= 0 AND stok_sesudah >= 0', name='ck_stock_adjustment_nonnegative_stock'),
    )
    id = db.Column(db.Integer, primary_key=True)
    barang_id = db.Column(db.Integer, db.ForeignKey('barang.id'), nullable=False, index=True)
    referensi_tipe = db.Column(db.String(20), nullable=False)
    referensi_id = db.Column(db.String(128), nullable=False)
    delta_qty = db.Column(db.Integer, nullable=False)
    stok_sebelum = db.Column(db.Integer, nullable=False)
    stok_sesudah = db.Column(db.Integer, nullable=False)
    catatan = db.Column(db.String(500), nullable=True)
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=True)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class AuditLog(db.Model):
    __tablename__ = 'audit_log'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=True)
    operasi = db.Column(db.String(80), nullable=False)
    entitas = db.Column(db.String(80), nullable=False)
    entitas_id = db.Column(db.String(128), nullable=True)
    detail = db.Column(db.JSON, nullable=False, default=dict)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    request_id = db.Column(db.String(64), nullable=True, index=True)
    ip_address = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(512), nullable=True)
    endpoint = db.Column(db.String(160), nullable=True)
    detail_json = db.Column(db.JSON, nullable=True)
    timestamp_utc = db.Column(db.DateTime(timezone=True), nullable=True, index=True)


class BiayaOperasional(db.Model):
    __tablename__ = 'biaya_operasional'
    id = db.Column(db.Integer, primary_key=True)
    tanggal = db.Column(db.Date, nullable=False, default=business_today, index=True)
    kategori = db.Column(db.String(50), nullable=False)
    keterangan = db.Column(db.String(255), nullable=True)
    nominal = db.Column(db.Numeric(14, 2), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=True)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (
        db.CheckConstraint("kategori IN ('Listrik', 'Plastik', 'Transportasi', 'Lainnya', 'Kulakan Barang', 'Biaya Operasional', 'Penarikan Pemilik (Prive)')", name='ck_biaya_operasional_kategori'),
        db.CheckConstraint('nominal >= 0', name='ck_biaya_operasional_nominal_nonnegative'),
    )


class ApiToken(db.Model):
    __tablename__ = 'api_token'
    id = db.Column(db.Integer, primary_key=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False, default='service', server_default='service')
    scopes = db.Column(db.String(255), nullable=False, default='read,write', server_default='read,write')
    expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default='1')
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class ForecastModelRegistry(db.Model):
    __tablename__ = 'forecast_model_registry'
    id = db.Column(db.Integer, primary_key=True)
    model_version = db.Column(db.String(80), nullable=False)
    trained_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    training_rows = db.Column(db.Integer, nullable=False, default=0)
    validation_metrics = db.Column(db.JSON, nullable=False, default=dict)
    selected_model = db.Column(db.String(80), nullable=False)


class StockOpname(db.Model):
    __tablename__ = 'stock_opname'
    id = db.Column(db.Integer, primary_key=True)
    barang_id = db.Column(db.Integer, db.ForeignKey('barang.id'), nullable=False, index=True)
    stok_sistem = db.Column(db.Integer, nullable=False)
    stok_fisik = db.Column(db.Integer, nullable=False)
    alasan = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending', server_default='pending')
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=False)
    disetujui_oleh = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=True)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class ReturTransaksi(db.Model):
    __tablename__ = 'retur_transaksi'
    id = db.Column(db.Integer, primary_key=True)
    kode_retur = db.Column(db.String(64), nullable=False, unique=True, index=True)
    transaksi_asal_id = db.Column(db.Integer, db.ForeignKey('transaksi_header.id'), nullable=False, index=True)
    tanggal = db.Column(db.Date, nullable=False, default=business_today, index=True)
    jenis_retur = db.Column(db.String(30), nullable=False)
    kondisi_barang = db.Column(db.String(20), nullable=False)
    barang_asal_id = db.Column(db.Integer, db.ForeignKey('barang.id'), nullable=False)
    qty_retur = db.Column(db.Integer, nullable=False)
    barang_pengganti_id = db.Column(db.Integer, db.ForeignKey('barang.id'), nullable=True)
    qty_pengganti = db.Column(db.Integer, nullable=False, default=0, server_default='0')
    selisih_uang = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    piutang_dipotong = db.Column(db.Numeric(14, 2), nullable=False, default=0, server_default='0')
    alasan = db.Column(db.String(500), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('pengguna.id'), nullable=True)
    dibuat_pada = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    __table_args__ = (
        db.CheckConstraint("jenis_retur IN ('refund', 'tukar_barang_lain', 'tukar_barang_sama')", name='ck_retur_jenis_valid'),
        db.CheckConstraint("kondisi_barang IN ('layak_jual', 'rusak')", name='ck_retur_kondisi_valid'),
        db.CheckConstraint('qty_retur > 0 AND qty_pengganti >= 0', name='ck_retur_qty_valid'),
    )

