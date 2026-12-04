/*
 * Small helpers with no side effects: times, numbers and text.
 */
export function formatDistance(metres) {
  return metres >= 1000 ? `${(metres / 1000).toFixed(1)}km` : `${Math.round(metres)}m`;
}

export function hhmm(minutes) {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}
export function isoToMinutes(iso) {
  return Number(iso.slice(11, 13)) * 60 + Number(iso.slice(14, 16));
}
export function nowMinutes() {
  const d = new Date();
  return d.getHours() * 60 + d.getMinutes();
}
export function todayISO() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
export function nextMidsummer() {
  const d = new Date();
  const thisYear = new Date(d.getFullYear(), 5, 21);
  return `${d > thisYear ? d.getFullYear() + 1 : d.getFullYear()}-06-21`;
}
export function compass(azimuth) {
  const names = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"];
  return names[Math.round(azimuth / 45) % 8];
}
export function roundTo(n, step) { return Math.round(n / step) * step; }
export function clamp(n, lo, hi) { return Math.min(hi, Math.max(lo, n)); }
export function debounce(fn, wait) {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), wait); };
}
export function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text;
  return div.innerHTML;
}
