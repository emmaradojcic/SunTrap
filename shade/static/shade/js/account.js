/*
 * Accounts: who's logged in, and the log in / create account dialog (/api/auth/).
 */
import { $, state } from "./config.js";
import { errorText, getJSON, send } from "./api.js";
import { setStatus } from "./ui.js";
import { drawSpots } from "./spots.js";
import { loadSavedStrolls } from "./strolls.js";
import { loadReminders } from "./reminders.js";

const authDialog = $("auth-dialog");
let authMode = "login";
let afterLogin = null;
let loginNote = "Log in to add your own spots.";

export async function loadUser() {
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

export function openAuth(note, then) {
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
