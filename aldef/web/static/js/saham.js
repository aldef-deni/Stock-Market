/* Halaman detail saham — chart interaktif (TradingView Lightweight Charts v5, di-host sendiri).
 * Panel: 0 = candlestick + EMA + volume, 1 = RSI(14), 2 = MACD(12,26,9).
 * Data dari /api/saham/<ticker>/chart (same-origin, butuh login). Tanpa inline script (CSP). */
(function () {
  "use strict";
  // Tombol "Analisa sekarang": cegah klik ganda & beri tahu bahwa proses sedang berjalan.
  var fa = document.getElementById("form-analisa");
  if (fa) fa.addEventListener("submit", function () {
    var b = document.getElementById("btn-analisa");
    if (b) { b.disabled = true; b.textContent = "Menganalisa… (±10–20 detik)"; }
  });
  var res = document.getElementById("hasil-analisa");
  if (res && res.scrollIntoView) res.scrollIntoView({ behavior: "smooth", block: "start" });

  var el = document.getElementById("lwc");
  if (!el) return;
  var msg = document.getElementById("chart-msg");
  var legend = document.getElementById("legend");
  var LWC = window.LightweightCharts;
  if (!LWC) { msg.textContent = "Library chart gagal dimuat."; return; }

  var currency = el.dataset.currency || "USD";
  var nf = new Intl.NumberFormat("id-ID", currency === "IDR"
    ? { maximumFractionDigits: 0 } : { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  var nf2 = new Intl.NumberFormat("id-ID", { maximumFractionDigits: 2 });
  var nfc = new Intl.NumberFormat("id-ID", { notation: "compact", maximumFractionDigits: 2 });
  function price(v) { return v == null ? "-" : nf.format(v); }

  var STORE = "aldef.chart.prefs";
  var prefs = { range: "1T", ema20: true, ema50: true, ema200: true, recs: true, paper: true, bt: false, levels: true };
  try { Object.assign(prefs, JSON.parse(localStorage.getItem(STORE) || "{}")); } catch (e) { /* storage diblokir */ }
  function save() { try { localStorage.setItem(STORE, JSON.stringify(prefs)); } catch (e) { /* abaikan */ } }

  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function theme() {
    return { bg: css("--panel") || "#fff", fg: css("--fg") || "#1b2230", muted: css("--muted") || "#5d6878",
             line: css("--line") || "#e2e6ec", up: css("--ok") || "#127a3e", down: css("--bad") || "#b3261e",
             acc: css("--acc") || "#1f5fbf", warn: css("--warn") || "#8a5a00" };
  }
  var EMA = { ema20: "#f0a020", ema50: "#3d8bfd", ema200: "#b26bff" };

  fetch(el.dataset.src, { credentials: "same-origin", headers: { Accept: "application/json" } })
    .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    .then(build)
    .catch(function (err) { msg.textContent = "Chart tidak bisa dimuat (" + err.message + ")."; });

  function build(d) {
    if (!d.candles || !d.candles.length) { msg.textContent = "Tidak ada data harga (" + (d.note || d.freshness) + ")."; return; }
    msg.remove();
    var t = theme();
    var dec = d.price_decimals;
    var chart = LWC.createChart(el, {
      autoSize: true,
      layout: { background: { type: "solid", color: t.bg }, textColor: t.muted, attributionLogo: true,
                fontFamily: "system-ui, -apple-system, 'Segoe UI', sans-serif" },
      grid: { vertLines: { color: t.line }, horzLines: { color: t.line } },
      rightPriceScale: { borderColor: t.line },
      timeScale: { borderColor: t.line, rightOffset: 6, barSpacing: 7 },
      crosshair: { mode: LWC.CrosshairMode.Normal },
      localization: { locale: "id-ID", priceFormatter: function (p) { return nf.format(p); } }
    });

    var candles = chart.addSeries(LWC.CandlestickSeries, {
      upColor: t.up, downColor: t.down, wickUpColor: t.up, wickDownColor: t.down, borderVisible: false,
      priceFormat: { type: "price", precision: dec, minMove: dec ? Math.pow(10, -dec) : 1 }
    }, 0);
    candles.setData(d.candles);

    var volume = chart.addSeries(LWC.HistogramSeries, {
      priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false
    }, 0);
    chart.priceScale("vol", 0).applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    function volData(th) {
      return d.volume.map(function (v) {
        return { time: v.time, value: v.value, color: (v.up ? th.up : th.down) + "55" };
      });
    }
    volume.setData(volData(t));

    var emaSeries = {};
    ["ema20", "ema50", "ema200"].forEach(function (k) {
      emaSeries[k] = chart.addSeries(LWC.LineSeries, { color: EMA[k], lineWidth: k === "ema200" ? 2 : 1,
        priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, visible: prefs[k] }, 0);
      emaSeries[k].setData(d[k]);
    });

    var rsi = chart.addSeries(LWC.LineSeries, { color: t.acc, lineWidth: 1, priceLineVisible: false,
      priceFormat: { type: "price", precision: 1, minMove: 0.1 } }, 1);
    rsi.setData(d.rsi);
    [70, 30].forEach(function (lvl) {
      rsi.createPriceLine({ price: lvl, color: t.muted, lineWidth: 1, lineStyle: LWC.LineStyle.Dashed,
                            axisLabelVisible: true, title: "" });
    });

    var hist = chart.addSeries(LWC.HistogramSeries, { priceLineVisible: false, lastValueVisible: false,
      priceFormat: { type: "price", precision: 3, minMove: 0.001 } }, 2);
    function histData(th) {
      return d.macd_hist.map(function (p) { return { time: p.time, value: p.value, color: (p.value >= 0 ? th.up : th.down) + "99" }; });
    }
    hist.setData(histData(t));
    var macd = chart.addSeries(LWC.LineSeries, { color: t.acc, lineWidth: 1, priceLineVisible: false, lastValueVisible: false }, 2);
    macd.setData(d.macd);
    var signal = chart.addSeries(LWC.LineSeries, { color: EMA.ema20, lineWidth: 1, priceLineVisible: false, lastValueVisible: false }, 2);
    signal.setData(d.macd_signal);

    var panes = chart.panes();
    if (panes.length === 3) { panes[0].setStretchFactor(3.2); panes[1].setStretchFactor(0.9); panes[2].setStretchFactor(0.9); }

    // --- marker: dipaskan ke bar yang ada (keputusan di akhir pekan → sesi berikutnya) ---------
    var times = d.candles.map(function (c) { return c.time; });
    function snap(day) {
      var lo = 0, hi = times.length - 1;
      if (day > times[hi]) return times[hi];
      while (lo < hi) { var mid = (lo + hi) >> 1; if (times[mid] < day) lo = mid + 1; else hi = mid; }
      return times[lo];
    }
    var markerApi = LWC.createSeriesMarkers(candles, []);
    function rColor(r, th) { return r == null ? th.muted : (r > 0 ? th.up : th.down); }
    function markers(th) {
      var out = [];
      d.markers.forEach(function (m) {
        var tm = snap(m.time);
        if (m.kind === "rec" && prefs.recs) {
          var blocked = m.status === "BLOCKED";
          var col = blocked ? th.muted : (m.action === "SELL" ? th.down : (m.action === "WATCH" ? th.warn : th.up));
          out.push({ time: tm, position: m.action === "SELL" ? "aboveBar" : "belowBar",
                     shape: m.action === "SELL" ? "arrowDown" : (m.action === "WATCH" ? "circle" : "arrowUp"),
                     color: col, text: m.action + (blocked ? " ⛔" : (m.status === "APPROVED" ? " ✓" : "")) });
        } else if (m.kind === "paper_entry" && prefs.paper) {
          out.push({ time: tm, position: "belowBar", shape: "arrowUp", color: th.acc, text: "Paper" });
        } else if (m.kind === "paper_exit" && prefs.paper) {
          out.push({ time: tm, position: "aboveBar", shape: "circle", color: rColor(m.r, th), text: m.text });
        } else if (m.kind === "bt_entry" && prefs.bt) {
          out.push({ time: tm, position: "belowBar", shape: "arrowUp", color: th.acc, size: 0.6 });
        } else if (m.kind === "bt_exit" && prefs.bt) {
          out.push({ time: tm, position: "aboveBar", shape: "circle", color: rColor(m.r, th), size: 0.6, text: m.text });
        }
      });
      out.sort(function (a, b) { return a.time < b.time ? -1 : a.time > b.time ? 1 : 0; });
      return out;
    }
    markerApi.setMarkers(markers(t));

    var priceLines = [];
    function drawLevels(th) {
      priceLines.forEach(function (pl) { candles.removePriceLine(pl); });
      priceLines = [];
      if (!prefs.levels) return;
      d.levels.forEach(function (l) {
        priceLines.push(candles.createPriceLine({ price: l.price, lineWidth: 1, axisLabelVisible: true, title: l.title,
          lineStyle: l.kind === "entry" ? LWC.LineStyle.Solid : LWC.LineStyle.Dashed,
          color: l.kind === "stop" ? th.down : (l.kind === "target" ? th.up : th.acc) }));
      });
    }
    drawLevels(t);

    // --- legenda crosshair ------------------------------------------------------------------
    var byTime = {};
    d.candles.forEach(function (c, i) { byTime[c.time] = i; });
    function lineAt(series, tm) { var arr = d[series]; for (var i = arr.length - 1; i >= 0; i--) { if (arr[i].time <= tm) return arr[i].value; } return null; }
    function showLegend(tm) {
      var i = byTime[tm]; if (i == null) i = d.candles.length - 1;
      var c = d.candles[i], prev = i > 0 ? d.candles[i - 1].close : null, th = theme();
      var chg = prev ? (c.close / prev - 1) * 100 : null;
      var col = chg == null ? th.fg : (chg >= 0 ? th.up : th.down);
      legend.innerHTML = "";
      function add(label, val, color) {
        var s = document.createElement("span");
        var b = document.createElement("b"); b.textContent = label + " ";
        s.appendChild(b); s.appendChild(document.createTextNode(val));
        if (color) s.style.color = color;
        legend.appendChild(s);
      }
      add(c.time, "");
      add("O", price(c.open)); add("H", price(c.high)); add("L", price(c.low)); add("C", price(c.close), col);
      if (chg != null) add("", (chg >= 0 ? "+" : "") + nf2.format(chg) + "%", col);
      add("Vol", nfc.format(d.volume[i].value));
      ["ema20", "ema50", "ema200"].forEach(function (k) { if (prefs[k]) add(k.toUpperCase(), price(lineAt(k, c.time)), EMA[k]); });
      var r = lineAt("rsi", c.time); if (r != null) add("RSI", nf2.format(r));
    }
    chart.subscribeCrosshairMove(function (p) { showLegend(p && p.time ? p.time : null); });
    showLegend(null);

    // --- rentang waktu ----------------------------------------------------------------------
    function setRange(code) {
      var last = new Date(times[times.length - 1] + "T00:00:00Z"), from = new Date(last);
      var months = { "1B": 1, "3B": 3, "6B": 6, "1T": 12, "3T": 36, "5T": 60 }[code];
      if (code === "YTD") from = new Date(Date.UTC(last.getUTCFullYear(), 0, 1));
      else if (months) from.setUTCMonth(from.getUTCMonth() - months);
      var f = from.toISOString().slice(0, 10);
      if (f < times[0]) chart.timeScale().fitContent();
      else chart.timeScale().setVisibleRange({ from: f, to: times[times.length - 1] });
      prefs.range = code; save();
      document.querySelectorAll("#ranges button").forEach(function (b) { b.classList.toggle("on", b.dataset.range === code); });
    }
    document.querySelectorAll("#ranges button").forEach(function (b) {
      b.addEventListener("click", function () { setRange(b.dataset.range); });
    });
    setRange(prefs.range);

    // --- toggle -------------------------------------------------------------------------------
    document.querySelectorAll("#toggles input").forEach(function (inp) {
      var k = inp.dataset.t; inp.checked = !!prefs[k];
      inp.addEventListener("change", function () {
        prefs[k] = inp.checked; save();
        if (emaSeries[k]) emaSeries[k].applyOptions({ visible: inp.checked });
        else if (k === "levels") drawLevels(theme());
        else markerApi.setMarkers(markers(theme()));
        showLegend(null);
      });
    });

    // --- ikut tema terang/gelap sistem ---------------------------------------------------------
    var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    function retheme() {
      var th = theme();
      chart.applyOptions({ layout: { background: { type: "solid", color: th.bg }, textColor: th.muted },
        grid: { vertLines: { color: th.line }, horzLines: { color: th.line } },
        rightPriceScale: { borderColor: th.line }, timeScale: { borderColor: th.line } });
      candles.applyOptions({ upColor: th.up, downColor: th.down, wickUpColor: th.up, wickDownColor: th.down });
      volume.setData(volData(th)); hist.setData(histData(th));
      rsi.applyOptions({ color: th.acc }); macd.applyOptions({ color: th.acc });
      markerApi.setMarkers(markers(th)); drawLevels(th); showLegend(null);
    }
    if (mq && mq.addEventListener) mq.addEventListener("change", retheme);
  }
})();
