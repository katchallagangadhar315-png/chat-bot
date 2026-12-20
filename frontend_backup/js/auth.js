/* Login, Register, and Guest Session handling */

import { apiRequest, getToken, initTheme, saveAuthSession, toggleTheme } from "./api.js";

initTheme();

if (getToken()) {
  window.location.href = "/";
}

const tabLogin = document.getElementById("tabLogin");
const tabRegister = document.getElementById("tabRegister");
const loginForm = document.getElementById("loginForm");
const registerForm = document.getElementById("registerForm");
const authError = document.getElementById("authError");
const guestBtn = document.getElementById("guestBtn");
const themeToggleBtn = document.getElementById("themeToggleBtn");

function setMode(mode) {
  authError.classList.add("hidden");
  if (mode === "login") {
    tabLogin.classList.add("active");
    tabRegister.classList.remove("active");
    tabLogin.setAttribute("aria-selected", "true");
    tabRegister.setAttribute("aria-selected", "false");
    loginForm.classList.remove("hidden");
    registerForm.classList.add("hidden");
  } else {
    tabRegister.classList.add("active");
    tabLogin.classList.remove("active");
    tabRegister.setAttribute("aria-selected", "true");
    tabLogin.setAttribute("aria-selected", "false");
    registerForm.classList.remove("hidden");
    loginForm.classList.add("hidden");
  }
}

function showError(msg) {
  authError.textContent = msg;
  authError.classList.remove("hidden");
}

tabLogin.addEventListener("click", () => setMode("login"));
tabRegister.addEventListener("click", () => setMode("register"));

themeToggleBtn.textContent = document.documentElement.getAttribute("data-theme") === "dark" ? "☀️" : "🌙";
themeToggleBtn.addEventListener("click", () => {
  const next = toggleTheme();
  themeToggleBtn.textContent = next === "dark" ? "☀️" : "🌙";
});

// Load public bot name/purpose
apiRequest("/api/config/public", { skipAuthRedirect: true, retries: 0 })
  .then((cfg) => {
    if (cfg && cfg.bot_name) {
      document.getElementById("authHeading").textContent = cfg.bot_name;
      document.title = `Sign In — ${cfg.bot_name}`;
    }
    if (cfg && cfg.guest_message_limit) {
      guestBtn.textContent = `Continue as Guest (${cfg.guest_message_limit} free messages)`;
    }
  })
  .catch(() => {});

loginForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  authError.classList.add("hidden");
  const email = document.getElementById("loginEmail").value.trim();
  const password = document.getElementById("loginPassword").value;
  if (!email || !password) {
    showError("Please enter both your email and password.");
    return;
  }

  const btn = document.getElementById("loginSubmitBtn");
  btn.disabled = true;
  btn.textContent = "Signing in...";
  try {
    const res = await apiRequest("/api/auth/login", {
      method: "POST",
      skipAuthRedirect: true,
      retries: 0,
      body: JSON.stringify({ email, password }),
    });
    saveAuthSession(res.access_token, res.user);
    window.location.href = "/";
  } catch (err) {
    showError(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Log In";
  }
});

registerForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  authError.classList.add("hidden");
  const username = document.getElementById("regUsername").value.trim();
  const email = document.getElementById("regEmail").value.trim();
  const password = document.getElementById("regPassword").value;

  if (username.length < 2) {
    showError("Username must be at least 2 characters.");
    return;
  }
  if (password.length < 8) {
    showError("Password must be at least 8 characters.");
    return;
  }

  const btn = document.getElementById("registerSubmitBtn");
  btn.disabled = true;
  btn.textContent = "Creating account...";
  try {
    const res = await apiRequest("/api/auth/register", {
      method: "POST",
      skipAuthRedirect: true,
      retries: 0,
      body: JSON.stringify({ username, email, password }),
    });
    saveAuthSession(res.access_token, res.user);
    window.location.href = "/";
  } catch (err) {
    showError(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Create Account";
  }
});

guestBtn.addEventListener("click", async () => {
  authError.classList.add("hidden");
  guestBtn.disabled = true;
  try {
    const res = await apiRequest("/api/auth/guest", {
      method: "POST",
      skipAuthRedirect: true,
      retries: 0,
    });
    saveAuthSession(res.access_token, res.user);
    window.location.href = "/";
  } catch (err) {
    showError(err.message);
    guestBtn.disabled = false;
  }
});
