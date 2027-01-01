// Runs before the page is drawn, so the wrong colours never flash.
document.documentElement.dataset.theme = localStorage.getItem("theme") || "";
document.documentElement.classList.toggle("calm", localStorage.getItem("effects") === "off");
