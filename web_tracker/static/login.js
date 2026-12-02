const authEls = {
  logo: document.querySelector("#authLogo"),
  title: document.querySelector("#authTitle"),
  intro: document.querySelector("#authIntro"),
  error: document.querySelector("#authError"),
  loginForm: document.querySelector("#loginForm"),
  setupForm: document.querySelector("#setupForm"),
};

async function initAuth() {
  let status;
  try {
    status = await apiGet("/api/auth/status");
  } catch (error) {
    showError(authEls.error, `Cannot reach the server: ${error.message}`);
    return;
  }
  if (status.user) {
    location.replace("/");
    return;
  }
  const appName = status.app?.name || "Task Tracker";
  document.title = status.needs_setup ? `Set up ${appName}` : `Sign in - ${appName}`;
  authEls.logo.hidden = !status.app?.has_logo;
  authEls.logo.alt = appName;
  if (status.needs_setup) {
    authEls.title.textContent = `Set up ${appName}`;
    authEls.intro.textContent = "Create the first admin account. The setup code is printed in the window where the server is running.";
    authEls.setupForm.hidden = false;
    document.querySelector("#setupCode").focus();
  } else {
    authEls.title.textContent = appName;
    authEls.intro.textContent = "Sign in to continue.";
    authEls.loginForm.hidden = false;
    document.querySelector("#loginUsername").focus();
  }
}

authEls.loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  showError(authEls.error, "");
  try {
    await apiPost("/api/login", {
      username: document.querySelector("#loginUsername").value,
      password: document.querySelector("#loginPassword").value,
    });
    location.replace("/");
  } catch (error) {
    document.querySelector("#loginPassword").value = "";
    showError(authEls.error, error.message);
  }
});

authEls.setupForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  showError(authEls.error, "");
  const password = document.querySelector("#setupPassword").value;
  if (password !== document.querySelector("#setupPassword2").value) {
    showError(authEls.error, "The passwords do not match.");
    return;
  }
  try {
    await apiPost("/api/setup", {
      setup_code: document.querySelector("#setupCode").value,
      display_name: document.querySelector("#setupDisplayName").value,
      username: document.querySelector("#setupUsername").value,
      password,
    });
    location.replace("/");
  } catch (error) {
    if (error.status === 409) {
      location.reload();
      return;
    }
    showError(authEls.error, error.message);
  }
});

initAuth();
