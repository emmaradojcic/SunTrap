/*
 * The Leaflet map and its layers, and the area and time the API is asked about.
 */
import { DATA_AREA, MAX_BBOX_DEG, START_VIEW, state } from "./config.js";
import { hhmm } from "./helpers.js";

export const map = L.map("map", {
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

export const shadowLayer = L.geoJSON(null, {
  pane: "shadows",
  renderer: L.canvas({ pane: "shadows" }),
  interactive: false,
  style: { stroke: false, fillColor: "#2e3a66", fillOpacity: 1 },
}).addTo(map);

export const walkLayer = L.layerGroup().addTo(map);     // under the spots
export const spotLayer = L.layerGroup().addTo(map);
export const pinLayer = L.layerGroup().addTo(map);
export const draftLayer = L.layerGroup().addTo(map);
export const strollLayer = L.layerGroup().addTo(map);

export function atParam() {
  return `${state.date}T${hhmm(state.minutes)}`;
}

export function currentBbox() {
  // The visible area, trimmed around the centre if it's larger than the API allows.
  const bounds = map.getBounds();
  const centre = bounds.getCenter();
  const halfW = Math.min(bounds.getEast() - bounds.getWest(), MAX_BBOX_DEG) / 2;
  const halfH = Math.min(bounds.getNorth() - bounds.getSouth(), MAX_BBOX_DEG) / 2;
  return [centre.lng - halfW, centre.lat - halfH, centre.lng + halfW, centre.lat + halfH]
    .map((n) => n.toFixed(5))
    .join(",");
}
