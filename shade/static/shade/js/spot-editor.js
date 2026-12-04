/*
 * Adding, editing, moving and deleting your own spots (/api/spots/).
 */
import { $, state } from "./config.js";
import { errorText, send } from "./api.js";
import { draftLayer, map, strollLayer } from "./mapview.js";
import { setStatus, showError } from "./ui.js";
import { refresh } from "./refresh.js";
import { stopPlaying } from "./day.js";
import { openAuth } from "./account.js";
import { stopDrawing } from "./strolls.js";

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

export function stopPlacing() {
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
export function openSpotDialog(feature, latlng) {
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

export async function deleteSpot(feature) {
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
