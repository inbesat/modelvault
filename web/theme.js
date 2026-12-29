"use strict";

// Runs before the stylesheet (synchronous, in <head>) so the saved theme paints on
// the first frame and the page never flashes the other colour scheme. The theme
// switch in app.js keeps this attribute in sync at runtime.
try {
  const choice = localStorage.getItem("theme");
  if (choice === "light" || choice === "dark") document.documentElement.setAttribute("data-theme", choice);
} catch { /* storage unavailable: keep the system theme */ }
