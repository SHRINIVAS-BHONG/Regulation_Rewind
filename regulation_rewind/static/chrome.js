// What every page shares: the light and dark button, and the effects.
import { start } from "/static/effects.js";
import { spreadFrom } from "/static/motion.js";

const root = document.documentElement;
const dark = () => (root.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";

export function themeButton(button) {
  const name = () => { root.classList.toggle("night", dark()); button.setAttribute("aria-label", `Use ${dark() ? "light" : "dark"} colours`); };
  button.onclick = () => spreadFrom(button, () => {
    root.dataset.theme = dark() ? "light" : "dark";
    localStorage.setItem("theme", root.dataset.theme);
    name();
  });
  name();
}

export function page() {
  themeButton(document.getElementById("theme"));
  start();
}
