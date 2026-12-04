/*
 * The day: the time slider (painted with that day's daylight), the date,
 * Now and Midsummer, and Play the day. Sunrise and sunset come from /api/sun/.
 */
import { $, PLAY_STEP_MIN, PLAY_TICK_MS, state } from "./config.js";
import { clamp, hhmm, isoToMinutes, nextMidsummer, nowMinutes, roundTo, todayISO } from "./helpers.js";
import { getJSON } from "./api.js";
import { showError } from "./ui.js";
import { refresh, refreshSoon } from "./refresh.js";
import { loadWeather } from "./weather.js";

export async function loadDay() {
  try {
    const sun = await getJSON(`/api/sun/?at=${state.date}T12:00`);
    const sunrise = isoToMinutes(sun.sunrise);
    const sunset = isoToMinutes(sun.sunset);
    const slider = $("time");
    slider.min = Math.max(0, roundTo(sunrise - 45, 5));
    slider.max = Math.min(1435, roundTo(sunset + 45, 5));
    state.minutes = clamp(state.minutes, +slider.min, +slider.max);
    slider.value = state.minutes;

    $("sunrise").textContent = `Sunrise ${sun.sunrise.slice(11, 16)}`;
    $("sunset").textContent = `Sunset ${sun.sunset.slice(11, 16)}`;
    paintDaylight(sunrise, sunset, +slider.min, +slider.max);
    showClock();
  } catch (err) {
    showError(err.message);
  }
}

function paintDaylight(sunrise, sunset, min, max) {
  // Night before sunrise, dawn into noon and back to dusk, night after sunset.
  const pct = (m) => (((m - min) / (max - min)) * 100).toFixed(1);
  const rise = pct(sunrise);
  const set = pct(sunset);
  const noon = pct((sunrise + sunset) / 2);
  $("time").style.setProperty(
    "--track",
    `linear-gradient(90deg, var(--night) 0%, var(--night) ${rise}%, var(--dawn) ${rise}%, ` +
      `var(--noon) ${noon}%, var(--dawn) ${set}%, var(--night) ${set}%, var(--night) 100%)`
  );
}

function showClock() {
  $("clock").textContent = hhmm(state.minutes);
  $("time").setAttribute("aria-valuetext", hhmm(state.minutes));
}

export function setDate(iso) {
  stopPlaying();
  state.date = iso;
  $("date").value = iso;
  loadDay().then(() => { loadWeather(); refresh(); });
}

// Each step waits until the map has finished redrawing before moving on.
// On a slower machine the day plays a little slower, but every step is shown,
// instead of each request being cancelled by the next one before it arrives.
async function togglePlay() {
  if (state.playing) return stopPlaying();
  const slider = $("time");
  if (state.minutes >= +slider.max) state.minutes = +slider.min;   // replay from dawn
  state.playing = true;
  $("play").setAttribute("aria-pressed", "true");
  $("play").textContent = "Pause";

  while (state.playing) {
    const started = performance.now();
    state.minutes = Math.min(state.minutes + PLAY_STEP_MIN, +slider.max);
    slider.value = state.minutes;
    showClock();
    await refresh();
    if (!state.playing) break;
    if (state.minutes >= +slider.max) { stopPlaying(); break; }
    const wait = PLAY_TICK_MS - (performance.now() - started);
    if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
  }
}

export function stopPlaying() {
  state.playing = false;
  $("play").setAttribute("aria-pressed", "false");
  $("play").textContent = "Play the day";
}

$("time").addEventListener("input", (e) => {
  stopPlaying();
  state.minutes = +e.target.value;
  showClock();
  refreshSoon();
});
$("date").addEventListener("change", (e) => { if (e.target.value) setDate(e.target.value); });
$("now").addEventListener("click", () => {
  state.minutes = roundTo(nowMinutes(), 5);
  setDate(todayISO());
});
$("midsummer").addEventListener("click", () => {
  state.minutes = 15 * 60;   // a sunny afternoon
  setDate(nextMidsummer());
});
$("play").addEventListener("click", togglePlay);
