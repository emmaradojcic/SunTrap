/*
 * Nearest sunshine to a pin (/api/spots/nearest-sunny/), the walking area around
 * it (/api/spots/within-walk/), and Sun near me, which puts the pin where the phone is.
 */
import { $, DATA_AREA, NEARBY_RADIUS_M, reducedMotion, state } from "./config.js";
import { hhmm, nowMinutes, roundTo, todayISO } from "./helpers.js";
import { getJSON } from "./api.js";
import { atParam, map, pinLayer, walkLayer } from "./mapview.js";
import { showError } from "./ui.js";
import { setDate } from "./day.js";

let nearbyRequest = 0;   // only the newest answer is shown (see findNearby)

export async function findNearby() {
  if (!state.pin) return;
  const request = ++nearbyRequest;
  const pin = state.pin;
  const { lat, lng } = pin;
  const url =
    `/api/spots/nearest-sunny/?lat=${lat.toFixed(6)}&lon=${lng.toFixed(6)}` +
    `&radius=${NEARBY_RADIUS_M}&limit=5&at=${encodeURIComponent(atParam())}`;
  try {
    const result = await getJSON(url);
    // The pin may have moved or been cleared while this was loading: drawing an
    // old answer would put lines on the map pointing at nothing.
    if (request !== nearbyRequest || state.pin !== pin) return;
    showNearby(result.features);
  } catch (err) {
    if (request === nearbyRequest) showError(err.message);
  }
  if (state.walkMinutes) findWalkArea();
}

let walkRequest = 0;

async function findWalkArea() {
  if (!state.pin || !state.walkMinutes) return;
  const request = ++walkRequest;
  const { lat, lng } = state.pin;
  const url =
    `/api/spots/within-walk/?lat=${lat.toFixed(6)}&lon=${lng.toFixed(6)}` +
    `&minutes=${state.walkMinutes}&at=${encodeURIComponent(atParam())}`;
  $("walk-summary").hidden = false;
  $("walk-summary").textContent = "Working out where you can walk…";
  try {
    const result = await getJSON(url);
    if (request !== walkRequest) return;   // the pin or the time changed while we waited
    walkLayer.clearLayers();
    L.geoJSON(result.area, {
      interactive: false,
      style: { color: "#8a6200", weight: 2, dashArray: "6 4", fillColor: "#f2b705", fillOpacity: 0.12 },
    }).addTo(walkLayer);
    const { total, in_sun } = result.summary;
    $("walk-summary").textContent = total
      ? `${in_sun} of ${total} spots within a ${result.minutes}-minute walk are in the sun.`
      : `No spots within a ${result.minutes}-minute walk.`;
  } catch (err) {
    if (request !== walkRequest) return;
    clearWalkArea();
    showError(err.message);
  }
}

function clearWalkArea() {
  walkRequest++;
  walkLayer.clearLayers();
  $("walk-summary").hidden = true;
}

function showNearby(features) {
  pinLayer.clearLayers();
  const here = state.pin;
  if (state.pinIsYou) {
    // A blue "you are here" dot, with a faint circle showing how accurate the GPS fix is
    if (state.pinAccuracy > 15) {
      L.circle(here, { radius: state.pinAccuracy, weight: 1, color: "#1a73e8", fillOpacity: 0.08, interactive: false })
        .addTo(pinLayer);
    }
    L.circleMarker(here, { radius: 8, weight: 3, color: "#fff", fillColor: "#1a73e8", fillOpacity: 1 })
      .bindTooltip("You are here")
      .addTo(pinLayer);
  } else {
    L.circleMarker(here, { radius: 9, weight: 3, color: "#2e3a66", fillColor: "#fff", fillOpacity: 1 })
      .addTo(pinLayer);
  }

  const list = $("nearby-list");
  list.replaceChildren();
  $("clear-pin").hidden = false;
  $("walk-row").hidden = false;

  if (!features.length) {
    $("nearby-hint").textContent = `No sunny spots within ${NEARBY_RADIUS_M}m at ${hhmm(state.minutes)}.`;
    return;
  }
  $("nearby-hint").textContent = state.pinIsYou ? "Nearest sunshine to you:" : "Nearest sunshine to your pin:";

  for (const f of features) {
    const [lon, lat] = f.geometry.coordinates;
    L.polyline([here, [lat, lon]], { color: "#2e3a66", weight: 2, dashArray: "4 6", interactive: false })
      .addTo(pinLayer);

    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = f.properties.name;
    button.addEventListener("click", () => {
      const view = () => { const m = state.markers.get(f.id); if (m) m.openPopup(); };
      if (reducedMotion) { map.setView([lat, lon], 18); view(); }
      else { map.once("moveend", view); map.flyTo([lat, lon], 18, { duration: 0.6 }); }
    });
    const distance = document.createElement("span");
    distance.className = "distance";
    distance.textContent = `${f.properties.distance_m}m`;
    item.append(button, distance);
    list.append(item);
  }
}

function clearPin() {
  nearbyRequest++;   // ignore any answer still on its way
  state.pin = null;
  state.pinIsYou = false;
  pinLayer.clearLayers();
  $("nearby-list").replaceChildren();
  $("nearby-hint").textContent = "Tap the map, or use Sun near me, to find the nearest sunshine.";
  $("clear-pin").hidden = true;
  $("walk-row").hidden = true;
  clearWalkArea();
}

// Browsers only share the location on HTTPS pages (and localhost), and always ask first.
const locateBtn = $("locate");
if (!("geolocation" in navigator)) locateBtn.hidden = true;

function locateMe() {
  showError(null);
  locateBtn.setAttribute("aria-busy", "true");
  locateBtn.textContent = "Finding you…";
  navigator.geolocation.getCurrentPosition(foundMe, notFound, {
    enableHighAccuracy: true,   // use GPS, not just Wi-Fi, when the phone has it
    timeout: 15000,             // give up after 15 seconds
    maximumAge: 60000,          // a fix from the last minute is fine
  });
}

function doneLocating() {
  locateBtn.removeAttribute("aria-busy");
  locateBtn.textContent = "Sun near me";
}

function foundMe(position) {
  doneLocating();
  const here = L.latLng(position.coords.latitude, position.coords.longitude);
  if (!DATA_AREA.contains(here)) {
    const km = (map.distance(here, DATA_AREA.getCenter()) / 1000).toFixed(1);
    showError(`You're ${km} km from Dublin city centre. Sun Trap only covers the city centre, so tap the map to pick a spot there instead.`);
    return;
  }
  state.pin = here;
  state.pinIsYou = true;
  state.pinAccuracy = position.coords.accuracy;
  if (reducedMotion) map.setView(here, 17);
  else map.flyTo(here, 17, { duration: 0.8 });
  // "Near me" means right now: jump the clock to now. Redrawing the map for the new
  // time also finds the nearest sunshine, because there's a pin.
  state.minutes = roundTo(nowMinutes(), 5);
  setDate(todayISO());
}

function notFound(error) {
  doneLocating();
  const reasons = {
    1: "Location is blocked for Sun Trap. Allow it in your browser's site settings, or tap the map instead.",
    2: "Your location isn't available right now. Tap the map instead.",
    3: "Finding your location took too long. Try again, or tap the map instead.",
  };
  showError(reasons[error.code] || "Couldn't find your location. Tap the map instead.");
}

locateBtn.addEventListener("click", locateMe);

$("clear-pin").addEventListener("click", clearPin);
$("walk-minutes").addEventListener("change", (e) => {
  state.walkMinutes = +e.target.value;
  if (state.walkMinutes) findWalkArea();
  else clearWalkArea();
});
