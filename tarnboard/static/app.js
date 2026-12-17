let statuses = ["Todo", "In Progress", "To be reviewed", "Done"];
let priorities = ["Low", "Normal", "High", "Critical"];

const state = {
  users: [],
  tasks: [],
  projects: [],
  me: null,
  view: "all",
  displayMode: localStorage.getItem("tarnboardDisplayMode") || "detailed",
  editingId: "",
  editingUpdatedAt: null,
  draggingId: "",
  boardRenderPending: false,
  events: null,
};

const $ = (selector) => document.querySelector(selector);
const els = {
  brandLogo: $("#brandLogo"),
  brandName: $("#brandName"),
  currentUserName: $("#currentUserName"),
  currentUserRole: $("#currentUserRole"),
  changePasswordBtn: $("#changePasswordBtn"),
  signOutBtn: $("#signOutBtn"),
  manageUsersBtn: $("#manageUsersBtn"),
  newTaskBtn: $("#newTaskBtn"),
  newTaskBtnTop: $("#newTaskBtnTop"),
  refreshBtn: $("#refreshBtn"),
  syncState: $("#syncState"),
  appVersion: $("#appVersion"),
  metrics: $("#metrics"),
  searchInput: $("#searchInput"),
  assigneeFilter: $("#assigneeFilter"),
  projectFilter: $("#projectFilter"),
  board: $("#board"),
  taskDialog: $("#taskDialog"),
  taskForm: $("#taskForm"),
  dialogTitle: $("#dialogTitle"),
  closeDialog: $("#closeDialog"),
  cancelDialog: $("#cancelDialog"),
  archiveTaskBtn: $("#archiveTaskBtn"),
  saveTaskBtn: $("#saveTaskBtn"),
  taskTitle: $("#taskTitle"),
  taskStatus: $("#taskStatus"),
  taskPriority: $("#taskPriority"),
  taskAssignee: $("#taskAssignee"),
  taskDescription: $("#taskDescription"),
  taskProject: $("#taskProject"),
  taskDeadline: $("#taskDeadline"),
  manageProjectsBtn: $("#manageProjectsBtn"),
  projectsDialog: $("#projectsDialog"),
  closeProjectsDialog: $("#closeProjectsDialog"),
  projectsError: $("#projectsError"),
  projectsList: $("#projectsList"),
  addProjectForm: $("#addProjectForm"),
  newProjectName: $("#newProjectName"),
  activityLog: $("#activityLog"),
  dialogError: $("#dialogError"),
  passwordDialog: $("#passwordDialog"),
  passwordForm: $("#passwordForm"),
  passwordNotice: $("#passwordNotice"),
  passwordError: $("#passwordError"),
  closePasswordDialog: $("#closePasswordDialog"),
  usersDialog: $("#usersDialog"),
  usersError: $("#usersError"),
  usersTableBody: $("#usersTableBody"),
  closeUsersDialog: $("#closeUsersDialog"),
  addUserForm: $("#addUserForm"),
  tempPasswordBox: $("#tempPasswordBox"),
  tempPasswordText: $("#tempPasswordText"),
  tempPasswordValue: $("#tempPasswordValue"),
  toast: $("#toast"),
  countAll: $("#countAll"),
  countMine: $("#countMine"),
  countUnassigned: $("#countUnassigned"),
  countArchived: $("#countArchived"),
};

function init() {
  bindEvents();
  refresh();
  connectEvents();
  setInterval(refresh, 30000);
}

function bindEvents() {
  document.querySelectorAll(".view").forEach((button) => {
    button.addEventListener("click", () => {
      state.view = button.dataset.view;
      document.querySelectorAll(".view").forEach((item) => item.classList.toggle("active", item === button));
      render();
    });
  });
  document.querySelectorAll(".display-option").forEach((button) => {
    button.classList.toggle("active", button.dataset.display === state.displayMode);
    button.addEventListener("click", () => {
      state.displayMode = button.dataset.display || "detailed";
      localStorage.setItem("tarnboardDisplayMode", state.displayMode);
      document.querySelectorAll(".display-option").forEach((item) => item.classList.toggle("active", item === button));
      renderBoard();
    });
  });
  els.searchInput.addEventListener("input", render);
  els.assigneeFilter.addEventListener("change", render);
  els.projectFilter.addEventListener("change", render);
  els.manageProjectsBtn.addEventListener("click", openProjectsDialog);
  els.closeProjectsDialog.addEventListener("click", () => els.projectsDialog.close());
  els.addProjectForm.addEventListener("submit", addProject);
  els.refreshBtn.addEventListener("click", refresh);
  els.newTaskBtn.addEventListener("click", () => openTaskDialog());
  els.newTaskBtnTop.addEventListener("click", () => openTaskDialog());
  els.closeDialog.addEventListener("click", closeTaskDialog);
  els.cancelDialog.addEventListener("click", closeTaskDialog);
  els.taskForm.addEventListener("submit", saveTask);
  els.archiveTaskBtn.addEventListener("click", archiveCurrentTask);
  els.signOutBtn.addEventListener("click", signOut);
  els.changePasswordBtn.addEventListener("click", () => openPasswordDialog(false));
  els.closePasswordDialog.addEventListener("click", () => els.passwordDialog.close());
  els.passwordDialog.addEventListener("cancel", (event) => {
    if (state.me?.must_change_password) event.preventDefault();
  });
  els.passwordForm.addEventListener("submit", changePassword);
  els.manageUsersBtn.addEventListener("click", openUsersDialog);
  els.closeUsersDialog.addEventListener("click", () => els.usersDialog.close());
  els.addUserForm.addEventListener("submit", addUser);
}

// ---- data -------------------------------------------------------------------------------

async function refresh() {
  try {
    applyState(await apiGet("/api/state"));
    setLive(true);
  } catch (error) {
    if (!handleAuthError(error)) setLive(false, error.message);
  }
}

function connectEvents() {
  const source = new EventSource("/api/events");
  state.events = source;
  source.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (message.type === "state") {
      applyState(message.state);
      setLive(true);
    }
  };
  source.onerror = () => {
    setLive(false, "- reconnecting...");
    // The browser retries on its own unless the server refused the stream (for example, signed out).
    if (source.readyState === EventSource.CLOSED) {
      setTimeout(async () => {
        await refresh();
        if (state.events === source) connectEvents();
      }, 5000);
    }
  };
}

function handleAuthError(error) {
  if (error.status === 401) {
    location.replace("/login");
    return true;
  }
  if (error.data?.must_change_password) {
    openPasswordDialog(true);
    return true;
  }
  return false;
}

function applyState(data) {
  state.users = data.users || [];
  state.tasks = data.tasks || [];
  state.projects = data.projects || [];
  statuses = data.statuses?.length ? data.statuses : statuses;
  priorities = data.priorities?.length ? data.priorities : priorities;
  state.me = data.current_user || null;
  applyApp(data.app || {});
  fillSelect(els.taskStatus, statuses);
  fillSelect(els.taskPriority, priorities);
  render();
  if (state.me?.must_change_password && !els.passwordDialog.open) openPasswordDialog(true);
  if (els.usersDialog.open && state.me?.role === "admin") loadUsers();
  if (els.projectsDialog.open) renderProjectsList();
}

function applyApp(app) {
  const name = app.name || "Tarnboard";
  document.title = name;
  els.brandName.textContent = name;
  els.brandLogo.alt = name;
  els.brandLogo.hidden = !app.has_logo;
  els.brandName.hidden = Boolean(app.has_logo);
  els.appVersion.textContent = app.version ? `Version ${app.version}` : "";
}

function fillSelect(select, values) {
  const current = select.value;
  select.innerHTML = values.map((value) => `<option>${escapeHtml(value)}</option>`).join("");
  if (values.includes(current)) select.value = current;
}

// ---- rendering --------------------------------------------------------------------------

function render() {
  renderIdentity();
  renderFilters();
  renderCounts();
  renderMetrics();
  renderBoard();
}

function renderIdentity() {
  const me = state.me;
  els.currentUserName.textContent = me?.display_name || "";
  els.currentUserRole.textContent = me ? `${me.username} - ${me.role === "admin" ? "Admin" : "Member"}` : "";
  els.newTaskBtn.hidden = !me?.can_create;
  els.newTaskBtnTop.hidden = !me?.can_create;
  els.manageUsersBtn.hidden = me?.role !== "admin";
  els.manageProjectsBtn.hidden = !me?.can_create;
}

function userById(id) {
  return state.users.find((user) => user.id === id);
}

function assigneeLabel(task) {
  if (task.assignee_id == null) return "Unassigned";
  const user = userById(task.assignee_id);
  if (!user) return "Unknown user";
  return user.active ? user.display_name : `${user.display_name} (inactive)`;
}

function renderFilters() {
  const used = new Set(state.tasks.map((task) => task.assignee_id));
  const options = [["all", "All assignees"], ["unassigned", "Unassigned"]];
  state.users
    .filter((user) => user.active || used.has(user.id))
    .forEach((user) => options.push([String(user.id), user.active ? user.display_name : `${user.display_name} (inactive)`]));
  const current = options.some(([value]) => value === els.assigneeFilter.value) ? els.assigneeFilter.value : "all";
  els.assigneeFilter.innerHTML = options.map(([value, label]) =>
    `<option value="${escapeHtml(value)}" ${value === current ? "selected" : ""}>${escapeHtml(label)}</option>`
  ).join("");
  // Project values are prefixed so a project id can never collide with the two built-in choices.
  const projectChoices = [["all", "All projects"], ["none", "No project"],
    ...state.projects.map((project) => [`p:${project.id}`, project.name])];
  const currentProject = projectChoices.some(([value]) => value === els.projectFilter.value) ? els.projectFilter.value : "all";
  els.projectFilter.innerHTML = projectChoices.map(([value, label]) =>
    `<option value="${escapeHtml(value)}" ${value === currentProject ? "selected" : ""}>${escapeHtml(label)}</option>`
  ).join("");
}

function renderCounts() {
  const active = state.tasks.filter((task) => !task.archived);
  els.countAll.textContent = active.length;
  els.countMine.textContent = active.filter((task) => task.assignee_id === state.me?.id).length;
  els.countUnassigned.textContent = active.filter((task) => task.assignee_id == null).length;
  els.countArchived.textContent = state.tasks.length - active.length;
}

function renderMetrics() {
  const visible = filteredTasks();
  const archive = state.view === "archive";
  const scope = state.tasks.filter((task) => task.archived === archive);
  const cards = [
    [archive ? "Archived" : "Visible", `${visible.length}/${scope.length}`],
    ...statuses.map((status) => [status, scope.filter((task) => task.status === status).length]),
  ];
  els.metrics.innerHTML = cards.map(([label, value]) => `
    <div class="metric">
      <strong>${escapeHtml(String(value))}</strong>
      <span>${escapeHtml(label)}</span>
    </div>
  `).join("");
}

function renderBoard() {
  // Re-rendering mid-drag would destroy the dragged card, so live updates wait until the drop.
  if (state.draggingId) {
    state.boardRenderPending = true;
    return;
  }
  const visible = filteredTasks();
  els.board.classList.toggle("compact-board", state.displayMode === "compact");
  if (state.displayMode === "compact") {
    els.board.innerHTML = `
      <section class="compact-list">
        ${visible.length ? visible.map(renderCompactTask).join("") : emptyState()}
      </section>
    `;
  } else {
    els.board.innerHTML = statuses.map((status) => {
      const tasks = visible.filter((task) => task.status === status);
      return `
        <section class="column" data-status="${escapeHtml(status)}">
          <div class="column-head">${escapeHtml(status)} <span>${tasks.length}</span></div>
          <div class="task-list">
            ${tasks.length ? tasks.map(renderTask).join("") : `<div class="empty">No tasks</div>`}
          </div>
        </section>
      `;
    }).join("");
  }
  bindTaskInteractions();
}

function emptyState() {
  if (state.tasks.length === 0 && state.me?.can_create) {
    return `<div class="empty">No tasks yet. Use <strong>New task</strong> to add the first one.</div>`;
  }
  return `<div class="empty">No tasks</div>`;
}

function statusSelect(task) {
  return `
    <select class="status-select" data-id="${escapeHtml(task.id)}" aria-label="Status">
      ${statuses.map((status) => `<option ${task.status === status ? "selected" : ""}>${escapeHtml(status)}</option>`).join("")}
    </select>
  `;
}

function renderTask(task) {
  const locked = task.archived;
  return `
    <article class="task-card ${className(task.status)} priority-${className(task.priority)} ${locked ? "archived-card" : ""}"
      data-id="${escapeHtml(task.id)}" draggable="${locked ? "false" : "true"}" tabindex="0">
      <div class="task-main">
        <div class="status-dot"></div>
        <div>
          <h3>${escapeHtml(task.title)}</h3>
          <p>${task.description ? escapeHtml(task.description) : "No description"}</p>
        </div>
      </div>
      <div class="task-meta">
        <div class="pill-row">
          <span class="pill priority-pill">${escapeHtml(task.priority)}</span>
          ${projectPill(task)}
          ${deadlinePill(task)}
        </div>
        <span class="pill assignee">${escapeHtml(assigneeLabel(task))}</span>
        ${locked ? `<span class="locked-note">Archived and locked</span>` : statusSelect(task)}
      </div>
      <div class="task-footer">${lastChangeText(task)}</div>
    </article>
  `;
}

function renderCompactTask(task) {
  const locked = task.archived;
  return `
    <article class="compact-row ${className(task.status)} priority-${className(task.priority)} ${locked ? "archived-card" : ""}"
      data-id="${escapeHtml(task.id)}" tabindex="0">
      <div class="status-dot"></div>
      <div class="compact-title">
        <strong>${escapeHtml(task.title)}</strong>
        <span>${lastChangeText(task)}</span>
      </div>
      <span class="pill">${escapeHtml(task.status)}</span>
      <span class="pill priority-pill">${escapeHtml(task.priority)}</span>
      <span class="compact-extra">${projectPill(task)}${deadlinePill(task)}</span>
      <span class="pill assignee">${escapeHtml(assigneeLabel(task))}</span>
      ${locked ? `<span class="locked-note">Archived</span>` : statusSelect(task)}
    </article>
  `;
}

function projectPill(task) {
  return task.project ? `<span class="pill project-pill" title="Project">${escapeHtml(task.project)}</span>` : "";
}

function deadlinePill(task) {
  if (!task.deadline) return "";
  const days = daysUntil(task.deadline);
  const open = !task.archived && task.status !== "Done";
  let urgency = "";
  let note = "";
  if (open && days < 0) [urgency, note] = ["overdue", ` (${-days} day${days === -1 ? "" : "s"} overdue)`];
  else if (open && days === 0) [urgency, note] = ["due-soon", " (today)"];
  else if (open && days <= 2) urgency = "due-soon";
  return `<span class="pill deadline-pill ${urgency}" title="Deadline">Due ${escapeHtml(formatDay(task.deadline))}${note}</span>`;
}

// Deadlines are calendar dates, so compare them with today's local date rather than a timestamp.
function daysUntil(isoDate) {
  const [y, m, d] = isoDate.split("-").map(Number);
  const now = new Date();
  return Math.round((Date.UTC(y, m - 1, d) - Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())) / 86400000);
}

function formatDay(isoDate) {
  const [y, m, d] = isoDate.split("-").map(Number);
  const sameYear = y === new Date().getFullYear();
  return new Date(y, m - 1, d).toLocaleDateString([], { year: sameYear ? undefined : "numeric", month: "short", day: "numeric" });
}

function bindTaskInteractions() {
  els.board.querySelectorAll(".task-card, .compact-row").forEach((card) => {
    const open = () => openTaskDialog(state.tasks.find((task) => task.id === card.dataset.id));
    card.addEventListener("dblclick", open);
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && event.target === card) open();
    });
  });
  els.board.querySelectorAll(".status-select").forEach((select) => {
    select.addEventListener("change", () => quickStatus(select.dataset.id, select.value));
  });
  bindDragAndDrop();
}

function bindDragAndDrop() {
  els.board.querySelectorAll(".task-card[draggable='true']").forEach((card) => {
    card.addEventListener("dragstart", (event) => {
      state.draggingId = card.dataset.id;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", card.dataset.id);
      card.classList.add("dragging");
      els.board.classList.add("drag-active");
    });
    card.addEventListener("dragend", endDrag);
  });
  els.board.querySelectorAll(".column[data-status]").forEach((column) => {
    column.addEventListener("dragover", (event) => {
      if (!state.draggingId) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      column.classList.add("drop-target");
    });
    column.addEventListener("dragleave", (event) => {
      if (!column.contains(event.relatedTarget)) column.classList.remove("drop-target");
    });
    column.addEventListener("drop", (event) => {
      event.preventDefault();
      const id = state.draggingId;
      const task = state.tasks.find((item) => item.id === id);
      endDrag();
      if (task && task.status !== column.dataset.status) quickStatus(id, column.dataset.status);
    });
  });
}

function endDrag() {
  if (!state.draggingId) return;
  state.draggingId = "";
  els.board.classList.remove("drag-active");
  els.board.querySelectorAll(".dragging, .drop-target").forEach((item) => item.classList.remove("dragging", "drop-target"));
  if (state.boardRenderPending) {
    state.boardRenderPending = false;
    renderBoard();
  }
}

function filteredTasks() {
  const search = els.searchInput.value.trim().toLowerCase();
  const assignee = els.assigneeFilter.value || "all";
  const project = els.projectFilter.value || "all";
  return state.tasks.filter((task) => {
    if ((state.view === "archive") !== task.archived) return false;
    if (state.view === "mine" && task.assignee_id !== state.me?.id) return false;
    if (state.view === "unassigned" && task.assignee_id != null) return false;
    if (assignee === "unassigned" && task.assignee_id != null) return false;
    if (assignee !== "all" && assignee !== "unassigned" && String(task.assignee_id) !== assignee) return false;
    if (project === "none" && task.project_id != null) return false;
    if (project.startsWith("p:") && String(task.project_id) !== project.slice(2)) return false;
    if (!search) return true;
    const logText = (task.logs || []).map((log) => `${log.user} ${log.message}`).join(" ");
    const haystack = `${task.title} ${task.description} ${task.status} ${task.priority} ${task.project || ""} ${assigneeLabel(task)} ${task.modified_by} ${logText}`;
    return haystack.toLowerCase().includes(search);
  });
}

// ---- task dialog ------------------------------------------------------------------------

function openTaskDialog(task = null) {
  if (!task && !state.me?.can_create) return;
  const archived = Boolean(task?.archived);
  state.editingId = task?.id || "";
  state.editingUpdatedAt = task?.updated_at ?? null;
  showError(els.dialogError, "");
  els.dialogTitle.textContent = task ? (archived ? "Archived task" : "Edit task") : "New task";
  els.archiveTaskBtn.hidden = !task || archived;
  els.saveTaskBtn.hidden = archived;
  els.taskTitle.value = task?.title || "";
  els.taskStatus.value = task?.status || statuses[0];
  els.taskPriority.value = task?.priority || "Normal";
  els.taskDescription.value = task?.description || "";
  const projectId = String((task ? task.project_id : projectFilterValue()) ?? "");
  els.taskProject.innerHTML = [["", "No project"], ...state.projects.map((project) => [String(project.id), project.name])]
    .map(([value, label]) => `<option value="${escapeHtml(value)}" ${value === projectId ? "selected" : ""}>${escapeHtml(label)}</option>`)
    .join("");
  els.taskDeadline.value = task?.deadline || "";
  const selected = task ? task.assignee_id : state.me?.id;
  const options = [["", "Unassigned"]];
  state.users.forEach((user) => {
    if (user.active) options.push([String(user.id), user.display_name]);
    else if (user.id === task?.assignee_id) options.push([String(user.id), `${user.display_name} (inactive)`]);
  });
  els.taskAssignee.innerHTML = options.map(([value, label]) =>
    `<option value="${escapeHtml(value)}" ${value === String(selected ?? "") ? "selected" : ""}>${escapeHtml(label)}</option>`
  ).join("");
  [els.taskTitle, els.taskStatus, els.taskPriority, els.taskAssignee, els.taskProject, els.taskDeadline,
    els.taskDescription].forEach((field) => {
    field.disabled = archived;
  });
  renderActivity(task);
  els.taskDialog.showModal();
  if (!archived) els.taskTitle.focus();
}

// A new task starts in the project the board is filtered to, which is usually the one being worked on.
function projectFilterValue() {
  const value = els.projectFilter.value || "";
  return value.startsWith("p:") ? Number(value.slice(2)) : null;
}

function renderActivity(task) {
  const logs = (task?.logs || []).slice().reverse();
  els.activityLog.innerHTML = logs.length ? logs.map((log) => `
    <div class="log-entry">
      <strong>${escapeHtml(log.message || log.action || "Changed")}</strong>
      <span>${escapeHtml(log.user || "system")} - ${formatDate(log.at)}</span>
    </div>
  `).join("") : `<div class="empty">No activity yet.</div>`;
}

function closeTaskDialog() {
  els.taskDialog.close();
}

async function saveTask(event) {
  event.preventDefault();
  const fields = {
    title: els.taskTitle.value,
    status: els.taskStatus.value,
    priority: els.taskPriority.value,
    assignee_id: els.taskAssignee.value ? Number(els.taskAssignee.value) : null,
    description: els.taskDescription.value,
    project_id: els.taskProject.value ? Number(els.taskProject.value) : null,
    deadline: els.taskDeadline.value || null,
  };
  els.saveTaskBtn.disabled = true;
  try {
    if (state.editingId) {
      // Send the version the dialog was opened with so the server can detect edits made by others meanwhile.
      await apiPost(`/api/tasks/${state.editingId}`, { ...fields, base_updated_at: state.editingUpdatedAt })
        .then((data) => applyState(data.state));
    } else {
      await apiPost("/api/tasks", fields).then((data) => applyState(data.state));
    }
    closeTaskDialog();
  } catch (error) {
    if (!handleAuthError(error)) showError(els.dialogError, error.message);
  } finally {
    els.saveTaskBtn.disabled = false;
  }
}

async function quickStatus(id, status) {
  const task = state.tasks.find((item) => item.id === id);
  if (!task || task.archived) return;
  try {
    const data = await apiPost(`/api/tasks/${id}`, { status, base_updated_at: task.updated_at });
    applyState(data.state);
  } catch (error) {
    if (!handleAuthError(error)) showToast(error.message);
    renderBoard();
  }
}

async function archiveCurrentTask() {
  if (!state.editingId || !confirm("Archive this task? It will be locked and cannot be edited afterwards.")) return;
  try {
    const data = await apiPost(`/api/tasks/${state.editingId}/archive`);
    applyState(data.state);
    closeTaskDialog();
  } catch (error) {
    if (!handleAuthError(error)) showError(els.dialogError, error.message);
  }
}

// ---- account ----------------------------------------------------------------------------

async function signOut() {
  try {
    await apiPost("/api/logout");
  } finally {
    location.replace("/login");
  }
}

function openPasswordDialog(required) {
  els.passwordForm.reset();
  showError(els.passwordError, "");
  els.passwordNotice.hidden = !required;
  els.closePasswordDialog.hidden = required;
  if (!els.passwordDialog.open) els.passwordDialog.showModal();
  $("#currentPassword").focus();
}

async function changePassword(event) {
  event.preventDefault();
  const newPassword = $("#newPassword").value;
  if (newPassword !== $("#newPassword2").value) {
    showError(els.passwordError, "The new passwords do not match.");
    return;
  }
  try {
    await apiPost("/api/account/password", { current_password: $("#currentPassword").value, new_password: newPassword });
    els.passwordDialog.close();
    showToast("Your password was changed. Your other sessions were signed out.", "ok");
    refresh();
  } catch (error) {
    if (error.status === 401) handleAuthError(error);
    else showError(els.passwordError, error.message);
  }
}

// ---- projects ---------------------------------------------------------------------------

function openProjectsDialog() {
  showError(els.projectsError, "");
  els.addProjectForm.reset();
  renderProjectsList();
  if (!els.projectsDialog.open) els.projectsDialog.showModal();
  els.newProjectName.focus();
}

function renderProjectsList() {
  // Live updates re-render this list, so keep any name someone is part-way through typing.
  const typing = {};
  els.projectsList.querySelectorAll("input[data-id]").forEach((input) => {
    if (input.value !== input.defaultValue) typing[input.dataset.id] = input.value;
  });
  const focusedId = document.activeElement?.dataset?.id;
  const counts = {};
  state.tasks.forEach((task) => {
    if (task.project_id != null && !task.archived) counts[task.project_id] = (counts[task.project_id] || 0) + 1;
  });
  els.projectsList.innerHTML = state.projects.length ? state.projects.map((project) => `
    <form class="project-row" data-id="${project.id}">
      <input data-id="${project.id}" value="${escapeHtml(project.name)}" maxlength="80" required aria-label="Project name">
      <span class="hint">${counts[project.id] || 0} open task${counts[project.id] === 1 ? "" : "s"}</span>
      <button type="submit" disabled>Rename</button>
    </form>
  `).join("") : `<div class="empty">No projects yet. Add the first one below.</div>`;
  els.projectsList.querySelectorAll(".project-row").forEach((row) => {
    const input = row.querySelector("input");
    const button = row.querySelector("button");
    const project = state.projects.find((item) => String(item.id) === row.dataset.id);
    const sync = () => { button.disabled = !input.value.trim() || input.value.trim() === project.name; };
    if (row.dataset.id in typing) input.value = typing[row.dataset.id];
    sync();
    input.addEventListener("input", sync);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && input.value !== project.name) {
        event.preventDefault();  // undo the edit instead of closing the dialog
        input.value = project.name;
        sync();
      }
    });
    row.addEventListener("submit", (event) => {
      event.preventDefault();
      renameProject(project, input.value);
    });
    if (row.dataset.id === focusedId) input.focus();
  });
}

async function addProject(event) {
  event.preventDefault();
  showError(els.projectsError, "");
  try {
    const data = await apiPost("/api/projects", { name: els.newProjectName.value });
    els.addProjectForm.reset();
    applyState(data.state);
    showToast(`Project ${data.project.name} added.`, "ok");
  } catch (error) {
    if (!handleAuthError(error)) showError(els.projectsError, error.message);
  }
}

async function renameProject(project, name) {
  showError(els.projectsError, "");
  try {
    const data = await apiPost(`/api/projects/${project.id}`, { name });
    els.projectsList.querySelector(`input[data-id="${project.id}"]`).defaultValue = data.project.name;
    applyState(data.state);
    showToast(`Project ${project.name} renamed to ${data.project.name}.`, "ok");
  } catch (error) {
    if (!handleAuthError(error)) showError(els.projectsError, error.message);
  }
}

// ---- user management (admins) -----------------------------------------------------------

async function openUsersDialog() {
  showError(els.usersError, "");
  els.tempPasswordBox.hidden = true;
  els.addUserForm.reset();
  if (!els.usersDialog.open) els.usersDialog.showModal();
  await loadUsers();
}

async function loadUsers() {
  try {
    const data = await apiGet("/api/admin/users");
    renderUsersTable(data.users);
  } catch (error) {
    if (!handleAuthError(error)) showError(els.usersError, error.message);
  }
}

function renderUsersTable(users) {
  els.usersTableBody.innerHTML = users.map((user) => {
    const self = user.id === state.me?.id;
    return `
      <tr data-id="${user.id}" class="${user.active ? "" : "inactive-row"}">
        <td>${escapeHtml(user.display_name)}${self ? ` <span class="hint">(you)</span>` : ""}</td>
        <td>${escapeHtml(user.username)}</td>
        <td>
          <select data-field="role" ${self ? "disabled" : ""} aria-label="Role">
            <option value="member" ${user.role === "member" ? "selected" : ""}>Member</option>
            <option value="admin" ${user.role === "admin" ? "selected" : ""}>Admin</option>
          </select>
        </td>
        <td><input type="checkbox" data-field="can_create" ${user.can_create ? "checked" : ""} ${user.role === "admin" ? "disabled" : ""} aria-label="Can create tasks"></td>
        <td>${user.active ? "Active" : "Deactivated"}${user.must_change_password ? `<div class="hint">Temporary password</div>` : ""}</td>
        <td class="row-actions">
          <button type="button" data-action="rename">Rename</button>
          <button type="button" data-action="reset">Reset password</button>
          ${self ? "" : `<button type="button" data-action="toggle" class="${user.active ? "danger" : ""}">${user.active ? "Deactivate" : "Reactivate"}</button>`}
        </td>
      </tr>
    `;
  }).join("");
  els.usersTableBody.querySelectorAll("tr").forEach((row) => {
    const id = Number(row.dataset.id);
    const user = users.find((item) => item.id === id);
    row.querySelector("[data-field='role']").addEventListener("change", (event) => updateUser(id, { role: event.target.value }));
    row.querySelector("[data-field='can_create']").addEventListener("change", (event) => updateUser(id, { can_create: event.target.checked }));
    row.querySelector("[data-action='rename']").addEventListener("click", () => {
      const name = prompt("New display name", user.display_name);
      if (name && name.trim() && name.trim() !== user.display_name) updateUser(id, { display_name: name });
    });
    row.querySelector("[data-action='reset']").addEventListener("click", () => resetPassword(user));
    row.querySelector("[data-action='toggle']")?.addEventListener("click", () => {
      if (user.active && !confirm(`Deactivate ${user.display_name}? They are signed out at once and cannot sign in. Their tasks are kept.`)) return;
      updateUser(id, { active: !user.active });
    });
  });
}

async function updateUser(id, changes) {
  showError(els.usersError, "");
  try {
    const data = await apiPost(`/api/admin/users/${id}`, changes);
    applyState(data.state);
  } catch (error) {
    if (!handleAuthError(error)) showError(els.usersError, error.message);
    loadUsers();
  }
}

async function resetPassword(user) {
  if (!confirm(`Reset the password of ${user.display_name}? They will be signed out everywhere.`)) return;
  showError(els.usersError, "");
  try {
    const data = await apiPost(`/api/admin/users/${user.id}/reset-password`);
    showTempPassword(`Temporary password for ${data.user.display_name} (${data.user.username}):`, data.temporary_password);
    applyState(data.state);
  } catch (error) {
    if (!handleAuthError(error)) showError(els.usersError, error.message);
  }
}

async function addUser(event) {
  event.preventDefault();
  showError(els.usersError, "");
  try {
    const data = await apiPost("/api/admin/users", {
      display_name: $("#newUserDisplayName").value,
      username: $("#newUserUsername").value,
      role: $("#newUserRole").value,
      can_create: $("#newUserCanCreate").checked,
    });
    els.addUserForm.reset();
    showTempPassword(`${data.user.display_name} can now sign in as ${data.user.username} with this temporary password:`,
      data.temporary_password);
    applyState(data.state);
  } catch (error) {
    if (!handleAuthError(error)) showError(els.usersError, error.message);
  }
}

function showTempPassword(text, password) {
  els.tempPasswordText.textContent = text;
  els.tempPasswordValue.textContent = password;
  els.tempPasswordBox.hidden = false;
}

// ---- helpers ----------------------------------------------------------------------------

let toastTimer = null;
function showToast(message, kind = "error") {
  els.toast.textContent = message;
  els.toast.classList.toggle("ok", kind === "ok");
  els.toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { els.toast.hidden = true; }, 6000);
}

function lastChangeText(task) {
  const logs = task.logs || [];
  const last = logs[logs.length - 1];
  if (last) return `${escapeHtml(last.user)} - ${escapeHtml(last.message)} - ${formatDate(last.at)}`;
  return `${escapeHtml(task.modified_by)} - ${formatDate(task.updated_at)}`;
}

function formatDate(value) {
  if (!value) return "";
  return new Date(Number(value) * 1000).toLocaleString([], {
    year: "numeric", month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit",
  });
}

function setLive(live, text = "") {
  els.syncState.classList.toggle("live", live);
  els.syncState.classList.toggle("offline", !live);
  els.syncState.textContent = live ? "Live sync" : `Offline ${text}`;
}

function className(value) {
  return String(value || "").replace(/\s+/g, "-");
}

init();
