/*
 * Spots on the map: the coloured dots, the category chips, and each spot's popup
 * with its sun times for the day (/api/spots/{id}/sun-times/).
 */
import { CATEGORY_NAMES, reducedMotion, state } from "./config.js";
import { escapeHtml, hhmm, todayISO } from "./helpers.js";
import { getJSON } from "./api.js";
import { map, spotLayer } from "./mapview.js";
import { setStatus } from "./ui.js";
import { deleteSpot, openSpotDialog } from "./spot-editor.js";
import { remindButtonHtml, toggleReminder } from "./reminders.js";

export function drawSpots() {
  spotLayer.clearLayers();
  state.markers.clear();
  if (!state.lastSpots) return;

  for (const feature of state.lastSpots.features) {
    const p = feature.properties;
    if (!state.categories.has(p.category)) continue;

    const [lon, lat] = feature.geometry.coordinates;
    const marker = L.circleMarker([lat, lon], {
      radius: p.category === "bench" ? 4 : 7,
      weight: 1.5,
      color: p.in_sun ? "#8a6200" : "#4b5868",
      fillColor: p.in_sun ? "#f2b705" : "#93a1b3",
      fillOpacity: 0.95,
    }).bindPopup(popupHtml(feature));

    marker.feature = feature;
    // Clicks on a dot also reach the map underneath. Note the time so the map
    // knows this click was meant for the spot, not for dropping a pin.
    marker.on("click", () => { state.spotClickedAt = Date.now(); });
    marker.addTo(spotLayer);
    state.markers.set(feature.id, marker);
  }

  // Asked to show a spot that wasn't on the map yet (see showSpot)
  const waiting = state.markers.get(state.openSpotAfterDraw);
  if (waiting) {
    state.openSpotAfterDraw = null;
    waiting.openPopup();
  }
}

const LOADING_TIMES = `<div class="popup-times"><p class="popup-times-note">Working out the sun times…</p></div>`;

function popupHtml(feature, timesHtml = LOADING_TIMES) {
  const p = feature.properties;
  const sunText = p.in_sun ? "In the sun" : "In the shade";
  let html =
    `<p class="popup-name">${escapeHtml(p.name)}</p>` +
    `<p class="popup-meta">${CATEGORY_NAMES[p.category] || p.category}</p>` +
    `<p class="popup-sun ${p.in_sun ? "is-sunny" : "is-shaded"}">${sunText} at ${hhmm(state.minutes)}</p>`;
  if (p.description && p.description !== "Imported from OpenStreetMap") {
    html += `<p class="popup-desc">${escapeHtml(p.description)}</p>`;
  }
  html += timesHtml;
  html += remindButtonHtml(feature);
  html += `<p class="popup-by">${p.created_by ? `Added by ${escapeHtml(p.created_by)}` : "From OpenStreetMap"}</p>`;
  if (canEdit(p)) {
    html +=
      `<div class="popup-actions">` +
      `<button type="button" data-action="edit" data-id="${feature.id}">Edit</button>` +
      `<button type="button" data-action="delete" data-id="${feature.id}" class="danger">Delete</button>` +
      `</div>`;
  }
  return html;
}

// Mirrors the API's rule: you can change your own spots; admins can change any.
function canEdit(p) {
  return state.user.authenticated && (state.user.is_staff || p.created_by === state.user.username);
}

document.querySelectorAll(".chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    const category = chip.dataset.category;
    const on = !state.categories.has(category);
    on ? state.categories.add(category) : state.categories.delete(category);
    chip.setAttribute("aria-pressed", String(on));
    drawSpots();
  });
});

// Edit and Delete buttons live inside popups, so wire them up when a popup opens.
map.on("popupopen", (e) => {
  // While placing a spot or drawing a route, clicks are for the map, not for popups.
  if (state.drawing || state.placing) { map.closePopup(); return; }
  wirePopup(e.popup.getElement());
  const marker = e.popup._source;   // the spot marker this popup belongs to
  if (marker && marker.feature && state.markers.get(marker.feature.id) === marker) {
    loadSunTimes(e.popup, marker.feature);
  }
});

function wirePopup(node) {
  node.querySelectorAll("[data-action]").forEach((button) => {
    const marker = state.markers.get(Number(button.dataset.id));
    if (!marker) return;
    if (button.dataset.action === "remind") {
      button.addEventListener("click", () => toggleReminder(marker));
      return;
    }
    button.addEventListener("click", () => {
      map.closePopup();
      if (button.dataset.action === "edit") openSpotDialog(marker.feature);
      else deleteSpot(marker.feature);
    });
  });
}

// Answers are kept per spot, day and position, so reopening a popup is instant
// and moving a spot fetches fresh times.
const sunTimesCache = new Map();
const SKY_ICONS = { "Clear skies": "☀️", "Partly cloudy": "⛅", "Mostly cloudy": "🌥️", "Overcast": "☁️" };

function sunTimesKey(feature) {
  const [lon, lat] = feature.geometry.coordinates;
  return `${feature.id}|${state.date}|${lon},${lat}`;
}

async function loadSunTimes(popup, feature) {
  const key = sunTimesKey(feature);
  try {
    if (!sunTimesCache.has(key)) {
      sunTimesCache.set(key, await getJSON(`/api/spots/${feature.id}/sun-times/?date=${state.date}`));
    }
  } catch (err) {
    sunTimesCache.delete(key);
    if (popup.isOpen()) {
      popup.setContent(popupHtml(feature,
        `<div class="popup-times"><p class="popup-times-note">Couldn't work out the sun times.</p></div>`));
      wirePopup(popup.getElement());
    }
    return;
  }
  redrawPopup(popup, feature);
}

// Rebuild an open popup (after its sun times arrive, or a reminder is turned on or off)
export function redrawPopup(popup, feature) {
  if (!popup.isOpen()) return;   // closed while we waited
  const times = sunTimesCache.get(sunTimesKey(feature));
  popup.setContent(popupHtml(feature, times ? sunTimesHtml(times) : LOADING_TIMES));
  wirePopup(popup.getElement());   // new content, so the buttons need wiring again
}

function sunTimesHtml(data) {
  const title = data.date === todayISO()
    ? "Sun today"
    : `Sun on ${new Date(`${data.date}T12:00`).toLocaleDateString("en-IE", { day: "numeric", month: "short" })}`;
  let html = `<div class="popup-times"><p class="popup-times-title">${title}</p>`;
  if (!data.windows.length) {
    html += `<p class="popup-times-note">No direct sun on this day.</p>`;
  } else {
    html += `<ul class="popup-times-list">`;
    for (const w of data.windows) {
      const sky = w.weather
        ? `<span class="popup-times-sky"><span aria-hidden="true">${SKY_ICONS[w.weather.sky] || ""}</span> ${w.weather.sky}</span>`
        : "";
      html += `<li><span class="popup-times-range">${w.start}–${w.end}</span>${sky}</li>`;
    }
    html += `</ul>`;
    if (!data.weather_available) html += `<p class="popup-times-note">No cloud forecast for this day yet.</p>`;
  }
  return html + `</div>`;
}

// Fly to a spot and open its popup. If it isn't on the map yet (off-screen), its
// popup opens when the map next draws the spots there (see the end of drawSpots).
// { here: true } means "it's already on the map, just open it when it's redrawn".
export function showSpot({ spot, lon, lat, here }) {
  state.openSpotAfterDraw = spot;
  const marker = state.markers.get(spot);
  if (here) { if (marker) { state.openSpotAfterDraw = null; marker.openPopup(); } return; }
  const target = L.latLng(lat, lon);
  if (map.getCenter().distanceTo(target) < 5 && map.getZoom() === 18) {
    // Already there, so the map won't move or redraw: open it now
    state.openSpotAfterDraw = null;
    if (marker) marker.openPopup();
    else setStatus("That spot is hidden by the filters above.");
    return;
  }
  if (reducedMotion) map.setView(target, 18);
  else map.flyTo(target, 18, { duration: 0.6 });
}
