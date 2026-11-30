const $ = (selector) => document.querySelector(selector);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtTime = (iso) => String(iso).replace("T", " ");

async function api(path, options = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = body.detail;
    throw new Error(Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : detail || res.statusText);
  }
  return res.json();
}

// ---- cameras ---------------------------------------------------------------
const cards = {};

function createCard(camera) {
  const root = document.createElement("article");
  root.className = "card";
  root.innerHTML = `
    <header><strong></strong><span class="badge"></span></header>
    <img alt="live stream">
    <footer>
      <label><input type="checkbox"> Detection enabled</label>
      <span class="meta"></span>
    </footer>`;
  // Set once: re-setting src would reconnect the MJPEG stream on every refresh.
  root.querySelector("img").src = `/api/stream/${encodeURIComponent(camera.id)}`;
  const toggle = root.querySelector("input");
  toggle.addEventListener("change", async () => {
    try {
      await api(`/api/cameras/${encodeURIComponent(camera.id)}`, {
        method: "PUT", body: JSON.stringify({ enabled: toggle.checked }),
      });
    } catch (err) { setMessage(err.message); }
    refresh();
  });
  return {
    root, toggle,
    title: root.querySelector("strong"),
    badge: root.querySelector(".badge"),
    meta: root.querySelector(".meta"),
  };
}

function renderCameras(cameras) {
  for (const camera of cameras) {
    if (!cards[camera.id]) {
      cards[camera.id] = createCard(camera);
      $("#cameras").appendChild(cards[camera.id].root);
    }
    const card = cards[camera.id];
    card.title.textContent = `${camera.id} · ${camera.name}`;
    card.badge.textContent = camera.connected ? "LIVE" : "OFFLINE";
    card.badge.className = `badge ${camera.connected ? "live" : "offline"}`;
    card.toggle.checked = camera.enabled;
    const last = camera.last_alert_time
      ? new Date(camera.last_alert_time * 1000).toLocaleTimeString() : "never";
    card.meta.textContent = `${camera.fps} fps · last alert ${last}`;
  }
}

// ---- settings --------------------------------------------------------------
let settingsDirty = false;

function renderSettings(settings) {
  if (settingsDirty) return;  // don't overwrite what the user is typing
  $("#mode").value = settings.mode;
  $("#phone").value = settings.phone_number;
  $("#cooldown").value = settings.cooldown_seconds;
}

function setMessage(text) {
  $("#msg").textContent = text;
}

$("#settings").addEventListener("input", () => { settingsDirty = true; });

$("#settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({
        mode: $("#mode").value,
        phone_number: $("#phone").value.trim(),
        cooldown_seconds: Number($("#cooldown").value),
      }),
    });
    settingsDirty = false;
    setMessage("Saved. Applies from the next detection tick.");
  } catch (err) { setMessage(err.message); }
  refresh();
});

$("#test").addEventListener("click", async () => {
  try {
    await api("/api/test-alert", { method: "POST" });
    setMessage("Test alert sent.");
  } catch (err) { setMessage(err.message); }
  refresh();
});

// ---- tables ----------------------------------------------------------------
function renderEvents(events) {
  $("#events").innerHTML = events.map((e) => `
    <tr>
      <td>${esc(fmtTime(e.timestamp))}</td>
      <td>${esc(e.camera_id)}</td>
      <td>${esc(e.person_count)}</td>
      <td>${esc(e.confidence)}</td>
      <td>${e.snapshot_path
        ? `<a href="/snapshots/${encodeURIComponent(e.snapshot_path)}" target="_blank">
             <img src="/snapshots/${encodeURIComponent(e.snapshot_path)}" alt="snapshot"></a>`
        : "–"}</td>
    </tr>`).join("");
}

function renderNotifications(rows) {
  $("#notifications").innerHTML = rows.map((n) => `
    <tr>
      <td>${esc(fmtTime(n.timestamp))}</td>
      <td>#${esc(n.event_id)}</td>
      <td>${esc(n.channel)}</td>
      <td>${esc(n.target_phone)}</td>
      <td><span class="badge ${esc(n.status)}">${esc(n.status)}</span></td>
      <td>${esc(n.details)}</td>
    </tr>`).join("");
}

// ---- refresh loop ----------------------------------------------------------
async function refresh() {
  try {
    const [cameras, settings, events, notifications] = await Promise.all([
      api("/api/cameras"), api("/api/settings"),
      api("/api/events?limit=30"), api("/api/notifications?limit=30"),
    ]);
    renderCameras(cameras);
    renderSettings(settings);
    renderEvents(events);
    renderNotifications(notifications);
    $("#conn").textContent = "online";
    $("#conn").className = "badge live";
  } catch (err) {
    $("#conn").textContent = "server unreachable";
    $("#conn").className = "badge offline";
  }
}

refresh();
setInterval(refresh, 3000);
