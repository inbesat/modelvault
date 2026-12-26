import pytest

import modelvault as mv


@pytest.mark.parametrize("link, expected", [
    ("owner/name", ("owner/name", None, None)),
    ("gpt2", ("gpt2", None, None)),
    ("https://huggingface.co/owner/name", ("owner/name", None, None)),
    ("huggingface.co/owner/name/", ("owner/name", None, None)),
    ("https://hf.co/owner/name?x=1#files", ("owner/name", None, None)),
    ("https://huggingface.co/owner/name/tree/main", ("owner/name", "main", None)),
    ("https://huggingface.co/owner/name/blob/main/a/b.gguf", ("owner/name", "main", "a/b.gguf")),
    ("https://huggingface.co/owner/name/resolve/abc/x%20y.gguf?download=true",
     ("owner/name", "abc", "x y.gguf")),
])
def test_accepts_model_links(link, expected):
    assert mv.parse_link(link) == expected


@pytest.mark.parametrize("link", [
    "https://evil.example/owner/name", "https://huggingface.co.evil.example/a/b",
    "https://huggingface.co/datasets/a/b", "https://huggingface.co/", "a/b/c", "", "own er/name",
])
def test_rejects_other_links(link):
    with pytest.raises(mv.VaultError):
        mv.parse_link(link)


def entry(path, size=20_000_000):
    return {"path": path, "size": size, "sha256": "x", "git_sha1": None}


def picked(files, **kw):
    options = {"only": None, "pattern": None, "take_all": False, "yes": True} | kw
    return {f["path"] for f in mv.choose_files({"files": files}, *options.values())}


def test_suggests_q4_k_m_with_vision_file_and_small_files():
    files = [entry("m-Q8_0.gguf"), entry("m-Q4_K_M.gguf"), entry("mmproj-F16.gguf"), entry("config.json", 10)]
    assert picked(files) == {"m-Q4_K_M.gguf", "mmproj-F16.gguf", "config.json"}


def test_link_to_one_shard_takes_the_whole_set():
    shards = [entry(f"big-Q5-0000{i}-of-00003.gguf") for i in (1, 2, 3)]
    files = shards + [entry("other-Q4_K_M.gguf")]
    assert picked(files, only=shards[1]["path"]) == {s["path"] for s in shards}


def test_skips_older_copies_of_the_same_weights():
    files = [entry("model.safetensors"), entry("pytorch_model.bin")]
    assert picked(files) == {"model.safetensors"}
    assert picked(files, take_all=True) == {"model.safetensors", "pytorch_model.bin"}


def test_pattern_selects_and_reports_no_match():
    files = [entry("m-Q5_K_M.gguf"), entry("m-Q4_K_M.gguf"), entry("README.md", 5)]
    assert picked(files, pattern="*q5_k_m*") == {"m-Q5_K_M.gguf", "README.md"}
    with pytest.raises(mv.VaultError):
        picked(files, pattern="*nothing*")


def test_split_covers_every_byte_once():
    assert mv.split_parts(0, 10) == []
    assert mv.split_parts(10, 10) == [(0, 10)]
    assert mv.split_parts(25, 10) == [(0, 10), (10, 10), (20, 5)]


def test_real_part_size_fits_the_free_limit():
    assert mv.PART_SIZE % mv.BLOCK == 0
    assert mv.PART_SIZE < 2_000_000_000


@pytest.mark.parametrize("name", ["../x", "a/../../x", "/etc/passwd", "C:/x", "a\\..\\x", "", "a:b", "x\x00y"])
def test_unsafe_file_names_are_refused(tmp_path, name):
    with pytest.raises(mv.VaultError):
        mv.safe_target(tmp_path, name)


@pytest.mark.parametrize("helper", [
    "mtp-m-Q4_K_M.gguf", "lora/m-LoRA-Q4_K_M.gguf", "imatrix-m-Q4_K_M.gguf", "m-Q4_K_M-extra.gguf"])
def test_small_helper_files_are_never_suggested_as_the_model(helper):
    files = [entry(helper, 700_000_000), entry("m-Q4_K_M.gguf", 20_000_000_000)]
    assert picked(files) == {"m-Q4_K_M.gguf"}


def test_a_full_model_with_mtp_in_its_name_is_still_suggested():
    files = [entry("Big-MTP-Q4_K_M.gguf", 18_000_000_000), entry("Big-MTP-Q8_0.gguf", 30_000_000_000)]
    assert picked(files) == {"Big-MTP-Q4_K_M.gguf"}


def test_uncommon_version_names_still_get_a_middle_sized_suggestion():
    files = [entry("m-UD-IQ2_XS.gguf", 24_000_000_000), entry("m-UD-Q4_K_XL.gguf", 36_000_000_000),
             entry("m-UD-Q8_K_XL.gguf", 62_000_000_000)]
    assert picked(files) == {"m-UD-Q4_K_XL.gguf"}
