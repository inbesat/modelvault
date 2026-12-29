"use strict";

// Runs before the stylesheets (synchronous, in <head>) so the saved theme paints on
// the first frame and the desktop shell never flashes the other colour scheme.
// Uses its own key so a shared port with the classic web page never mixes settings.
try {
  const choice = localStorage.getItem("mv.theme");
  if (choice === "light" || choice === "dark") document.documentElement.setAttribute("data-theme", choice);
} catch { /* storage unavailable: keep the system theme */ }
