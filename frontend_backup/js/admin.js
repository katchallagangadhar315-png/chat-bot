/* Admin Dashboard: Metrics, Vanilla Canvas Charts, User Management, and Audit Logs */

import { apiRequest, getToken, initTheme, showToast, toggleTheme } from "./api.js";
import { escapeHtml } from "./markdown.js";

initTheme();

if (!getToken()) {
  window.location.href = "/login.html";
}

const themeBtn = document.getElementById("themeBtn");
const refreshBtn = document.getElementById("refreshBtn");
const statsGrid = document.getElementById("statsGrid");
const usersTableBody = document.getElementById("usersTableBody");
const flaggedTableBody = document.getElementById("flaggedTableBody");
const logsTableBody = document.getElementById("logsTableBody");

function updateThemeIcon() {
  themeBtn.textContent = document.documentElement.getAttribute("data-theme") === "dark" ? "☀️" : "🌙";
}
updateThemeIcon();

themeBtn.addEventListener("click", () => {
  toggleTheme();
  updateThemeIcon();
  if (lastStats) {
    drawUsageChart(lastStats.daily_usage);
    drawFeedbackChart(lastStats.feedback_positive, lastStats.feedback_negative);
  }
});

let lastStats = null;

function renderStatsCards(stats) {
  const cards = [
    { label: "Total Users", value: stats.total_users },
    { label: "Active Users", value: stats.active_users },
    { label: "Conversations", value: stats.total_conversations },
    { label: "Messages", value: stats.total_messages },
    { label: "Documents", value: stats.total_documents },
    { label: "Flagged Messages", value: stats.flagged_messages },
  ];
  statsGrid.innerHTML = cards
    .map(
      (c) => `
      <div class="stat-card">
        <div class="stat-label">${escapeHtml(c.label)}</div>
        <div class="stat-value">${c.value}</div>
      </div>`
    )
    .join("");
}

function drawUsageChart(dailyUsage) {
  const canvas = document.getElementById("usageChart");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  const styles = getComputedStyle(document.documentElement);
  const textColor = styles.getPropertyValue("--text-muted").trim() || "#64748b";
  const accent = styles.getPropertyValue("--accent").trim() || "#4f46e5";
  const border = styles.getPropertyValue("--border-color").trim() || "#e2e8f0";

  const padL = 36;
  const padB = 28;
  const padT = 16;
  const plotW = w - padL - 12;
  const plotH = h - padB - padT;

  const maxVal = Math.max(4, ...dailyUsage.map((d) => d.messages));

  ctx.strokeStyle = border;
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i += 1) {
    const y = padT + (plotH * i) / 4;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - 12, y);
    ctx.stroke();

    ctx.fillStyle = textColor;
    ctx.font = "11px sans-serif";
    ctx.fillText(String(Math.round(maxVal * (1 - i / 4))), 6, y + 4);
  }

  const barStep = plotW / Math.max(1, dailyUsage.length);
  const barW = Math.max(10, barStep * 0.55);

  dailyUsage.forEach((d, idx) => {
    const x = padL + idx * barStep + (barStep - barW) / 2;
    const barH = (d.messages / maxVal) * plotH;
    const y = padT + plotH - barH;

    ctx.fillStyle = accent;
    ctx.fillRect(x, y, barW, barH);

    if (idx % 2 === 0 || dailyUsage.length <= 7) {
      ctx.fillStyle = textColor;
      ctx.font = "10px sans-serif";
      ctx.fillText(d.date.slice(5), x, h - 8);
    }
  });
}

function drawFeedbackChart(pos, neg) {
  const canvas = document.getElementById("feedbackChart");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  const styles = getComputedStyle(document.documentElement);
  const textColor = styles.getPropertyValue("--text-primary").trim() || "#0f172a";
  const mutedColor = styles.getPropertyValue("--text-muted").trim() || "#64748b";
  const success = styles.getPropertyValue("--success").trim() || "#10b981";
  const danger = styles.getPropertyValue("--danger").trim() || "#ef4444";

  const total = pos + neg;
  const cx = w / 2;
  const cy = h / 2 - 14;
  const radius = 64;

  if (total === 0) {
    ctx.strokeStyle = mutedColor;
    ctx.lineWidth = 18;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = mutedColor;
    ctx.font = "13px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("No feedback yet", cx, cy + 5);
    return;
  }

  const posAngle = (pos / total) * Math.PI * 2;
  ctx.lineWidth = 22;

  // Positive arc
  ctx.strokeStyle = success;
  ctx.beginPath();
  ctx.arc(cx, cy, radius, -Math.PI / 2, -Math.PI / 2 + posAngle);
  ctx.stroke();

  // Negative arc
  if (neg > 0) {
    ctx.strokeStyle = danger;
    ctx.beginPath();
    ctx.arc(cx, cy, radius, -Math.PI / 2 + posAngle, -Math.PI / 2 + Math.PI * 2);
    ctx.stroke();
  }

  ctx.fillStyle = textColor;
  ctx.font = "bold 16px sans-serif";
  ctx.textAlign = "center";
  ctx.fillText(`${Math.round((pos / total) * 100)}% 👍`, cx, cy + 6);

  ctx.font = "12px sans-serif";
  ctx.fillStyle = mutedColor;
  ctx.fillText(`Up: ${pos}  |  Down: ${neg}`, cx, h - 14);
}

function renderUsersTable(users) {
  usersTableBody.innerHTML = "";
  users.forEach((u) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${escapeHtml(u.username)}</td>
      <td>${escapeHtml(u.email)}</td>
      <td><span class="badge">${escapeHtml(u.role)}</span></td>
      <td>${u.conversation_count}</td>
      <td>${u.message_count}</td>
      <td><span class="badge ${u.is_active ? "active" : "disabled"}">${u.is_active ? "Active" : "Disabled"}</span></td>
      <td></td>
    `;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-secondary";
    btn.textContent = u.is_active ? "Disable" : "Enable";
    btn.addEventListener("click", async () => {
      try {
        await apiRequest(`/api/admin/users/${u.id}`, {
          method: "PATCH",
          body: JSON.stringify({ is_active: !u.is_active }),
        });
        showToast(`User ${u.is_active ? "disabled" : "enabled"}.`, "success");
        await loadDashboard();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    tr.lastElementChild.appendChild(btn);
    usersTableBody.appendChild(tr);
  });
}

function renderLogs(logsData) {
  flaggedTableBody.innerHTML = logsData.flagged_messages.length
    ? logsData.flagged_messages
        .map(
          (f) => `
      <tr>
        <td>${escapeHtml(f.username)}</td>
        <td>${escapeHtml(f.flag_reason || "Flagged")}</td>
        <td>${escapeHtml(f.content.slice(0, 140))}</td>
        <td>${new Date(f.created_at).toLocaleString()}</td>
      </tr>`
        )
        .join("")
    : '<tr><td colspan="4" style="color:var(--text-muted);">No flagged messages.</td></tr>';

  logsTableBody.innerHTML = logsData.logs.length
    ? logsData.logs
        .slice(0, 40)
        .map(
          (l) => `
      <tr>
        <td><span class="badge">${escapeHtml(l.level)}</span></td>
        <td>${escapeHtml(l.event)}</td>
        <td>${l.user_id ?? "-"}</td>
        <td>${escapeHtml(l.ip_address || "-")}</td>
        <td>${escapeHtml((l.details || "").slice(0, 120))}</td>
        <td>${new Date(l.created_at).toLocaleString()}</td>
      </tr>`
        )
        .join("")
    : '<tr><td colspan="6" style="color:var(--text-muted);">No logs recorded yet.</td></tr>';
}

async function loadDashboard() {
  try {
    const me = await apiRequest("/api/auth/me");
    if (me.role !== "admin") {
      showToast("Administrator access required.", "error");
      setTimeout(() => {
        window.location.href = "/";
      }, 900);
      return;
    }

    const [stats, users, logsData] = await Promise.all([
      apiRequest("/api/admin/stats"),
      apiRequest("/api/admin/users"),
      apiRequest("/api/admin/logs"),
    ]);

    lastStats = stats;
    renderStatsCards(stats);
    drawUsageChart(stats.daily_usage);
    drawFeedbackChart(stats.feedback_positive, stats.feedback_negative);
    renderUsersTable(users);
    renderLogs(logsData);
  } catch (err) {
    showToast(err.message, "error");
  }
}

refreshBtn.addEventListener("click", loadDashboard);
loadDashboard();
