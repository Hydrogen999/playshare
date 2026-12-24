import { api } from "./api.js";

const tabLogin = document.getElementById("tabLogin");
const tabRegister = document.getElementById("tabRegister");
const loginForm = document.getElementById("loginForm");
const registerForm = document.getElementById("registerForm");
const authMsg = document.getElementById("authMsg");

let busy = false;

function setTab(mode) {
  const login = mode === "login";
  loginForm.classList.toggle("hidden", !login);
  registerForm.classList.toggle("hidden", login);

  tabLogin.className = login ? "bg-brand-600 text-white" : "";
  tabRegister.className = !login ? "bg-brand-600 text-white" : "";

  showMsg("");
}

function showMsg(text, type = "error") {
  if (!text) {
    authMsg.classList.add("hidden");
    return;
  }
  authMsg.classList.remove("hidden");
  authMsg.className = "z-error mt-4 " + (type === "error" ? "" : "z-ok");
  authMsg.textContent = text;
}

tabLogin.addEventListener("click", () => setTab("login"));
tabRegister.addEventListener("click", () => setTab("register"));

loginForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (busy) return;
  busy = true;

  const fd = new FormData(loginForm);
  try {
    showMsg("Logging in…", "success");
    const { access_token } = await api.login({
      email: fd.get("email"),
      password: fd.get("password"),
    });
    localStorage.removeItem("ps_token");
    api.saveToken(access_token);
    showMsg("Redirecting…", "success");
    window.location.href = "/home";
  } catch (err) {
    showMsg(err.message || "Login failed");
    busy = false;
  }
});

registerForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(registerForm);
  try {
    showMsg("Creating account...", "success");
    const { access_token } = await api.register({
      email: fd.get("email"),
      username: fd.get("username"),
      real_name: fd.get("real_name"),
      phone: fd.get("phone"),
      password: fd.get("password"),
      ref_code: (fd.get("ref_code") || "").toString().trim() || null,
      date_of_birth: (fd.get("date_of_birth") || "").toString() || null,
      email_code: (fd.get("email_code") || "").toString().trim() || null,
    });
    localStorage.removeItem("ps_token");
    api.saveToken(access_token);
    showMsg("Redirecting…", "success");
    window.location.href = "/home";
  } catch (err) {
    showMsg(err.message || "Registration failed");
    busy = false;
  }
});

// Only auto-redirect if token is VALID
(async () => {
  const token = api.getToken();
  if (!token) return;
  try {
    await api.me();
    window.location.href = "/home";
  } catch {
    api.clearToken();
  }
})();