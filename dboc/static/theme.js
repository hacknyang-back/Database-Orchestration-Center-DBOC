/* Applied in <head> before first paint (external file: CSP forbids inline scripts).
   Choice persists in localStorage; default is the dark console. */
(function () {
  var t = null;
  try { t = localStorage.getItem("dboc_theme"); } catch (e) { /* storage blocked */ }
  if (t !== "light" && t !== "dark") t = "dark";
  document.documentElement.setAttribute("data-theme", t);
})();
