// "New section: Summaries" card. Shown once per device until closed (X, "later", the backdrop or Esc).
// Following the link also counts as seen, so it doesn't come back after login.
(function () {
  var promo = document.querySelector("[data-promo]");
  if (!promo) return;
  var KEY = "hnu-board:promo-closed";
  try {
    if (localStorage.getItem(KEY) === promo.dataset.promo) { promo.remove(); return; }
  } catch (e) {}

  function remember() {
    try { localStorage.setItem(KEY, promo.dataset.promo); } catch (e) {}
  }
  function close() {
    remember();
    promo.remove();
    document.removeEventListener("keydown", onKey);
  }
  function onKey(event) { if (event.key === "Escape") close(); }

  promo.querySelectorAll("[data-promo-close]").forEach(function (el) { el.addEventListener("click", close); });
  promo.querySelector(".promo__cta").addEventListener("click", remember);
  document.addEventListener("keydown", onKey);

  // A short delay so the page shows first, then the card slides in.
  setTimeout(function () {
    promo.hidden = false;
    promo.querySelector(".promo__cta").focus({ preventScroll: true });
  }, 600);
})();
