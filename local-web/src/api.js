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

export async function api(path, body = undefined, timeoutMs = 0) {
  const token = takeTokenFromHash();
  const options = { headers: { "X-ModelVault-Token": token } };
  const controller = timeoutMs ? new AbortController() : null;
  if (controller) options.signal = controller.signal;
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const alarm = controller && setTimeout(() => controller.abort(), timeoutMs);
  let reply;
  try {
    reply = await fetch(path, options);
  } catch {
    if (controller?.signal.aborted) {
      throw new ApiProblem("ModelVault took too long to respond. Try again.");
    }
    throw new ApiProblem("ModelVault isn't running. Start it again in the terminal with: python modelvault.py web --desktop");
  } finally {
    clearTimeout(alarm);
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
export const fetchSavedCard = (id) => api(`/api/card?id=${encodeURIComponent(String(id))}`);
export const fetchDetails = (id) => api(`/api/details?id=${encodeURIComponent(String(id))}`);
export const fetchPublishing = () => api("/api/publishing");
export const fetchHealth = () => api("/api/health");
export const fetchVersions = (id) => api(`/api/versions?id=${encodeURIComponent(String(id))}`);
export const fetchCompare = (fromId, toId) => api(`/api/compare?from=${encodeURIComponent(String(fromId))}&to=${encodeURIComponent(String(toId))}`);
export const fetchStatus = () => api("/api/status");
export const fetchQueue = (timeoutMs = 10000) => api("/api/queue", undefined, timeoutMs);
export const fetchQueueJob = (id) => api(`/api/queue/job?id=${encodeURIComponent(String(id))}`);
export const fetchJob = () => api("/api/job");
export const startJob = (body) => api("/api/jobs", body);
export const stopJob = () => api("/api/job/stop", {});
export const queueAction = (what, body = {}) => api(`/api/queue/${what}`, body);
export const saveCategory = (id, category, uncensored) => api("/api/category", { id, category, uncensored: Boolean(uncensored) });
export const setMark = (repo, important) => api("/api/mark", { repo, important: Boolean(important) });
export const openTelegramSetup = () => api("/api/setup", {});
export const openGithubSetup = () => api("/api/github", {});
