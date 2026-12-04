/*
 * Settings, the shared state of the page, and the $ shortcut.
 *
 * `state` is the one object every module reads and changes: the chosen date and
 * time, what's on the map, who's logged in, and what the user is in the middle of.
 */
import { nowMinutes, roundTo, todayISO } from "./helpers.js";

export const START_VIEW = { center: [53.3425, -6.259], zoom: 16 };
export const DATA_AREA = L.latLngBounds([53.336, -6.27], [53.349, -6.248]);
export const MAX_BBOX_DEG = 0.095;      // the API rejects areas larger than 0.1°
export const NEARBY_RADIUS_M = 800;
export const PLAY_STEP_MIN = 10;
export const PLAY_TICK_MS = 700;
export const CATEGORY_NAMES = {
  beer_garden: "Beer garden",
  terrace: "Café terrace",
  park: "Park",
  bench: "Bench",
};
export const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export const state = {
  date: todayISO(),
  minutes: roundTo(nowMinutes(), 5),
  categories: new Set(Object.keys(CATEGORY_NAMES)),
  lastSpots: null,
  reminders: new Map(), // spot id -> reminder id, for the spots you're watching
  openSpotAfterDraw: null,   // a spot whose popup should open once the map has drawn it
  weather: null,       // the chosen day's forecast from /api/weather/ (null until it arrives)
  markers: new Map(),
  pin: null,
  pinIsYou: false,     // true when the pin came from "Sun near me" (the phone's location)
  pinAccuracy: 0,      // how sure the phone is of that location, in metres
  playing: false,
  user: { authenticated: false, username: null, is_staff: false },
  placing: null,       // function to call with the clicked location while placing a spot
  draft: null,         // the spot being added or edited: { id, latlng }
  drawing: null,       // points clicked so far while drawing a stroll, or null
  stroll: null,        // the current route, planned or saved (see Sunny Stroll below)
  walkMinutes: 0,      // walking area around the pin: 0 (off), 5, 10 or 15 minutes
};

export const $ = (id) => document.getElementById(id);
