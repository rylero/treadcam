// Spotify remote: controls the Spotify app (which keeps playing audio in the background)
// through the Web API. PKCE login, so no client secret lives in this static site.
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const KEY = "treadcam.spotify.";
  const get = (k) => { try { return localStorage.getItem(KEY + k); } catch { return null; } };
  const set = (k, v) => { try { v == null ? localStorage.removeItem(KEY + k) : localStorage.setItem(KEY + k, v); } catch {} };
  const REDIRECT = location.origin + location.pathname;
  const SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing";
  let now = null, nowAt = 0, pollTimer = 0;

  const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

  async function login() {
    if (window.treadcamRunning?.()) { status("Finish your run before connecting. Logging in leaves this page.", true); return; }
    const clientId = ($("spClient").value || get("client") || "").trim();
    if (!/^[0-9a-f]{32}$/i.test(clientId)) { status("Paste your Spotify app's Client ID first (32 characters).", true); openSetup(true); return; }
    set("client", clientId);
    const verifier = b64url(crypto.getRandomValues(new Uint8Array(48)));
    sessionStorage.setItem(KEY + "verifier", verifier);
    const challenge = b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
    location.href = "https://accounts.spotify.com/authorize?" + new URLSearchParams({
      response_type: "code", client_id: clientId, scope: SCOPES, redirect_uri: REDIRECT,
      code_challenge_method: "S256", code_challenge: challenge,
    });
  }

  async function tokenRequest(params) {
    const r = await fetch("https://accounts.spotify.com/api/token", {
      method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ client_id: get("client"), ...params }),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error_description || j.error || r.status);
    set("access", j.access_token);
    set("expires", String(Date.now() + (j.expires_in - 60) * 1000));
    if (j.refresh_token) set("refresh", j.refresh_token);
  }

  async function handleRedirect() {
    const q = new URLSearchParams(location.search);
    if (!q.has("code") && !q.has("error")) return;
    history.replaceState(null, "", REDIRECT);
    if (q.get("error")) { status("Spotify login cancelled.", true); return; }
    try {
      await tokenRequest({ grant_type: "authorization_code", code: q.get("code"), redirect_uri: REDIRECT,
        code_verifier: sessionStorage.getItem(KEY + "verifier") || "" });
    } catch (e) { status("Spotify login failed: " + e.message + ". Check the Redirect URI in your Spotify app.", true); }
  }

  async function token() {
    if (!get("access")) return null;
    if (Date.now() > +get("expires")) {
      try { await tokenRequest({ grant_type: "refresh_token", refresh_token: get("refresh") }); }
      catch { logout(); status("Spotify session expired. Connect again.", true); return null; }
    }
    return get("access");
  }

  async function api(method, path, body) {
    const t = await token(); if (!t) throw Object.assign(new Error("not connected"), { status: 401 });
    const r = await fetch("https://api.spotify.com/v1" + path, {
      method, headers: { Authorization: "Bearer " + t, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (r.status === 204 || r.status === 202) return null;
    const j = await r.json().catch(() => null);
    if (!r.ok) throw Object.assign(new Error(j?.error?.message || "HTTP " + r.status), { status: r.status, reason: j?.error?.reason });
    return j;
  }

  async function refresh() {
    try {
      now = await api("GET", "/me/player?additional_types=episode"); nowAt = Date.now();
      render();
    } catch (e) {
      if (e.status === 401) { logout(); }
      else status("Spotify: " + e.message, true);
    }
  }

  async function control(action) {
    const paths = { play: ["PUT", "/me/player/play"], pause: ["PUT", "/me/player/pause"],
                    next: ["POST", "/me/player/next"], prev: ["POST", "/me/player/previous"] };
    try {
      await api(...paths[action]);
    } catch (e) {
      if (e.status === 404 || e.reason === "NO_ACTIVE_DEVICE") {
        // Nothing active: hand playback to the first device Spotify knows (your phone, if the app is open).
        const d = await api("GET", "/me/player/devices").catch(() => null);
        const dev = d?.devices?.find((x) => x.type === "Smartphone") || d?.devices?.[0];
        if (dev) { await api("PUT", "/me/player", { device_ids: [dev.id], play: true }).catch(() => {}); }
        else { status("Open the Spotify app and start any song once, then come back.", true); return; }
      } else if (e.status === 403) { status("Spotify only allows remote control with Premium.", true); return; }
      else { status("Spotify: " + e.message, true); return; }
    }
    status("");
    setTimeout(refresh, 350);
  }

  function fmt(ms) { const s = Math.max(0, Math.floor(ms / 1000)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }

  function render() {
    const connected = !!get("access");
    $("spConnect").hidden = connected;
    $("spPlayer").hidden = !connected;
    if (!connected) return;
    const item = now?.item;
    $("spTitle").textContent = item ? item.name : "Nothing playing";
    $("spArtist").textContent = item ? (item.artists || []).map((a) => a.name).join(", ") || item.show?.name || "" : "Start a song in Spotify, or tap play";
    const art = item?.album?.images?.slice(-1)[0]?.url || item?.images?.slice(-1)[0]?.url;
    $("spArt").hidden = !(art && /^https:\/\//.test(art));
    if (art && /^https:\/\//.test(art) && $("spArt").src !== art) $("spArt").src = art;
    $("spPlay").textContent = now?.is_playing ? "❚❚" : "▶";
    $("spPlay").setAttribute("aria-label", now?.is_playing ? "Pause" : "Play");
    tickProgress();
  }

  function tickProgress() {
    const item = now?.item;
    if (!item) { $("spBar").style.width = "0"; $("spTime").textContent = ""; return; }
    const pos = Math.min(item.duration_ms, (now.progress_ms || 0) + (now.is_playing ? Date.now() - nowAt : 0));
    $("spBar").style.width = (100 * pos / item.duration_ms).toFixed(1) + "%";
    $("spTime").textContent = `${fmt(pos)} / ${fmt(item.duration_ms)}`;
    if (now.is_playing && pos >= item.duration_ms) refresh();
  }

  function logout() { ["access", "refresh", "expires"].forEach((k) => set(k, null)); now = null; render(); }
  function status(t, err) { $("spMsg").textContent = t || ""; $("spMsg").className = err ? "err" : "muted"; }
  function openSetup(open) { $("spSetup").open = open; }

  function poll() {
    clearInterval(pollTimer);
    if (!get("access") || document.visibilityState !== "visible") return;
    refresh();
    pollTimer = setInterval(() => { refresh(); }, 5000);
  }

  // wiring
  $("spRedirect").textContent = REDIRECT;
  $("spClient").value = get("client") || "";
  $("spLogin").onclick = login;
  $("spCopy").onclick = async () => {
    try { await navigator.clipboard.writeText(REDIRECT); $("spCopy").textContent = "Copied"; }
    catch { getSelection().selectAllChildren($("spRedirect")); }
  };
  $("spPlay").onclick = () => control(now?.is_playing ? "pause" : "play");
  $("spNext").onclick = () => control("next");
  $("spPrev").onclick = () => control("prev");
  $("spLogout").onclick = (e) => { e.preventDefault(); logout(); };
  document.addEventListener("visibilitychange", poll);
  setInterval(tickProgress, 1000);
  if (!get("client")) openSetup(true);

  handleRedirect().then(() => { render(); poll(); });
})();
