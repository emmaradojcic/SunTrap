/*
 * The installable app: the service worker and the Install app link.
 */
import { $ } from "./config.js";
import { setStatus } from "./ui.js";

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
