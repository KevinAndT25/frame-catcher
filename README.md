# Frame Catcher — UI untuk Video Downloader MultiLink v3

Satu halaman web (jalan lokal di VS Code). Logika intinya sama dengan notebook Colab final
`colab/Video_Downloader_Colab_MultiLink_v3.ipynb`.

**Alur:** isi link (satu atau banyak, pisahkan Enter/spasi) → klik **Detect** →
preview (otomatis bila 1 link; tombol "Lihat preview" bila banyak link) →
**Download video** per link (pilih format) → **Download semua foto (ZIP)** (border hitam dihapus).

## Menjalankan di VS Code
Butuh Python 3.10+. ffmpeg tidak perlu dipasang manual (dibawa paket `imageio-ffmpeg`).

```
python -m venv .venv
.venv\Scripts\Activate.ps1        # Windows PowerShell   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python run.py
```
Browser terbuka di http://127.0.0.1:5000 . Atau tekan **F5** di VS Code (konfigurasi sudah ada).

## Struktur
```
run.py                 titik masuk
backend/core.py        yt-dlp, jalur Bilibili (ganti host CDN), deteksi gambar, ZIP  (dari notebook v3)
backend/app.py         server Flask + API
frontend/              index.html, style.css, app.js
tests/test_app.py      python -m unittest discover -s tests -v
colab/                 notebook final v3
```

## Catatan
- Hasil ZIP foto: folder `<channel>_photo/` berisi `<caption>_<urutan>.png`, urut Link 1 → terakhir
  (caption kembar otomatis diberi `_link<N>`). ZIP video per link dinamai `<caption>_<nomor link>.mp4`.
- Kualitas yang dikunci situs (login/premium) butuh `cookies.txt` (ekspor browser yang sudah login) di folder proyek.
- Perbarui yt-dlp berkala: `pip install -U yt-dlp`.
- File sementara dihapus otomatis setelah 6 jam. Server hanya mendengarkan 127.0.0.1 (komputer sendiri).
- Gunakan hanya untuk video milik Anda atau yang diizinkan untuk diunduh.
