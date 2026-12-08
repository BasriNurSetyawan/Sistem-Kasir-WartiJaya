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
};
