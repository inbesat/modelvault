"use strict";

// Runs before the stylesheet (synchronous, in <head>) so the saved theme paints on
// the first frame. The switch in site.js keeps the attribute in sync at runtime and
// recolours anything already drawn.
try {
  const choice = localStorage.getItem("site.theme");
  if (choice === "light" || choice === "dark") document.documentElement.setAttribute("data-theme", choice);
} catch { /* storage unavailable: keep the system theme */ }
