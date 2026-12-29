"use strict";

// The home page: a story about one real file, told while scrolling, and then the newest models.
let leaveHome = () => {};
let onThemeChange = () => {};

function pattern(sha, label) {
  const make = (tag, props) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
    return node;
  };
  const svg = make("svg", { viewBox: "0 0 16 16", class: "pattern", "shape-rendering": "crispEdges", ...(label ? { role: "img", "aria-label": label } : { "aria-hidden": "true" }) });
  svg.append(make("path", { d: patternPath(sha) }));
  return svg;
}

const round = (n) => human(n).replace(".0 ", " ");

function chapter(name, title, ...rest) {
  return h("section", { class: `chapter ${name}` }, h("div", { class: "words" }, h("div", {}, h(name === "hero" ? "h1" : "h2", {}, title), ...rest)));
}

function homePage() {
  const newest = models.slice().sort((a, b) => String(b.published).localeCompare(String(a.published)));
  const intro = [h("p", {}, "Download them without an account. Every file has a checksum, so you can check that nothing changed.")];
  if (newest.length === 0) {
    return [h("div", { class: "story still" }, chapter("hero", "Open AI models, kept exactly as they were", ...intro,
      h("p", {}, h("strong", {}, "No models have been published yet."), " They appear here once they are.")))];
  }
  const [m] = newest;
  const [file] = bySize(m.files);
  const { unit, cubes } = cubesFor(file.size);
  const groups = file.sha256.match(/.{4}/g).map((four) => h("span", {}, four));
  const canvas = h("canvas", { "aria-hidden": "true" });
  const stage = h("div", { class: "stage" }, canvas, pattern(file.sha256));
  const chapters = [
    chapter("hero", "Open AI models, kept exactly as they were", ...intro,
      h("p", { class: "go" }, h("a", { class: "button main", href: "#/models" }, "See the models")),
      h("p", { class: "caption" }, h("a", { href: `#/model/${m.id}` }, file.path), `, ${human(file.size)}. `,
        h("span", { class: "in-3d" }, `Each cube is ${round(unit)} of it. `), "The pattern is its checksum.")),
    chapter("parts", "Big files come in parts",
      h("p", {}, "GitHub takes files up to 2 GB, so larger ones are split. One command downloads the parts, joins them and checks the result."),
      h("p", {}, "If your internet drops, run it again and it carries on where it stopped.")),
    chapter("check", "One changed byte would show",
      h("p", {}, "A checksum is a short code worked out from every byte of a file. This is the one for the file you're looking at, four characters for each row of cubes."),
      h("p", { class: "sum", role: "img", "aria-label": `SHA-256 ${file.sha256}` }, groups),
      h("p", {}, "Your download has to give the same code. If it doesn't, the command won't keep the file.")),
    chapter("copy", "The original can go away",
      h("p", {}, "People delete models, rename them or make them private. These copies are stored separately, so losing the original doesn't take them down.")),
  ];
  const story = h("div", { class: "story still" }, h("div", { class: "behind" }, stage), chapters);
  const page = [story, h("section", { class: "wide newest" }, h("h2", {}, "Newest models"),
    h("ul", { class: "models" }, newest.slice(0, 3).map((x) => row(x, "h3"))),
    h("p", { class: "go" }, h("a", { class: "button", href: "#/models" }, models.length > 3 ? `See all ${models.length} models` : "Search all models")))];
  tellStory(story, stage, canvas, chapters, { bits: bitsOf(file.sha256), cubes, onRow: (n) => groups.forEach((g, i) => g.classList.toggle("on", i < n)) });
  return page;
}

/** Adds the 3D object and ties it to the scrolling. Without 3D, or if the visitor prefers less motion, the flat pattern stays. */
async function tellStory(story, stage, canvas, chapters, file) {
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const tooShort = window.innerHeight < 540;       // a phone on its side has no room for both
  if (calm.matches || tooShort || navigator.connection?.saveData) return;
  let left = false;
  leaveHome = () => { left = true; onThemeChange = () => {}; };
  let scene;
  try {
    const { start } = await import("/scene.js");
    if (left || !story.isConnected) return;
    story.classList.remove("still");        // first, because the scene measures its canvas
    scene = start(canvas, file);
    onThemeChange = scene.recolour;
  } catch {
    story.classList.add("still");           // no WebGL here
    return;
  }

  // 0 at the first chapter, 1 at the second, and so on. The last one counts up to 4 as it leaves.
  const follow = () => {
    const at = window.scrollY - story.offsetTop;
    const i = Math.max(0, chapters.findLastIndex((c) => c.offsetTop <= at));
    scene.scrollTo(i + Math.min(1, Math.max(0, (at - chapters[i].offsetTop) / chapters[i].offsetHeight)));
  };
  const point = (e) => {
    if (e.pointerType === "mouse" && window.scrollY < story.offsetTop + story.offsetHeight) {
      scene.pointAt((e.clientX / innerWidth) * 2 - 1, (e.clientY / innerHeight) * 2 - 1);
    }
  };
  const theme = matchMedia("(prefers-color-scheme: dark)");
  const room = (c) => {
    const words = c.firstElementChild;
    return words.clientHeight - words.firstElementChild.offsetHeight - parseFloat(getComputedStyle(words).paddingBottom);
  };
  const sized = new ResizeObserver(() => { scene.resize(chapters.map(room)); follow(); });
  const quiet = () => { leaveHome(); story.classList.add("still"); };
  window.addEventListener("scroll", follow, { passive: true });
  window.addEventListener("pointermove", point, { passive: true });
  theme.addEventListener("change", scene.recolour);
  calm.addEventListener("change", quiet);
  canvas.addEventListener("webglcontextlost", quiet);
  sized.observe(stage);
  leaveHome = () => {
    leaveHome = () => {};
    onThemeChange = () => {};
    window.removeEventListener("scroll", follow);
    window.removeEventListener("pointermove", point);
    theme.removeEventListener("change", scene.recolour);
    calm.removeEventListener("change", quiet);
    canvas.removeEventListener("webglcontextlost", quiet);
    sized.disconnect();
    scene.stop();
  };
}
