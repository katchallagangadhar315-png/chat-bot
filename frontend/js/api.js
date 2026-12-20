/* Fetch wrapper, JWT persistence, theme preference, and automatic retry/backoff */

export const API_BASE_URL = "https://chat-bot-backend-hthq.onrender.com";

export function resolveApiUrl(path) {
  if (!path) return "";
  if (
    path.startsWith("http://") ||
    path.startsWith("https://") ||
    path.startsWith("blob:") ||
    path.startsWith("data:")
  ) {
    return path;
  }
  return `${API_BASE_URL}${path.startsWith("/") ? path : `/${path}`}`;
}

const STORAGE_KEYS = {
  TOKEN: "nova_access_token",
  USER: "nova_user",
  THEME: "nova_theme",
};

export function getToken() {
  return localStorage.getItem(STORAGE_KEYS.TOKEN);
}

export function getSavedUser() {
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.USER);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function saveAuthSession(token, user) {
  localStorage.setItem(STORAGE_KEYS.TOKEN, token);
  localStorage.setItem(STORAGE_KEYS.USER, JSON.stringify(user));
}

export function clearAuthSession() {
  localStorage.removeItem(STORAGE_KEYS.TOKEN);
  localStorage.removeItem(STORAGE_KEYS.USER);
}

export function initTheme() {
  const saved = localStorage.getItem(STORAGE_KEYS.THEME);
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const theme = saved || (prefersDark ? "dark" : "light");
  document.documentElement.setAttribute("data-theme", theme);
  return theme;
}

export function toggleTheme() {
  const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  const next = current === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem(STORAGE_KEYS.THEME, next);
  return next;
}

export function showToast(message, type = "info", durationMs = 3800) {
  let container = document.getElementById("toastContainer");
  if (!container) {
    container = document.createElement("div");
    container.id = "toastContainer";
    container.className = "toast-container";
    container.setAttribute("aria-live", "polite");
    document.body.appendChild(container);
  }
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => {
    toast.remove();
  }, durationMs);
}

export class ApiError extends Error {
  constructor(message, status = 0, code = "ERROR") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function mapFriendlyError(status, detail) {
  if (status === 401) return detail || "Your session expired. Please log in again.";
  if (status === 403) return detail || "You do not have permission to perform this action.";
  if (status === 429) return detail || "Too many requests. Please slow down and try again shortly.";
  if (status >= 500) return detail || "Server error. Please try again in a moment.";
  return detail || "Request failed. Please check your input and try again.";
}

export async function apiRequest(path, options = {}) {
  const { retries = 2, skipAuthRedirect = false, ...fetchOptions } = options;
  const headers = new Headers(fetchOptions.headers || {});
  const token = getToken();

  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (fetchOptions.body && !(fetchOptions.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let delay = 500;
  for (let attempt = 0; attempt <= retries; attempt += 1) {
    try {
      const response = await fetch(`${API_BASE_URL}${path}`, { ...fetchOptions, headers });

      if (response.status === 204) return null;

      const contentType = response.headers.get("content-type") || "";
      const isJson = contentType.includes("application/json");
      const data = isJson ? await response.json().catch(() => null) : null;

      if (!response.ok) {
        if (response.status === 401 && !skipAuthRedirect) {
          clearAuthSession();
          if (!window.location.pathname.endsWith("/login.html")) {
            window.location.href = "/login.html";
          }
        }
        // Retry transient 502/503/504 errors automatically
        if ([502, 503, 504].includes(response.status) && attempt < retries) {
          await new Promise((r) => setTimeout(r, delay));
          delay *= 2;
          continue;
        }
        const detail = data && data.detail ? data.detail : null;
        throw new ApiError(mapFriendlyError(response.status, detail), response.status);
      }

      return data;
    } catch (err) {
      if (err instanceof ApiError) throw err;
      if (attempt < retries) {
        await new Promise((r) => setTimeout(r, delay));
        delay *= 2;
        continue;
      }
      throw new ApiError("Network error. Please check your connection and try again.", 0, "NETWORK_ERROR");
    }
  }
}

export async function streamChatRequest(payload, handlers, abortSignal) {
  const token = getToken();
  const isFormData = payload instanceof FormData;
  const headers = {};
  if (!isFormData) {
    headers["Content-Type"] = "application/json";
  }
  if (token) headers.Authorization = `Bearer ${token}`;

  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/chat/stream`, {
      method: "POST",
      headers,
      body: isFormData ? payload : JSON.stringify(payload),
      signal: abortSignal,
    });
  } catch (err) {
    if (err.name === "AbortError") throw err;
    throw new ApiError("Network connection failed. Please check your internet and try again.", 0, "NETWORK_ERROR");
  }

  if (!response.ok) {
    const errBody = await response.json().catch(() => ({}));
    if (response.status === 401) {
      clearAuthSession();
      window.location.href = "/login.html";
    }
    const detail = Array.isArray(errBody.detail)
      ? errBody.detail.map((d) => d.msg || "").filter(Boolean).join("; ")
      : errBody.detail;
    throw new ApiError(mapFriendlyError(response.status, detail), response.status);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const frames = buffer.split("\n\n");
    buffer = frames.pop() || "";

    for (const frame of frames) {
      const line = frame.split("\n").find((l) => l.startsWith("data: "));
      if (!line) continue;
      let parsed;
      try {
        parsed = JSON.parse(line.slice(6));
      } catch {
        continue;
      }
      if (parsed.type === "meta" && handlers.onMeta) handlers.onMeta(parsed);
      else if (parsed.type === "status" && handlers.onStatus) handlers.onStatus(parsed);
      else if (parsed.type === "image_result" && handlers.onImageResult) handlers.onImageResult(parsed);
      else if (parsed.type === "token" && handlers.onToken) handlers.onToken(parsed.text || "");
      else if (parsed.type === "done" && handlers.onDone) handlers.onDone(parsed);
      else if (parsed.type === "error" && handlers.onError) handlers.onError(parsed);
    }
  }
}