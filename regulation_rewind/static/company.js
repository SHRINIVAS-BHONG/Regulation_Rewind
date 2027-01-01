import { page } from "/static/chrome.js";
import { el, nice } from "/static/datepicker.js";
import { toast } from "/static/motion.js";
import { api, signOut, whoAmI } from "/static/session.js";

const $ = (id) => document.getElementById(id);
const button = (text, onclick, className = "") => el("button", { type: "button", textContent: text, onclick, className });
const when = (time) => new Date(time).toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
const row = (title, detail, ...controls) => el("li", {}, el("div", {}, el("strong", { textContent: title }), el("span", { className: "soft", textContent: detail })), ...controls);
const attempt = async (job, done) => {
  try { await job(); if (done) toast(done); } catch (error) { toast(error.message); }
};
let me;

/* ---- asks for the password before something important ---- */
function ask(title, text, action, job) {
  $("ask-title").textContent = title;
  $("ask-text").textContent = text;
  $("ask-go").textContent = action;
  $("ask-password").value = $("ask-problem").textContent = "";
  $("ask-form").onsubmit = async (event) => {
    event.preventDefault();
    try { await job($("ask-password").value); $("ask").close(); }
    catch (error) { $("ask-problem").textContent = error.message; }
  };
  $("ask").showModal();
}
$("ask-cancel").onclick = () => $("ask").close();
$("ask").onclose = () => { $("ask-password").value = ""; };

/* ---- people ---- */
function showLink(token, text) {
  $("link").hidden = false;
  $("link-text").textContent = text;
  $("link-address").value = `${location.origin}/join#${token}`;
  $("link-address").select();
}
$("link-copy").onclick = () => attempt(() => navigator.clipboard.writeText($("link-address").value), "Link copied.");

async function drawTeam() {
  const { people, invitations } = await api("/api/team");
  $("team").replaceChildren(...people.map((person) => {
    const role = el("select", { onchange: () => attempt(() => api(`/api/team/${person.id}`, { method: "PATCH", json: { role: role.value } }), `${person.name} is now ${role.value}.`).then(refresh) },
      ...["viewer", "editor", "admin"].map((r) => el("option", { value: r, textContent: r[0].toUpperCase() + r.slice(1) })));
    role.setAttribute("aria-label", `Role of ${person.name}`);
    role.value = person.role;
    const mine = person.id === me.id;
    return row(mine ? `${person.name} (you)` : person.name, `${person.email}${person.two_step ? ", two-step sign-in on" : ""}`, role,
      mine ? "" : button("New password link", () => attempt(async () => {
        const { token, days } = await api(`/api/team/${person.id}/new-password`, { method: "POST" });
        showLink(token, `Send this to ${person.name}. It works once, for ${days} days.`);
      })),
      mine ? "" : button("Remove", () => confirm(`Remove ${person.name}? They are signed out at once.`) && attempt(() => api(`/api/team/${person.id}`, { method: "DELETE" }), `${person.name} was removed.`).then(refresh)));
  }));
  $("waiting").replaceChildren(...invitations.map((i) => row(i.email, `Invited as ${i.role}, until ${when(i.expires_at)}`,
    button("Cancel invitation", () => attempt(() => api(`/api/team/invitations/${i.id}`, { method: "DELETE" }), "Invitation cancelled.").then(refresh)))));
}
$("invite").onsubmit = (event) => {
  event.preventDefault();
  attempt(async () => {
    const email = $("invite-email").value.trim();
    const { token, days } = await api("/api/team/invitations", { json: { email, role: $("invite-role").value } });
    showLink(token, `Send this to ${email} yourself, in a way you trust. It works once, for ${days} days.`);
    $("invite-email").value = "";
    await refresh();
  });
};

/* ---- my sign-in ---- */
function drawMe() {
  $("company-name").textContent = me.company;
  $("hello").textContent = `Signed in as ${me.name}, ${me.role}`;
  $("two-step-state").textContent = me.two_step ? "On. Signing in needs your password and a code from your phone." : "Off. Turn it on so a stolen password is not enough.";
  $("two-step").textContent = me.two_step ? "Turn off" : "Set up two-step sign-in";
  $("devices").replaceChildren(...me.sessions.map((s) => row(s.current ? `${s.device} (this one)` : s.device, `Since ${when(s.created_at)}, last used ${when(s.used_at)}`,
    s.current ? "" : button("Sign out", () => attempt(() => api(`/api/me/sessions/${s.id}`, { method: "DELETE" }), "Signed out.").then(refresh)))));
  $("others").hidden = me.sessions.length < 2;
}
$("two-step").onclick = () => me.two_step
  ? ask("Turn off two-step sign-in?", "Your password alone will be enough to sign in.", "Turn off", async (password) => { await api("/api/me/two-step/off", { json: { password } }); await refresh(); })
  : ask("Set up two-step sign-in", "You need an authenticator app on your phone.", "Continue", async (password) => {
    const { secret } = await api("/api/me/two-step", { json: { password } });
    $("setup-key").textContent = secret.match(/.{1,4}/g).join(" ");
    $("set-up").hidden = false;
  });
$("confirm-code").onsubmit = (event) => {
  event.preventDefault();
  attempt(async () => {
    await api("/api/me/two-step/confirm", { json: { code: $("new-code").value } });
    $("set-up").hidden = true;
    $("setup-key").textContent = $("new-code").value = "";
    await refresh();
  }, "Two-step sign-in is on.");
};
$("change").onsubmit = (event) => {
  event.preventDefault();
  attempt(async () => {
    await api("/api/me/password", { json: { password: $("old").value, new_password: $("new").value } });
    $("change").reset();
    await refresh();
  }, "Password changed. Other devices were signed out.");
};
$("others").onclick = () => attempt(() => api("/api/me/sessions", { method: "DELETE" }), "Other devices were signed out.").then(refresh);
$("sign-out").onclick = () => signOut();

/* ---- activity and data ---- */
let oldest;
async function drawLog(older = false) {
  const found = await api(`/api/activity${older ? `?before=${oldest}` : ""}`);
  const rows = found.map((a) => row(`${a.who} ${a.what}`, `${a.about ? `${a.about}, ` : ""}${when(a.at)}`));
  if (older) $("activity").append(...rows); else $("activity").replaceChildren(...rows);
  oldest = found.at(-1)?.id;
  $("more").hidden = found.length < 50;
}
$("more").onclick = () => attempt(() => drawLog(true));
$("export").onclick = () => attempt(async () => {
  const address = URL.createObjectURL(await api("/api/export"));
  el("a", { href: address, download: "regulation-rewind-export.zip" }).click();
  setTimeout(() => URL.revokeObjectURL(address), 60000);
  await drawLog();
}, "Downloaded. The file is not encrypted, so keep it somewhere safe.");
$("delete").onclick = () => ask(`Delete ${me.company}?`, "All its people, policies and activity are deleted. This cannot be undone.", "Delete everything", async (password) => {
  await api("/api/company/delete", { json: { password } });
  await signOut();
});

async function refresh() {
  me = await whoAmI();
  if (!me) return location.replace("/sign-in");
  drawMe();
  const admin = me.role === "admin";
  for (const id of ["people", "log", "data"]) $(id).hidden = !admin;
  if (admin) await Promise.all([drawTeam(), drawLog()]);
}
refresh().then(page);
