/*
 * Sun reminders: "tell me when this spot gets sun" (/api/alerts/).
 */
import { $, state } from "./config.js";
import { todayISO } from "./helpers.js";
import { errorText, getJSON, send } from "./api.js";
import { map } from "./mapview.js";
import { setStatus, showError } from "./ui.js";
import { redrawPopup, showSpot } from "./spots.js";
import { openAuth } from "./account.js";

//
// A reminder is saved to your account (/api/alerts/) and lasts until you stop it.
// Each day the page asks /api/alerts/upcoming/ for the sunny windows of every spot
// you're watching, and sets a timer for 15 minutes before each one. When it fires,
// the phone shows a notification (through the service worker, which Android needs).
// This works while Sun Trap is open (in a tab or as the installed app); it doesn't
// wake a closed app.
//
// Windows where the forecast says no sunshine at all are skipped. Times are Dublin
// time, so this assumes the phone is set to Irish time.

const REMIND_BEFORE_MIN = 15;
const RELOAD_REMINDERS_MS = 30 * 60 * 1000;   // pick up a new day and fresher forecasts
let reminderTimers = [];

export function remindButtonHtml(feature) {
  if (!state.user.authenticated) {
    return `<button type="button" class="popup-remind" data-action="remind" data-id="${feature.id}">` +
      `Log in to get sun reminders</button>`;
  }
  const on = state.reminders.has(feature.id);
  return `<button type="button" class="popup-remind" data-action="remind" data-id="${feature.id}" aria-pressed="${on}">` +
    `${on ? "Reminders on · Stop" : "Remind me when it's sunny"}</button>`;
}

export async function toggleReminder(marker) {
  const feature = marker.feature;
  const name = feature.properties.name;
  if (!state.user.authenticated) {
    map.closePopup();
    // Logging in redraws the spots, so find this one again by its id afterwards
    openAuth("Log in to get sun reminders.", () => showSpot({ spot: feature.id, lon: 0, lat: 0, here: true }));
    return;
  }
  const reminderId = state.reminders.get(feature.id);
  let result;
  if (reminderId) {
    result = await send("DELETE", `/api/alerts/${reminderId}/`);
    if (result.ok) setStatus(`Reminders stopped for ${name}.`);
  } else {
    // Ask now, while it's a direct response to a tap (browsers require that)
    if ("Notification" in window && Notification.permission === "default") {
      await Notification.requestPermission();
    }
    result = await send("POST", "/api/alerts/", { spot: feature.id });
    if (result.ok) {
      setStatus(notificationsAllowed()
        ? `Reminders on for ${name}. You'll get a notification ${REMIND_BEFORE_MIN} minutes before it's sunny, while Sun Trap is open.`
        : `Reminders on for ${name}. Notifications are blocked, so reminders will only show here.`);
    }
  }
  if (!result.ok) { showError(errorText(result)); return; }
  await loadReminders();
  if (marker.getPopup()) redrawPopup(marker.getPopup(), feature);
}

export async function loadReminders() {
  reminderTimers.forEach(clearTimeout);
  reminderTimers = [];
  state.reminders.clear();
  const list = $("reminders-list");
  if (!state.user.authenticated) {
    $("reminders").hidden = true;
    list.replaceChildren();
    return;
  }
  let data;
  try {
    data = await getJSON(`/api/alerts/upcoming/?date=${todayISO()}`);
  } catch (err) {
    showError(err.message);
    return;
  }
  list.replaceChildren();
  $("reminders").hidden = data.alerts.length === 0;
  $("reminders-note").textContent = data.alerts.length && !notificationsAllowed()
    ? "Notifications are off for Sun Trap, so reminders only show here. You can allow them in your browser's site settings."
    : "";

  for (const alert of data.alerts) {
    state.reminders.set(alert.spot, alert.id);
    alert.windows.filter(sunExpected).forEach((w) => scheduleReminder(alert, w, data.date));

    const item = document.createElement("li");
    const open = document.createElement("button");
    open.type = "button";
    open.className = "link-btn";
    open.textContent = alert.spot_name;
    open.addEventListener("click", () => showSpot(alert));
    const next = document.createElement("span");
    next.className = "distance";
    next.textContent = nextSunText(alert.windows, data.date);
    const stop = document.createElement("button");
    stop.type = "button";
    stop.className = "link-btn danger";
    stop.textContent = "Stop";
    stop.setAttribute("aria-label", `Stop reminders for ${alert.spot_name}`);
    stop.addEventListener("click", async () => {
      const result = await send("DELETE", `/api/alerts/${alert.id}/`);
      if (!result.ok) { showError(errorText(result)); return; }
      setStatus(`Reminders stopped for ${alert.spot_name}.`);
      loadReminders();
    });
    const label = document.createElement("span");
    label.append(open, " ", next);
    item.append(label, stop);
    list.append(item);
  }
}

// Worth a reminder unless the forecast says there'll be no sunshine at all
function sunExpected(w) {
  return !w.weather || w.weather.sunshine_minutes > 0;
}

function windowStart(date, w) { return new Date(`${date}T${w.start}:00`); }
function windowEnd(date, w) { return new Date(`${date}T${w.end}:00`); }

function nextSunText(windows, date) {
  const now = new Date();
  const current = windows.find((w) => windowStart(date, w) <= now && now < windowEnd(date, w));
  if (current) return `sunny now until ${current.end}`;
  const next = windows.find((w) => windowStart(date, w) > now);
  if (!next) return "no more sun today";
  return `next sun ${next.start}${next.weather ? ` (${next.weather.sky.toLowerCase()})` : ""}`;
}

function scheduleReminder(alert, w, date) {
  const start = windowStart(date, w).getTime();
  const remindAt = start - REMIND_BEFORE_MIN * 60 * 1000;
  const now = Date.now();
  if (start <= now) return;                       // already started or over
  const tag = `sun-${alert.spot}-${date}-${w.start}`;
  const fire = () => notifySun(alert, w, tag);
  if (remindAt > now) reminderTimers.push(setTimeout(fire, remindAt - now));
  else fire();                                    // less than 15 minutes to go: remind now
}

function notificationsAllowed() {
  return "Notification" in window && Notification.permission === "granted";
}

async function notifySun(alert, w, tag) {
  // Each window is announced once, even if the page is reloaded
  const seen = JSON.parse(localStorage.getItem("suntrap-reminded") || "[]");
  if (seen.includes(tag)) return;
  localStorage.setItem("suntrap-reminded", JSON.stringify(seen.concat(tag).slice(-50)));

  const minutes = Math.max(1, Math.round((windowStart(todayISO(), w) - Date.now()) / 60000));
  const title = `☀️ Sun in ${minutes} minute${minutes === 1 ? "" : "s"}`;
  const sky = w.weather ? `, ${w.weather.sky.toLowerCase()}` : "";
  const body = `${alert.spot_name} is in the sun ${w.start}–${w.end}${sky}.`;
  setStatus(`${title}: ${body}`);
  if (!notificationsAllowed()) return;
  const options = { body, tag, icon: document.querySelector('link[rel="apple-touch-icon"]').href };
  const registration = "serviceWorker" in navigator ? await navigator.serviceWorker.getRegistration() : null;
  if (registration) registration.showNotification(title, options);   // phones need this way
  else new Notification(title, options);
}

setInterval(() => { if (state.user.authenticated) loadReminders(); }, RELOAD_REMINDERS_MS);
