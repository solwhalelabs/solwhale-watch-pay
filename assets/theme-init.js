/* Applies a saved light/dark choice before first paint (loaded in <head>, not deferred).
 * Without a saved choice, the CSS follows prefers-color-scheme. Stores only "light" or "dark". */
(function () {
  try {
    var t = localStorage.getItem("swl-theme");
    if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
  } catch (e) { /* storage blocked: follow the OS setting */ }
})();
