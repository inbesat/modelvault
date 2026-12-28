"use strict";

// Searches Hugging Face's public model list straight from the browser. No login, and only listings:
// never weights. Everything that comes back is untrusted and is only ever shown as text.

const HUB = "https://huggingface.co";
const HUB_LIST = `${HUB}/api/models?`;
const HUB_ORDER = { downloads: "downloads", likes: "likes", newest: "createdAt", updated: "lastModified" };
const HUB_FIELDS = ["downloads", "likes", "createdAt", "lastModified", "gated", "pipeline_tag", "tags"];
const HUB_FORMATS = { gguf: "GGUF", safetensors: "safetensors", mlx: "MLX", onnx: "ONNX" };
const HUB_PAGE = 50;

function searchWords(typed) {
  const link = typed.trim().match(/^(?:https?:\/\/)?(?:www\.)?huggingface\.co\/([\w.-]+(?:\/[\w.-]+)?)/i);
  return link ? link[1] : typed.trim();
}

function hubAddresses({ words, sort, gguf, abliterated, format, task, license }) {
  const address = (search, filters) => {
    const query = new URLSearchParams({ sort: HUB_ORDER[sort] || HUB_ORDER.downloads, limit: HUB_PAGE });
    if (search) query.set("search", search);
    for (const f of filters) query.append("filter", f);
    for (const f of HUB_FIELDS) query.append("expand", f);
    return HUB_LIST + query;
  };
  const filters = gguf ? ["gguf"] : Object.hasOwn(HUB_FORMATS, format) ? [format] : [];
  if (/^[a-z][a-z0-9-]{1,64}$/.test(task || "")) filters.push(task);
  if (/^[a-z][a-z0-9.-]{1,64}$/.test(license || "")) filters.push("license:" + license);
  if (!abliterated) return [address(words, filters)];
  // Some say it only in the name and some only in the tags, so ask for both.
  return [address(`abliterated ${words}`.trim(), filters), address(words, [...filters, "abliterated"])];
}

function hubModel(m) {
  if (!m || typeof m.id !== "string" || !/^[\w.-]+(\/[\w.-]+)?$/.test(m.id)) return null;
  const tags = (Array.isArray(m.tags) ? m.tags : []).map(String);
  const day = (time) => (typeof time === "string" ? time.slice(0, 10) : null);
  return {
    repo: m.id, kind: m.pipeline_tag ? String(m.pipeline_tag).replaceAll("-", " ") : null,
    downloads: Number(m.downloads) || 0, likes: Number(m.likes) || 0, gated: Boolean(m.gated),
    updated: day(m.lastModified), created: day(m.createdAt),
    formats: Object.keys(HUB_FORMATS).filter((f) => tags.includes(f)).map((f) => HUB_FORMATS[f]),
    license: (tags.find((t) => t.startsWith("license:")) || "").slice(8) || null,
    abliterated: /ablit/i.test(m.id) || tags.some((t) => /^ablit/i.test(t)),
  };
}

function hubProblem(reply) {
  if (reply.status !== 429) return `Hugging Face couldn't answer (error ${reply.status}). Try again in a moment.`;
  const seconds = Number((reply.headers.get("RateLimit") || "").match(/t=(\d+)/)?.[1]);
  const minutes = Math.ceil(seconds / 60);
  const wait = !seconds ? "a few minutes" : minutes === 1 ? "1 minute" : `${minutes} minutes`;
  return `Hugging Face asks for a break after many searches. Try again in ${wait}.`;
}

class HubSearch {
  constructor(options, fetcher = (address) => fetch(address, { credentials: "omit" })) {
    this.field = HUB_ORDER[options.sort] || HUB_ORDER.downloads;
    this.fetcher = fetcher;
    this.seen = new Set();
    this.lists = hubAddresses(options).map((next) => ({ next, waiting: [] }));
  }

  get finished() {
    return this.lists.every((l) => !l.next && l.waiting.length === 0);
  }

  async fill(list) {
    while (list.waiting.length === 0 && list.next) {
      let reply;
      try {
        reply = await this.fetcher(list.next);
      } catch {
        throw new Error("Couldn't reach Hugging Face. Check your internet connection, then try again.");
      }
      if (!reply.ok) throw new Error(hubProblem(reply));
      list.waiting = (await reply.json()).filter(hubModel);
      const next = (reply.headers.get("Link") || "").match(/<([^>]+)>;\s*rel="next"/)?.[1];
      list.next = next && next.startsWith(HUB_LIST) ? next : null;
    }
  }

  // The next models in order. Each list is already sorted, so the best one is always at the front of one.
  async more(count) {
    const found = [];
    while (found.length < count) {
      try {
        await Promise.all(this.lists.map((l) => this.fill(l)));
      } catch (e) {
        if (found.length > 0) return found;     // the next call runs into the same problem and reports it
        throw e;
      }
      const ready = this.lists.filter((l) => l.waiting.length > 0);
      if (ready.length === 0) break;
      const rank = (l) => l.waiting[0][this.field] || 0;
      const model = hubModel(ready.reduce((a, b) => (rank(b) > rank(a) ? b : a)).waiting.shift());
      if (this.seen.has(model.repo)) continue;
      this.seen.add(model.repo);
      found.push(model);
    }
    return found;
  }
}

// The same facts as mv_details.py, from Hugging Face's answer about one model. The repo's owner chose some of this text.
function factsFrom(info) {
  const word = (v) => (typeof v === "string" && /^[\w.-]{1,80}$/.test(v) ? v : null);
  const number = (v) => (Number.isInteger(v) && v > 0 && v < 1e15 ? v : null);
  const { gguf, config, safetensors, pipeline_tag: task, tags } = info;
  const base = (Array.isArray(tags) ? tags : []).find((t) => /^base_model:\w[\w.-]{0,95}\/\w[\w.-]{0,95}$/.test(t));
  const precision = Object.entries(safetensors?.parameters || {})
    .filter(([k, n]) => /^(?:BF16|F(?:16|32|64)|F8_E[45]M[23]|[IU](?:8|16|32|64))$/.test(k) && number(n))
    .map(([k]) => k).sort();
  const found = { precision: precision.length ? precision : null, architecture: word(gguf?.architecture) || word(config?.model_type),
    parameters: number(gguf?.total) || number(safetensors?.total), context: number(gguf?.context_length) || number(config?.max_position_embeddings),
    task: word(task), base: base && base.slice("base_model:".length) };
  return Object.fromEntries(Object.entries(found).filter(([, value]) => value));
}

async function hubFacts(repo, commit, fetcher = (address) => fetch(address, { credentials: "omit" })) {
  const name = repo.split("/").map(encodeURIComponent).join("/");
  const reply = await fetcher(`https://huggingface.co/api/models/${name}/revision/${encodeURIComponent(commit)}`);
  return reply.ok ? { facts: factsFrom(await reply.json()), at: new Date().toISOString() } : { facts: {} };
}


function vaultStats(models) {
  const stats = { total: models.length, bytes: 0, verified: 0, stored: 0, incomplete: 0, damaged: 0, changed: 0 };
  for (const m of models) {
    if (["verified", "stored", "incomplete", "damaged"].includes(m.status)) stats[m.status]++;
    if (["stored", "verified"].includes(m.status)) stats.bytes += m.size;
    if (["gone", "changed"].includes(m.original?.kind)) stats.changed++;
  }
  return stats;
}

function matchesArchive(m, terms, format) {
  const fields = [m.repo, m.commit, m.license, m.family, m.architecture, m.task, ...(m.weights || []),
    ...(m.formats || []), ...(m.quantizations || [])].filter(Boolean).join(" ").toLowerCase();
  return (!format || (m.formats || []).includes(format)) && terms.every(term => fields.includes(term));
}
