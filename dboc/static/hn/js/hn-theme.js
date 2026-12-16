/* HackNyang Admin Design System — theme switch helper (v1.0.0). Classic script (works from file://), no dependencies.
   <script src="js/hn-theme.js"></script> then HNTheme.init(); put data-hn-theme-toggle on any <button>.
   The theme lives in <html data-theme="light|dark">; the choice is stored in localStorage (key configurable); first visit follows the OS.
   Every toggle button gets a title + aria-label naming the action ("Switch to dark mode"), pass labels via HNTheme.init({labels:{dark:'…',light:'…'}}).
   A 'hn:theme' event fires on window after every change, so other widgets (charts) can redraw. Products with their own switch
   (LAC) just keep it and set the same attribute — this file is optional. */
(function (g) {
  'use strict';
  var opts = { key: 'hn.theme', labels: { dark: 'Switch to dark mode', light: 'Switch to light mode' } };
  var root = document.documentElement;
  function current() { return root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light'; }
  function paint() {
    var next = current() === 'dark' ? 'light' : 'dark', tip = next === 'dark' ? opts.labels.dark : opts.labels.light;
    var btns = document.querySelectorAll('[data-hn-theme-toggle]');
    for (var i = 0; i < btns.length; i++) { btns[i].title = tip; btns[i].setAttribute('aria-label', tip); }
  }
  function set(theme, store) {
    root.setAttribute('data-theme', theme);
    if (store !== false) { try { localStorage.setItem(opts.key, theme); } catch (e) { /* private mode: still works for this page */ } }
    paint();
    g.dispatchEvent(new Event('hn:theme'));
  }
  g.HNTheme = {
    current: current,
    set: set,
    toggle: function () { set(current() === 'dark' ? 'light' : 'dark'); },
    init: function (o) {
      if (o) { if (o.key) opts.key = o.key; if (o.labels) opts.labels = o.labels; }
      var saved = null; try { saved = localStorage.getItem(opts.key); } catch (e) { /* ignore */ }
      set(saved === 'dark' || saved === 'light' ? saved : (g.matchMedia && g.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'), false);
      document.addEventListener('click', function (e) { var b = e.target.closest && e.target.closest('[data-hn-theme-toggle]'); if (b) g.HNTheme.toggle(); });
    }
  };
})(window);
