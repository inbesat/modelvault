// Local loopback API client for the private desktop UI (127.0.0.1 only).
// Mirrors the sessionStorage token and error semantics of ModelVault's Python HTTP server.

export class ApiProblem extends Error {}

export function takeTokenFromHash() {
  const found = location.hash.match(/^#token=([\w-]+)$/);
  if (found) {
    sessionStorage.setItem("token", found[1]);
    history.replaceState(null, "", "#/vault");
  }
  return sessionStorage.getItem("token") || "";
}

export async function api(path, body = undefined) {
  const token = takeTokenFromHash();
  const options = { headers: { "X-ModelVault-Token": token } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let reply;
  try {
    reply = await fetch(path, options);
  } catch {
    throw new ApiProblem("ModelVault isn't running. Start it again in the terminal with: python modelvault.py web");
  }
  let data;
  try {
    data = await reply.json();
  } catch {
    throw new ApiProblem(`Unexpected response from ModelVault (${reply.status}).`);
  }
  if (!reply.ok) throw new ApiProblem(data.error || `Request failed (${reply.status}).`);
  return data;
}

export const fetchLocalVault = () => api("/api/local/vault");
export const fetchLocalModel = (id) => api(`/api/local/model?id=${encodeURIComponent(String(id))}`);
export const fetchLocalOutbox = () => api("/api/local/outbox");
export const fetchInspect = (link) => api(`/api/inspect?link=${encodeURIComponent(link || "")}`);
export const fetchEvidence = (repo) => api(`/api/evidence?repo=${encodeURIComponent(repo || "")}`);
export const fetchCard = (repo) => api(`/api/card?repo=${encodeURIComponent(repo || "")}`);
export const fetchPublishing = () => api("/api/publishing");
export const fetchJob = () => api("/api/job");
export const startJob = (body) => api("/api/jobs", body);
export const stopJob = () => api("/api/job/stop", {});
export const setMark = (repo, important) => api("/api/mark", { repo, important: Boolean(important) });
export const openTelegramSetup = () => api("/api/setup", {});
export const openGithubSetup = () => api("/api/github", {});
