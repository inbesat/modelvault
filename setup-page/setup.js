"use strict";

const byId = (id) => document.getElementById(id);
const all = (selector) => document.querySelectorAll(selector);
const TITLES = { known: "Connect Telegram", login: "Connect Telegram", code: "Enter the code", password: "Enter your password",
  channel: "Choose the channel", done: "Telegram is connected" };
const WAITS = { state: "Loading...", login: "Asking Telegram for a code...", code: "Logging in...", password: "Logging in...",
  use: "Looking for your channel...", look: "Looking for your channel...", channel: "Connecting the channel...", create: "Making the channel..." };

const found = location.hash.match(/^#token=([\w-]+)$/);
if (found) {
  sessionStorage.setItem("token", found[1]);
  history.replaceState(null, "", "/");
}
let shown = "";

function show(now) {
  for (const part of all("[data-step]")) part.hidden = part.dataset.step !== now.step;
  for (const name of all("[data-name]")) name.textContent = now.name;
  byId("title").textContent = document.title = TITLES[now.step];
  document.title += " - ModelVault";
  byId("bot").hidden = !now.bot;
  for (const id of ["api_id", "api_hash"]) {
    byId(id).required = !now.saved;
    byId(id).placeholder = now.saved ? "Saved. Leave empty to keep it" : "";
  }
  byId("channels").replaceChildren(...now.channels.map((c) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "main";
    button.textContent = "Use this channel";
    button.setAttribute("aria-label", `Use the channel ${c.title}`);
    button.addEventListener("click", () => send("channel", { id: c.id }));
    const title = document.createElement("strong");
    title.textContent = c.title;
    const row = document.createElement("li");
    row.append(title, button);
    return row;
  }));
  byId("found").hidden = now.channels.length === 0;
  byId("none").hidden = now.channels.length > 0;
  byId("chosen").textContent = now.title;
  byId("site").hidden = byId("site-link").hidden = !now.site;
  if (now.site) byId("site-link").href = now.site;
  if (now.step === shown) return;
  if (shown) (document.querySelector(`[data-step="${now.step}"] input`) || byId("title")).focus();
  shown = now.step;
}

async function send(step, body) {
  const problem = byId("problem");
  problem.textContent = "";
  byId("wait").textContent = WAITS[step];
  for (const button of all("button")) button.disabled = true;
  const options = { headers: { "X-ModelVault-Token": sessionStorage.getItem("token") || "" } };
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  try {
    const reply = await fetch(`/api/${step}`, options);
    const answer = await reply.json();
    if (reply.ok) {
      for (const secret of all('input[type="password"], #api_id, #code')) secret.value = "";
      show(answer);
    } else {
      problem.textContent = answer.error;
      if (step === "code" && answer.error.includes("expired")) await send("state").then(() => { problem.textContent = answer.error; });
    }
  } catch {
    problem.textContent = "The setup has closed. Open ModelVault setup again to continue.";
  }
  byId("wait").textContent = "";
  for (const button of all("button")) button.disabled = false;
}

for (const form of all("form")) {
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    send(form.dataset.send, Object.fromEntries(new FormData(form)));
  });
}
for (const button of all("button[data-send]")) button.addEventListener("click", () => send(button.dataset.send, {}));

function logInAgain() {
  for (const part of all("[data-step]")) part.hidden = part.dataset.step !== "login";
  byId("title").textContent = TITLES.login;
  byId("problem").textContent = "";
  shown = "login";
  byId("phone").focus();
}
byId("other").addEventListener("click", logInAgain);
byId("again").addEventListener("click", logInAgain);

send("state");
