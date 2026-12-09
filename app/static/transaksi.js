(() => {
  const form = document.getElementById('sale-form');
  const input = document.getElementById('product-search');
  const selectedId = document.getElementById('selected-product-id');
  const listbox = document.getElementById('product-suggestions');
  const status = document.getElementById('product-search-status');
  const details = document.getElementById('selected-product-details');
  const unitWrap = document.getElementById('sale-unit-wrap');
  const unitSelect = document.getElementById('sale-unit');
  const quantityInput = document.getElementById('product-quantity');
  const addButton = document.getElementById('add-to-cart');
  const cartLines = document.getElementById('cart-lines');
  const cartPayload = document.getElementById('cart-payload');
  const paidInput = document.getElementById('buyer-paid');
  const discountInput = document.getElementById('discount-amount');
  const paymentStatusInput = document.getElementById('payment-status');
  const summaryItemCount = document.getElementById('summary-item-count');
  const summaryTotal = document.getElementById('summary-total');
  const summaryPaid = document.getElementById('summary-paid');
  const summaryChange = document.getElementById('summary-change');
  const summaryChangeValue = document.getElementById('summary-change-value');
  const csrfToken = form?.querySelector('input[name="csrf_token"]')?.value || '';
  if (!form || !input || !selectedId || !listbox || !status || !details
      || !quantityInput || !addButton || !cartLines || !cartPayload) return;

  let matches = [];
  const cart = new Map();
  let activeIndex = -1;
  let requestNumber = 0;
  let debounceTimer;
  let autoKasbon = false;
  let isSubmitting = false;

  const generateIdempotencyKey = () => {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID();
    }
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
      const r = Math.random() * 16 | 0;
      return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16);
    });
  };
  let currentIdempotencyKey = generateIdempotencyKey();

  const formatRupiah = value => `Rp ${Math.max(0, Number(value) || 0).toLocaleString('id-ID')}`;

  const calculateCartSubtotal = () => [...cart.values()].reduce(
    (total, line) => total + (Number(line.harga) * Number(line.jumlah_terjual)), 0,
  );
  const calculateCartTotal = () => Math.max(0, calculateCartSubtotal() - Number(discountInput?.value || 0));

  const updateCashierSummary = () => {
    const itemCount = cart.size;
    const unitCount = [...cart.values()].reduce((total, line) => total + Number(line.jumlah_terjual) * line.pack_size, 0);
    const total = calculateCartTotal();
    const paid = Number(paidInput?.value || 0);
    summaryItemCount.textContent = `${itemCount} item (${unitCount} unit)`;
    summaryTotal.textContent = formatRupiah(total);
    summaryPaid.textContent = formatRupiah(paid);
    const underpaid = total > 0 && paid < total;
    const lunasOption = paymentStatusInput?.querySelector('option[value="lunas"]');
    const transferOption = paymentStatusInput?.querySelector('option[value="transfer_qris"]');
    if (lunasOption) lunasOption.disabled = underpaid;
    if (transferOption) transferOption.disabled = underpaid;
    if (underpaid) {
      if (paymentStatusInput.value !== 'kasbon') autoKasbon = true;
      paymentStatusInput.value = 'kasbon';
    } else if (autoKasbon && paid >= total) {
      paymentStatusInput.value = 'lunas';
      autoKasbon = false;
    }
    summaryChange.dataset.state = 'empty';
    if (total > 0 && paid <= 0) {
      summaryChange.dataset.state = 'debt';
      summaryChangeValue.textContent = `Dicatat sebagai Kasbon (Piutang): ${formatRupiah(total)}`;
    } else if (underpaid) {
      summaryChange.dataset.state = 'short';
      summaryChangeValue.textContent = `Nominal kurang dari total belanja — status otomatis dialihkan ke Kasbon (Sisa Piutang: ${formatRupiah(total - paid)})`;
    } else if (paymentStatusInput?.value === 'kasbon' && total > 0) {
      summaryChange.dataset.state = 'debt';
      summaryChangeValue.textContent = `Dicatat sebagai Kasbon (Piutang): ${formatRupiah(total)}`;
    } else if (total > 0 && paid >= total) {
      summaryChange.dataset.state = 'success';
      summaryChangeValue.textContent = formatRupiah(paid - total);
    } else {
      summaryChangeValue.textContent = 'Rp 0';
    }
  };

  const closeList = () => {
    listbox.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    activeIndex = -1;
  };

  const selectItem = (item) => {
    if (item.stok < 1) return;
    selectedId.value = String(item.id);
    input.value = item.nama_barang;
    input.setCustomValidity('');
    status.textContent = 'Barang berhasil dipilih.';
    details.textContent = `${item.nama_barang} · stok ${item.stok} unit · harga Rp ${Number(item.harga).toLocaleString('id-ID')}`;
    details.hidden = false;
    unitSelect.replaceChildren(new Option('Eceran (1 pcs)', 'eceran'));
    if (Number(item.isi_per_dus) > 1) {
      unitSelect.add(new Option(`Dus/Slop (${item.isi_per_dus} pcs)`, 'dus'));
      unitWrap.hidden = false;
    } else {
      unitWrap.hidden = true;
    }
    closeList();
  };

  const setActive = (nextIndex) => {
    const buttons = [...listbox.querySelectorAll('.product-suggestion:not(:disabled)')];
    if (!buttons.length) return;
    activeIndex = (nextIndex + buttons.length) % buttons.length;
    buttons.forEach((button, index) => {
      const isActive = index === activeIndex;
      button.classList.toggle('active', isActive);
      button.setAttribute('aria-selected', String(isActive));
    });
    input.setAttribute('aria-activedescendant', buttons[activeIndex].id);
  };

  const showMatches = (items) => {
    matches = items;
    listbox.replaceChildren();
    activeIndex = -1;
    for (const [index, item] of items.entries()) {
      const option = document.createElement('button');
      option.type = 'button';
      option.id = `product-suggestion-${index}`;
      option.className = 'product-suggestion';
      option.setAttribute('role', 'option');
      option.setAttribute('aria-selected', 'false');
      option.disabled = item.stok < 1;

      const name = document.createElement('b');
      name.textContent = item.nama_barang;
      const info = document.createElement('small');
      info.textContent = item.stok > 0
        ? `Stok ${item.stok} · Rp ${Number(item.harga).toLocaleString('id-ID')}`
        : 'Stok habis';
      option.append(name, info);
      option.addEventListener('mousedown', (event) => event.preventDefault());
      option.addEventListener('click', () => selectItem(item));
      listbox.append(option);
    }
    listbox.hidden = items.length === 0;
    input.setAttribute('aria-expanded', String(items.length > 0));
    status.textContent = items.length
      ? `${items.length} saran ditemukan. Pilih barang yang sesuai.`
      : 'Tidak ada barang yang cocok.';
  };

  const search = async (query, currentRequest) => {
    try {
      const url = new URL(input.dataset.suggestionsUrl, window.location.origin);
      url.searchParams.set('q', query);
      const response = await fetch(url, { headers: { Accept: 'application/json' } });
      if (currentRequest !== requestNumber) return;
      if (!response.ok) throw new Error('suggestion request failed');
      const payload = await response.json();
      showMatches(payload.items || []);
    } catch {
      if (currentRequest !== requestNumber) return;
      closeList();
      status.textContent = 'Saran barang gagal dimuat. Coba ketik kembali.';
    }
  };

  input.addEventListener('input', () => {
    selectedId.value = '';
    input.setCustomValidity('');
    details.hidden = true;
    const query = input.value.trim();
    const currentRequest = ++requestNumber;
    clearTimeout(debounceTimer);
    if (!query) {
      matches = [];
      closeList();
      status.textContent = 'Mulai ketik untuk mencari barang.';
      return;
    }
    status.textContent = 'Mencari barang…';
    debounceTimer = setTimeout(() => search(query, currentRequest), 180);
  });

  input.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown' && !listbox.hidden) {
      event.preventDefault();
      setActive(activeIndex + 1);
    } else if (event.key === 'ArrowUp' && !listbox.hidden) {
      event.preventDefault();
      setActive(activeIndex < 0 ? 0 : activeIndex - 1);
    } else if (event.key === 'Enter' && !listbox.hidden) {
      event.preventDefault();
      const enabled = matches.filter((item) => item.stok > 0);
      if (enabled.length) selectItem(enabled[activeIndex < 0 ? 0 : activeIndex]);
    } else if (event.key === 'Escape') {
      closeList();
    }
  });

  input.addEventListener('focus', () => {
    if (input.value.trim() && !selectedId.value) {
      const currentRequest = ++requestNumber;
      search(input.value.trim(), currentRequest);
    }
  });

  const renderCart = () => {
    cartLines.replaceChildren();
    for (const [itemId, line] of cart) {
      const row = document.createElement('tr');
      const name = document.createElement('td');
      const quantity = document.createElement('td');
      const action = document.createElement('td');
      const nameStrong = document.createElement('b');
      const priceInfo = document.createElement('small');
      const quantityControls = document.createElement('div');
      const decrease = document.createElement('button');
      const quantityLabel = document.createElement('span');
      const increase = document.createElement('button');
      const remove = document.createElement('button');
      const subtotal = document.createElement('strong');
      name.className = 'cart-product-cell';
      nameStrong.textContent = line.nama_barang;
      priceInfo.textContent = `${formatRupiah(line.harga)} × ${line.jumlah_terjual} unit`;
      name.append(nameStrong, priceInfo);
      quantityControls.className = 'cart-quantity-controls';
      decrease.type = increase.type = 'button';
      decrease.className = increase.className = 'quantity-stepper';
      decrease.textContent = '−';
      increase.textContent = '+';
      quantityLabel.textContent = `${line.jumlah_terjual} ${line.satuan === 'dus' ? 'dus' : 'unit'}`;
      decrease.disabled = line.jumlah_terjual <= 1;
      increase.disabled = line.jumlah_terjual >= Math.floor(line.stok / line.pack_size);
      decrease.addEventListener('click', () => {
        line.jumlah_terjual -= 1;
        renderCart();
      });
      increase.addEventListener('click', () => {
        if (line.jumlah_terjual < Math.floor(line.stok / line.pack_size)) line.jumlah_terjual += 1;
        renderCart();
      });
      quantityControls.append(decrease, quantityLabel, increase);
      quantity.append(quantityControls);
      subtotal.className = 'cart-subtotal';
      subtotal.textContent = formatRupiah(line.harga * line.jumlah_terjual);
      remove.type = 'button';
      remove.className = 'button small cart-remove';
      remove.textContent = 'Hapus';
      remove.addEventListener('click', () => {
        cart.delete(itemId);
        if (!cart.size) {
          currentIdempotencyKey = generateIdempotencyKey();
        }
        renderCart();
      });
      action.append(remove);
      action.append(subtotal, remove);
      row.append(name, quantity, action);
      cartLines.append(row);
    }
    if (!cart.size) {
      const row = document.createElement('tr');
      const empty = document.createElement('td');
      empty.colSpan = 3;
      empty.textContent = 'Keranjang masih kosong.';
      row.append(empty);
      cartLines.append(row);
    }
    cartPayload.value = JSON.stringify([...cart.values()].map((line) => ({
      barang_id: line.barang_id,
      jumlah_terjual: line.jumlah_terjual,
      satuan: line.satuan,
    })));
    updateCashierSummary();
    updateCrossSell();
  };

  const crossSellContainer = document.getElementById('ai-cross-sell-container');
  const crossSellItems = document.getElementById('ai-cross-sell-items');

  const updateCrossSell = async () => {
    if (!crossSellContainer || !crossSellItems) return;
    const itemIds = [...new Set([...cart.values()].map(line => line.barang_id))];
    if (!itemIds.length) {
      crossSellContainer.style.display = 'none';
      return;
    }
    try {
      const res = await fetch('/ai/cross-sell', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          'X-CSRF-Token': csrfToken
        },
        body: JSON.stringify({ cart_item_ids: itemIds })
      });
      if (!res.ok) return;
      const data = await res.json();
      if (data.suggestions && data.suggestions.length > 0) {
        crossSellItems.replaceChildren();
        for (const suggestion of data.suggestions) {
          const row = document.createElement('div');
          row.style.marginTop = '4px';
          const name = document.createElement('b');
          name.textContent = suggestion.nama_barang;
          const reason = document.createElement('span');
          reason.style.color = '#647974';
          reason.textContent = suggestion.alasan;
          row.append('\u{1F449} ', name, ' \u{2014} ', reason);
          crossSellItems.append(row);
        }
        crossSellContainer.style.display = 'block';
      } else {
        crossSellContainer.style.display = 'none';
      }
    } catch {
      crossSellContainer.style.display = 'none';
    }
  };

  addButton.addEventListener('click', () => {
    const item = matches.find((candidate) => String(candidate.id) === selectedId.value);
    const quantity = Number(quantityInput.value);
    if (!item) {
      input.setCustomValidity('Pilih barang dari daftar saran sebelum menambahkan.');
      input.reportValidity();
      return;
    }
    if (!Number.isSafeInteger(quantity) || quantity < 1) {
      quantityInput.reportValidity();
      return;
    }
    const satuan = unitSelect.value;
    const packSize = satuan === 'dus' ? Number(item.isi_per_dus) : 1;
    const cartKey = `${item.id}:${satuan}`;
    const existing = cart.get(cartKey)?.jumlah_terjual || 0;
    if (existing + quantity > Math.floor(item.stok / packSize)) {
      quantityInput.setCustomValidity(`Jumlah pada keranjang melebihi stok ${item.stok} unit.`);
      quantityInput.reportValidity();
      return;
    }
    quantityInput.setCustomValidity('');
    const salePrice = satuan === 'dus'
      ? (Number(item.harga_dus) > 0 ? Number(item.harga_dus) : Number(item.harga) * packSize)
      : Number(item.harga);
    cart.set(cartKey, {
      cart_key: cartKey,
      barang_id: item.id,
      nama_barang: item.nama_barang,
      harga: salePrice,
      stok: Number(item.stok),
      jumlah_terjual: existing + quantity,
      satuan,
      pack_size: packSize,
    });
    renderCart();
    selectedId.value = '';
    input.value = '';
    details.hidden = true;
    status.textContent = `${item.nama_barang} ditambahkan ke keranjang.`;
    quantityInput.value = '1';
    closeList();
  });

  const waInput = document.getElementById('buyer-wa');
  // Payment controls also drive the live cashier summary above.
  const customerInput = document.getElementById('customer-name');
  const queueStatus = document.getElementById('offline-queue-status');
  const syncButton = document.getElementById('sync-pending-sales');
  const receiptButton = document.getElementById('whatsapp-send');
  const LAST_RECEIPT_KEY = 'warti-jaya-last-receipt';
  const QUEUE_KEY = 'warti-jaya-pending-sales-v1';
  const readQueue = () => { try { return JSON.parse(localStorage.getItem(QUEUE_KEY) || '[]'); } catch { return []; } };
  const writeQueue = queue => { localStorage.setItem(QUEUE_KEY, JSON.stringify(queue)); updateQueueStatus(); };
  const registerBackgroundSync = async () => {
    try { const registration = await navigator.serviceWorker?.ready; await registration?.sync?.register('warti-jaya-pending-sales'); } catch { /* Online event and manual sync remain available. */ }
  };
  const updateQueueStatus = () => {
    const count = readQueue().length;
    queueStatus.textContent = count ? `Menunggu Koneksi (Offline) · ${count} transaksi tertunda` : (navigator.onLine ? 'Semua transaksi tersinkron.' : 'Offline');
  };
  const saveTransaction = async pending => {
    const response = await fetch('/transaksi/simpan', {
      method: 'POST', credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken,
        'Idempotency-Key': pending.client_key,
        'Accept': 'application/json',
      },
      body: JSON.stringify({ ...pending, csrf_token: csrfToken })
    });
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw new Error(detail.error || 'Transaksi gagal disimpan.');
    }
    return response.json();
  };
  const flushQueue = async () => {
    if (!navigator.onLine) { updateQueueStatus(); showAppNotification('warning', 'Anda sedang offline. Transaksi tetap menunggu sinkronisasi.'); return; }
    let queue = readQueue();
    let syncedAny = false;
    while (queue.length) {
      try {
        const pending = queue[0];
        const receipt = await saveTransaction(pending);
        queue = queue.slice(1); writeQueue(queue);
        syncedAny = true;
        saveLastReceiptToSession(receipt, pending);
      } catch (error) { queueStatus.textContent = `Menunggu Koneksi (Offline) · ${queue.length} transaksi tertunda`; showAppNotification('warning', error.message || 'Sinkronisasi tertunda sampai koneksi tersedia.'); return; }
    }
    if (syncedAny) {
      window.location.reload();
    }
  };
  const saveLastReceiptToSession = (receipt, pending) => {
    const payload = {
      ...receipt,
      items: receipt.items,
      bayar: pending.bayar || undefined,
      kembalian: pending.bayar ? Math.max(0, Number(pending.bayar) - Number(receipt.total)) : undefined,
      nomor_wa: pending.nomor_wa || '',
    };
    try {
      sessionStorage.setItem(LAST_RECEIPT_KEY, JSON.stringify(payload));
    } catch { /* Ignore sessionStorage quota errors. */ }
    return payload;
  };
  const renderLastReceiptBanner = () => {
    const banner = document.getElementById('last-receipt-banner');
    if (!banner) return;
    let payload = null;
    try {
      const raw = sessionStorage.getItem(LAST_RECEIPT_KEY);
      if (raw) payload = JSON.parse(raw);
    } catch {
      payload = null;
    }
    if (!payload) return;
    const titleEl = document.getElementById('last-receipt-title');
    const metaEl = document.getElementById('last-receipt-meta');
    const printEl = document.getElementById('last-receipt-print');
    const waEl = document.getElementById('last-receipt-wa');
    const closeEl = document.getElementById('last-receipt-close');
    if (titleEl) titleEl.textContent = `Transaksi ${payload.kode || ''} berhasil disimpan.`.trim();
    if (metaEl) {
      const statusText = payload.status_bayar === 'kasbon'
        ? `Kasbon (${payload.nama_pelanggan || 'Pelanggan Umum'}) · Sisa Rp ${Number(payload.sisa_piutang || 0).toLocaleString('id-ID')}`
        : `Total Rp ${Number(payload.total || 0).toLocaleString('id-ID')}`;
      metaEl.textContent = statusText;
    }
    if (printEl && payload.id) {
      printEl.href = `/rekap/struk/${payload.id}?auto_print=1`;
      printEl.hidden = false;
    }
    if (waEl) {
      waEl.onclick = () => window.kirimStrukWhatsApp?.(payload);
    }
    if (closeEl) {
      closeEl.onclick = () => {
        banner.hidden = true;
        try { sessionStorage.removeItem(LAST_RECEIPT_KEY); } catch { /* noop */ }
      };
    }
    banner.hidden = false;
  };
  const showReceipt = (receipt, pending) => {
    const payload = saveLastReceiptToSession(receipt, pending);
    queueStatus.textContent = `Transaksi ${receipt.kode} berhasil disimpan.`;
    showAppNotification('success', `Transaksi ${receipt.kode || receipt.id || ''} berhasil disimpan.`.trim());
    if (pending.nomor_wa && typeof window.kirimStrukWhatsApp === 'function') {
      window.kirimStrukWhatsApp(payload);
    }
    cart.clear();
    paidInput.value = '';
    paymentStatusInput.value = 'lunas';
    if (discountInput) discountInput.value = '0';
    currentIdempotencyKey = generateIdempotencyKey();
    renderCart();
    window.location.reload();
  };
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (isSubmitting) return;
    const submitButton = form.querySelector('.transaction-submit');
    if (!cart.size) {
      addButton.focus();
      status.textContent = 'Tambahkan minimal satu barang sebelum menyimpan transaksi.';
      showAppNotification('error', 'Tambahkan minimal satu barang sebelum menyimpan transaksi.');
      return;
    }
    if (Number(discountInput?.value || 0) > calculateCartSubtotal()) {
      showAppNotification('error', 'Diskon tidak boleh melebihi subtotal transaksi.'); return;
    }
    customerInput.setCustomValidity('');
    isSubmitting = true;
    submitButton.disabled = true;
    submitButton.textContent = 'Menyimpan transaksi...';
    showAppNotification('info', 'Menyimpan transaksi...');
    const rawNominal = Number(paidInput.value || 0);
    const cartTotal = calculateCartTotal();
    const effectiveStatus = rawNominal <= 0 || rawNominal < cartTotal
      ? 'kasbon'
      : (paymentStatusInput.value === 'kasbon' ? 'lunas' : paymentStatusInput.value);
    const attemptKey = currentIdempotencyKey || generateIdempotencyKey();
    currentIdempotencyKey = attemptKey;
    const pending = { client_key: attemptKey,
      items: [...cart.values()].map(line => ({ barang_id: line.barang_id, jumlah_terjual: line.jumlah_terjual, satuan: line.satuan })),
      tanggal: form.querySelector('[name="tanggal"]').value, nomor_wa: waInput.value.trim(),
      status_bayar: effectiveStatus, nama_pelanggan: customerInput.value.trim(),
      nominal_bayar: paidInput.value || '', bayar: paidInput.value || '',
      diskon_rp: discountInput?.value || '0' };
    let succeeded = false;
    try {
      const receipt = await saveTransaction(pending);
      succeeded = true;
      showReceipt(receipt, pending);
    } catch (error) {
      if (!navigator.onLine || error instanceof TypeError) {
        const queue = readQueue(); queue.push(pending); writeQueue(queue);
        registerBackgroundSync();
        queueStatus.textContent = `Menunggu Koneksi (Offline) · ${queue.length} transaksi tersimpan di browser.`;
        showAppNotification('warning', 'Koneksi offline. Transaksi masuk antrean dan akan disinkronkan otomatis.');
      } else {
        queueStatus.textContent = error.message;
        showAppNotification('error', error.message || 'Transaksi gagal disimpan.');
      }
    } finally {
      isSubmitting = false;
      submitButton.disabled = false;
      submitButton.textContent = 'Simpan Transaksi';
      window.finishAppFormLoading?.(form);
      if (!succeeded) {
        currentIdempotencyKey = generateIdempotencyKey();
      }
    }
  });
  syncButton.addEventListener('click', flushQueue);
  paidInput.addEventListener('input', updateCashierSummary);
  discountInput?.addEventListener('input', updateCashierSummary);
  paymentStatusInput.addEventListener('change', updateCashierSummary);
  document.querySelectorAll('.quick-payment').forEach(button => {
    button.addEventListener('click', () => {
      const amount = button.dataset.payment === 'exact' ? calculateCartTotal() : Number(button.dataset.payment);
      paidInput.value = amount ? String(amount) : '';
      paidInput.dispatchEvent(new Event('input', { bubbles: true }));
    });
  });
  window.addEventListener('online', flushQueue);
  navigator.serviceWorker?.addEventListener('message', event => {
    if (event.data?.type === 'SYNC_PENDING_SALES') flushQueue();
  });
  renderLastReceiptBanner();
  updateQueueStatus();
  quantityInput.addEventListener('input', () => quantityInput.setCustomValidity(''));
  renderCart();
})();
