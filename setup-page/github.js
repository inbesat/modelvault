"use strict";

const byId = (id) => document.getElementById(id);
const NEW_KEY = "https://github.com/settings/personal-access-tokens/new?name=Model+uploads&expires_in=90&contents=write";

const found = location.hash.match(/^#token=([\w-]+)$/);
if (found) {
  sessionStorage.setItem("token", found[1]);
  history.replaceState(null, "", "/");
}

function show(now, editing) {
  const done = now.step === "done" && !editing;
  byId("form").hidden = done;
  byId("done").hidden = !done;
  byId("title").textContent = done ? "Publishing is set up" : "Set up publishing";
  document.title = `${byId("title").textContent} - ModelVault`;
  if (now.repo) {
    byId("repo").value = byId("link").href = `https://github.com/${now.repo}`;
    byId("link").textContent = now.repo;
  }
  byId("key").required = now.step !== "done";
  byId("key").placeholder = now.step === "done" ? "Saved. Leave empty to keep it" : "github_pat_...";
  byId("expires").hidden = !now.expires;
  if (now.expires) {
    const day = new Date(`${now.expires}T00:00:00`).toLocaleDateString(undefined, { dateStyle: "long" });
    byId("expires").textContent = `The key works until ${day}. After that, make a new one and paste it here.`;
  }
}

async function send(step, body) {
  const problem = byId("problem");
  problem.textContent = "";
  byId("wait").textContent = { state: "Loading...", save: "Checking the key with GitHub...", remove: "Removing the key..." }[step];
  for (const button of document.querySelectorAll("button")) button.disabled = true;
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
      byId("key").value = "";
      show(answer);
      if (body) byId("title").focus();
    } else {
      problem.textContent = answer.error;
    }
  } catch {
    problem.textContent = "The setup has closed. Open it again from ModelVault to continue.";
  }
  byId("wait").textContent = "";
  for (const button of document.querySelectorAll("button")) button.disabled = false;
}

byId("make").href = NEW_KEY;
byId("form").addEventListener("submit", (e) => {
  e.preventDefault();
  send("save", Object.fromEntries(new FormData(e.target)));
});
byId("change").addEventListener("click", () => {
  show({ step: "done", repo: byId("link").textContent }, true);
  byId("repo").focus();
});
byId("remove").addEventListener("click", () => {
  if (confirm("Remove the key from this PC? Models that are already public stay public. To cancel the key itself, delete it on GitHub.")) send("remove", {});
});

send("state");
