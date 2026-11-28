/* Halaman Rekomendasi: pantau job Refresh (latar belakang) lalu muat ulang tabel saat selesai.
 * Polling /api/jobs tiap 4 detik, maksimal ±25 menit. Tanpa inline script (CSP). */
(function () {
  "use strict";
  var card = document.getElementById("refresh-card");
  if (!card) return;
  var list = document.getElementById("job-status");

  // cegah klik ganda pada tombol Refresh
  Array.prototype.forEach.call(document.querySelectorAll(".refresh-form"), function (f) {
    f.addEventListener("submit", function () {
      Array.prototype.forEach.call(document.querySelectorAll(".refresh-form button"), function (b) { b.disabled = true; });
      var b = f.querySelector("button"); if (b) b.textContent = "Memulai…";
    });
  });

  var ids = (card.dataset.jobs || "").split(",").filter(function (x) { return /^\d+$/.test(x); });
  if (!ids.length) return;
  var started = Date.now(), timer = null;

  function li(text, spin, cls) {
    var el = document.createElement("li");
    if (spin) { var s = document.createElement("span"); s.className = "spin"; el.appendChild(s); }
    var t = document.createElement("span"); t.textContent = text; if (cls) t.className = cls;
    el.appendChild(t);
    return el;
  }

  function poll() {
    fetch("/api/jobs?ids=" + ids.join(","), { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
      .then(function (d) {
        list.hidden = false;
        list.innerHTML = "";
        var running = 0, done = 0;
        d.jobs.forEach(function (j) {
          if (j.status === "running") {
            running++;
            var secs = Math.max(0, Math.round((Date.now() - new Date(j.started_at + (j.started_at.endsWith("Z") || j.started_at.indexOf("+") > 0 ? "" : "Z")).getTime()) / 1000));
            list.appendChild(li(j.market + ": sedang menganalisa watchlist… " + secs + " detik", true));
          } else if (j.status === "ok") {
            done++;
            list.appendChild(li(j.market + ": selesai — " + (j.recommendations || 0) + " rekomendasi pada run ini", false, "ok"));
          } else {
            list.appendChild(li(j.market + ": " + j.status + (j.error ? " — " + j.error : ""), false, "bad"));
          }
        });
        if (running === 0) {
          clearInterval(timer);
          if (done > 0) {
            list.appendChild(li("Memuat ulang tabel…", true));
            setTimeout(function () { window.location.href = "/recs?msg=" + encodeURIComponent("Rekomendasi diperbarui."); }, 1200);
          }
        } else if (Date.now() - started > 25 * 60 * 1000) {
          clearInterval(timer);
          list.appendChild(li("Belum selesai setelah 25 menit — cek menu Run & Job atau logs/refresh.log.", false, "bad"));
        }
      })
      .catch(function (e) { list.hidden = false; list.innerHTML = ""; list.appendChild(li("Status tidak bisa dibaca (" + e.message + ")", false, "bad")); });
  }
  poll();
  timer = setInterval(poll, 4000);
})();
