/*
 * Sun Trap map.
 *
 * Everything on the map comes from the REST API:
 *   /api/sun/                  sunrise and sunset, for the slider's range
 *   /api/shadows/              building shadows for the current view and time
 *   /api/spots/sunny/          spots in the current view, each in sun or shade
 *   /api/spots/nearest-sunny/  closest sunny spots to a tapped point
 *   /api/spots/                add, edit and delete your own spots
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
    markers: new Map(),
    pin: null,
    playTimer: null,
    user: { authenticated: false, username: null, is_staff: false },
    placing: null,       // function to call with the clicked location while placing a spot
    draft: null,         // the spot being added or edited: { id, latlng }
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
  const draftLayer = L.layerGroup().addTo(map);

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
                     username: "Username", password: "Password" };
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
      marker.addTo(spotLayer);
      state.markers.set(feature.id, marker);
    }
  }

  function popupHtml(feature) {
    const p = feature.properties;
    const sunText = p.in_sun ? "In the sun" : "In the shade";
    let html =
      `<p class="popup-name">${escapeHtml(p.name)}</p>` +
      `<p class="popup-meta">${CATEGORY_NAMES[p.category] || p.category}</p>` +
      `<p class="popup-sun ${p.in_sun ? "is-sunny" : "is-shaded"}">${sunText} at ${hhmm(state.minutes)}</p>`;
    if (p.description && p.description !== "Imported from OpenStreetMap") {
      html += `<p class="popup-desc">${escapeHtml(p.description)}</p>`;
    }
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
    if (state.placing) {
      const done = state.placing;
      stopPlacing();
      done(e.latlng);
      return;
    }
    state.pin = e.latlng;
    findNearby();
  });

  // Edit and Delete buttons live inside popups, so wire them up when a popup opens.
  map.on("popupopen", (e) => {
    const node = e.popup.getElement();
    node.querySelectorAll("[data-action]").forEach((button) => {
      const marker = state.markers.get(Number(button.dataset.id));
      if (!marker) return;
      button.addEventListener("click", () => {
        map.closePopup();
        if (button.dataset.action === "edit") openSpotDialog(marker.feature);
        else deleteSpot(marker.feature);
      });
    });
  });

  // ---------- Accounts ----------

  const authDialog = $("auth-dialog");
  let authMode = "login";
  let afterLogin = null;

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
  }

  function openAuth(note, then) {
    afterLogin = then || null;
    setAuthMode("login");
    $("auth-note").textContent = note || "Log in to add your own spots.";
    $("auth-form").reset();
    authDialog.showModal();
  }

  function setAuthMode(mode) {
    authMode = mode;
    const isLogin = mode === "login";
    $("auth-title").textContent = isLogin ? "Log in" : "Create an account";
    $("auth-submit").textContent = isLogin ? "Log in" : "Create account";
    $("auth-switch").textContent = isLogin ? "New here? Create an account" : "Already have an account? Log in";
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
  loadDay().then(refresh);
})();
