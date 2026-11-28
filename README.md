# Aldef Market Reader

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
| Waktu | Disimpan dalam **UTC**, ditampilkan dalam **WIB (Asia/Jakarta)**. Jam bursa, hari libur, dan DST dari library kalender bursa — tidak di-hard-code. |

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

Semua file divalidasi saat start; salah ketik atau nilai di luar batas langsung gagal dengan pesan jelas.

> **Nilai regulasi wajib dicek ulang.** Fraksi harga (tick size), batas ARA/ARB, ukuran lot, dan
> harga minimum di `risk.yaml` adalah titik awal. Ketentuan BEI/OJK dan SEC/FINRA bisa berubah —
> cocokkan dengan aturan resmi terbaru sebelum mengandalkannya.

### Aturan risk (semua wajib lulus)

Data fresh · regime tidak termasuk daftar blokir (default `RISK_OFF`, `UNKNOWN`) · tidak disuspensi ·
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

Scheduler otomatis berbasis kalender dijadwalkan di Fase 2. Sementara itu, jalankan perintah di
atas lewat Task Scheduler/cron, atau cek waktunya dengan `aldef calendar`.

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

## Roadmap

- **Fase 2 — Otomasi & notifikasi:** scheduler per pasar berbasis kalender; bot Telegram (ringkasan,
  tombol Approve/Reject, `/status`, `/watchlist`, `/report`); dashboard web di
  `https://market.aldef.tech`; Docker + docker-compose dengan rahasia di `.env`.
- **Fase 3 — Evaluasi:** backtest per setup (biaya & slippage), paper trading untuk rekomendasi
  APPROVED, laporan kinerja (win rate, rata-rata R, max drawdown, expectancy, vs ^GSPC/^IXIC/^JKSE).

---

**Disclaimer:** Alat bantu riset, bukan saran keuangan. Tidak ada jaminan akurasi data maupun
hasil. Investasi saham mengandung risiko kehilangan modal. Gunakan dengan pertimbangan sendiri.
