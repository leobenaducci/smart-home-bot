'use strict';
// Light, dark, or the phone's: chosen with the ☾ button in the header and kept
// on this device. Loaded in <head> without `defer` so the page never paints
// in the wrong one first. `?theme=dark` (or light) sets it too, which is how
// a caller that already knows -- the Alfred app's own screens -- can ask.
(function () {
  const KEY = 'devices-theme';
  const ORDER = ['auto', 'dark', 'light'];
  const GLYPH = { auto: '◐', dark: '☾', light: '☀' };
  const params = new URLSearchParams(location.search);
  const fromUrl = params.get('theme');
  // `?embed=1`: the page inside another screen (the app's Casa), which has
  // its own header and its own way between rooms and plan. Its theme is that
  // screen's and is not kept: the same storage serves the page in Alfred.
  const embedded = params.get('embed') === '1';
  if (embedded) document.documentElement.dataset.embed = '1';
  if (ORDER.includes(fromUrl) && !embedded) try { localStorage.setItem(KEY, fromUrl); } catch (e) {}
  const read = () => {
    if (embedded && ORDER.includes(fromUrl)) return fromUrl;
    try { return localStorage.getItem(KEY) || 'auto'; } catch (e) { return 'auto'; }
  };
  const apply = mode => {
    if (mode === 'auto') delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = mode;
  };
  apply(read());
  window.addEventListener('DOMContentLoaded', () => {
    const b = document.getElementById('theme-btn');
    if (!b) return;
    const paint = mode => {
      b.textContent = GLYPH[mode];
      const label = typeof t === 'function' ? t('devices.theme_' + mode) : mode;
      b.title = label; b.setAttribute('aria-label', label);
    };
    paint(read());
    // app.js calls this again once the catalogue has loaded.
    window.themePaint = () => paint(read());
    b.addEventListener('click', () => {
      const next = ORDER[(ORDER.indexOf(read()) + 1) % ORDER.length];
      try { localStorage.setItem(KEY, next); } catch (e) {}
      apply(next); paint(next);
    });
  });
})();
