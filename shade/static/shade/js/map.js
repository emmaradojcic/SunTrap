/*
 * Sun Trap map.
 *
 * Everything on the map comes from the REST API:
 *   /api/sun/                  sunrise and sunset, for the slider's range
 *   /api/shadows/              building shadows for the current view and time
 *   /api/spots/sunny/          spots in the current view, each in sun or shade
 *   /api/spots/nearest-sunny/  closest sunny spots to a tapped point
 */
(function () {
  "use strict";

  // ---------- Settings ----------

  const START_VIEW = { center: [53.3425, -6.259], zoom: 16 };
  const DATA_AREA = L.latLngBounds([53.336, -6.27], [53.349, -6.248]);
  const MAX_BBOX_DEG = 0.095;      // the API rejects areas larger than 0.1°
  const NEARBY_RADIUS_M = 800;
  const PLAY_STEP_MIN = 10;
  const PLAY_TICK_MS = 700;
  const CATEGORY_NAMES = {
    beer_garden: "Beer garden",
    terrace: "Café terrace",
    park: "Park",
    bench: "Bench",
  };
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const state = {
    date: todayISO(),
    minutes: roundTo(nowMinutes(), 5),
    categories: new Set(Object.keys(CATEGORY_NAMES)),
    lastSpots: null,
    markers: new Map(),
    pin: null,
    playTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  // ---------- Map and layers ----------

  const map = L.map("map", {
    preferCanvas: true,              // canvas draws thousands of shadows far faster than SVG
    minZoom: 14,
    maxBounds: DATA_AREA.pad(1),
    zoomControl: false,
  }).setView(START_VIEW.center, START_VIEW.zoom);

  L.control.zoom({ position: "topright" }).addTo(map);

  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    // OpenStreetMap's tile servers refuse requests that don't say which site
    // they come from. Django's security settings hide that by default, so we
    // send the site's address (just the origin, never the full page URL).
    referrerPolicy: "strict-origin-when-cross-origin",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);

  // Shadows get their own layer. Each shadow is drawn solid, and the whole
  // layer is made see-through, so overlapping shadows show as one even shade
  // instead of stacking up darker where they overlap.
  map.createPane("shadows");
  map.getPane("shadows").style.zIndex = 350;      // above the map tiles, below the spots
  map.getPane("shadows").style.opacity = "0.38";

  const shadowLayer = L.geoJSON(null, {
    pane: "shadows",
    renderer: L.canvas({ pane: "shadows" }),
    interactive: false,
    style: { stroke: false, fillColor: "#2e3a66", fillOpacity: 1 },
  }).addTo(map);

  const spotLayer = L.layerGroup().addTo(map);
  const pinLayer = L.layerGroup().addTo(map);

  // ---------- Talking to the API ----------

  let refreshController = null;

  async function getJSON(url, signal) {
    const response = await fetch(url, { signal, headers: { Accept: "application/json" } });
    if (!response.ok) {
      let message = `The server returned an error (${response.status}).`;
      try {
        const body = await response.json();
        const first = Object.values(body)[0];
        message = Array.isArray(first) ? first[0] : first || message;
      } catch (_) { /* not JSON: keep the generic message */ }
      throw new Error(message);
    }
    return response.json();
  }

  function atParam() {
    return `${state.date}T${hhmm(state.minutes)}`;
  }

  function currentBbox() {
    // The visible area, trimmed around the centre if it's larger than the API allows.
    const bounds = map.getBounds();
    const centre = bounds.getCenter();
    const halfW = Math.min(bounds.getEast() - bounds.getWest(), MAX_BBOX_DEG) / 2;
    const halfH = Math.min(bounds.getNorth() - bounds.getSouth(), MAX_BBOX_DEG) / 2;
    return [centre.lng - halfW, centre.lat - halfH, centre.lng + halfW, centre.lat + halfH]
      .map((n) => n.toFixed(5))
      .join(",");
  }

  async function refresh() {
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
    } catch (err) {
      if (err.name !== "AbortError") showError(err.message);
    }
  }

  const refreshSoon = debounce(refresh, 150);

  // ---------- Drawing ----------

  function drawShadows(collection) {
    shadowLayer.clearLayers();
    shadowLayer.addData(collection);
  }

  function drawSpots() {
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
      }).bindPopup(popupHtml(p));

      marker.addTo(spotLayer);
      state.markers.set(feature.id, marker);
    }
  }

  function popupHtml(p) {
    const sunText = p.in_sun ? "In the sun" : "In the shade";
    return (
      `<p class="popup-name">${escapeHtml(p.name)}</p>` +
      `<p class="popup-meta">${CATEGORY_NAMES[p.category] || p.category}</p>` +
      `<p class="popup-sun ${p.in_sun ? "is-sunny" : "is-shaded"}">${sunText} at ${hhmm(state.minutes)}</p>`
    );
  }

  function showSun(sun, summary) {
    $("map").classList.toggle("is-night", !sun.is_up);
    $("sun-line").textContent = sun.is_up
      ? `The sun is ${Math.round(sun.elevation)}° up, in the ${compass(sun.azimuth)}.`
      : "The sun is down, so everything is in shade.";
    $("summary").textContent = summary.total
      ? `${summary.in_sun} of ${summary.total} spots in the sun`
      : "No spots in this part of the map";
  }

  function showError(message) {
    const box = $("error");
    box.hidden = !message;
    box.textContent = message || "";
  }

  // ---------- The day: slider, date and play ----------

  async function loadDay() {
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

  function setDate(iso) {
    stopPlaying();
    state.date = iso;
    $("date").value = iso;
    loadDay().then(refresh);
  }

  function togglePlay() {
    if (state.playTimer) return stopPlaying();
    const slider = $("time");
    if (state.minutes >= +slider.max) state.minutes = +slider.min;   // replay from dawn
    $("play").setAttribute("aria-pressed", "true");
    $("play").textContent = "Pause";
    state.playTimer = setInterval(() => {
      state.minutes = Math.min(state.minutes + PLAY_STEP_MIN, +slider.max);
      slider.value = state.minutes;
      showClock();
      refresh();
      if (state.minutes >= +slider.max) stopPlaying();
    }, PLAY_TICK_MS);
  }

  function stopPlaying() {
    clearInterval(state.playTimer);
    state.playTimer = null;
    $("play").setAttribute("aria-pressed", "false");
    $("play").textContent = "Play the day";
  }

  // ---------- Nearest sunshine to a pin ----------

  async function findNearby() {
    const { lat, lng } = state.pin;
    const url =
      `/api/spots/nearest-sunny/?lat=${lat.toFixed(6)}&lon=${lng.toFixed(6)}` +
      `&radius=${NEARBY_RADIUS_M}&limit=5&at=${encodeURIComponent(atParam())}`;
    try {
      const result = await getJSON(url);
      showNearby(result.features);
    } catch (err) {
      showError(err.message);
    }
  }

  function showNearby(features) {
    pinLayer.clearLayers();
    const here = state.pin;
    L.circleMarker(here, { radius: 9, weight: 3, color: "#2e3a66", fillColor: "#fff", fillOpacity: 1 })
      .addTo(pinLayer);

    const list = $("nearby-list");
    list.replaceChildren();
    $("clear-pin").hidden = false;

    if (!features.length) {
      $("nearby-hint").textContent = `No sunny spots within ${NEARBY_RADIUS_M}m at ${hhmm(state.minutes)}.`;
      return;
    }
    $("nearby-hint").textContent = "Nearest sunshine to your pin:";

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
    state.pin = null;
    pinLayer.clearLayers();
    $("nearby-list").replaceChildren();
    $("nearby-hint").textContent = "Tap the map to find the nearest sunshine.";
    $("clear-pin").hidden = true;
  }

  // ---------- Events ----------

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
  $("clear-pin").addEventListener("click", clearPin);

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const category = chip.dataset.category;
      const on = !state.categories.has(category);
      on ? state.categories.add(category) : state.categories.delete(category);
      chip.setAttribute("aria-pressed", String(on));
      drawSpots();
    });
  });

  map.on("moveend", refreshSoon);
  map.on("click", (e) => {
    state.pin = e.latlng;
    findNearby();
  });

  // ---------- Small helpers ----------

  function hhmm(minutes) {
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
  }
  function isoToMinutes(iso) {
    return Number(iso.slice(11, 13)) * 60 + Number(iso.slice(14, 16));
  }
  function nowMinutes() {
    const d = new Date();
    return d.getHours() * 60 + d.getMinutes();
  }
  function todayISO() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }
  function nextMidsummer() {
    const d = new Date();
    const thisYear = new Date(d.getFullYear(), 5, 21);
    return `${d > thisYear ? d.getFullYear() + 1 : d.getFullYear()}-06-21`;
  }
  function compass(azimuth) {
    const names = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"];
    return names[Math.round(azimuth / 45) % 8];
  }
  function roundTo(n, step) { return Math.round(n / step) * step; }
  function clamp(n, lo, hi) { return Math.min(hi, Math.max(lo, n)); }
  function debounce(fn, wait) {
    let timer;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), wait); };
  }
  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text;
    return div.innerHTML;
  }

  // ---------- Start ----------

  $("date").value = state.date;
  loadDay().then(refresh);
})();