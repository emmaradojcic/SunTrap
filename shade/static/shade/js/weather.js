/*
 * Will the clouds let the sun through? The day's forecast from /api/weather/,
 * shown as a line under the sun and a strip of hourly cloud under the slider.
 */
import { $, state } from "./config.js";
import { getJSON } from "./api.js";
import { map } from "./mapview.js";
import { showSun } from "./refresh.js";

// Fetched once per date; moving the slider just looks up the right hour.
export async function loadWeather() {
  const date = state.date;
  state.weather = null;
  $("cloud-strip").hidden = true;
  $("weather-line").hidden = true;
  try {
    const weather = await getJSON(`/api/weather/?at=${date}T12:00`);
    if (date !== state.date) return;   // the date changed while we waited
    state.weather = weather;
    paintClouds();
    if (state.lastSpots) showSun(state.lastSpots.sun, state.lastSpots.summary);
  } catch (err) {
    // The weather is extra information: without it the map still works
    console.warn("No weather:", err.message);
  }
}

export function thisHourWeather() {
  if (!state.weather || !state.weather.available) return null;
  const hour = Math.floor(state.minutes / 60);
  return state.weather.hours.find((h) => h.hour === hour) || null;
}

export function showWeather(sunIsUp) {
  const line = $("weather-line");
  if (!state.weather) { line.hidden = true; return; }
  line.hidden = false;
  if (!state.weather.available) {
    line.textContent = `${state.weather.message} The map shows a clear sky.`;
    return;
  }
  const h = thisHourWeather();
  if (!h) { line.hidden = true; return; }
  let text = `${h.sky} (${h.cloud_cover}% cloud)`;
  if (sunIsUp) {
    if (h.sunshine_minutes >= 45) text += ", so expect sunshine.";
    else if (h.sunshine_minutes >= 15) text += `, about ${h.sunshine_minutes} minutes of sunshine this hour.`;
    else text += ", so little direct sun this hour.";
  } else {
    text += ".";
  }
  line.textContent = text;
}

// One block per hour under the slider, from sunny yellow (clear) to grey (overcast)
function paintClouds() {
  const strip = $("cloud-strip");
  strip.replaceChildren();
  if (!state.weather || !state.weather.available) { strip.hidden = true; return; }
  const slider = $("time");
  const min = +slider.min;
  const max = +slider.max;
  const pct = (m) => (((m - min) / (max - min)) * 100).toFixed(2);
  for (const h of state.weather.hours) {
    const start = Math.max(h.hour * 60, min);
    const end = Math.min(h.hour * 60 + 60, max);
    if (end <= start) continue;   // outside the slider's range
    const block = document.createElement("span");
    block.style.left = `${pct(start)}%`;
    block.style.width = `${pct(end) - pct(start)}%`;
    block.style.background = `color-mix(in srgb, var(--mist) ${h.cloud_cover}%, var(--noon))`;
    block.title = `${String(h.hour).padStart(2, "0")}:00 · ${h.cloud_cover}% cloud`;
    strip.append(block);
  }
  strip.hidden = false;
}
