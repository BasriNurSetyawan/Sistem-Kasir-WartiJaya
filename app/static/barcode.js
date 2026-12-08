(() => {
  function startScanner(button, targetInput, onScan) {
    if (!window.Html5Qrcode) {
      showAppNotification('warning', 'Pemindai barcode belum tersedia. Masukkan kode secara manual.');
      return;
    }
    const box = document.getElementById(`scanner-${targetInput.id}`) || (() => {
      const element = document.createElement('div');
      element.id = `scanner-${targetInput.id}`;
      element.className = 'scanner-box';
      button.insertAdjacentElement('afterend', element);
      return element;
    })();
    box.hidden = false;
    const scanner = new Html5Qrcode(box.id);
    scanner.start({ facingMode: 'environment' }, { fps: 10, qrbox: { width: 240, height: 140 } }, async code => {
      targetInput.value = code;
      targetInput.dispatchEvent(new Event('input', { bubbles: true }));
      await scanner.stop().catch(() => {});
      box.hidden = true;
      showAppNotification('success', 'Barcode berhasil dipindai.');
      if (onScan) onScan(code);
    }).catch(() => {
      box.hidden = true;
      showAppNotification('error', 'Kamera tidak dapat diakses. Izinkan penggunaan kamera atau masukkan kode secara manual.');
    });
  }

  document.querySelectorAll('[data-scan-target]').forEach(button => {
    button.addEventListener('click', () => {
      const target = document.getElementById(button.dataset.scanTarget);
      if (target) startScanner(button, target);
    });
  });

  const productSearch = document.getElementById('product-search');
  if (productSearch) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'button secondary'; button.textContent = 'Scan Barcode';
    productSearch.insertAdjacentElement('afterend', button);
    button.addEventListener('click', () => startScanner(button, productSearch, async code => {
      const url = new URL(productSearch.dataset.suggestionsUrl, location.origin);
      url.searchParams.set('q', code);
      try {
        const response = await fetch(url);
        const payload = await response.json();
        const item = (payload.items || []).find(value => value.stok > 0);
        if (!item) { showAppNotification('warning', 'Kode barcode tidak ditemukan atau stok kosong.'); return; }
        const input = document.getElementById('product-search');
        input.value = item.nama_barang;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        setTimeout(() => {
          document.getElementById('selected-product-id').value = String(item.id);
          document.getElementById('product-quantity').value = '1';
          document.getElementById('add-to-cart').click();
        }, 250);
      } catch (error) { showAppNotification('error', error.message || 'Pencarian barcode gagal. Silakan coba lagi.'); }
    }));
  }
})();
