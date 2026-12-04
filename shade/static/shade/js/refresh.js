/*
 * Redrawing the map for the chosen time and the visible area:
 * /api/shadows/ and /api/spots/sunny/, then everything that depends on them.
 */
import { $, state } from "./config.js";
import { compass, debounce } from "./helpers.js";
import { getJSON } from "./api.js";
import { atParam, currentBbox, map, shadowLayer } from "./mapview.js";
import { showError } from "./ui.js";
import { showWeather, thisHourWeather } from "./weather.js";
import { drawSpots } from "./spots.js";
import { findNearby } from "./nearby.js";
import { refreshStroll } from "./strolls.js";

let refreshController = null;

export async function refresh() {
  if (refreshController) refreshController.abort();   // drop out-of-date requests
  const controller = new AbortController();
  refreshController = controller;

  const query = `at=${encodeURIComponent(atParam())}&bbox=${currentBbox()}`;
  try {
    const [shadows, spots] = await Promise.all([
      getJSON(`/api/shadows/?${query}`, controller.signal),
      getJSON(`/api/spots/sunny/?${query}`, controller.signal),
    ]);
    drawShadows(shadows);
    state.lastSpots = spots;
    drawSpots();
    showSun(spots.sun, spots.summary);
    showError(null);
    if (state.pin) findNearby();
    refreshStroll();
  } catch (err) {
    if (err.name !== "AbortError") showError(err.message);
  }
}

export const refreshSoon = debounce(refresh, 150);

function drawShadows(collection) {
  shadowLayer.clearLayers();
  shadowLayer.addData(collection);
}

export function showSun(sun, summary) {
  $("map").classList.toggle("is-night", !sun.is_up);
  $("sun-line").textContent = sun.is_up
    ? `The sun is ${Math.round(sun.elevation)}° up, in the ${compass(sun.azimuth)}.`
    : "The sun is down, so everything is in shade.";
  // Sunny spots only get sun if the clouds let it through
  const hour = thisHourWeather();
  const cloudy = sun.is_up && hour && hour.sunshine_minutes < 15;
  $("summary").textContent = summary.total
    ? `${summary.in_sun} of ${summary.total} spots in the sun${cloudy && summary.in_sun ? ", if the clouds part" : ""}`
    : "No spots in this part of the map";
  showWeather(sun.is_up);
}
