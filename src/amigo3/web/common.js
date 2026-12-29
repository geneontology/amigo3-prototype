/* Helpers shared by every page script; each page loads this file first.
   Scripts take what they need with `const {esc} = AmigoCommon;`, so a file that
   still carries a local copy is unaffected. */
window.AmigoCommon = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  // `number` shows a missing value as NaN; `numberOrZero` shows it as 0.
  const number = n => Number(n).toLocaleString();
  const numberOrZero = n => Number(n || 0).toLocaleString();
  // Without `fallback` the error is the server's `detail`, as JSON when it is
  // not a string; with one it is `detail || fallback`. An error without a detail,
  // such as a proxy's HTML page, is reported by its status.
  async function fetchJSON(url, options = {}, fallback) {
    const response = await fetch(url, options);
    if (response.ok) return response.json();
    const text = await response.text();
    let detail;
    try { detail = JSON.parse(text)?.detail; } catch { /* Not JSON. */ }
    if (detail === undefined) throw new Error(`${fallback || 'The request failed'} (HTTP ${response.status})`);
    throw new Error(fallback === undefined ? (typeof detail === 'string' ? detail : JSON.stringify(detail)) : detail || fallback);
  }
  // GET, or POST `body` as JSON when one is given.
  function api(path, body, signal) {
    const options = body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {};
    if (signal) options.signal = signal;
    return fetchJSON(path, options);
  }
  // For one place on a page that shows responses: only the latest request may draw there.
  // `const begin = latestOnly()` once; `const current = begin()` before each request, then
  // after every wait, return without drawing unless `current()` is still true.
  function latestOnly() {
    let latest = 0;
    return () => { const request = ++latest; return () => request === latest; };
  }
  // The object URL is released a second later, once the browser has started the download.
  function download(blob, name) {
    const url = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = url; a.download = name; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return {esc, number, numberOrZero, fetchJSON, api, latestOnly, download};
})();
// "Skip to content" only moves the focus. Followed as a #fragment link it would add a
// history entry, which pages answer like any other: by reloading, returning to the first
// page of results or opening the default tab.
document.addEventListener('click', event => {
  const link = event.target.closest?.('.skip-link');
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const content = document.querySelector(link.hash);
  event.preventDefault();
  content.tabIndex = -1;
  content.addEventListener('blur', () => content.removeAttribute('tabindex'), {once: true});
  content.focus({preventScroll: true});
  content.scrollIntoView();
});
