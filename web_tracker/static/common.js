// Shared by the sign-in page and the app.

async function apiGet(path) {
  const response = await fetch(path, { cache: "no-store", credentials: "same-origin" });
  return handleResponse(response);
}

async function apiPost(path, body = {}) {
  const response = await fetch(path, {
    method: "POST",
    credentials: "same-origin",
    // The server rejects writes without this header; browsers never add it to cross-site requests.
    headers: { "Content-Type": "application/json", "X-Requested-With": "TaskTracker" },
    body: JSON.stringify(body),
  });
  return handleResponse(response);
}

async function handleResponse(response) {
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error(`Server error (${response.status}). Please try again.`);
  }
  if (!response.ok || data.error) {
    const error = new Error(data.error || response.statusText);
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return data;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#039;",
  }[char]));
}

function showError(element, message) {
  element.textContent = message || "";
  element.hidden = !message;
}
