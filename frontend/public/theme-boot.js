/* Sets theme, accent, density and text size on <html> before the first paint (no flash).
   External file on purpose: the CSP is script-src 'self', so an inline script is not allowed. Keep in sync with src/ui/appearance.ts. */
(function () {
  try {
    var d = document.documentElement, g = function (k, f) { var v = localStorage.getItem('eva_ui_' + k); return v || f; };
    var theme = g('theme', 'system');
    if (theme === 'system') theme = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
    d.setAttribute('data-theme', theme);
    d.setAttribute('data-accent', g('accent', 'default'));
    d.setAttribute('data-density', g('density', 'normal'));
    d.setAttribute('data-text', g('text', 'normal'));
  } catch (e) { document.documentElement.setAttribute('data-theme', 'dark'); }
})();
