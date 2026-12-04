/*
 * Sunny Stroll: walking directions that prefer the sun (/api/routes/), how sunny a
 * route is (/api/strolls/check/), and your saved strolls (/api/strolls/).
 */
import { $, reducedMotion, state } from "./config.js";
import { formatDistance, hhmm } from "./helpers.js";
import { errorText, getJSON, send } from "./api.js";
import { atParam, map, strollLayer } from "./mapview.js";
import { setStatus, showError } from "./ui.js";
import { stopPlaying } from "./day.js";
import { openAuth } from "./account.js";
import { stopPlacing } from "./spot-editor.js";

//
// Click a start, any stops, and a destination. pgRouting finds two routes
// along real streets: the quickest, and the sunniest for the chosen time.
// state.stroll is either
//   { kind: "planned", waypoints, mode, results: { quickest, sunniest } }  or
//   { kind: "saved", path, name, result }                                  (a saved stroll, fixed path)

let routeRequest = 0;   // lets us ignore answers to out-of-date requests

function startDrawing() {
  stopPlaying();
  stopPlacing();
  clearStroll();
  map.closePopup();
  state.drawing = [];
  map.doubleClickZoom.disable();   // so quick clicks add points instead of zooming
  $("map").classList.add("is-placing");
  $("drawing").hidden = false;
  updateDrawing();
}

export function addStrollPoint(latlng) {
  if (state.drawing.length >= 10) return;
  state.drawing.push(latlng);
  updateDrawing();
}

async function updateDrawing() {
  const points = state.drawing;
  $("drawing-text").textContent =
    points.length === 0 ? "Click where you'll start walking."
    : points.length === 1 ? "Now click where you're going."
    : `${points.length - 2 === 0 ? "Add stops" : `${points.length - 2} stop${points.length > 3 ? "s" : ""}. Add more`} or finish.`;
  $("drawing-finish").disabled = points.length < 2;
  $("drawing-undo").disabled = points.length === 0;

  strollLayer.clearLayers();
  drawWaypoints(points);
  if (points.length < 2) return;

  // Live preview along real streets while you click
  const request = ++routeRequest;
  const waypoints = points.map((p) => [p.lng, p.lat]);
  try {
    const data = await fetchRoute(waypoints, "quickest");
    if (request !== routeRequest || !state.drawing) return;
    const line = data.route.coordinates.map(([lon, lat]) => [lat, lon]);
    L.polyline(line, { color: "#2f3b44", weight: 4, dashArray: "6 6", interactive: false }).addTo(strollLayer);
    showError(null);
  } catch (err) {
    if (request === routeRequest) showError(err.message);
  }
}

function drawWaypoints(points) {
  points.forEach((p, i) => {
    const isEnd = i === 0 || i === points.length - 1;
    L.circleMarker(p, {
      radius: isEnd ? 7 : 5, weight: 3, color: "#2f3b44",
      fillColor: i === 0 ? "#f2b705" : "#fff", fillOpacity: 1, interactive: false,
    }).addTo(strollLayer);
  });
}

export function stopDrawing() {
  state.drawing = null;
  routeRequest++;
  map.doubleClickZoom.enable();
  $("map").classList.remove("is-placing");
  $("drawing").hidden = true;
}

function finishDrawing() {
  const points = state.drawing;
  if (!points || points.length < 2) return;
  stopDrawing();
  state.stroll = {
    kind: "planned",
    waypoints: points.map((p) => [+p.lng.toFixed(6), +p.lat.toFixed(6)]),
    mode: "sunniest",
    results: {},
  };
  $("stroll-name").value = "";
  $("stroll-save").hidden = false;
  $("route-modes").hidden = false;
  planRoutes();
}

// POST /api/routes/: the waypoints go as a GeoJSON MultiPoint in the body,
// the same way strolls/check/ takes its LineString.
async function fetchRoute(waypoints, mode) {
  const result = await send("POST", `/api/routes/?at=${encodeURIComponent(atParam())}`, {
    waypoints: { type: "MultiPoint", coordinates: waypoints },
    mode,
  });
  if (!result.ok) throw new Error(errorText(result));
  return result.data;
}

// Ask for both routes at once so the card can compare them.
async function planRoutes() {
  const stroll = state.stroll;
  const request = ++routeRequest;
  try {
    const [quickest, sunniest] = await Promise.all([
      fetchRoute(stroll.waypoints, "quickest"),
      fetchRoute(stroll.waypoints, "sunniest"),
    ]);
    if (request !== routeRequest || state.stroll !== stroll) return;
    stroll.results = { quickest, sunniest };
    showError(null);
    drawStroll();
  } catch (err) {
    if (request === routeRequest) showError(err.message);
  }
}

// A saved stroll keeps its exact path; only the sunshine is recalculated.
async function checkStroll() {
  const stroll = state.stroll;
  const result = await send(
    "POST",
    `/api/strolls/check/?at=${encodeURIComponent(atParam())}`,
    { path: { type: "LineString", coordinates: stroll.path } }
  );
  if (state.stroll !== stroll) return;   // cleared or replaced while we waited
  if (!result.ok) {
    showError(errorText(result));
    clearStroll();
    return;
  }
  stroll.result = result.data;
  drawStroll();
}

function currentResult() {
  const s = state.stroll;
  return s.kind === "planned" ? s.results[s.mode] : s.result;
}

function currentPath() {
  const s = state.stroll;
  return s.kind === "planned" ? s.results[s.mode].route.coordinates : s.path;
}

function drawRoute(coordinates, shadedGeometry) {
  const line = coordinates.map(([lon, lat]) => [lat, lon]);
  // A dark edge under a yellow line, then the shaded stretches drawn over it in the shadow colour.
  L.polyline(line, { color: "#2f3b44", weight: 9, opacity: 0.55, interactive: false }).addTo(strollLayer);
  L.polyline(line, { color: "#f2b705", weight: 5, interactive: false }).addTo(strollLayer);
  if (shadedGeometry) {
    L.geoJSON(shadedGeometry, { style: { color: "#2e3a66", weight: 5 }, interactive: false }).addTo(strollLayer);
  }
}

function drawStroll() {
  const s = state.stroll;
  const data = currentResult();
  if (!data) return;
  strollLayer.clearLayers();

  if (s.kind === "planned") {
    // The route you didn't pick, faint, for comparison
    const other = s.results[s.mode === "sunniest" ? "quickest" : "sunniest"];
    if (other) {
      const line = other.route.coordinates.map(([lon, lat]) => [lat, lon]);
      L.polyline(line, { color: "#5b6872", weight: 4, opacity: 0.6, dashArray: "2 8", interactive: false }).addTo(strollLayer);
    }
  }
  drawRoute(currentPath(), data.shaded_geometry);
  if (s.kind === "planned") drawWaypoints(s.waypoints.map(([lon, lat]) => L.latLng(lat, lon)));

  $("stroll").hidden = false;
  $("stroll-percent").textContent = `${data.sunny_percent}%`;
  $("stroll-bar-fill").style.width = `${data.sunny_percent}%`;
  $("stroll-detail").textContent = data.sun.is_up
    ? `${formatDistance(data.length_m)} walk at ${hhmm(state.minutes)}: ` +
      `${formatDistance(data.sunny_m)} in the sun, ${formatDistance(data.shaded_m)} in shade.`
    : `${formatDistance(data.length_m)} walk. The sun is down at ${hhmm(state.minutes)}.`;

  if (s.kind === "planned") {
    for (const mode of ["sunniest", "quickest"]) {
      const r = s.results[mode];
      $(`meta-${mode}`).textContent = r ? `${formatDistance(r.length_m)}, ${r.sunny_percent}% sun` : "";
    }
    document.querySelectorAll(".route-mode").forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.mode === s.mode)));
  }
}

function clearStroll() {
  state.stroll = null;
  routeRequest++;
  strollLayer.clearLayers();
  $("stroll").hidden = true;
}

async function saveStroll() {
  if (!state.stroll || !currentResult()) return;
  const name = $("stroll-name").value.trim() || `Stroll on ${state.date}`;
  const result = await send("POST", "/api/strolls/", {
    type: "Feature",
    geometry: { type: "LineString", coordinates: currentPath() },
    properties: { name },
  });
  if (!result.ok) {
    showError(errorText(result));
    return;
  }
  $("stroll-save").hidden = true;
  $("stroll-name").value = name;
  setStatus(`Saved ${name}.`);
  loadSavedStrolls();
}

function openSavedStroll(feature) {
  stopDrawing();
  state.stroll = { kind: "saved", path: feature.geometry.coordinates, name: feature.properties.name, result: null };
  $("stroll-save").hidden = true;      // already saved
  $("route-modes").hidden = true;      // a saved stroll is one fixed path
  checkStroll();
  const bounds = L.latLngBounds(feature.geometry.coordinates.map(([lon, lat]) => [lat, lon]));
  map.fitBounds(bounds, { padding: [60, 60], animate: !reducedMotion });
}

export async function loadSavedStrolls() {
  const list = $("saved-list");
  if (!state.user.authenticated) {
    $("saved").hidden = true;
    list.replaceChildren();
    return;
  }
  let data;
  try {
    data = await getJSON("/api/strolls/");
  } catch (err) {
    showError(err.message);
    return;
  }
  list.replaceChildren();
  $("saved").hidden = data.features.length === 0;
  for (const f of data.features) {
    const item = document.createElement("li");
    const open = document.createElement("button");
    open.type = "button";
    open.className = "link-btn";
    open.textContent = f.properties.name;
    open.addEventListener("click", () => openSavedStroll(f));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "link-btn danger";
    remove.textContent = "Delete";
    remove.setAttribute("aria-label", `Delete ${f.properties.name}`);
    remove.addEventListener("click", async () => {
      if (!window.confirm(`Delete ${f.properties.name}? This can't be undone.`)) return;
      const result = await send("DELETE", `/api/strolls/${f.id}/`);
      if (!result.ok) { showError(errorText(result)); return; }
      setStatus(`Deleted ${f.properties.name}.`);
      loadSavedStrolls();
    });
    const meta = document.createElement("span");
    meta.className = "distance";
    meta.textContent = formatDistance(f.properties.length_m);
    const left = document.createElement("span");
    left.append(open, " ", meta);
    item.append(left, remove);
    list.append(item);
  }
}

export function refreshStroll() {
  if (!state.stroll) return;
  if (state.stroll.kind === "planned") planRoutes();
  else checkStroll();
}

$("plan-stroll").addEventListener("click", startDrawing);
$("drawing-finish").addEventListener("click", finishDrawing);
$("drawing-undo").addEventListener("click", () => { state.drawing.pop(); updateDrawing(); });
$("drawing-cancel").addEventListener("click", () => { stopDrawing(); strollLayer.clearLayers(); showError(null); });
$("stroll-clear").addEventListener("click", clearStroll);
document.querySelectorAll(".route-mode").forEach((button) => {
  button.addEventListener("click", () => {
    if (!state.stroll || state.stroll.kind !== "planned") return;
    state.stroll.mode = button.dataset.mode;
    drawStroll();
  });
});
$("stroll-save").addEventListener("submit", (e) => {
  e.preventDefault();
  if (state.user.authenticated) saveStroll();
  else openAuth("Log in to save your stroll.", saveStroll);
});
document.addEventListener("keydown", (e) => {
  if (!state.drawing) return;
  if (e.key === "Escape") { stopDrawing(); strollLayer.clearLayers(); }
  if (e.key === "Enter") finishDrawing();
});
