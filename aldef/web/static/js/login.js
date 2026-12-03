// Halaman login: tombol mata (tampilkan/sembunyikan password), peringatan Caps Lock,
// dan status "memproses" saat submit. File terpisah karena CSP melarang script inline.
(function () {
  "use strict";

  function init() {
    var pw = document.getElementById("password");
    var eye = document.getElementById("toggle-password");
    var caps = document.getElementById("caps-warning");
    var form = document.getElementById("login-form");
    var btn = document.getElementById("login-submit");
    if (!pw) return;

    // Tombol mata hanya muncul bila JavaScript aktif (tanpa JS, field tetap password biasa).
    if (eye) {
      eye.hidden = false;
      eye.addEventListener("click", function () {
        var show = pw.type === "password";
        pw.type = show ? "text" : "password";
        eye.setAttribute("aria-pressed", show ? "true" : "false");
        var label = show ? "Sembunyikan password" : "Tampilkan password";
        eye.setAttribute("aria-label", label);
        eye.title = label;
        // kembalikan fokus ke field & kursor ke akhir teks
        pw.focus();
        try { var n = pw.value.length; pw.setSelectionRange(n, n); } catch (e) { /* abaikan */ }
      });
    }

    if (caps) {
      var onKey = function (ev) {
        if (typeof ev.getModifierState !== "function") return;
        caps.classList.toggle("show", ev.getModifierState("CapsLock"));
      };
      pw.addEventListener("keydown", onKey);
      pw.addEventListener("keyup", onKey);
      pw.addEventListener("blur", function () { caps.classList.remove("show"); });
    }

    if (form && btn) {
      form.addEventListener("submit", function (ev) {
        var user = document.getElementById("username");
        if ((user && !user.value.trim()) || !pw.value) {
          ev.preventDefault();
          (user && !user.value.trim() ? user : pw).focus();
          return;
        }
        // password disembunyikan lagi sebelum dikirim (tidak tersimpan sebagai teks di riwayat form)
        if (pw.type !== "password") {
          pw.type = "password";
          if (eye) { eye.setAttribute("aria-pressed", "false"); eye.setAttribute("aria-label", "Tampilkan password"); }
        }
        btn.classList.add("busy");
        btn.disabled = true;
        var label = btn.querySelector(".label");
        if (label) label.textContent = "Memproses…";
      });
      // tombol aktif kembali bila halaman dibuka lagi lewat tombol Back (bfcache)
      window.addEventListener("pageshow", function () {
        btn.classList.remove("busy");
        btn.disabled = false;
        var label = btn.querySelector(".label");
        if (label) label.textContent = "Masuk";
      });
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
