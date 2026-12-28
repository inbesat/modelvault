"""web/search.js, the part of the page that asks Hugging Face for its public model list. Runs in Node."""
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import mv_details
import mv_web

WEB = Path(__file__).parent.parent / "web"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs Node to run the page's script")


def js(body: str, **values):
    """Run the body with search.js loaded. `answer` is what a fake Hugging Face says per address."""
    script = (WEB / "search.js").read_text("utf-8") + """
    const given = JSON.parse(require("fs").readFileSync(0, "utf8"));
    const asked = [];
    const fetcher = async (address) => {
      asked.push(address);
      const page = given.pages[asked.length - 1] || {};
      if (page.offline) throw new TypeError("Failed to fetch");
      const headers = new Map(Object.entries(page.headers || {}));
      return { ok: (page.status || 200) < 400, status: page.status || 200,
               headers: { get: (n) => headers.get(n) ?? null }, json: async () => page.models || [] };
    };
    (async () => { """ + body + """ })().then((r) => console.log(JSON.stringify(r)));"""
    done = subprocess.run(["node", "-e", script], input=json.dumps({"pages": [], **values}), capture_output=True,
                          text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def model(name, downloads=0, **more):
    return {"id": name, "downloads": downloads, "likes": 1, "tags": [], "gated": False,
            "createdAt": "2026-01-01T00:00:00.000Z", "lastModified": "2026-02-01T00:00:00.000Z", **more}


def next_page(url):
    return {"Link": f'<{url}>; rel="next"'}


MORE = "https://huggingface.co/api/models?cursor=abc"
RUN = "const s = new HubSearch(given.options, fetcher);"
PLAIN = {"words": "", "sort": "downloads", "gguf": False, "abliterated": False}


@pytest.mark.parametrize("typed, words", [
    ("qwen 8b", "qwen 8b"), ("  qwen  ", "qwen"), ("https://huggingface.co/owner/name", "owner/name"),
    ("huggingface.co/owner/name/tree/main?x=1", "owner/name"), ("https://evil.example/a/b", "https://evil.example/a/b")])
def test_a_pasted_link_finds_that_model(typed, words):
    assert js("return searchWords(given.typed)", typed=typed) == words


def test_the_question_asked_matches_the_filters():
    ask = "return hubAddresses(given.options)"
    [plain] = js(ask, options={**PLAIN, "words": "a&b=c"})
    assert plain.startswith("https://huggingface.co/api/models?") and "search=a%26b%3Dc" in plain
    assert "sort=downloads" in plain and "filter" not in plain
    [gguf] = js(ask, options={**PLAIN, "sort": "newest", "gguf": True})
    assert "sort=createdAt" in gguf and "filter=gguf" in gguf
    named, tagged = js(ask, options={**PLAIN, "words": "qwen", "abliterated": True, "gguf": True})
    assert "search=abliterated+qwen" in named and "filter=abliterated" not in named
    assert "search=qwen" in tagged and "filter=gguf" in tagged and "filter=abliterated" in tagged


def test_an_unknown_order_falls_back_to_downloads():
    assert "sort=downloads" in js("return hubAddresses(given.options)", options={**PLAIN, "sort": "evil"})[0]


def test_results_come_page_by_page():
    pages = [{"models": [model("a/1", 9), model("a/2", 8)], "headers": next_page(MORE)}, {"models": [model("a/3", 7)]}]
    first, half, rest, end, asked = js(RUN + """
        const names = (l) => l.map((m) => m.repo);
        const first = names(await s.more(2)), half = s.finished;
        return [first, half, names(await s.more(2)), s.finished, asked];""", options=PLAIN, pages=pages)
    assert (first, half, rest, end) == (["a/1", "a/2"], False, ["a/3"], True)
    assert asked[1] == MORE


def test_two_lists_become_one_in_order_without_repeats():
    pages = [{"models": [model("a/named", 9), model("a/both", 5)]}, {"models": [model("b/tagged", 7), model("a/both", 5)]}]
    names = js(RUN + "return (await s.more(9)).map((m) => m.repo)", options={**PLAIN, "abliterated": True}, pages=pages)
    assert names == ["a/named", "b/tagged", "a/both"]


def test_only_hugging_face_is_followed():
    pages = [{"models": [model("a/1")], "headers": next_page("https://evil.example/api/models?x")}]
    assert js(RUN + "await s.more(5); return [s.finished, asked.length]", options=PLAIN, pages=pages) == [True, 1]


def test_a_result_holds_what_the_page_shows():
    m = model("a/1", 45_416_287, tags=["gguf", "abliterated", "license:mit"], pipeline_tag="text-generation", gated="auto")
    [r] = js(RUN + "return s.more(1)", options=PLAIN, pages=[{"models": [m]}])
    assert r == {"repo": "a/1", "kind": "text generation", "downloads": 45_416_287, "likes": 1, "gated": True,
                 "updated": "2026-02-01", "created": "2026-01-01", "formats": ["GGUF"], "license": "mit",
                 "abliterated": True}


def test_odd_entries_are_left_out():
    odd = [{"id": "a/b?x=<script>"}, {"id": 5}, {}, None, model("a/fine")]
    assert js(RUN + "return (await s.more(9)).map((m) => m.repo)", options=PLAIN, pages=[{"models": odd}]) == ["a/fine"]


@pytest.mark.parametrize("page, words", [
    ({"offline": True}, "internet connection"), ({"status": 500}, "error 500"),
    ({"status": 429, "headers": {"RateLimit": '"api";r=0;t=126'}}, "3 minutes"),
    ({"status": 429}, "a few minutes")])
def test_problems_are_explained(page, words):
    assert words in js(RUN + "try { await s.more(1) } catch (e) { return e.message }", options=PLAIN, pages=[page])


def test_a_failed_page_can_be_asked_for_again():
    pages = [{"offline": True}, {"models": [model("a/1")]}]
    assert js(RUN + "await s.more(1).catch(() => 0); return (await s.more(1)).length", options=PLAIN, pages=pages) == 1


def test_a_problem_halfway_loses_no_results():
    pages = [{"models": [model("a/1")], "headers": next_page(MORE)}, {"offline": True}, {"offline": True},
             {"models": [model("a/2")]}]
    assert js(RUN + """
        const first = (await s.more(2)).map((m) => m.repo), problem = await s.more(1).catch((e) => e.message);
        return [first, problem, (await s.more(1)).map((m) => m.repo)];""", options=PLAIN, pages=pages) == [
            ["a/1"], "Couldn't reach Hugging Face. Check your internet connection, then try again.", ["a/2"]]


def test_both_pages_may_ask_hugging_face_and_nobody_else():
    [rule] = json.loads((WEB / "vercel.json").read_text("utf-8"))["headers"]
    for policy in (mv_web.HEADERS["Content-Security-Policy"], rule["headers"][0]["value"]):
        [allowed] = re.findall(r"connect-src ([^;]+)", policy)
        assert set(allowed.split()) - {"'self'", "http://127.0.0.1:8391"} == {"https://huggingface.co"}


def test_the_website_asks_for_an_update_when_modelvault_on_the_pc_is_too_old():
    api = re.search(r"^async function api\(.*?^}", (WEB / "app.js").read_text("utf-8"), re.S | re.M)[0]
    said = js("""
      class Problem extends Error {} class NotConnected extends Problem {}
      const PC = "", token = "", fetch = async () => ({ ok: false, status: 404, json: async () => ({ error: given.error }) });
      const said = [];
      for (const SITE of [true, false]) {
        """ + api + """
        await api("/api/publishing").catch((e) => said.push(e.message));
      }
      return said;""", error="Nothing here.")
    assert "newest setup file" in said[0] and said[1] == "Nothing here."


def note(job, own="Making owner/tiny public"):
    """What stands under a model's Public download heading while this command runs."""
    page = (WEB / "app.js").read_text("utf-8")
    parts = "\n".join(re.search(rf"^function {name}\(.*?^}}", page, re.S | re.M)[0]
                      for name in ("human", "timeLeft", "percentOf", "numbers", "tellBusy"))
    return js(parts + """
      const job = given.job, note = { dataset: { own: given.own } };
      tellBusy(note);
      return [note.hidden, note.textContent || ""];""", job=job, own=own)


HALF = {"done": 50_000_000, "total": 100_000_000, "speed": 1_000_000, "left": 50}


def test_a_model_page_shows_how_far_its_upload_is():
    hidden, text = note({"state": "running", "title": "Making owner/tiny public", "progress": HALF})
    assert not hidden and text.startswith("Uploading") and "50.0%" in text and "about 1 min left" in text
    assert "Starting" in note({"state": "running", "title": "Making owner/tiny public", "progress": None})[1]


def test_a_model_page_says_what_it_is_waiting_for():
    hidden, text = note({"state": "running", "title": "Verifying big/model", "progress": {**HALF, "left": 3600}})
    assert not hidden and "Verifying big/model" in text and "about 60 min left" in text and "one thing at a time" in text
    assert "Verifying big/model" in note({"state": "running", "title": "Verifying big/model", "progress": None})[1]


@pytest.mark.parametrize("job", [None, {"state": "done", "title": "Verifying big/model", "progress": HALF}])
def test_a_model_page_shows_no_note_when_nothing_runs(job):
    assert note(job)[0]


TOLD = {"gguf": {"total": 134_515_008, "architecture": "llama", "context_length": 8192}, "pipeline_tag": "text-generation",
        "tags": ["gguf", "base_model:quantized:owner/base", "base_model:owner/base"]}
ODD = {"gguf": {"total": "many", "architecture": "<b>", "context_length": -1}, "config": ["x"], "pipeline_tag": {"a": 1},
       "tags": ["base_model:../../x", 7]}


@pytest.mark.parametrize("info", [TOLD, ODD, {}, {"config": {"max_position_embeddings": 16384},
                                                  "safetensors": {"parameters": {"BF16": 60, "F32": 5, "X": 7}}}, {"tags": None, "gguf": None, "config": {"model_type": "qwen3_5"},
                                                  "safetensors": {"total": 2_000_000_000}}])
def test_the_website_reads_the_same_facts_as_modelvault(info):
    about = SimpleNamespace(**info)
    if "safetensors" in info:
        about.safetensors = SimpleNamespace(**info["safetensors"])
    assert js("return factsFrom(given.info)", info=info) == mv_details.facts_of(about)


def test_the_website_asks_hugging_face_about_the_stored_version():
    ask = "return [await hubFacts('owner/tiny', 'abc', fetcher), asked]"
    known, asked = js(ask, pages=[{"models": TOLD}])
    assert asked == ["https://huggingface.co/api/models/owner/tiny/revision/abc"]
    assert known["facts"]["context"] == 8192 and known["at"]
    assert js(ask, pages=[{"status": 404}])[0] == {"facts": {}}


def test_each_list_in_the_menu_holds_the_right_models():
    page = (WEB / "app.js").read_text("utf-8")
    parts = "\n".join([re.search(r"^const SHELVES = .*?;$", page, re.S | re.M)[0],
                       re.search(r"^function onShelf\(.*?^}", page, re.S | re.M)[0]])
    models = [{"id": 1, "status": "verified", "important": True, "original": {"kind": "gone"}},
              {"id": 2, "status": "stored", "original": {"kind": "live"}},
              {"id": 3, "status": "damaged"}, {"id": 4, "status": "incomplete"}]
    shown = js(parts + """
      const published = new Set([2]);
      return Object.fromEntries(SHELVES.map(([shelf]) => [shelf, given.models.filter((m) => onShelf(m, shelf)).map((m) => m.id)]));
      """, models=models)
    assert shown == {"": [1, 2, 3, 4], "verified": [1], "stored": [2], "damaged": [3], "incomplete": [4],
                     "public": [2], "lost": [1], "important": [1]}


def test_every_part_the_script_looks_up_is_in_the_page():
    script, page = ((WEB / name).read_text("utf-8") for name in ("app.js", "index.html"))
    assert "byId(" not in (WEB / "pages.js").read_text("utf-8")
    wanted = set(re.findall(r'byId\("([\w-]+)"\)', script))
    assert {"shelves", "job", "connection"} <= wanted <= set(re.findall(r'id="([\w-]+)"', page))


def test_item_progress_and_missing_estimates_never_display_byte_speed_or_nan():
    for progress in ({"unit": "items", "label": "Scan", "done": 2, "total": 8},
                     {"done": 0, "total": 0}):
        _, text = note({"state": "running", "title": "Scan", "progress": progress})
        assert "NaN" not in text and "left" not in text
        if "unit" in progress:
            assert "2 of 8 items" in text and "25.0%" in text


def test_discovery_filters_and_old_gguf_link():
    import urllib.parse
    options = {**PLAIN, "task": "text-generation", "format": "safetensors", "license": "apache-2.0"}
    [url] = js("return hubAddresses(given.options)", options=options)
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["filter"] == [
        "safetensors", "text-generation", "license:apache-2.0"]
    [url] = js("return hubAddresses(given.options)", options={**options, "gguf": True})
    assert "filter=gguf" in url and "filter=safetensors" not in url


def test_dashboard_excludes_incomplete_and_damaged_sizes():
    rows = [dict(status=s, size=n, original={"kind": k}) for s, n, k in (
        ("stored", 12, "live"), ("verified", 6, "gone"), ("incomplete", 1000, "changed"), ("damaged", 2000, "live"))]
    assert js("return vaultStats(given.rows)", rows=rows) == {
        "total": 4, "bytes": 18, "verified": 1, "stored": 1, "incomplete": 1, "damaged": 1, "changed": 2}


def test_vault_search_combines_format_and_terms():
    m = {"repo": "owner/Alpha", "formats": ["GGUF"], "quantizations": ["Q4_K_M"], "license": "MIT"}
    assert js('return matchesArchive(given.m, ["alpha", "q4", "mit"], "GGUF")', m=m)
    assert not js('return matchesArchive(given.m, ["alpha"], "ONNX")', m=m)
