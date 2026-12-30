// Who is signed in. The access token stays in this page's memory, where it dies with the page.
// The refresh token is in a cookie that no script can read, this one included.
const HINT = "signed-in"; // "stay" or "brief": saves asking the server on every visit
const IDLE = 15 * 60000;
let token = "", renewing = null;

export const mayBeSignedIn = () => Boolean(localStorage.getItem(HINT));

async function send(path, options = {}) {
  const headers = { ...options.headers, ...(token && { Authorization: `Bearer ${token}` }) };
  if (options.json) {
    headers["Content-Type"] = "application/json";
    options = { ...options, method: options.method || "POST", body: JSON.stringify(options.json) };
  }
  return fetch(path, { ...options, headers });
}

function accept(tokens) {
  token = tokens.access_token;
  localStorage.setItem(HINT, tokens.stay ? "stay" : "brief");
  localStorage.setItem("active", Date.now());
}

// One tab at a time, because each refresh token works once.
function renew() {
  if (!mayBeSignedIn()) return Promise.resolve(false);
  const job = async () => {
    const reply = await fetch("/api/auth/refresh", { method: "POST" });
    if (reply.ok) { accept(await reply.json()); return true; }
    token = "";
    if (reply.status === 401) localStorage.removeItem(HINT);
    return false;
  };
  renewing ??= (navigator.locks ? navigator.locks.request("strata-refresh", job) : job()).finally(() => { renewing = null; });
  return renewing;
}

export async function api(path, options) {
  if (!token && mayBeSignedIn()) await renew();
  let reply = await send(path, options);
  if (reply.status === 401 && token && await renew()) reply = await send(path, options);
  if (reply.status === 204) return null;
  if (reply.ok && !reply.headers.get("content-type")?.includes("json")) return reply.blob();
  const body = await reply.json().catch(() => ({}));
  if (!reply.ok) {
    const detail = Array.isArray(body.detail) ? body.detail.map((d) => d.msg).join("; ") : body.detail;
    const error = new Error(detail || `Something went wrong (${reply.status}). Please try again.`);
    throw Object.assign(error, { status: reply.status, needsCode: body.needs_code });
  }
  return body;
}

// Sign in, sign up or join: each answers with tokens.
export async function enter(path, json) { accept(await api(path, { json })); }

export async function signOut(to = "/") {
  await fetch("/api/auth/sign-out", { method: "POST" }).catch(() => {});
  leave(to);
}
function leave(to) {
  token = "";
  for (const name of [HINT, "active", "recent"]) localStorage.removeItem(name); // questions can say a lot
  location.replace(to); // a fresh page, so no private text stays on the screen
}

// A sign-in on a shared computer ends by itself after 15 idle minutes, in every tab.
let noted = 0;
for (const kind of ["pointerdown", "keydown", "scroll"]) {
  addEventListener(kind, () => {
    if (Date.now() - noted < 10000 || !mayBeSignedIn()) return;
    noted = Date.now();
    localStorage.setItem("active", noted);
  }, { passive: true });
}
const idle = () => localStorage.getItem(HINT) === "brief" && Date.now() - (+localStorage.getItem("active") || 0) > IDLE;
setInterval(() => { if (idle()) signOut("/sign-in"); }, 20000);
addEventListener("storage", (event) => { if (event.key === HINT && !event.newValue && token) leave("/sign-in"); });

export async function whoAmI() {
  if (!mayBeSignedIn()) return null;
  if (idle()) { await signOut("/sign-in"); return null; }
  return api("/api/me").catch(() => null);
}
