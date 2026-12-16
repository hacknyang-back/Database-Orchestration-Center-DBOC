/* Applied in <head> before first paint (external file: CSP forbids inline scripts).
   HADS theme switch (hn/js/hn-theme.js): <html data-theme="light|dark">; the choice persists under DBOC's existing key,
   so a theme picked before the HADS migration is kept. First visit follows the OS setting (HADS rule).
   Buttons carry data-hn-theme-toggle; app.js repaints their icon and label on the 'hn:theme' event. */
(function () {
  if (!window.HNTheme) { document.documentElement.setAttribute("data-theme", "dark"); return; }
  window.HNTheme.init({ key: "dboc_theme", labels: { dark: "다크 테마로 전환", light: "라이트 테마로 전환" } });
})();
