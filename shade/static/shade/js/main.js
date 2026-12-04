import { $, state } from "./config.js";
import { map } from "./mapview.js";
import { refresh, refreshSoon } from "./refresh.js";
import { loadDay } from "./day.js";
import { loadWeather } from "./weather.js";
import { findNearby } from "./nearby.js";
import { loadUser } from "./account.js";
import { stopPlacing } from "./spot-editor.js";
import { addStrollPoint } from "./strolls.js";

// Loaded for its own start-up code; nothing else needs to call into it
import "./pwa.js";

map.on("moveend", refreshSoon);
map.on("click", (e) => {
  if (state.drawing) {
    addStrollPoint(e.latlng);
    return;
  }
  if (state.placing) {
    const done = state.placing;
    stopPlacing();
    done(e.latlng);
    return;
  }
  if (Date.now() - (state.spotClickedAt || 0) < 100) return;   // that click opened a spot's popup
  state.pin = e.latlng;
  state.pinIsYou = false;
  findNearby();
});

$("date").value = state.date;
loadUser();
loadDay().then(() => { loadWeather(); refresh(); });
