<p align="center">
  <a href="https://market.aldef.tech" target="_blank">
    <img src="docs/images/aldef-landscape02.png" width="520" alt="Logo Aldef Tech">
  </a>
</p>

<p align="center">
  <strong>Aldef Stock Market — Riset Saham Berbasis Aturan untuk NASDAQ, NYSE & IDX.</strong>
</p>

<p align="center">
  <a href="https://market.aldef.tech"><img src="https://img.shields.io/badge/Dashboard-market.aldef.tech-0ea5e9?style=flat-square" alt="Dashboard market.aldef.tech"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11 atau lebih baru">
  <img src="https://img.shields.io/badge/FastAPI-0.110%2B-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/SQLAlchemy-2-D71F00?style=flat-square&logo=sqlalchemy&logoColor=white" alt="SQLAlchemy 2">
  <img src="https://img.shields.io/badge/MySQL%20%2F%20MariaDB-8%20%2F%2010.11-4479A1?style=flat-square&logo=mysql&logoColor=white" alt="MySQL 8 atau MariaDB 10.11">
  <img src="https://img.shields.io/badge/Rule--based-Tanpa_AI_saat_runtime-7c3aed?style=flat-square" alt="Rule-based, tanpa AI saat runtime">
</p>

## Tentang Aldef Stock Market

**Aldef Stock Market** adalah platform riset saham yang berjalan otomatis dan **sepenuhnya berbasis aturan (rule-based)**. Setiap sinyal dihasilkan dari rumus, indikator, dan aturan yang bisa diuji — **tidak ada pemanggilan AI/LLM saat runtime** dan **tidak ada eksekusi order ke broker**. Platform menghasilkan sinyal dan rekomendasi; keputusan akhir selalu di tangan pemilik melalui **Owner Approval**.

Pasar yang dicakup: **NASDAQ** dan **NYSE** (Amerika Serikat, USD) serta **IDX** (Bursa Efek Indonesia, IDR).

### Prinsip platform

- **Alasan selalu lengkap** — setiap rekomendasi memuat daftar aturan yang lulus dan gagal, beserta nilai aktual dan ambangnya.
- **Risk tidak bisa ditawar** — satu saja aturan risk gagal, rekomendasi berstatus `BLOCKED` dan tidak bisa di-approve.
- **Setiap angka punya sumber** — provider, waktu data, dan URL berita/filing ikut tersimpan.
- **Data tidak ditebak** — data kosong atau telat ditandai `missing`/`stale`, tidak diisi otomatis, dan tidak pernah memicu sinyal.
- **Semua tercatat** — setiap event ditulis ke log JSONL dan database.
- **Waktu konsisten** — disimpan dalam UTC; jam bursa, hari libur, dan DST dari kalender bursa (bukan hard-code).

## Fitur Utama

### Analisa pasar
- **Regime pasar** (risk-on / neutral / risk-off) dari posisi indeks terhadap MA50/MA200, VIX, yield US 10Y, dan USD/IDR.
- **Makroekonomi**: suku bunga The Fed, inflasi CPI, dan aturan Sahm (risiko resesi) dari FRED untuk AS; BI Rate dan inflasi Indonesia untuk IDX.
- **Sinyal teknikal**: RSI, EMA/SMA, MACD, ATR, volume relatif, breakout, support/resistance — setup didefinisikan di config (`breakout_volume`, `pullback_ema`).
- **Berita & katalis**: RSS, filing resmi SEC EDGAR 8-K, keterbukaan informasi IDX; tagging kata kunci (earnings, dividen, merger, buyback, rights issue, suspensi) dan skor sentimen kamus.
- **Portofolio** multi-mata uang: P/L dalam USD & IDR, sinyal keluar (stop/target/tren patah), jadwal dividen.
- **Valuasi fundamental**: P/E (termasuk dibanding median sektor), P/B, P/S, ROE, debt/equity, profit margin, dan kapitalisasi pasar — untuk saham dan IPO.
- **IPO & listing baru**: kalender IPO, statistik return hari ke-1/5/20 setelah listing, dan skor valuasi.

### Untuk investor
- **Peringatan bearish** (AMAN / WASPADA / BEARISH): death cross EMA50/EMA200, harga di bawah EMA200, EMA200 menurun, pola lower-high/lower-low, MACD negatif, drawdown dari puncak 52 minggu, dan RSI lemah. Level BEARISH memblokir BUY dan memicu SELL untuk posisi yang dimiliki — bukan sinyal short.
- **Strategi opsi (analisa saja)**: iron condor (netral), bear call spread, dan bear put spread untuk saham AS — strike, premi, max profit/loss, breakeven, dan perkiraan peluang profit dari option chain.

### Proteksi modal (risk)
- Modal per mata uang atau total IDR dengan kurs harian; batas loss per trade, jumlah posisi, eksposur sektor & pasar.
- Sizing otomatis: per lembar untuk saham AS, per **lot (100 lembar)** untuk IDX, dibulatkan ke bawah.
- Fraksi harga (tick size), batas ARA/ARB IDX, reward:risk minimum, blokir saat risk-off, earnings dekat, atau saham disuspensi.

### Rekomendasi & Owner Approval
- Rekomendasi `BUY` / `SELL` / `WATCH` dengan entry, stop loss, target, jumlah, max loss (termasuk dalam IDR), dan skor per modul.
- Keputusan **Approve / Reject** lewat dashboard, CLI, atau tombol di bot Telegram — hanya mengubah status, tanpa order ke broker.

### Dashboard web — [market.aldef.tech](https://market.aldef.tech)
- Ringkasan regime, makroekonomi, peringatan bearish, rekomendasi menunggu keputusan, jadwal & job, laporan harian, dan halaman hasil.
- **Halaman detail saham** dengan **chart interaktif** (candlestick, EMA20/50/200, volume, RSI, MACD, penanda sinyal, garis entry/stop/target), kartu peringatan bearish & valuasi, analisa opsi, dan tombol **Analisa sekarang**.
- **Refresh rekomendasi** per pasar yang berjalan di latar belakang.
- Waktu otomatis mengikuti zona waktu browser pengguna; tampilan responsif untuk ponsel; tema terang & gelap.
- Keamanan: login wajib, CSRF, cookie aman, CSP ketat, tanpa script pihak ketiga.

### Otomasi & notifikasi
- **Scheduler per pasar** berbasis kalender bursa (XNYS & XIDX): premarket, intraday opsional, postclose — cukup satu cron tiap 5 menit.
- **Bot Telegram**: ringkasan run, rekomendasi baru dengan tombol Approve/Reject, serta perintah `/status`, `/pending`, `/watchlist`, `/report`.

### Evaluasi
- **Backtest** setiap setup per pasar dengan biaya transaksi & slippage — memakai logika aturan yang sama persis dengan sinyal live.
- **Paper trading** otomatis untuk rekomendasi yang di-approve.
- **Laporan kinerja**: win rate, rata-rata R, expectancy, profit factor, max drawdown, dan perbandingan dengan indeks acuan (^GSPC/^IXIC untuk AS, ^JKSE untuk IDX).

## Cara Kerja

```mermaid
flowchart LR
    A[Kalender bursa<br/>XNYS / XIDX] --> B[Scheduler]
    B --> C[Market<br/>regime]
    C --> D[Trading<br/>setup & indikator]
    D --> E[News<br/>RSS & filing]
    E --> F[Portfolio<br/>eksposur]
    F --> G[Scoring]
    G --> H{Risk}
    H -- PASS --> I[PENDING]
    H -- BLOCK --> J[BLOCKED]
    I --> K[Owner Approval<br/>Dashboard / Telegram]
    K -- APPROVED --> L[Paper trading &<br/>laporan kinerja]
```

## Teknologi

| Area | Teknologi |
| --- | --- |
| Bahasa | Python 3.11+ |
| Backend & dashboard | FastAPI, Jinja2, Starlette sessions |
| Data & indikator | pandas, NumPy, PyArrow (cache Parquet) |
| Kalender bursa | exchange_calendars (XNYS, XIDX) |
| Database | MySQL 8 / MariaDB 10.11 via SQLAlchemy 2 & Alembic |
| Sumber data | yfinance, FRED (Federal Reserve Bank of St. Louis), Nasdaq Trader, SEC EDGAR, RSS (feedparser) |
| Chart | TradingView Lightweight Charts 5.3 (Apache-2.0, di-host sendiri) |
| CLI | Typer |
| Deploy | cPanel Setup Python App (Passenger / LiteSpeed) atau Docker Compose |
| Testing | pytest |

## Mulai Cepat

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env          # isi DATABASE_URL, kredensial dashboard, dll.
aldef db upgrade && aldef db check
aldef run --market IDX --job premarket
aldef analyze --ticker AAPL
aldef web                      # dashboard di http://127.0.0.1:8000
```

Panduan lengkap — konfigurasi, aturan risk, file data, jadwal, bot Telegram, deploy ke cPanel/Docker, backtest, dan pengujian — ada di **[docs/PANDUAN.md](docs/PANDUAN.md)**.

## Disclaimer

> **Alat bantu riset, bukan saran keuangan.** Semua sinyal dihasilkan oleh aturan tanpa AI dan memakai data gratis yang bisa telat, tidak lengkap, atau salah. Platform tidak mengeksekusi order dan tidak terhubung ke broker. Kinerja masa lalu (backtest maupun paper trading) tidak menjamin hasil di masa depan. Investasi saham mengandung risiko kehilangan modal — keputusan dan risikonya sepenuhnya di tangan pengguna.

## Kustomisasi

<p align="center">
  <strong>JIKA BERMINAT UNTUK KUSTOMISASI BISA MENGHUBUNGI DENI AFRIZAL</strong>
</p>

<p align="center">
  <a href="https://wa.me/628128968609" target="_blank">
    <img src="https://img.shields.io/badge/WhatsApp-Hubungi_Deni_Afrizal-25D366?style=for-the-badge&logo=whatsapp&logoColor=white" alt="Hubungi Deni Afrizal melalui WhatsApp">
  </a>
</p>

## Kontak

Punya kebutuhan platform riset pasar, dashboard trading, otomasi data keuangan, atau sistem digital lainnya? Kunjungi [aldeftech.com/contact](https://aldeftech.com/contact) untuk mendiskusikan kebutuhan Anda bersama Aldef Tech.

---

<p align="center">
  © Aldef Tech. Seluruh hak cipta dilindungi.
</p>
