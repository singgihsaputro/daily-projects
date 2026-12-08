---
name: indonesian-umkm-final-tax
description: Calculates Indonesia's 0.5% final income tax for small businesses (PPh Final UMKM, PP 55/2022) month by month from an omzet CSV (monthly totals or individual sales, Rupiah in any common format) and checks what was paid. Applies the Rp500 juta yearly exemption for individuals (WP orang pribadi), the time limits (7 years individuals, 4 years koperasi/CV/firma/BUMDes/perseroan perorangan, 3 years PT), the Rp4.8 miliar threshold, amounts withheld by customers, and the due date (15th of the next month). Flags underpayments, late payments with an interest estimate, excess withholding, withholding at the wrong rate (PPh 23 2% instead of 0.5%), income that does not belong in PP 55 (rent, construction, professional services), the month omzet passes Rp4.8 miliar (PKP registration), and a business past its time limit. Report in Indonesian. Use when an UMKM, warung, toko, CV or koperasi asks how much PPh final to pay or whether their setoran is right.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# PPh Final UMKM 0,5% (PP 55/2022)

`scripts/pph_final_umkm.py` menghitung PPh final 0,5% per masa pajak dari data omzet dan memeriksa
setorannya. Python 3.8+ saja, tanpa internet. Laporan dalam Bahasa Indonesia.

## Yang perlu diminta dari pengguna

1. **Data omzet** sebagai CSV (ekspor dari Excel, aplikasi kasir atau buku kas), salah satu:
   - per bulan: kolom `bulan` (mis. `Januari 2026`, `2026-01`, `01/2026`) dan `omzet`; opsional
     `dipotong` (PPh final yang dipotong pembeli), `disetor`, `tanggal_setor`;
   - per transaksi: kolom `tanggal` dan `jumlah`; opsional `kategori`, `pph_dipotong`, `pemotong`.
   Pemisah koma, titik koma atau tab; angka boleh `Rp12.500.000`, `12.500.000` atau `12500000`.
2. **Status wajib pajak**: orang pribadi (`--wp op`) atau badan (`--wp badan --jenis pt|cv|firma|
   koperasi|bumdes|perseroan_perorangan`), dan **tahun NPWP terdaftar** (`--terdaftar`).
3. Opsional: setoran dalam file terpisah (`--setoran`, kolom `masa`, `jumlah`, `tanggal_setor`), omzet
   tahun ini yang tidak ada di file (`--omzet-awal`), omzet tahun lalu (`--omzet-tahun-lalu`), tarif
   bunga sanksi per bulan dari KMK yang berlaku (`--tarif-bunga 0.61`).

Kategori yang bukan objek PP 55 ditulis di kolom `kategori`: `sewa` (sewa tanah/bangunan),
`konstruksi`, `properti` (jual tanah/bangunan), `pekerjaan_bebas` (jasa profesi orang pribadi),
`bunga`, `dividen`, `luar_negeri`. Baris lain dianggap omzet usaha.

## Langkah

1. Jalankan:

   ```bash
   python3 scripts/pph_final_umkm.py omzet.csv --wp op --terdaftar 2021
   python3 scripts/pph_final_umkm.py transaksi.csv --wp badan --jenis cv --terdaftar 2023 --setoran setoran.csv --tarif-bunga 0.61
   ```

   `--tahun` memilih tahun pajak (default: tahun terbaru di data), `--per YYYY-MM-DD` tanggal acuan
   status (default hari ini WIB), `--json` untuk data mentah. Exit code: 0 tidak ada masalah, 1 ada
   yang perlu ditindaklanjuti, 2 input tidak terbaca.
2. Baca **Kesimpulan** dan tabel per masa: omzet, kumulatif, omzet kena pajak, PPh 0,5%, dipotong pihak
   lain, harus disetor, disetor, jatuh tempo, status.
3. Tindak lanjuti **Temuan** dari atas: kurang setor (dengan kode billing KAP 411128 KJS 420),
   keterlambatan dan perkiraan sanksi bunga, kelebihan potong, potongan dengan tarif lain, omzet lewat
   Rp4,8 miliar (pengukuhan PKP), tahun terakhir atau tidak berhak lagi.
4. Sampaikan angka yang harus disetor per masa dan tenggatnya. Untuk hal yang bergantung pada aturan
   terbaru (perpanjangan masa berlaku untuk orang pribadi, tarif bunga bulan itu), sebut sumbernya dan
   sarankan cek ke KPP atau konsultan pajak.

Aturan lengkap, contoh perhitungan dan batasannya ada di `references/pp55.md`.

## Aturan yang dipakai

| Aturan | Nilai |
|---|---|
| Tarif | 0,5% dari omzet bruto per bulan, final, dibulatkan ke bawah ke rupiah penuh |
| WP orang pribadi | omzet kumulatif sampai Rp500 juta setahun tidak dikenai; pajak dari bagian di atasnya |
| Batas omzet | Rp4,8 miliar setahun; bila terlewati, tetap 0,5% sampai Desember, tarif umum tahun berikutnya |
| Jangka waktu | 7 tahun (orang pribadi), 4 tahun (koperasi, CV, firma, BUMDes/BUMDesma, perseroan perorangan), 3 tahun (PT); dihitung dari tahun terdaftar, paling awal 2018 (2022 untuk BUMDes dan perseroan perorangan) |
| Jatuh tempo setor | tanggal 15 bulan berikutnya (digeser dari Sabtu/Minggu ke Senin) |
| Dipotong pembeli | PPh final 0,5% yang dipotong pemotong dikurangkan dari setoran sendiri |

## Batasan

- Libur nasional tidak diperhitungkan saat menggeser jatuh tempo.
- Sanksi bunga hanya perkiraan: tarif per bulan berubah tiap bulan (KMK) dan ditetapkan lewat STP.
- Masa berlaku PP 55 bisa diubah pemerintah (misalnya perpanjangan untuk orang pribadi); pakai
  `--batas-tahun` bila aturan yang berlaku berbeda dari PP 55/2022.
- Tidak menghitung PPN, PPh 21 karyawan, atau PPh dengan tarif umum setelah keluar dari PP 55.
- Omzet suami-istri yang NPWP-nya digabung harus dijumlahkan dulu dalam satu file.
