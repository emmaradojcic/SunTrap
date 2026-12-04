/*
 * Sun Trap map.
 *
 * Everything on the map comes from the REST API:
 *   /api/sun/                  sunrise and sunset, for the slider's range
 *   /api/weather/              the day's cloud and sunshine forecast, hour by hour
 *   /api/shadows/              building shadows for the current view and time
 *   /api/spots/sunny/          spots in the current view, each in sun or shade
 *   /api/spots/nearest-sunny/  closest sunny spots to a tapped point
 *   /api/spots/within-walk/    the area you can walk to in a few minutes, and its spots
 *   /api/spots/{id}/sun-times/ when a spot is in the sun on the chosen day (in its popup)
 *   /api/spots/                add, edit and delete your own spots
 *   /api/routes/               walking directions along real streets, quickest or sunniest (POST)
 *   /api/strolls/check/        how much of a saved route is in the sun
 *   /api/strolls/              save, list and delete your strolls
 *   /api/alerts/               your sun reminders: watch a spot, stop watching
 *   /api/alerts/upcoming/      today's sunny times for the spots you're watching
 *   /api/auth/...              who's logged in, log in, log out, create account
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
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' +
      ' · Weather: <a href="https://open-meteo.com/">Open-Meteo</a>',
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

  const walkLayer = L.layerGroup().addTo(map);     // under the spots
  const spotLayer = L.layerGroup().addTo(map);
  const pinLayer = L.layerGroup().addTo(map);
  const draftLayer = L.layerGroup().addTo(map);
  const strollLayer = L.layerGroup().addTo(map);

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

  // Sends a change (POST, PATCH, DELETE) with the CSRF token Django needs.
  // The token is read fresh each time because Django changes it on login.
  async function send(method, url, body) {
    const response = await fetch(url, {
      method,
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-CSRFToken": getCookie("csrftoken"),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = null;
    try { data = await response.json(); } catch (_) { /* empty or HTML response */ }
    return { ok: response.ok, status: response.status, data };
  }

  // Turns API errors like {"name": ["This field may not be blank."]} into one readable message.
  function errorText(result) {
    const labels = { name: "Name", category: "Type", location: "Location", description: "Description",
                     username: "Username", password: "Password", waypoints: "Route", mode: "Route type" };
    if (result.status === 403 && (!result.data || !result.data.detail)) {
      return "Your session has expired. Reload the page and try again.";
    }
    if (!result.data) return `Something went wrong (error ${result.status}). Try again.`;
    if (result.data.detail) return result.data.detail;
    return Object.entries(result.data)
      .map(([field, messages]) => {
        const text = Array.isArray(messages) ? messages.join(" ") : String(messages);
        return labels[field] ? `${labels[field]}: ${text}` : text;
      })
      .join(" ");
  }

  function getCookie(name) {
    const match = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return match ? decodeURIComponent(match[1]) : "";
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
      refreshStroll();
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

  function showSun(sun, summary) {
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

  // ---------- Weather: will the clouds let the sun through? ----------

  // Fetched once per date; moving the slider just looks up the right hour.
  async function loadWeather() {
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

  function thisHourWeather() {
    if (!state.weather || !state.weather.available) return null;
    const hour = Math.floor(state.minutes / 60);
    return state.weather.hours.find((h) => h.hour === hour) || null;
  }

  function showWeather(sunIsUp) {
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

  function stopPlaying() {
    state.playing = false;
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
    if (state.walkMinutes) findWalkArea();
  }

  // ---------- Walking area: everywhere you can reach in a few minutes ----------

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
    state.pin = null;
    state.pinIsYou = false;
    pinLayer.clearLayers();
    $("nearby-list").replaceChildren();
    $("nearby-hint").textContent = "Tap the map, or use Sun near me, to find the nearest sunshine.";
    $("clear-pin").hidden = true;
    $("walk-row").hidden = true;
    clearWalkArea();
  }

  // ---------- Sun near me: the pin goes where the phone is ----------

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
  $("walk-minutes").addEventListener("change", (e) => {
    state.walkMinutes = +e.target.value;
    if (state.walkMinutes) findWalkArea();
    else clearWalkArea();
  });

  // Phones: hide the panel to see the whole map, then bring it back.
  // The buttons only appear on small screens (see the media queries at the end of map.css).
  function setPanelOpen(open) {
    document.body.classList.toggle("panel-collapsed", !open);
    $("panel-hide").setAttribute("aria-expanded", String(open));
    $("panel-show").setAttribute("aria-expanded", String(open));
    map.invalidateSize();   // the map's visible size changed, so Leaflet must re-measure it
    $(open ? "panel-hide" : "panel-show").focus();
  }
  $("panel-hide").addEventListener("click", () => setPanelOpen(false));
  $("panel-show").addEventListener("click", () => setPanelOpen(true));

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

  // ---------- A spot's sun times (in its popup) ----------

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
  function redrawPopup(popup, feature) {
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

  // ---------- Accounts ----------

  const authDialog = $("auth-dialog");
  let authMode = "login";
  let afterLogin = null;
  let loginNote = "Log in to add your own spots.";

  async function loadUser() {
    try {
      state.user = await getJSON("/api/auth/me/");
    } catch (_) { /* stay logged out */ }
    showAccount();
  }

  function showAccount() {
    const u = state.user;
    $("account-name").textContent = u.authenticated ? `Logged in as ${u.username}` : "";
    $("login-btn").hidden = u.authenticated;
    $("logout-btn").hidden = !u.authenticated;
    drawSpots();   // popups show Edit and Delete only on spots you can change
    loadSavedStrolls();
    loadReminders();
  }

  function openAuth(note, then) {
    afterLogin = then || null;
    loginNote = note || "Log in to add your own spots.";
    setAuthMode("login");
    $("auth-form").reset();
    authDialog.showModal();
  }

  function setAuthMode(mode) {
    authMode = mode;
    const isLogin = mode === "login";
    $("auth-title").textContent = isLogin ? "Log in" : "Create an account";
    $("auth-submit").textContent = isLogin ? "Log in" : "Create account";
    $("auth-switch").textContent = isLogin ? "New here? Create an account" : "Already have an account? Log in";
    $("auth-note").textContent = isLogin ? loginNote : "Create an account to add and edit your own spots.";
    $("auth-hint").hidden = isLogin;
    $("auth-form").password.autocomplete = isLogin ? "current-password" : "new-password";
    $("auth-error").textContent = "";
  }

  $("auth-switch").addEventListener("click", () => setAuthMode(authMode === "login" ? "register" : "login"));

  $("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    const username = form.username.value.trim();
    const password = form.password.value;
    if (!username || !password) {
      $("auth-error").textContent = "Enter a username and password.";
      return;
    }
    $("auth-submit").disabled = true;
    const url = authMode === "login" ? "/api/auth/login/" : "/api/auth/register/";
    const result = await send("POST", url, { username, password });
    $("auth-submit").disabled = false;
    if (!result.ok) {
      $("auth-error").textContent = errorText(result);
      return;
    }
    state.user = result.data;
    authDialog.close();
    showAccount();
    setStatus(authMode === "login" ? `Logged in as ${state.user.username}.` : `Account created. Welcome, ${state.user.username}.`);
    if (afterLogin) { const next = afterLogin; afterLogin = null; next(); }
  });

  $("login-btn").addEventListener("click", () => openAuth());
  $("logout-btn").addEventListener("click", async () => {
    const result = await send("POST", "/api/auth/logout/");
    if (result.ok) state.user = result.data;
    showAccount();
    setStatus("Logged out.");
  });

  // ---------- Adding, editing and deleting spots ----------

  const spotDialog = $("spot-dialog");

  function startPlacing(text, onPlace) {
    if (state.drawing) { stopDrawing(); strollLayer.clearLayers(); }
    stopPlaying();
    map.closePopup();
    state.placing = onPlace;
    $("placing-text").textContent = text;
    $("placing").hidden = false;
    $("map").classList.add("is-placing");
  }

  function stopPlacing() {
    state.placing = null;
    $("placing").hidden = true;
    $("map").classList.remove("is-placing");
  }

  $("placing-cancel").addEventListener("click", () => {
    stopPlacing();
    clearDraft();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.placing) { stopPlacing(); clearDraft(); }
  });

  $("add-spot").addEventListener("click", () => {
    const begin = () => startPlacing("Click the map where the spot is.", (latlng) => openSpotDialog(null, latlng));
    if (state.user.authenticated) begin();
    else openAuth("Log in to add a spot. It only takes a minute to create an account.", begin);
  });

  // feature = an existing spot to edit, or null to add a new one at latlng.
  function openSpotDialog(feature, latlng) {
    const form = $("spot-form");
    form.reset();
    $("spot-error").textContent = "";
    if (feature) {
      const [lon, lat] = feature.geometry.coordinates;
      const p = feature.properties;
      state.draft = { id: feature.id, latlng: L.latLng(lat, lon) };
      form.name.value = p.name;
      form.category.value = p.category;
      form.description.value = p.description === "Imported from OpenStreetMap" ? "" : (p.description || "");
      $("spot-title").textContent = "Edit spot";
      $("spot-submit").textContent = "Save changes";
    } else {
      state.draft = { id: null, latlng };
      $("spot-title").textContent = "Add a spot";
      $("spot-submit").textContent = "Add spot";
    }
    showDraft();
    spotDialog.showModal();
  }

  function showDraft() {
    draftLayer.clearLayers();
    const { latlng } = state.draft;
    L.circleMarker(latlng, { radius: 10, weight: 3, color: "#2f3b44", fillColor: "#f2b705", fillOpacity: 1, dashArray: "3 3" })
      .addTo(draftLayer);
    $("spot-where").textContent = `Location ${latlng.lat.toFixed(5)}, ${latlng.lng.toFixed(5)}.`;
  }

  function clearDraft() {
    state.draft = null;
    draftLayer.clearLayers();
  }

  // "Move it": hide the form, let the user click a new location, then bring the form back
  // with everything they'd typed still in it.
  $("spot-move").addEventListener("click", () => {
    spotDialog.dataset.moving = "true";
    spotDialog.close();
    startPlacing("Click the spot's new location.", (latlng) => {
      state.draft.latlng = latlng;
      showDraft();
      spotDialog.showModal();
    });
  });

  spotDialog.addEventListener("close", () => {
    if (spotDialog.dataset.moving === "true") { delete spotDialog.dataset.moving; return; }
    clearDraft();
  });

  $("spot-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    const name = form.name.value.trim();
    if (!name) {
      $("spot-error").textContent = "Give the spot a name.";
      form.name.focus();
      return;
    }
    const { id, latlng } = state.draft;
    const body = {
      type: "Feature",
      geometry: { type: "Point", coordinates: [+latlng.lng.toFixed(6), +latlng.lat.toFixed(6)] },
      properties: { name, category: form.category.value, description: form.description.value.trim() },
    };
    $("spot-submit").disabled = true;
    const result = id ? await send("PATCH", `/api/spots/${id}/`, body) : await send("POST", "/api/spots/", body);
    $("spot-submit").disabled = false;
    if (!result.ok) {
      $("spot-error").textContent = errorText(result);
      return;
    }
    spotDialog.close();
    setStatus(id ? `Saved changes to ${name}.` : `Added ${name}.`);
    refresh();
  });

  async function deleteSpot(feature) {
    const name = feature.properties.name;
    if (!window.confirm(`Delete ${name}? This can't be undone.`)) return;
    const result = await send("DELETE", `/api/spots/${feature.id}/`);
    if (!result.ok) {
      showError(errorText(result));
      return;
    }
    setStatus(`Deleted ${name}.`);
    refresh();
  }

  document.querySelectorAll("dialog [data-close]").forEach((button) => {
    button.addEventListener("click", () => button.closest("dialog").close());
  });

  function setStatus(message) {
    $("status").textContent = message;
  }

  // ---------- Sunny Stroll: walking directions that prefer the sun ----------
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

  function addStrollPoint(latlng) {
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

  function stopDrawing() {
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

  async function loadSavedStrolls() {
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

  function refreshStroll() {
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

  function formatDistance(metres) {
    return metres >= 1000 ? `${(metres / 1000).toFixed(1)}km` : `${Math.round(metres)}m`;
  }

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
  loadUser();
  loadDay().then(() => { loadWeather(); refresh(); });

  // ---------- Sun reminders: "tell me when this spot gets sun" ----------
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

  function remindButtonHtml(feature) {
    if (!state.user.authenticated) {
      return `<button type="button" class="popup-remind" data-action="remind" data-id="${feature.id}">` +
        `Log in to get sun reminders</button>`;
    }
    const on = state.reminders.has(feature.id);
    return `<button type="button" class="popup-remind" data-action="remind" data-id="${feature.id}" aria-pressed="${on}">` +
      `${on ? "Reminders on · Stop" : "Remind me when it's sunny"}</button>`;
  }

  async function toggleReminder(marker) {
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

  async function loadReminders() {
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

  // Fly to a spot and open its popup. If it isn't on the map yet (off-screen), its
  // popup opens when the map next draws the spots there (see the end of drawSpots).
  // { here: true } means "it's already on the map, just open it when it's redrawn".
  function showSpot({ spot, lon, lat, here }) {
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

  setInterval(() => { if (state.user.authenticated) loadReminders(); }, RELOAD_REMINDERS_MS);

  // ---------- Installable app ----------

  // Start the service worker (shade/templates/shade/sw.js), which lets phones install
  // Sun Trap and shows a friendly page when there's no connection. Waiting for "load"
  // keeps it from competing with the map's first requests.
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch((error) => {
        console.warn("Service worker not started:", error);
      });
    });
  }

  // The "Install app" link. Chrome, Edge and Android fire "beforeinstallprompt" when the
  // site can be installed: we keep that event and show the link, and the link opens the
  // browser's own install dialog. Safari on iPhone/iPad has no such event, so there the
  // link shows how to use Share > Add to Home Screen instead.
  const installBtn = $("install-btn");
  const installHint = $("install-hint");
  let installPrompt = null;

  const runningAsApp = window.matchMedia("(display-mode: standalone)").matches
    || navigator.standalone === true;                      // iPhone's own flag
  const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);   // iPads say "Mac"

  if (!runningAsApp && isIOS) {
    installBtn.hidden = false;
    installBtn.setAttribute("aria-controls", "install-hint");
    installBtn.setAttribute("aria-expanded", "false");
  }

  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();        // don't let the browser show its own mini-bar; we have a link
    installPrompt = event;
    installBtn.hidden = false;
  });

  installBtn.addEventListener("click", async () => {
    if (installPrompt) {
      installPrompt.prompt();
      const choice = await installPrompt.userChoice;
      installPrompt = null;        // each event can only be used once, so hide the link
      installBtn.hidden = true;    // until the browser offers installing again
      if (choice.outcome !== "accepted") return;
    } else if (isIOS) {
      installHint.hidden = !installHint.hidden;              // iPhone: show/hide the steps
      installBtn.setAttribute("aria-expanded", String(!installHint.hidden));
    }
  });

  window.addEventListener("appinstalled", () => {
    installBtn.hidden = true;
    installHint.hidden = true;
    setStatus("Sun Trap is installed. Open it from your home screen.");
  });
})();