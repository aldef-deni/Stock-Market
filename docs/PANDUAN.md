# Panduan Teknis — Aldef Stock Market

> Kembali ke [README](../README.md).

Sistem riset saham **NASDAQ, NYSE (USD)** dan **IDX (IDR)** yang berjalan otomatis dan sepenuhnya
**berbasis aturan (rule-based)**. Sistem membaca kondisi pasar, sinyal teknikal, berita/filing,
portofolio, dan IPO, lalu menghasilkan rekomendasi yang **menunggu keputusan pemilik**.

> **⚠️ Alat bantu riset, bukan saran keuangan.**
> Semua sinyal berasal dari rumus dan aturan yang bisa diperiksa, memakai data gratis yang bisa
> telat atau salah. Sistem **tidak** mengeksekusi order dan **tidak** terhubung ke broker.
> Keputusan akhir dan risikonya sepenuhnya di tangan Anda.

---

## Prinsip

| Prinsip | Penerapan |
|---|---|
| Tanpa AI saat runtime | Tidak ada pemanggilan LLM/AI. Semua analisa dari indikator & aturan di `config/`. |
| Alasan selalu lengkap | Setiap rekomendasi memuat daftar aturan **lulus** dan **gagal** beserta nilai aktual, ambang, sumber, dan waktu data. |
| Risk tidak bisa ditawar | Satu saja aturan risk gagal → `risk_verdict: BLOCK` → status `BLOCKED` (tidak bisa di-approve; juga dijaga constraint database). |
| Setiap angka punya sumber | Provider, timestamp data (`as_of`), dan URL berita/filing ikut tersimpan. |
| Data tidak ditebak | Data kosong/telat ditandai `missing`/`stale`. Tidak ada pengisian otomatis (no forward-fill). Data `stale` tidak pernah memicu sinyal. |
| Semua tercatat | Event ditulis ke `logs/events-YYYYMMDD.jsonl` **dan** tabel `events` di database. |
| Waktu | Disimpan dalam **UTC**. Dashboard menampilkan waktu di **zona waktu browser pengguna** (dari pengaturan perangkat, tanpa izin lokasi), bisa diganti ke WIB/UTC di footer; laporan file & CLI memakai **WIB (Asia/Jakarta)**. Jam bursa, hari libur, dan DST dari library kalender bursa — tidak di-hard-code. |

## Arsitektur

```
aldef/
├── core/         config (Pydantic), model, kalender bursa, waktu, FX, DB (SQLAlchemy+Alembic), event log
├── providers/    interface data + implementasi: yfinance, Nasdaq Trader, RSS, SEC EDGAR, CSV IDX, kalender IPO
├── modules/
│   ├── market     regime risk-on/neutral/risk-off (indeks vs MA50/MA200, VIX, US10Y, USD/IDR)
│   ├── trading    indikator (RSI, EMA/SMA, MACD, ATR, volume relatif, S/R) + setup dari config
│   ├── risk       aturan proteksi modal hard-coded → PASS/BLOCK, sizing per lembar / per lot
│   ├── news       RSS + filing resmi, tagging kata kunci, sentimen kamus (bisa dimatikan)
│   ├── portfolio  posisi multi-mata uang, P/L USD & IDR, sinyal keluar, dividen
│   └── ipo        kalender IPO + return hari ke-1/5/20 setelah listing
├── pipeline/     orchestrator (runner), scoring, factory
├── reporting/    laporan harian Markdown + HTML
└── migrations/   migrasi skema database (Alembic)
```

Alur satu run (`aldef run --market IDX --job premarket`):

1. **market** → regime pasar
2. kurs **USD/IDR**
3. **portfolio** → valuasi & eksposur
4. per ticker (watchlist + posisi): **trading** → **news** → skor **portfolio** → **scoring** → **risk**
5. rekomendasi `PENDING` / `BLOCKED` → database (tidak dobel untuk sesi data yang sama)
6. **IPO** (job premarket), dividen mendatang, laporan di `reports/`

## Persyaratan

- Python **3.11+** (sudah dites dengan Python 3.14)
- **MySQL 8** (InnoDB, utf8mb4)
- Koneksi internet untuk data

## Instalasi

```powershell
cd "Stock Market Aldef"
python -m venv .venv
.\.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
copy .env.example .env               # Linux/macOS: cp .env.example .env
```

Buat database & user MySQL:

```sql
CREATE DATABASE aldef CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'aldef'@'%' IDENTIFIED BY 'ganti-password-kuat';
GRANT ALL PRIVILEGES ON aldef.* TO 'aldef'@'%';
```

Isi `.env`, lalu jalankan migrasi:

```ini
DATABASE_URL=mysql+pymysql://aldef:ganti-password-kuat@localhost:3306/aldef?charset=utf8mb4
EDGAR_USER_AGENT=NamaAnda email-anda@contoh.com
```

```powershell
aldef db check        # koneksi, revisi skema, jumlah baris per tabel
aldef db upgrade      # buat/perbarui tabel
aldef config-check
```

> **Lokasi project.** `aldef` mencari folder project (yang berisi `config/` dan `.env`) dari
> env `ALDEF_HOME`, lalu dari folder tempat perintah dijalankan. Di hosting/cron, jalankan
> dari folder project atau set `ALDEF_HOME=/home/<user>/<folder-project>`.

> Untuk mencoba tanpa MySQL, isi sementara `DATABASE_URL=sqlite:///data/aldef-dev.db`,
> atau tambahkan `--no-db` pada `run`/`analyze` (tidak ada yang disimpan ke database).

## Konfigurasi (`config/`)

| File | Isi |
|---|---|
| `settings.yaml` | Pasar & kalender (XNYS / XIDX), provider, jeda request, cache, batas kesegaran data, jadwal job relatif terhadap open/close |
| `watchlist.yaml` | Ticker yang di-scan per pasar (AS apa adanya, IDX berakhiran `.JK`) |
| `market.yaml` | Indeks per pasar, ambang VIX, kenaikan yield 10Y, pelemahan rupiah, ambang skor regime |
| `setups.yaml` | Setup trading (`breakout_volume`, `pullback_ema`) dan parameternya |
| `risk.yaml` | Modal, batas loss/posisi/eksposur, R:R minimum, aturan blokir, lot, fraksi harga, ARA/ARB |
| `news.yaml` | Feed RSS, EDGAR, file keterbukaan IDX, kamus tag & sentimen, filter relevansi |
| `portfolio.yaml` | Lokasi file portofolio, aturan keluar (stop/target/EMA), jendela dividen |
| `scoring.yaml` | Bobot skor modul dan ambang BUY/WATCH |
| `valuation.yaml` | Ambang valuasi fundamental (P/E, P/B, ROE, debt/equity, market cap) |
| `bearish.yaml` | Peringatan bearish investor: EMA death cross, EMA200, struktur turun, MACD, drawdown, RSI, level |
| `options.yaml` | Analisa opsi AS: jatuh tempo, jarak strike, lebar spread, likuiditas, ambang kredit/debit |

Semua file divalidasi saat start; salah ketik atau nilai di luar batas langsung gagal dengan pesan jelas.

> **Nilai regulasi wajib dicek ulang.** Fraksi harga (tick size), batas ARA/ARB, ukuran lot, dan
> harga minimum di `risk.yaml` adalah titik awal. Ketentuan BEI/OJK dan SEC/FINRA bisa berubah —
> cocokkan dengan aturan resmi terbaru sebelum mengandalkannya.

### Aturan risk (semua wajib lulus)

Data fresh · regime tidak termasuk daftar blokir (default `RISK_OFF`, `UNKNOWN`) ·
tidak dalam peringatan bearish (default `BEARISH`, `block_on_bearish`) · tidak disuspensi ·
tidak ada earnings dalam N hari · stop loss & target ada · stop < entry < target · harga ≥ minimum ·
harga kelipatan tick · entry dalam batas ARA/ARB (IDX) · R:R ≥ minimum · modal tersedia ·
jumlah ≥ 1 lembar/lot · max loss ≤ batas · posisi terbuka < maksimum · belum memiliki saham tsb ·
eksposur pasar & sektor ≤ batas.

**Sizing:** `lembar = floor(modal × %risiko ÷ (entry − stop))`, dibatasi nilai posisi maksimum.
AS per **1 lembar**, IDX dibulatkan ke bawah per **lot (100 lembar)**. Entry dibulatkan ke tick
terdekat, stop & target ke bawah (konservatif).

**Modal:** `per_currency` (USD untuk AS, IDR untuk IDX, dihitung terpisah) atau `total_idr`
(satu modal IDR dibagi per wilayah; porsi AS dikonversi dengan kurs harian yang wajib fresh).

## File data (`data/`)

| File | Keterangan |
|---|---|
| `portfolio.json` | Posisi Anda (**tidak di-commit**). Salin dari `portfolio.example.json`. IDX: `unit: "lot"`, AS: `unit: "share"`. |
| `idx_emiten.csv` | Daftar emiten IDX: `ticker,name,sector,board`. Perbarui manual dari daftar perusahaan tercatat di idx.co.id. |
| `idx_disclosures.csv` | Keterbukaan informasi IDX: `date,ticker,title,url`. Diisi manual; suspensi di sini bisa memblokir sinyal. |
| `ipo_idx.csv` | IPO IDX: `ticker,company,listing_date,offer_price,status,url`. |
| `ohlcv/` | Cache harga Parquet (otomatis). |

## Cara pakai

```powershell
# Jalankan job per pasar
aldef run --market IDX --job premarket
aldef run --market NASDAQ --job postclose
aldef run --market NYSE --job intraday          # data harian: hanya memeriksa ulang posisi

# Full scan seluruh daftar simbol (lambat; hormati rate limit)
aldef run --market NYSE --job premarket --full-scan --limit 200

# Analisa satu ticker
aldef analyze --ticker BBRI.JK
aldef analyze --ticker AAPL
aldef analyze --ticker AAPL --json              # format rekomendasi lengkap

# Owner approval
aldef recs --status PENDING
aldef decide 20261128-NYSE-JNJ-001a94c2 approve --note "sesuai rencana"
aldef decide 20261128-NYSE-JNJ-001a94c2 reject

# Investor: peringatan bearish & analisa opsi
aldef bearish --ticker BBRI.JK                   # AMAN / WASPADA / BEARISH + kondisi aktif
aldef options --ticker AAPL                      # iron condor, bear call spread, bear put spread (AS saja)

# Lain-lain
aldef calendar --market NYSE --days 5            # sesi & jadwal job dalam WIB (DST otomatis)
aldef symbols update --market NASDAQ             # daftar simbol dari Nasdaq Trader → database
aldef config-check
aldef -v run --market IDX --job premarket        # tampilkan log event di konsol
```

### Status rekomendasi

| Status | Arti |
|---|---|
| `PENDING` | Lolos risk, menunggu keputusan Anda |
| `APPROVED` / `REJECTED` | Sudah diputuskan (hanya dari `PENDING`, sekali saja) |
| `BLOCKED` | Ada aturan risk yang gagal; alasannya di `risk_reasons`. Tidak bisa di-approve |

Action: `BUY` (setup terpicu & skor total ≥ ambang), `WATCH` (hampir terpicu), `SELL` (posisi yang
dimiliki kena stop/target/tren patah). `HOLD` untuk posisi ditampilkan di laporan.

### Jadwal

Job dihitung dari kalender bursa (`exchange_calendars`: XNYS untuk NYSE/NASDAQ, XIDX untuk IDX),
jadi hari libur dan pergantian DST AS otomatis tertangani. Contoh (WIB):

| Pasar | Premarket (60 mnt sebelum open) | Postclose (30 mnt setelah close) |
|---|---|---|
| IDX | 08:00 | 16:20 |
| NYSE/NASDAQ (musim dingin AS) | 20:30 | 04:30 (hari berikutnya) |
| NYSE/NASDAQ (musim panas AS) | 19:30 | 03:30 (hari berikutnya) |

Jadwal ini dijalankan otomatis oleh scheduler (lihat **Fase 2** di bawah). Cek waktunya dengan
`aldef calendar --market NYSE` atau `aldef scheduler status`.

### Laporan & log

- `reports/YYYY-MM-DD_<PASAR>_<job>.md` dan `.html` — regime beserta aturannya, rekomendasi,
  alasan blokir, sumber berita, portofolio, dividen, IPO, dan bagian **Kualitas data**.
- `logs/events-YYYYMMDD.jsonl` — setiap event (tanggal UTC). Salinannya ada di tabel `events`.

## Sumber data & keterbatasan

- **yfinance (Yahoo Finance) tidak resmi.** Data bisa telat, tidak lengkap, berubah format, atau
  terkena rate limit/timeout. Kegagalan ditandai `missing`/`stale` dan tidak ditebak. Patuhi ToS Yahoo.
- **RSS Yahoo** sering memuat berita sektor/umum. Filter relevansi hanya menilai item yang menyebut
  ticker atau nama perusahaan.
- **SEC EDGAR** mewajibkan User-Agent berisi nama + email (`EDGAR_USER_AGENT` di `.env`) dan
  maksimal 10 request/detik. Tanpa User-Agent, EDGAR dilewati dan ditandai missing.
- **IDX**: situs idx.co.id tidak di-scrape otomatis (anti-bot & ToS). Daftar emiten, keterbukaan
  informasi, dan IPO diisi manual lewat CSV.
- **Kalender IPO AS** memakai endpoint publik Nasdaq yang bukan API resmi dan bisa berubah.
- **Kalender bursa** dari `exchange_calendars` hanya mencakup sekitar 1 tahun ke depan, dan libur
  IDX tahun berikutnya bergantung pada SKB pemerintah. Perbarui library secara berkala. Jeda
  siang IDX tidak dimodelkan (analisa memakai bar harian).
- **Intraday** di Fase 1 hanya memeriksa ulang posisi, karena provider yang dipakai berbasis bar harian.

## Pengujian

```powershell
pytest                    # unit + integrasi offline (tanpa jaringan)
pytest -m network         # test yang mengakses yfinance
pytest -m mysql           # test integrasi MySQL (isi TEST_DATABASE_URL di .env)
```

Cakupan test: indikator (dibandingkan dengan hitungan manual & implementasi referensi), sizing per
lembar/lot, fraksi harga & ARA/ARB, konversi kurs, aturan risk termasuk 20+ kasus yang wajib BLOCK,
kalender bursa (libur, DST, sesi IDX dalam WIB), regime pasar, news, portofolio, IPO, migrasi
database, dan pipeline end-to-end dengan provider palsu.

## Fase 2 — Otomasi, notifikasi & dashboard

### Scheduler

`aldef scheduler tick` menghitung job yang jatuh tempo dari kalender bursa, lalu menjalankannya:
premarket (open − 60 menit), postclose (close + 30 menit), dan intraday bila diaktifkan. Setiap job
hanya berjalan **sekali per sesi** — tick yang tumpang-tindih tidak menjalankan job dua kali (kunci di
tabel `scheduled_jobs`). Karena jadwal dihitung dari kalender bursa, **zona waktu server dan cron
tidak berpengaruh**; libur, half day, dan DST AS otomatis tertangani.

```bash
aldef scheduler tick --dry-run     # lihat job yang jatuh tempo sekarang
aldef scheduler tick               # jalankan (dipasang di cron tiap 5 menit)
aldef scheduler status             # jadwal berikutnya (WIB) + riwayat job
aldef scheduler loop               # tick terus-menerus (Docker/VPS)
```

### Bot Telegram

1. Buat bot lewat **@BotFather** → salin token ke `TELEGRAM_BOT_TOKEN` di `.env`.
2. Cari chat ID Anda: kirim pesan apa saja ke bot, lalu jalankan `aldef telegram poll`
   (chat ID tampil di layar) → isi `TELEGRAM_OWNER_CHAT_ID`.
3. `aldef telegram test` → harus menerima pesan uji.
4. Di server: isi `TELEGRAM_WEBHOOK_SECRET` (acak ≥ 32 karakter), lalu `aldef telegram set-webhook`
   (mendaftarkan `https://market.aldef.tech/telegram/webhook`). Cek dengan `aldef telegram info`.

Setelah setiap job terjadwal, bot mengirim **ringkasan run** dan setiap rekomendasi **PENDING baru**
(BUY/SELL/WATCH) dengan tombol **✅ Approve / ❌ Reject**. Perintah: `/status`, `/pending`,
`/watchlist`, `/report [IDX|NASDAQ|NYSE]`, `/help`. Bot **hanya** melayani chat ID pemilik; tombol
memakai aturan yang sama dengan CLI (hanya PENDING; BLOCKED tidak bisa di-approve). Tidak ada order
yang dikirim ke broker.

### Dashboard web

Halaman: ringkasan (regime per pasar, jumlah PENDING, jadwal & job), daftar & detail rekomendasi
(aturan lulus/gagal, alasan BLOCK, sumber) dengan Approve/Reject, keputusan, run & job, laporan.

Wajib diisi di `.env` (tanpa ini dashboard menolak semua akses):

```ini
DASHBOARD_USER=owner
DASHBOARD_PASSWORD=minimal-10-karakter
DASHBOARD_SECRET_KEY=acak-minimal-32-karakter
```

Buat nilai acak: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
Lokal: `aldef web` → http://127.0.0.1:8000. Cek kesehatan: `GET /healthz`.

### Deploy ke cPanel (market.aldef.tech)

1. Upload `aldef-deploy.zip` ke folder project lewat File Manager → Extract (timpa).
2. **Setup Python App** → *Create Application*: Python **3.11+**, *Application root* = folder project,
   *Application URL* = `market.aldef.tech`, *Startup file* = `passenger_wsgi.py`,
   *Entry point* = `application`.
3. Terminal (perintah `source …/activate` ada di halaman Setup Python App):
   ```bash
   cd ~/folder-project && source /home/<user>/virtualenv/<folder-project>/3.11/bin/activate
   pip install -e .
   aldef db upgrade && aldef db check
   ```
   **Tanpa Terminal:** di halaman Setup Python App, isi *Configuration files* dengan
   `requirements.txt` → **Run Pip Install**; lalu isi *Execute python script* dengan
   `cpanel_setup.py` → **Run Script** (menjalankan `db upgrade` + `db check`).
4. **Wajib bila folder aplikasi = document root domain:** salin isi `deploy/htaccess-aldef.conf` ke
   bagian **atas** `.htaccess` (di atas blok `CLOUDLINUX PASSENGER`, jangan ubah blok itu). Tanpa ini
   server web bisa menyajikan laporan, log, dan `data/portfolio.json` langsung tanpa login.
   Uji: `curl -s -o /dev/null -w "%{http_code}\n" https://market.aldef.tech/README.md` harus `403`.
5. Klik **Restart** di Setup Python App → buka `https://market.aldef.tech/healthz`, lalu login.
   - Bila `CREATE APPLICATION` diulang, cPanel menimpa `passenger_wsgi.py` dengan template bawaan
     (error `RecursionError`) — extract ulang file itu dari zip deploy.
   - Bila log berisi `PYTHONHOME = .../3.7` setelah ganti versi Python, LiteSpeed masih memakai path
     lama: buat symlink `ln -s ~/virtualenv/<app>/3.11 ~/virtualenv/<app>/3.7` atau minta support restart LiteSpeed.
6. **Cron Jobs** → tiap 5 menit (`*/5 * * * *`):
   ```bash
   cd /home/<user>/folder-project && /home/<user>/virtualenv/<folder-project>/3.11/bin/aldef scheduler tick >> logs/cron.log 2>&1
   ```
7. Telegram: `aldef telegram set-webhook`.

Setiap pembaruan: upload & extract zip baru → `pip install -e .` → `aldef db upgrade` → Restart.

### Deploy dengan Docker (VPS)

```bash
docker compose run --rm migrate          # migrasi database
docker compose up -d web scheduler       # dashboard (127.0.0.1:8000) + scheduler loop
docker compose --profile localdb up -d   # opsional: MySQL di container
```

Pasang reverse proxy HTTPS (nginx/Caddy) ke `127.0.0.1:8000`. Rahasia hanya di `.env`.
> Catatan: `Dockerfile` dan `docker-compose.yml` belum diuji di lingkungan pengembangan (Docker tidak
> terpasang); uji di server sebelum dipakai produksi.

### Halaman detail saham

Ketik ticker di kotak **Cari** pada navigasi dashboard (`ANTM`, `BBRI.JK`, `AAPL`, ...) atau buka
`https://market.aldef.tech/saham/<TICKER>`. Saham IDX boleh tanpa `.JK`; saham AS dicari di daftar
resmi Nasdaq Trader (di-cache 24 jam di `data/cache/`). Isi halaman:

- harga terakhir, perubahan, OHLC, volume, nilai transaksi, rentang 52 minggu, status & waktu data;
- **chart interaktif** (TradingView Lightweight Charts v5.3.0, di-host sendiri — tidak ada CDN, CSP tetap
  ketat): candlestick + EMA20/50/200 + volume, panel RSI(14) dan MACD, legenda crosshair, rentang
  1B–5T, toggle indikator, penanda rekomendasi/paper/backtest, garis entry/stop/target; ikut tema terang/gelap;
- teknikal (RSI, MACD, ATR, jarak ke EMA, support/resistance), return 1B/3B/1T, regime pasar;
- evaluasi kedua setup (aturan lulus/gagal + nilai, level ter-tick, R:R), backtest khusus saham itu,
  riwayat rekomendasi, paper trading, dan berita/filing tersimpan;
- tombol **Analisa sekarang**: menjalankan pipeline lengkap (termasuk risk) → rekomendasi PENDING/BLOCKED.

Lisensi library chart: `aldef/web/static/vendor/lightweight-charts-5.3.0/LICENSE` (Apache-2.0) & `NOTICE.txt`.

## Makro & valuasi

### Data makro (Market Analyst)

Aturan makro ikut menentukan **regime pasar** (`config/market.yaml` → `macro`). Aturan yang datanya
kosong atau basi (> 75 hari) **dicatat tetapi tidak dihitung** dalam skor regime.

| Pasar | Aturan | Sumber |
|---|---|---|
| NASDAQ, NYSE | Fed Funds naik ≤ 25 bps dalam 6 bulan · inflasi CPI tahunan ≤ 4% · aturan Sahm < 0,5 | FRED |
| IDX | BI Rate naik ≤ 25 bps dalam 6 bulan · inflasi dalam sasaran BI (1,5–3,5%) | `data/macro_id.csv` (manual) |

- **FRED gratis.** Tanpa key dipakai unduhan CSV publik; isi `FRED_API_KEY` di `.env` (gratis, daftar
  di fred.stlouisfed.org) untuk API resmi yang lebih andal. Data di-cache 12 jam di `data/cache/`.
  Sumber: FRED, Federal Reserve Bank of St. Louis.
- **Indonesia**: isi `data/macro_id.csv` dari bi.go.id (tidak di-scrape). Kolom `date,bi_rate,inflation_yoy`,
  satu baris per bulan, mis. `2026-10-01,5.75,2.6`. Ekspor Excel Indonesia (`;` dan koma desimal) juga terbaca.

### Valuasi (fundamental)

Modul valuasi (`config/valuation.yaml`) menilai P/E (dan dibanding 1,5× median P/E sektor bila ada
≥ 3 peer tersimpan), P/B, ROE, debt/equity, profit margin, dan kapitalisasi pasar. Data dari yfinance
(tidak resmi), di-cache 7 hari di tabel `fundamentals`. Data kosong (mis. debt/equity bank) tidak dihitung.

Skor valuasi tampil di setiap rekomendasi, halaman saham (kartu **Valuasi**), dan tabel IPO. Bobotnya
ke skor total **0** secara default (`config/scoring.yaml` → `weights.valuation`); naikkan, mis. `0.10`,
bila ingin valuasi ikut memengaruhi BUY/WATCH.

## Peringatan bearish & strategi opsi (investor)

Sistem ini ditujukan untuk **investasi**, jadi modul bearish menjawab "apakah sebaiknya menahan diri /
mengurangi posisi?" — **bukan** sinyal short selling.

### Peringatan bearish

`config/bearish.yaml`. Tujuh kondisi, masing-masing bernilai **aktif** bila kondisi bearish terpenuhi:

| Aturan | Kondisi |
|---|---|
| `bear_death_cross` | EMA50 < EMA200 |
| `bear_below_ema200` | close < EMA200 |
| `bear_ema200_falling` | EMA200 lebih rendah dari 20 sesi lalu |
| `bear_lower_high_low` | 2 swing high terakhir turun **dan** 2 swing low terakhir turun |
| `bear_macd_negative` | MACD < signal dan MACD < 0 |
| `bear_drawdown` | turun ≥ 20% dari puncak 52 minggu |
| `bear_rsi_weak` | RSI14 < 40 |

Skor = % kondisi aktif. **BEARISH** bila skor ≥ 60 **dan** (death cross atau close < EMA200);
**WASPADA** bila skor ≥ 40; selain itu **AMAN**. Data tidak fresh atau histori < 220 sesi → **UNKNOWN**
(tidak dinilai, tidak memblokir apa pun).

Dampak: BEARISH **memblokir BUY** (`risk.yaml` → `rules.block_on_bearish`, kosongkan `[]` untuk menonaktifkan)
dan memicu **SELL** untuk posisi yang dimiliki (`bearish.yaml` → `portfolio_exit`). Tampil di: halaman
**Ringkasan** (daftar *Peringatan bearish* 7 hari terakhir), halaman saham (kartu **Peringatan bearish**),
laporan harian, dan CLI `aldef bearish`. Riwayat tersimpan di tabel `bearish_alerts` (migrasi 0006).

### Strategi opsi: condor & bear spread (hanya analisa)

`config/options.yaml`, hanya **NASDAQ/NYSE** (IDX tidak punya opsi saham). Tidak ada order ke broker.
Buka dari halaman saham → **Buka analisa opsi** (`/saham/<ticker>/opsi`) atau `aldef options --ticker AAPL`.

1. Jatuh tempo: dalam 21–60 hari, terdekat ke 35 hari; **bulanan (Jumat ketiga) didahulukan** karena paling likuid.
2. Expected move `EM = harga × IV_ATM × √(hari/365)`; strike jual di `harga ± 0,75 × EM`; lebar spread ≈ 5% harga.
3. Harga **natural** (jual di bid, beli di ask) — konservatif.

| Strategi | Pandangan | Rumus |
|---|---|---|
| Bear call spread | bearish ringan (kredit) | kredit = bid(K1) − ask(K2); max loss = (K2 − K1) − kredit; BE = K1 + kredit |
| Bear put spread | bearish (debit) | debit = ask(K1) − bid(K2); max profit = (K1 − K2) − debit; BE = K1 − debit |
| Iron condor | netral / sideways (kredit) | bear call spread + bull put spread; BE = K_put − kredit dan K_call + kredit |

Aturan (semua wajib lulus agar **LAYAK DIPERTIMBANGKAN**): DTE dalam rentang, IV tersedia, semua strike ada,
likuiditas `max(open interest, volume)` ≥ 100 per kaki (Yahoo sering melaporkan OI 0), selisih bid-ask ≤ 25%,
kaki yang dijual punya bid, tidak ada earnings sebelum jatuh tempo, rasio kredit/lebar ≥ 0,10 (spread) atau
≥ 0,20 (condor), debit/lebar ≤ 0,50, dan konteks bearish: bear spread butuh level **WASPADA/BEARISH**,
condor butuh level **bukan BEARISH**. Peluang profit = perkiraan model lognormal dari IV — bukan jaminan.

> Opsi berisiko tinggi: kerugian bisa sebesar *max loss* per kontrak, ada risiko assignment dini dan
> kebutuhan margin. Kuotasi Yahoo bisa telat 15+ menit.

## Fase 3 — Evaluasi

Konfigurasi di `config/evaluation.yaml`: biaya beli/jual & slippage per pasar (**cek ulang ke broker
Anda**), aturan backtest, dan aturan paper trading.

### Backtest

```bash
aldef backtest --market IDX                       # semua setup, watchlist, 5 tahun
aldef backtest --market NASDAQ --setup breakout_volume --years 3
aldef backtest --market NYSE --ticker KO --ticker JPM
```

Backtest memakai **logika aturan yang sama persis** dengan sinyal live (indikator dihitung sekali,
aturan dievaluasi per bar; dibuktikan oleh test konsistensi — tidak ada lookahead). Asumsi:
sinyal di close bar t → entry di **open bar t+1** (+ slippage); satu posisi per ticker; stop/target dari
sinyal dibulatkan ke tick; sinyal dilewati bila R:R < minimum atau open sudah melewati stop/target;
exit di stop/target/gap/timeout (20 sesi); bila stop & target tersentuh di bar yang sama → stop
(konservatif); biaya dikurangkan dari R. Hasil tersimpan di tabel `backtest_runs`.

### Paper trading

Setiap rekomendasi **BUY yang APPROVED** otomatis dicatat sebagai posisi simulasi di harga entry
(job postclose, atau manual `aldef paper sync`). Posisi ditutup oleh aturan exit yang sama dengan
backtest, atau oleh rekomendasi **SELL yang APPROVED** untuk saham tersebut. Hanya sesi yang dibuka
**setelah** keputusan Anda yang dihitung. `aldef paper list` menampilkan posisi.

### Laporan kinerja

`aldef performance` (otomatis tiap job postclose) menulis `reports/YYYY-MM-DD_ALL_performance.md/.html`:
win rate, rata-rata R, expectancy, profit factor, max drawdown (R & %), total return dengan risiko tetap
per trade, posisi terbuka, trade selesai, backtest terakhir per setup, dan perbandingan buy & hold
indeks acuan (^JKSE untuk IDX, ^IXIC untuk NASDAQ, ^GSPC untuk NYSE). Di dashboard: menu **Hasil**.

> Kinerja masa lalu (backtest maupun paper trading) tidak menjamin hasil masa depan.

---

**Disclaimer:** Alat bantu riset, bukan saran keuangan. Tidak ada jaminan akurasi data maupun
hasil. Investasi saham mengandung risiko kehilangan modal. Gunakan dengan pertimbangan sendiri.
