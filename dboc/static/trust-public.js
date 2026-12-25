/* /trust — the pre-login public summary. Reads only static/trust/security-trust.json (no API, no cookies) and draws it
   with the same renderer as the signed-in 제품 소개 page, so both always show the same record. */
import { loadTrust, renderTrust, bindTrust } from "/static/trust.js";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ICON = {
  dark: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  light: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
};
function paintTheme() {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light", word = next === "light" ? "라이트" : "다크";
  document.querySelectorAll("[data-theme-toggle]").forEach((b) => {
    b.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${ICON[next]}</svg><span>${word}</span>`;
    b.setAttribute("aria-label", `${word} 테마로 전환`); b.title = b.getAttribute("aria-label");
  });
}
/* the brightness chosen here is the one the console uses (same key); the design was already applied by hn-boot.js */
document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-theme-toggle]")) return;
  const t = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = t; paintTheme();
  try { localStorage.setItem("dboc_theme", t); } catch { /* blocked storage: for this page only */ }
});
paintTheme();

const box = document.getElementById("trustbox");
loadTrust().then((d) => {
  box.innerHTML = renderTrust(d, esc, { publicPage: true });
  bindTrust(box);
  document.title = `보안 검증 현황 — ${d.product} ${d.version}`;
}).catch((e) => {
  box.innerHTML = `<div class="callout bad"><b>보안 검증 기록을 표시하지 못했습니다.</b> ${esc(e.message || e)}</div>`;
});
