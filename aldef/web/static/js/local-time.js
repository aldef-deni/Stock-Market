/* Tampilkan semua waktu dashboard di zona waktu browser pengguna (atau WIB / UTC sesuai pilihan).
 * Server mengirim <time class="lt" datetime="...Z">teks WIB</time>; waktu disimpan UTC.
 * Zona waktu diambil dari pengaturan perangkat (Intl), tanpa izin lokasi/GPS. */
(function () {
  "use strict";
  var KEY = "aldef.tz";
  var browserTz = "UTC";
  try { browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"; } catch (e) { /* browser lama */ }
  var ID_LABEL = { "Asia/Jakarta": "WIB", "Asia/Pontianak": "WIB", "Asia/Makassar": "WITA", "Asia/Jayapura": "WIT" };

  function mode() { try { return localStorage.getItem(KEY) || "local"; } catch (e) { return "local"; } }
  function setMode(m) { try { localStorage.setItem(KEY, m); } catch (e) { /* storage diblokir */ } }
  function zone(m) { return m === "wib" ? "Asia/Jakarta" : (m === "utc" ? "UTC" : browserTz); }

  var cache = {};
  function formatter(tz) {
    if (!cache[tz]) {
      cache[tz] = new Intl.DateTimeFormat("id-ID", { timeZone: tz, day: "2-digit", month: "2-digit", year: "numeric",
        hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short" });
    }
    return cache[tz];
  }
  function fmt(d, tz) {
    var g = {};
    formatter(tz).formatToParts(d).forEach(function (p) { g[p.type] = p.value; });
    var label = ID_LABEL[tz] || (tz === "UTC" ? "UTC" : g.timeZoneName);
    return g.day + "-" + g.month + "-" + g.year + " " + g.hour + ":" + g.minute + " " + label;
  }

  function apply() {
    var m = mode(), tz = zone(m);
    var nodes = document.querySelectorAll("time.lt[datetime]");
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i], d = new Date(el.getAttribute("datetime"));
      if (isNaN(d.getTime())) continue;
      try {
        el.textContent = fmt(d, tz);
        el.title = "UTC " + d.toISOString().slice(0, 16).replace("T", " ") + " · " + fmt(d, "Asia/Jakarta");
      } catch (e) { /* zona tidak dikenal: biarkan teks WIB dari server */ }
    }
    var lbl = document.getElementById("tz-label");
    if (lbl) lbl.textContent = m === "local" ? browserTz : (m === "wib" ? "Asia/Jakarta" : "UTC");
    var sel = document.getElementById("tz-mode");
    if (sel) sel.value = m;
  }

  function init() {
    apply();
    var sel = document.getElementById("tz-mode");
    if (sel) sel.addEventListener("change", function () { setMode(sel.value); apply(); });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
