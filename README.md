# CLI Pengunduh Pixiv

Program berbasis CLI/TUI untuk mengunduh karya Pixiv di Termux dan Linux. Program ini hanya memakai **pustaka bawaan Python**, jadi tidak memerlukan pemasangan paket melalui `pip`. Tanpa masuk ke akun, program memakai layanan web Pixiv; setelah masuk, mode OAuth/App API dapat digunakan untuk mengakses karya R18 yang tersedia bagi akunmu.

## Fitur

- Jalankan antarmuka CLI interaktif dengan perintah `pixiv`.
- Masukkan **ID angka** atau **URL karya** langsung di prompt.
- Unduh beberapa karya sekaligus, termasuk semua halaman karya multi-halaman.
- Mode OAuth/App API untuk karya R18, privat, dan karya yang hanya dapat diakses setelah login, sesuai izin akun.
- Masuk secara manual melalui peramban atau otomatis melalui Chromium tanpa tampilan; kata sandi tidak disimpan.
- Folder unduhan dapat diganti kapan saja dan pengaturannya disimpan.
- Berkas unduhan menggunakan nama `{id}_{judul}_pXX` dan ekstensi gambar yang sesuai.
- Unduhan yang terputus disimpan sebagai `.part` dan bisa dilanjutkan.
- Akhiri program dengan mengetik `exit` atau menekan `Ctrl+C`.

## Pemasangan (Termux)

```bash
git clone https://github.com/RedxzSensei/Pixiv-CLI-.git
bash install.sh
pixiv
```

Skrip pemasangan menyalin program ke `$PREFIX/bin/pixiv` (`/data/data/com.termux/files/usr/bin/pixiv` di Termux). Tidak ada paket tambahan yang perlu dipasang melalui pip.

Alternatif tanpa instalasi:

```bash
python3 /storage/emulated/0/ssweb/pixiv.py
```

## Mengaktifkan akses R18 / masuk ke Pixiv

### Masuk otomatis (cara praktis di Termux)

Sekali pasang Selenium:

```bash
pip install selenium
```

Lalu jalankan:

```bash
pixiv --login-auto
```

CLI akan menanyakan cara masuk ke akun:

1. **Pixiv ID + kata sandi** — untuk akun yang sudah memiliki Pixiv ID.
2. **Alamat e-mail + kode masuk** — Pixiv mengirim kode/PIN ke alamat e-mail; masukkan kode tersebut saat diminta di Termux.

Kata sandi tidak disimpan dalam berkas pengaturan. Chromium tanpa tampilan mengisi formulir dan menangkap callback `pixiv://` secara otomatis. CLI kemudian menukarkan callback tersebut dengan token penyegaran. Jika Pixiv meminta verifikasi dua langkah (2FA), kode akan diminta melalui Termux.

Jika peramban membuka halaman untuk membuat atau mengganti **Pixiv ID dan kata sandi**, akun yang hanya memakai alamat e-mail belum memiliki kredensial untuk OAuth/App API. Selesaikan pengaturan tersebut satu kali melalui peramban atau aplikasi Pixiv, lalu coba login kembali.

Pixiv mungkin mewajibkan verifikasi reCAPTCHA. Chromium tanpa tampilan tidak dapat menyelesaikan tantangan gambar interaktif. Jika itu terjadi, CLI akan menampilkan petunjuk; lakukan login melalui peramban Android dengan perintah `pixiv --login`.

### Masuk secara manual

Sekali saja, jalankan:

```bash
pixiv --login
```

Kemudian:

1. CLI membuat sesi app-api sendiri lalu membuka **URL authorize** di peramban
   Android/PC:
   `https://oauth.secure.pixiv.net/auth/authorize?…&code_challenge=…`
   Salin URL itu juga kalau peramban tidak terbuka otomatis.
2. Masuk ke akun Pixiv di peramban tersebut. Jika akun sudah tersimpan, pilih
   *Lanjutkan dengan akun ini* (*Continue with current account*). Jika muncul
   halaman persetujuan, pilih *Izinkan* (*Allow* / *許可*).
3. Setelah disetujui, peramban membuka
   `https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback?code=…&state=…`.
   Halaman itu **boleh** menampilkan “Invalid Request” (peramban tidak memiliki
   sesi app-api milik CLI) — yang penting **kode OAuth ada di URL**.
4. Salin **URL lengkap** dari bilah alamat (tekan lama → *Salin alamat*), lalu
   kembali ke Termux. Tempel URL atau kode tersebut. Kamu juga dapat menekan
   **Enter** agar CLI menunggu tautan callback di papan klip Android.
5. Jika kode kedaluwarsa (sekitar 30 detik), jalankan kembali `pixiv --login`
   dan gunakan URL authorize yang baru. Kode terikat pada sesi PKCE tersebut.

Contoh URL callback yang dapat diterima CLI:

```text
https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback?code=...&state=...
pixiv://account/login?code=...
https://accounts.pixiv.net/post-redirect?code=...&state=...
```

> **Kenapa muncul “Invalid Request”?** Endpoint
> `.../users/auth/pixiv/start` hanya menerima permintaan `POST` dan memerlukan
> kuki sesi `app_api_session_id` milik peramban yang sama. Formulir POST lokal
> (`127.0.0.1`) berasal dari situs berbeda, sehingga kuki tersebut tidak ikut
> terkirim dan server membalas *invalid request*.Sejak versi 1.3.2, CLI yang
> membuat sesi app-api dan menjalankan `POST /start` sendiri; peramban hanya
> perlu menyetujui permintaan.
>
> Jika peramban berhenti di `accounts.pixiv.net/post-redirect`, berarti
> peramban tidak menyelesaikan langkah OAuth (halaman itu hanya memamerkan
> `return_to`). Gunakan **`pixiv --login-auto`**: CLI mengendalikan Chromium
> tanpa tampilan dan menyelesaikan seluruh handshake memakai kuki yang sama.

CLI menyimpan token penyegaran secara lokal dengan izin berkas `600` di:

```text
~/.config/pixiv-cli/auth.json
```

Untuk keluar dari akun dan menghapus token:

```bash
pixiv --logout
```

Kamu juga dapat mengetik perintah `login`, `auth`, atau `logout` langsung di CLI interaktif.

## Cara pakai

### Mode interaktif

```text
$ pixiv
PENGUNDUH PIXIV
CLI interaktif • pengambilan data web + API OAuth • versi 1.3.2

Kiat
  • Tempel tautan Pixiv atau ID angka, lalu tekan Enter untuk mengunduh.
  • Masukkan beberapa karya sekaligus: 123456 654321 atau pisahkan dengan koma.
  • Aktifkan akses R18/API setelah masuk: login (atau jalankan pixiv --login).
  • Ganti folder unduhan: path /storage/emulated/0/anime
  • Lihat lokasi folder unduhan: path
  • Perintah lain: help, tips, auth, logout, clear, exit (atau Ctrl+C).

Folder unduhan saat ini: /storage/emulated/0/anime
pixiv> 123456
pixiv> https://www.pixiv.net/artworks/654321
pixiv> 111111 222222 333333
pixiv> path /storage/emulated/0/anime
pixiv> exit
```

### Mode sekali jalan (untuk skrip)

```bash
# Satu karya
pixiv 123456

# Beberapa karya
pixiv 123456 654321 https://www.pixiv.net/artworks/777777

# Folder unduhan khusus
pixiv 123456 -o /storage/emulated/0/anime
```

Memilih mode autentikasi:

```bash
# Otomatis: gunakan API jika token tersedia; jika tidak, gunakan mode web tanpa login
pixiv --auth-mode auto

# Wajib memakai OAuth/App API
pixiv --auth-mode api 123456

# Selalu tanpa login dan tanpa memakai token
pixiv --auth-mode web 123456
```

Bantuan lengkap:

```bash
pixiv --help
pixiv --tips
```

## Folder unduhan dan pengaturan

Urutan pemilihan folder unduhan:

1. `PIXIV_DOWNLOAD_DIR` jika variabel lingkungan tersebut ditetapkan;
2. folder yang tersimpan dalam berkas pengaturan;
3. `/storage/emulated/0/anime` pada Android/Termux;
4. `~/Downloads/Pixiv` pada sistem operasi lain.

Berkas pengaturan berada di:

```text
~/.config/pixiv-cli/config.json
```

Folder dapat diganti permanen di dalam CLI:

```text
pixiv> path /storage/emulated/0/anime
```

## Format masukan yang dapat digunakan

- ID karya: `123456`
- URL standar: `https://www.pixiv.net/artworks/123456`
- URL dengan penanda bahasa: `https://www.pixiv.net/en/artworks/123456`
- URL ilustrasi lama: `https://www.pixiv.net/member_illustrations.php?mode=medium&illust_id=123456`
- URL jaringan pengiriman konten (CDN): `https://i.pximg.net/.../123456_p0.jpg`
- Beberapa masukan: `123456 654321` atau `123456,654321`

## Catatan

Mode bawaan tanpa login memakai layanan web Pixiv. Setelah `pixiv --login`, CLI memakai App API dengan token Bearer dan header `Referer` untuk mengunduh karya R18 atau karya yang hanya dapat diakses setelah login. Akses tetap dapat ditolak jika akun belum cukup umur, wilayah tidak diizinkan, karya bersifat privat milik orang lain, atau Pixiv mengubah alur/API. Hormati hak cipta dan ketentuan Pixiv; unduh hanya konten yang memang berhak kamu akses.

## Pemecahan masalah login

| Pesan | Arti dan solusi |
| --- | --- |
| `invalid request` / URL `.../users/auth/pixiv/start?code_challenge=...` | Kuki sesi app-api tidak ikut terkirim. Jalankan `pixiv --login-auto` (Chromium tanpa tampilan) atau ulangi `pixiv --login` dengan URL app-api yang baru. |
| `State OAuth tidak cocok` | Callback berasal dari sesi masuk sebelumnya. Jalankan kembali `pixiv --login` dan tempel URL terbaru. |
| `Kode otorisasi ditolak atau kedaluwarsa` | Kode berlaku sekitar 30 detik. Masuk kembali dan tempel kode segera. Tekan Enter agar CLI menunggu callback di papan klip. |
| `Token penyegaran sudah tidak valid` | Jalankan `pixiv --login` lagi. |
| `Pixiv meminta verifikasi reCAPTCHA` | Peramban tanpa tampilan tidak dapat menyelesaikan tantangan gambar. Gunakan `pixiv --login` melalui peramban Android. |
| `Callback tidak ditemukan di papan klip` | Salin URL lengkap dari bilah alamat, bukan hanya teks halaman, atau tempel URL secara manual. |

## Menghapus instalasi

```bash
rm -f "${PREFIX:-/usr/local}/bin/pixiv"
```

Di Termux, lokasi program biasanya `/data/data/com.termux/files/usr/bin/pixiv`.
