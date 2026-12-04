/*
 * Talking to the REST API: reading JSON, sending changes with the CSRF token,
 * and turning API errors into readable messages.
 */
export async function getJSON(url, signal) {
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
export async function send(method, url, body) {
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
export function errorText(result) {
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
