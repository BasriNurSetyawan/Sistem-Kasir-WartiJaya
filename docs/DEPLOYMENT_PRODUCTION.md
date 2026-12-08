# Deployment produksi Sistem Kasir Warti Jaya

## Checklist umum

1. Gunakan Python 3.10+ dan virtualenv terpisah.
2. Simpan `SECRET_KEY`, `API_TOKEN`/`API_TOKENS`, `DATABASE_URL`, dan kredensial provider di environment manager; jangan commit `.env`.
3. Jalankan migration sebagai satu job sebelum menambah worker:

   ```bash
   alembic -c migrations/alembic.ini upgrade head
   ```

4. Verifikasi `/health` dan `/ready`, lalu jalankan smoke test login, checkout, backup, dan restore pada salinan database.
5. Aktifkan HTTPS, `SESSION_COOKIE_SECURE=true`, HSTS di reverse proxy, dan backup terenkripsi pada storage terpisah.

## PythonAnywhere / SQLite

Gunakan satu worker WSGI, letakkan database dan direktori backup pada persistent storage,
dan jadwalkan backup berkala. Pastikan file backup `.db` serta metadata `.json` memiliki
retensi yang jelas dan tidak berada di direktori publik. Batas file database 512 MB harus
dipantau melalui disk quota; ketika mendekati batas, arsipkan backup dan pindahkan histori
ke database server.

## PostgreSQL atau MySQL

Set `DATABASE_URL` dengan driver yang sesuai (`postgresql://...` atau
`mysql+pymysql://...`). Jalankan migration dari satu proses deployment, bukan dari semua
worker aplikasi. Gunakan connection pool, backup native database, TLS, least-privilege
database user, dan uji restore pada environment terpisah. SQLite backup endpoint hanya
berlaku untuk backend SQLite.

## Observability dan alert

Semua response membawa `X-Request-ID`. Pantau latency, 4xx/5xx, kegagalan provider AI,
stockout, dan kapasitas database. Audit log menyimpan metadata request tanpa password,
token, atau API key; tetap lakukan redaksi tambahan pada log reverse proxy.
