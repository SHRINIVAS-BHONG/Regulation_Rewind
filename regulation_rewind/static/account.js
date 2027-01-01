import { page } from "/static/chrome.js";
import { api, enter } from "/static/session.js";

const $ = (id) => document.getElementById(id);
const link = location.hash.slice(1); // after the #, so it never reaches a server's log
if (link) history.replaceState(null, "", location.pathname);
let kind = { "/sign-up": "up", "/join": "join" }[location.pathname] || "in";

const TEXT = {
  in: ["Welcome back", "", "Sign in", "New here? ", "/sign-up", "Create a company account"],
  up: ["Create your company", "You will be its first admin, and can then invite others.", "Create account", "Have an account? ", "/sign-in", "Sign in"],
  join: ["Join your company", "", "Join", "", "", ""],
  new: ["Choose a new password", "", "Save and sign in", "", "", ""],
};
function draw() {
  const [heading, intro, go, before, href, text] = TEXT[kind];
  $("heading").textContent = document.title = heading;
  $("intro").textContent = intro;
  $("go").textContent = go;
  $("other").replaceChildren(before, ...(href ? [Object.assign(document.createElement("a"), { href, textContent: text })] : []));
  for (const part of document.querySelectorAll("[data-for]")) part.hidden = !part.dataset.for.split(" ").includes(kind);
  $("password").autocomplete = kind === "in" ? "current-password" : "new-password";
}
draw();

if (kind === "join") {
  api("/api/auth/link", { json: { token: link } }).then((found) => {
    kind = found.new_password ? "new" : "join";
    TEXT.join[0] = `Join ${found.company}`;
    TEXT[kind][1] = found.new_password ? `For ${found.email}. This also signs you out everywhere else.` : `You were invited as ${found.role}, with ${found.email}.`;
    draw();
  }).catch((error) => {
    for (const part of document.querySelectorAll("[data-for], #go")) part.hidden = true;
    $("heading").textContent = "This link does not work";
    $("intro").textContent = error.message;
  });
}

$("reveal").onclick = () => {
  const hidden = $("password").type === "password";
  $("password").type = hidden ? "text" : "password";
  $("reveal").textContent = hidden ? "Hide" : "Show";
};
const value = (id) => $(id).value.trim();
$("account").onsubmit = async (event) => {
  event.preventDefault();
  const empty = [...document.querySelectorAll("#account label:not([hidden]) input:not([type=checkbox])")].find((i) => !i.value.trim());
  if (empty) { $("problem").textContent = "Fill in every box first."; return empty.focus(); }
  const password = $("password").value;
  const [path, json] = {
    in: ["sign-in", { email: value("email"), password, code: value("code"), stay: $("stay").checked }],
    up: ["sign-up", { company: value("firm"), name: value("name"), email: value("email"), password }],
    join: ["join", { token: link, name: value("name"), password }],
    new: ["join", { token: link, password }],
  }[kind];
  $("go").disabled = true;
  $("problem").textContent = "";
  try {
    await enter(`/api/auth/${path}`, json);
    location.replace(kind === "up" ? "/company" : "/app#policies");
  } catch (error) {
    const first = error.needsCode && $("code-row").hidden;
    if (error.needsCode) { $("code-row").hidden = false; $("code").value = ""; $("code").focus(); }
    if (first) $("intro").textContent = error.message; else $("problem").textContent = error.message;
    $("go").disabled = false;
  }
};
page();
