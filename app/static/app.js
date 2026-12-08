(() => {
  const icons = { info: 'i', success: '✓', warning: '!', error: '×' };
  const allowedTypes = new Set(Object.keys(icons));
  const container = () => document.getElementById('appNotificationContainer');

  window.showAppNotification = function (type, message, options = {}) {
    const target = container();
    if (!target || !message) return null;
    const variant = allowedTypes.has(type) ? type : 'info';
    const item = document.createElement('div');
    item.className = `app-notification toast-${variant}`;
    item.setAttribute('role', variant === 'error' ? 'alert' : 'status');
    const icon = document.createElement('span');
    icon.className = 'app-notification-icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.textContent = icons[variant];
    const text = document.createElement('span');
    text.className = 'app-notification-message';
    text.textContent = String(message);
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'app-notification-close';
    close.setAttribute('aria-label', 'Tutup notifikasi');
    close.textContent = '×';
    close.addEventListener('click', () => item.remove());
    item.append(icon, text, close);
    target.appendChild(item);
    const timeout = Number(options.duration ?? (variant === 'error' ? 7000 : 4500));
    if (timeout > 0) window.setTimeout(() => item.remove(), timeout);
    return item;
  };

  window.finishAppFormLoading = function (form) {
    if (!form) return;
    form.removeAttribute('aria-busy');
    form.querySelectorAll('[data-app-loading]').forEach(button => {
      button.disabled = false;
      button.textContent = button.dataset.appOriginalText || 'Kirim';
      delete button.dataset.appLoading;
    });
  };

  const originalFetch = window.fetch.bind(window);
  window.fetch = async function (...args) {
    try {
      const response = await originalFetch(...args);
      if (!response.ok) {
        let message = `Permintaan gagal (${response.status}).`;
        try {
          const copy = response.clone();
          const payload = await copy.json();
          message = payload.error || payload.message || message;
        } catch (_) { /* Keep status fallback for non-JSON responses. */ }
        window.showAppNotification(response.status >= 500 ? 'error' : 'warning', message);
      }
      return response;
    } catch (error) {
      window.showAppNotification('error', 'Tidak dapat terhubung ke server. Periksa koneksi internet Anda.');
      throw error;
    }
  };

  document.addEventListener('submit', event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || form.dataset.noAppLoading === 'true') return;
    const button = form.querySelector('button[type="submit"]:not([disabled])');
    if (!button) return;
    if (!button.dataset.appOriginalText) button.dataset.appOriginalText = button.textContent.trim();
    button.dataset.appLoading = 'true';
    button.disabled = true;
    button.textContent = 'Memproses...';
    form.setAttribute('aria-busy', 'true');
    window.showAppNotification('info', 'Memproses data...');
  }, true);

  document.addEventListener('click', event => {
    const close = event.target.closest('.app-notification-close');
    if (close) close.closest('.app-notification')?.remove();
    const exportLink = event.target.closest('a[href*="admin_export_csv"], a[href*="admin_backup"]');
    if (exportLink) window.showAppNotification('info', 'Menyiapkan berkas unduhan...');
  });

  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('[data-server-notification="true"]').forEach(item => {
      const message = item.querySelector('.app-notification-message')?.textContent.trim();
      const type = [...item.classList].find(value => value.startsWith('toast-'))?.replace('toast-', '') || 'info';
      item.querySelector('.app-notification-close')?.addEventListener('click', () => item.remove());
      if (message) window.setTimeout(() => item.remove(), type === 'error' ? 7000 : 5000);
    });
  });
})();

window.kirimStrukWhatsApp = function (dataTransaksi) {
  const trx = dataTransaksi || {};
  const items = trx.items || [];
  const money = value => `Rp ${Number(value || 0).toLocaleString('id-ID')}`;
  const lines = [
    '*STRUK BELANJA - TOKO WARTI JAYA*',
    `Kode Transaksi: ${trx.kode || trx.id || '-'}`,
    `Tanggal/Waktu: ${trx.tanggal || new Date().toLocaleString('id-ID')}`,
    '',
    ...items.map(item => `${item.nama_barang} x ${item.jumlah_terjual} = ${money(item.subtotal)}`),
    `Total Belanja: ${money(trx.total)}`,
  ];
  if (trx.bayar !== undefined && trx.bayar !== null && trx.bayar !== '') lines.push(`Nominal Bayar: ${money(trx.bayar)}`);
  if (trx.kembalian !== undefined && trx.kembalian !== null && trx.kembalian !== '') lines.push(`Kembalian: ${money(trx.kembalian)}`);
  lines.push('', 'Terima kasih telah berbelanja di Toko Warti Jaya.');
  let phone = String(trx.nomor_wa || '').replace(/[^\d+]/g, '').replace(/^\+/, '');
  if (phone.startsWith('08')) phone = `62${phone.slice(1)}`;
  else if (phone.startsWith('8')) phone = `62${phone}`;
  const target = phone ? `https://wa.me/${phone}` : 'https://wa.me/';
  window.open(`${target}?text=${encodeURIComponent(lines.join('\n'))}`, '_blank', 'noopener');
  window.showAppNotification('success', 'Struk WhatsApp sudah disiapkan.');
};
