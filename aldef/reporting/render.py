"""Laporan harian per pasar: Markdown + HTML (Jinja2). Waktu ditampilkan dalam WIB."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from aldef import __version__
from aldef.core.timeutil import fmt_display, iso_utc

TEMPLATES = Path(__file__).parent / "templates"
DISCLAIMER = ("Alat bantu riset, bukan saran keuangan. Semua sinyal dihasilkan oleh aturan "
              "(rule-based) tanpa AI; data gratis bisa telat atau salah. Keputusan akhir di tangan pemilik.")


def money(v, ccy: str | None = None) -> str:
    if v is None:
        return "-"
    if ccy == "IDR":
        return "Rp" + f"{v:,.0f}".replace(",", ".")
    if ccy == "USD":
        return f"${v:,.2f}"
    return f"{v:,.4f}".rstrip("0").rstrip(".")


def num(v, d: int = 2) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "ya" if v else "tidak"
    if isinstance(v, (int, float)):
        return f"{v:,.{d}f}"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(num(x, d) for x in v) + "]"
    return str(v)


def _env() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined,
                      autoescape=select_autoescape(enabled_extensions=("html.j2",), default=False),
                      trim_blocks=True, lstrip_blocks=True)
    env.filters.update(money=money, num=num, iso=iso_utc)
    return env


def build_context(run, cfg) -> dict:
    tz = cfg.settings.app.display_timezone
    wib = lambda dt: fmt_display(dt, tz)  # noqa: E731
    recs = []
    for t in run.tickers:
        r = t.recommendation
        if r is None:
            continue
        recs.append({
            "rec": r, "id": t.stored_id or r.id, "created": t.created, "ticker": t,
            "risk_failed": [x for x in r.risk_reasons if not x.passed],
            "risk_passed": [x for x in r.risk_reasons if x.passed],
            "news_sources": [s for s in r.sources if s.url],
        })
    order = {"BUY": 0, "SELL": 1, "WATCH": 2, "HOLD": 3}
    recs.sort(key=lambda x: (order[x["rec"].action.value], x["rec"].status.value != "PENDING",
                             -x["rec"].scores.total))
    data_issues = []
    for t in run.tickers:
        if t.error:
            data_issues.append({"ticker": t.ticker, "status": "error", "note": t.error})
        elif t.bars is not None and t.bars.freshness.value != "ok":
            data_issues.append({"ticker": t.ticker, "status": t.bars.freshness.value, "note": t.bars.note})
        if t.news is not None and t.news.errors:
            data_issues.append({"ticker": t.ticker, "status": "news", "note": "; ".join(t.news.errors)})
    if run.regime:
        for s in run.regime.sources:
            if s.note and not s.note.endswith(": ok") and ":" in s.note:
                data_issues.append({"ticker": s.note.split(":")[0], "status": s.note.split(":")[1].strip(),
                                    "note": "data makro/indeks"})
    if run.usdidr is not None and run.usdidr.freshness.value != "ok":
        data_issues.append({"ticker": "USDIDR", "status": run.usdidr.freshness.value,
                            "note": run.usdidr.source.note or ""})
    no_rec = [t for t in run.tickers if t.recommendation is None and t.exit is None and t.error is None]
    holds = [t for t in run.tickers if t.exit is not None and t.recommendation is None]
    order_b = {"BEARISH": 0, "WASPADA": 1}
    bearish = sorted([t.bearish for t in run.tickers if getattr(t, "bearish", None) is not None and t.bearish.is_warning],
                     key=lambda b: (order_b[b.level], -(b.score or 0), b.ticker))
    return {
        "bearish": bearish,
        "run": run, "cfg": cfg, "wib": wib, "recs": recs, "data_issues": data_issues, "no_rec": no_rec,
        "holds": holds, "disclaimer": DISCLAIMER, "version": __version__,
        "currency": cfg.settings.markets[run.market].currency,
        "positions": [pv for pv in (run.snapshot.positions if run.snapshot else [])
                      if pv.position.market == run.market],
    }


def render(run, cfg, fmt: str) -> str:
    return _env().get_template(f"daily.{fmt}.j2").render(**build_context(run, cfg))


def write_reports(run, cfg) -> list[Path]:
    from aldef.pipeline.runner import report_date

    out_dir = cfg.reports_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    d = report_date(run, cfg.settings.app.display_timezone)
    base = out_dir / f"{d.isoformat()}_{run.market}_{run.job}"
    paths = []
    for fmt in ("md", "html"):
        p = base.with_suffix(f".{fmt}")
        p.write_text(render(run, cfg, fmt), encoding="utf-8")
        paths.append(p)
    return paths
