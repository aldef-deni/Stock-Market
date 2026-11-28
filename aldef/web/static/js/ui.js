/* UI umum dashboard: tabel bertumpuk di ponsel (label kolom per sel) & menu ponsel.
 * Tabel ber-class "stack": setiap <td> diberi data-label dari judul kolom (<th>) baris pertama,
 * lalu CSS (layar ≤ 700px) menampilkan tiap baris sebagai kartu. Tanpa JS: tabel tetap bisa digeser. */
(function () {
  "use strict";
  function stack(table) {
    var head = table.querySelector("tr");
    if (!head) return;
    var labels = Array.prototype.map.call(head.querySelectorAll("th"), function (th) { return th.textContent.trim(); });
    if (!labels.length) return;
    Array.prototype.forEach.call(table.querySelectorAll("tr"), function (tr) {
      Array.prototype.forEach.call(tr.querySelectorAll("td"), function (td, i) {
        if (!td.hasAttribute("data-label")) td.setAttribute("data-label", labels[i] || "");
      });
    });
    table.classList.add("js-stack");
  }
  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("table.stack"), stack);
    // tutup menu ponsel saat klik di luar panel
    var menu = document.querySelector("details.mnav");
    if (menu) document.addEventListener("click", function (e) { if (menu.open && !menu.contains(e.target)) menu.open = false; });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
