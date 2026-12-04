/*
 * Messages in the panel, the phone layout's hide/show button, and dialog close buttons.
 */
import { $ } from "./config.js";
import { map } from "./mapview.js";

export function showError(message) {
  const box = $("error");
  box.hidden = !message;
  box.textContent = message || "";
}

export function setStatus(message) {
  $("status").textContent = message;
}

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

document.querySelectorAll("dialog [data-close]").forEach((button) => {
  button.addEventListener("click", () => button.closest("dialog").close());
});
