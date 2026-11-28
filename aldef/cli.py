"""CLI `aldef`. Perintah analisa (run/analyze) ditambahkan di langkah berikutnya."""

from __future__ import annotations

from datetime import timedelta

import typer

from aldef.core.calendars import for_market
from aldef.core.config import MARKETS, load_config
from aldef.core.timeutil import fmt_display, utcnow

app = typer.Typer(help="Aldef Market Reader — rule-based, tanpa AI. Alat bantu riset, bukan saran keuangan.",
                  no_args_is_help=True)
db_app = typer.Typer(help="Database (MySQL) & migrasi")
app.add_typer(db_app, name="db")


@app.command("config-check")
def config_check():
    """Validasi semua file config."""
    cfg = load_config()
    typer.echo(f"Config OK (hash {cfg.config_hash})")
    for m in MARKETS:
        typer.echo(f"  {m}: {len(cfg.watchlist.for_market(m))} ticker watchlist, "
                   f"kalender {cfg.settings.markets[m].calendar}")


@app.command("calendar")
def calendar(market: str = typer.Option(..., "--market", "-m", help="NASDAQ | NYSE | IDX"),
             days: int = typer.Option(5, help="Jumlah sesi ke depan")):
    """Tampilkan sesi bursa berikutnya beserta jadwal job (dalam WIB)."""
    cfg = load_config()
    market = market.upper()
    cal = for_market(market, cfg.settings)
    tz = cfg.settings.app.display_timezone
    jobs = cfg.settings.jobs
    at = utcnow()
    typer.echo(f"{market} ({cal.code}) - sekarang {fmt_display(at, tz)}, "
               f"{'BUKA' if cal.is_open(at) else 'tutup'}")
    shown = 0
    while shown < days:
        st = cal.next_session(at)
        jt = cal.job_times(st.session, jobs.premarket.minutes_before_open, jobs.postclose.minutes_after_close)
        typer.echo(f"  {st.session}  open {fmt_display(st.open_utc, tz)}  close {fmt_display(st.close_utc, tz)}"
                   f"  | premarket {fmt_display(jt['premarket'], tz)}  postclose {fmt_display(jt['postclose'], tz)}")
        at = st.close_utc + timedelta(minutes=1)
        shown += 1


@db_app.command("upgrade")
def db_upgrade():
    """Jalankan migrasi skema ke versi terbaru."""
    from aldef.core.db import current_revision, make_engine, upgrade

    cfg = load_config()
    engine = make_engine(cfg.database_url())
    upgrade(engine)
    typer.echo(f"Skema database pada revisi {current_revision(engine)} ({engine.dialect.name})")


if __name__ == "__main__":
    app()
