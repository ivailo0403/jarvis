"""search_documents: reading Word/Excel/PowerPoint/OpenDocument/e-book/PDF/text files, keeping the index
fresh, finding passages by words and by meaning, and keeping secrets and JARVIS's own folders out."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from jarvis.config import DEFAULTS
from jarvis.tools import Guard, Risk, ToolContext, build_registry
from jarvis.tools import documents as D


def _zip(path: Path, parts: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return path


def _docx(path: Path, *paras: str) -> Path:
    body = "".join(f'<w:p><w:r><w:t xml:space="preserve">{p}</w:t></w:r></w:p>' for p in paras)
    return _zip(path, {"word/document.xml": f'<w:document xmlns:w="x"><w:body>{body}</w:body></w:document>'})


def _pdf(path: Path, text: str) -> Path:
    """A one-page PDF with a line of text (written by hand: no PDF library needed)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))
    return path


# Meaning without a model: words that mean the same thing share a dimension, in either language.
CONCEPTS = {"paint": 0, "боя": 0, "бои": 0, "colour": 0, "supplier": 1, "доставчик": 1, "vendor": 1,
            "price": 2, "prices": 2, "цени": 2, "cost": 2, "dog": 3, "куче": 3, "mortgage": 4, "ипотека": 4}


class FakeEmbedder:
    def __init__(self, dims: int = 8) -> None:
        self.dims, self.calls, self.query_prefix = dims, 0, ""

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dims
        for w in D.re.findall(r"[^\W_]+", text.lower()):
            if w in CONCEPTS:
                v[CONCEPTS[w]] += 1.0
        v[-1] += 0.01  # never all zeros
        return v

    def embed(self, texts):
        self.calls += 1
        return [self._vec(t) for t in texts]

    def query(self, text):
        return self._vec(text)

    def up(self):
        return True


@pytest.fixture
def setup(tmp_path: Path):
    docs = tmp_path / "Documents"
    docs.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = {**DEFAULTS, "documents": {"folders": [str(docs)], "start_delay": 3600}, "services": []}
    ctx = ToolContext(workspace=ws, allowed_roots=[docs, ws], data_dir=tmp_path / "data", cfg=cfg)
    ix = D.indexer(ctx, start=False)
    ix.embedder = FakeEmbedder()
    yield ctx, ix, docs
    D.close_all()


def test_passages_overlap_and_stay_short():
    text = " ".join(f"Sentence number {i} is about the store." for i in range(200))
    parts = D.passages(text)
    assert len(parts) > 5 and all(len(p) <= D.CHUNK for p in parts)
    assert parts[0].startswith("Sentence number 0") and parts[-1].endswith("store.")
    words = set(text.split())
    assert all(p.split()[0] in words and p.split()[-1] in words for p in parts)  # whole words at both ends
    joined = " ".join(parts)
    assert all(f"number {i} " in joined for i in range(200))
    assert D.passages("") == [] and D.passages("short note") == ["short note"]


def test_reads_office_files_ebooks_pdf_and_old_text(tmp_path: Path):
    docx = _docx(tmp_path / "a.docx", "Offer for Hameleon", "Paint 5 L &amp; brushes")
    assert D.extract(docx).split("\n")[:2] == ["Offer for Hameleon", "Paint 5 L & brushes"]
    xlsx = _zip(tmp_path / "b.xlsx", {
        "xl/workbook.xml": '<workbook><sheets><sheet name="Prices" sheetId="1"/></sheets></workbook>',
        "xl/sharedStrings.xml": "<sst><si><t>Item</t></si><si><t>Боя бяла</t></si></sst>",
        "xl/worksheets/sheet1.xml": '<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr">'
                                    '<is><t>Price</t></is></c></row><row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2"><v>23.5</v></c>'
                                    '</row></sheetData></worksheet>'})
    assert D.extract(xlsx) == "Sheet Prices:\nItem\tPrice\nБоя бяла\t23.5"
    pptx = _zip(tmp_path / "c.pptx", {"ppt/slides/slide2.xml": "<p:sld><a:p><a:t>Second</a:t></a:p></p:sld>",
                                      "ppt/slides/slide1.xml": "<p:sld><a:p><a:t>First</a:t></a:p></p:sld>"})
    assert D.extract(pptx).replace("\n", " ").split() == ["Slide", "1:", "First", "Slide", "2:", "Second"]
    odt = _zip(tmp_path / "d.odt", {"content.xml": "<office:text><text:h>Plan</text:h><text:p>Run 10 km</text:p></office:text>"})
    assert D.extract(odt).split() == ["Plan", "Run", "10", "km"]
    epub = _zip(tmp_path / "e.epub", {
        "META-INF/container.xml": '<container><rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>',
        "OEBPS/book.opf": '<package><manifest><item id="c2" href="two.xhtml"/><item id="c1" href="one.xhtml"/></manifest>'
                          '<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>',
        "OEBPS/one.xhtml": "<html><body><p>Chapter one</p></body></html>",
        "OEBPS/two.xhtml": "<html><body><p>Chapter two</p><script>alert(1)</script></body></html>"})
    assert D.extract(epub).split() == ["Chapter", "one", "Chapter", "two"]
    pdf = _pdf(tmp_path / "f.pdf", "Mortgage contract Postbank")
    assert "Mortgage contract Postbank" in D.extract(pdf)
    old = tmp_path / "g.txt"
    old.write_bytes("Цени на боя".encode("cp1251"))
    assert D.extract(old) == "Цени на боя"
    page = tmp_path / "h.html"
    page.write_text("<html><style>p{}</style><p>Hello&nbsp;there</p><p>again</p></html>", encoding="utf-8")
    assert D.extract(page).split() == ["Hello", "there", "again"]
    rtf = tmp_path / "i.rtf"
    rtf.write_text(r"{\rtf1\ansi{\*\generator x}\b Bold \b0 text\par next \'e1}", encoding="ascii")
    assert D.extract(rtf).split() == ["Bold", "text", "next", "б"]
    (tmp_path / "broken.docx").write_bytes(b"not a zip")
    with pytest.raises(zipfile.BadZipFile):
        D.extract(tmp_path / "broken.docx")


def test_walk_skips_secrets_hidden_folders_and_jarvis_itself(tmp_path: Path):
    root = tmp_path / "Docs"
    for rel in ["notes.md", "Business/plan.docx", "passwords.txt", ".env", "id_rsa", "~$plan.docx", "photo.jpg",
                "node_modules/x.md", ".git/readme.md", "jarvis/README.md", "jarvis/data/memo.txt", "keys/api.key",
                "Bank recovery codes.txt", "Project/notes.txt", "lol passes.txt", "pw.txt", "My logins.md",
                "пароли.txt", "Passport scan notes.txt", "compass bearings.md", "bypass plan.txt"]:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    found = sorted(str(p.relative_to(root)).replace("\\", "/") for p in D.walk([root], [root / "jarvis"]))
    assert found == ["Business/plan.docx", "Passport scan notes.txt", "Project/notes.txt", "bypass plan.txt",
                     "compass bearings.md", "notes.md"]


def test_lists_of_logins_are_private_whatever_the_name():
    assert D.looks_private("facebook\nivo.petrov@gmail.com : Qwerty!9\ninstagram\nivo@abv.bg: Sledo2024")
    assert D.looks_private("Gmail\nuser: ivo\npassword: hunter2\n")
    assert D.looks_private("fb  Qwerty!9\nig  Sledo2024x\nbank  Ab12cd34\nmail Zz9!kk11")
    assert not D.looks_private("Supplier Dulux: white paint 15 L costs 89 euro.\nRollers 6.50 each.")
    assert not D.looks_private("Price list\nDulux 15L 89.00\nRoller 25cm 6.50\nTape 48mm 2.20\nBrush 5cm 3.10")
    assert not D.looks_private("Meeting notes. Email: sales@shop.bg is the address for orders. We agreed on prices.")


def test_private_files_are_dropped_from_an_existing_index(setup):
    ctx, ix, docs = setup
    (docs / "plan.md").write_text("Grow the store with paint offers.", encoding="utf-8")
    (docs / "accounts.txt").write_text("fb\nivo@abv.bg : Qwerty!9\nig\nivo@gmail.com : Sledo2024\n", encoding="utf-8")
    ix.index.put(D._key(docs / "lol passes.txt"), 1.0, 9, ["gmail ivo Qwerty!9"])  # indexed before the new rules
    ix.index.put(D._key(docs / "accounts.txt"), 1.0, 9, ["fb\nivo@abv.bg : Qwerty!9\nig\nivo@gmail.com : Sledo2024"])
    ix.index.set_meta("privacy", "1")
    ix.refresh()
    paths = set(ix.index.known())
    assert D._key(docs / "lol passes.txt") not in paths
    assert ix.index.counts()["passages"] == 1  # only plan.md has text now
    assert ix.index.text_of(D._key(docs / "accounts.txt")) == ""  # read again, kept out as private
    hits, _ = ix.search("Qwerty gmail password")
    assert all("Qwerty" not in h["text"] for h in hits)
    for f in ctx.data_dir.glob("documents.sqlite3*"):  # no leftovers in the files themselves (WAL included)
        raw = f.read_bytes()
        assert b"Qwerty!9" not in raw and b"Sledo2024" not in raw, f.name


def test_index_reads_changes_and_forgets_removed_files(setup):
    ctx, ix, docs = setup
    a = docs / "Suppliers"
    a.mkdir()
    _docx(a / "offer.docx", "Supplier Dulux: white paint 15 L costs 89 euro.")
    (docs / "dog.md").write_text("Sledo is a tracking dog. Training every morning.", encoding="utf-8")
    done = ix.refresh()
    assert done == {"read": 2, "removed": 0, "embedded": 2, "complete": True}
    assert ix.index.counts() == {"files": 2, "with_text": 2, "passages": 2, "vectors": 2}
    assert ix.refresh()["read"] == 0  # nothing changed: nothing read again

    (docs / "dog.md").write_text("Sledo is a tracking dog. Training every evening now.", encoding="utf-8")
    import os
    import time

    os.utime(docs / "dog.md", (time.time() + 5, time.time() + 5))
    assert ix.refresh()["read"] == 1
    hits, _ = ix.search("evening training")
    assert "every evening now" in hits[0]["text"]

    (a / "offer.docx").unlink()
    assert ix.refresh()["removed"] == 1
    assert ix.index.counts()["files"] == 1


def test_finds_by_meaning_across_languages_and_by_words(setup):
    ctx, ix, docs = setup
    (docs / "prices.txt").write_text("Vendor list: white paint, 89 euro for 15 litres.", encoding="utf-8")
    (docs / "loan.txt").write_text("Ипотека в Пощенска банка, 2.45% лихва.", encoding="utf-8")
    (docs / "walks.txt").write_text("Walk the dog at seven. Bring water.", encoding="utf-8")
    ix.refresh()
    reg = build_registry(ctx.cfg)
    out = reg.get("search_documents").func(ctx, query="цени на боя от доставчик")  # no shared words at all
    first = out.split("\n")[1]
    assert first.startswith("1. ") and first.endswith("prices.txt (part 1)")
    assert "by meaning and words" in out
    out = reg.get("search_documents").func(ctx, query="mortgage")
    assert out.split("\n")[1].endswith("loan.txt (part 1)")
    # without the meaning model, exact words still work
    ix.embedder = None
    out = reg.get("search_documents").func(ctx, query="water")
    assert "walks.txt" in out.split("\n")[1] and "words only" in out
    assert reg.get("search_documents").func(ctx, query="zebra").startswith("Nothing in your documents matches")


def test_results_hide_secrets_and_keep_the_files_own_spelling(setup):
    ctx, ix, docs = setup
    (docs / "Bank Notes.TXT").write_text("Card 4111 1111 1111 1111, PIN: 4821. Mortgage at Postbank.", encoding="utf-8")
    ix.refresh()
    out = build_registry(ctx.cfg).get("search_documents").func(ctx, query="mortgage postbank")
    assert "4111" not in out and "4821" not in out and "[hidden]" in out
    assert str(docs / "Bank Notes.TXT") in out


def test_folder_filter_and_two_passages_per_file(setup):
    ctx, ix, docs = setup
    (docs / "A").mkdir()
    (docs / "B").mkdir()
    (docs / "A" / "long.txt").write_text(" ".join(["Paint prices change every month."] * 120), encoding="utf-8")
    (docs / "B" / "other.txt").write_text("Paint prices at the other store.", encoding="utf-8")
    ix.refresh()
    hits, _ = ix.search("paint prices", limit=10)
    assert [h["path"].rsplit("/", 1)[-1] for h in hits].count("long.txt") == 2
    hits, _ = ix.search("paint prices", under=str(docs / "B"))
    assert [h["path"].rsplit("/", 1)[-1] for h in hits] == ["other.txt"]


def test_new_embedding_model_redoes_the_vectors(setup):
    ctx, ix, docs = setup
    (docs / "n.txt").write_text("Dog training notes.", encoding="utf-8")
    ix.refresh()
    assert ix.index.meta("dims") == "8"
    ix.embedder = FakeEmbedder(dims=12)
    (docs / "m.txt").write_text("More dog notes.", encoding="utf-8")
    ix.refresh()
    assert ix.index.meta("dims") == "12" and ix.index.counts()["vectors"] == 2
    hits, used = ix.search("куче")
    assert used and {h["path"].rsplit("/", 1)[-1] for h in hits} == {"n.txt", "m.txt"}


def test_empty_index_starts_reading_and_says_so(setup):
    ctx, ix, docs = setup
    poked = []
    ix.poke = lambda: poked.append(1)
    out = build_registry(ctx.cfg).get("search_documents").func(ctx, query="anything")
    assert poked and out.startswith("Your documents aren't read yet")


def test_index_tool_status_add_and_remove(setup, tmp_path: Path):
    ctx, ix, docs = setup
    ix.poke = lambda: None
    t = build_registry(ctx.cfg).get("documents_index")
    extra = tmp_path / "Business"
    extra.mkdir()
    (extra / "plan.md").write_text("Expand the paint section.", encoding="utf-8")
    assert t.func(ctx, action="add", folder=str(extra)) == f"Added {extra.resolve()}. Reading it now."
    assert D.folders_for(ctx.cfg, ctx.data_dir) == [docs, extra.resolve()]
    ix.refresh()
    status = t.func(ctx)
    assert "Files: 1 (1 with text); passages: 1, 1 with meaning" in status and str(extra.resolve()) in status
    assert t.func(ctx, action="remove", folder=str(docs)).startswith(f"{docs.resolve()} isn't one of the folders you added")
    assert t.func(ctx, action="remove", folder=str(extra)).startswith("Removed")
    ix.refresh()
    assert ix.index.counts()["files"] == 0
    # adding a folder outside the user's folders asks first; searching never does
    assert t.risk_for({"action": "add", "folder": "/somewhere/else"}, ctx) == Risk.CONFIRM
    assert t.risk_for({"action": "add", "folder": str(docs / "x")}, ctx) == Risk.SAFE
    assert build_registry(ctx.cfg).get("search_documents").risk_for({"query": "x"}, ctx) == Risk.SAFE


def test_never_indexes_jarvis_data_even_if_added(setup):
    ctx, ix, docs = setup
    ix.poke = lambda: None
    (ctx.data_dir / "memo.txt").write_text("secret plans", encoding="utf-8")
    build_registry(ctx.cfg).get("documents_index").func(ctx, action="add", folder=str(ctx.data_dir))
    ix.refresh()
    assert ix.index.counts()["files"] == 0


def test_embedder_retries_a_too_long_passage_shorter(monkeypatch):
    import httpx

    e = D.Embedder("http://127.0.0.1:9/v1")
    seen = []

    def post(texts, timeout=None):
        seen.append([len(t) for t in texts])
        if any(len(t) > 300 for t in texts):
            raise httpx.HTTPStatusError("too large", request=httpx.Request("POST", "http://x"), response=httpx.Response(500))
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(e, "_post", post)
    out = e.embed(["a" * 120, "b" * 1000, "c" * 50])
    assert out == [[1.0, 0.0], [1.0, 0.0], [1.0, 0.0]]
    assert seen == [[120, 1000, 50], [120], [1000], [500], [250], [50]]

    def always(texts, timeout=None):
        raise httpx.HTTPStatusError("no", request=httpx.Request("POST", "http://x"), response=httpx.Response(500))

    monkeypatch.setattr(e, "_post", always)
    assert e.embed(["x" * 150]) == [None]  # given up: stored empty, never retried


def test_embedder_comes_from_the_embed_service(tmp_path: Path):
    (tmp_path / "llm.key").write_text("k123\n", encoding="utf-8")
    cfg = {**DEFAULTS, "paths": {**DEFAULTS["paths"], "data": str(tmp_path)},
           "services": [{"name": "embed", "health": "http://127.0.0.1:8081/health",
                         "command": ["llama-server", "-m", "{root}/models/Qwen3-Embedding-0.6B-Q8_0.gguf",
                                     "--embedding", "--api-key-file", "{data}/llm.key"]}]}
    sandbox = tmp_path / "drive-test-data"  # a test drive's own data folder: the server's key is still the live one
    sandbox.mkdir()
    e = D.embedder_for(cfg, sandbox)
    assert e.url == "http://127.0.0.1:8081/v1"
    assert e.headers == {"Authorization": "Bearer k123"}
    assert e.query_prefix == D.QWEN_QUERY
    assert D.embedder_for({**DEFAULTS, "services": []}, tmp_path) is None
    e = D.embedder_for({**DEFAULTS, "documents": {"embed_url": "http://h:1/v1", "query_prefix": "q: "}}, tmp_path)
    assert (e.url, e.headers, e.query_prefix) == ("http://h:1/v1", {}, "q: ")


def test_tools_are_on_by_default_and_go_through_the_guard(setup, tmp_path: Path):
    ctx, ix, docs = setup
    reg = build_registry(DEFAULTS)
    assert reg.get("search_documents") and reg.get("documents_index")
    (docs / "n.txt").write_text("Dog food order for Friday.", encoding="utf-8")
    ix.refresh()
    guard = Guard(ctx, lambda s: False, tmp_path / "log.jsonl")
    out = guard.run(build_registry(ctx.cfg).get("search_documents"), {"query": "dog food"})
    assert "n.txt" in out


def test_read_file_opens_word_and_pdf(setup):
    ctx, ix, docs = setup
    reg = build_registry(ctx.cfg)
    _docx(docs / "offer.docx", "Offer", "Paint 15 L")
    assert reg.get("read_file").func(ctx, path=str(docs / "offer.docx")).split("\n")[:2] == ["Offer", "Paint 15 L"]
    _pdf(docs / "c.pdf", "Contract text")
    assert "Contract text" in reg.get("read_file").func(ctx, path=str(docs / "c.pdf"))
    (docs / "bad.pdf").write_bytes(b"%PDF-1.4 nonsense")
    assert reg.get("read_file").func(ctx, path=str(docs / "bad.pdf")).startswith(("Can't read bad.pdf", "No readable text"))


def test_cloud_only_files_are_not_downloaded_to_be_read(setup, monkeypatch):
    ctx, ix, docs = setup
    (docs / "local.txt").write_text("Paint on the shelf.", encoding="utf-8")
    (docs / "cloud.txt").write_text("Paint in the cloud.", encoding="utf-8")
    real = Path.stat

    class Cloud:
        def __init__(self, st):
            self._st = st
            self.st_file_attributes = 0x400000

        def __getattr__(self, name):
            return getattr(self._st, name)

    monkeypatch.setattr(Path, "stat", lambda self, **k: Cloud(real(self, **k)) if self.name == "cloud.txt" else real(self, **k))
    assert ix.refresh()["read"] == 1
    hits, _ = ix.search("paint")
    assert [h["path"].rsplit("/", 1)[-1] for h in hits] == ["local.txt"]


def test_dashboard_shows_how_far_the_index_has_got(setup, tmp_path):
    import httpx

    from jarvis.agent import Agent
    from jarvis.dashboard.core import Core
    from jarvis.dashboard.power import Power
    from jarvis.dashboard.server import Dashboard
    from jarvis.memory.local import LocalMemory

    ctx, ix, docs = setup
    (docs / "a.txt").write_text("Paint list.", encoding="utf-8")
    ix.refresh()
    ctx.memory = LocalMemory(tmp_path / "m.sqlite3")
    reg = build_registry(ctx.cfg)
    agent = Agent(type("B", (), {"name": "f", "model": "m", "available": lambda s: True})(), ctx.memory, reg,
                  Guard(ctx, lambda s: False, tmp_path / "log.jsonl"), ctx, ctx.cfg)
    core = Core(agent, ctx.cfg)
    d = Dashboard(core, Power({"services": []}, {"root": tmp_path, "data": tmp_path, "home": tmp_path}, tmp_path / "l"), port=0)
    d.start_in_thread()
    try:
        c = httpx.Client(base_url=d.url, headers={"X-JARVIS-Token": d.token}, timeout=10)
        assert c.get("/api/status").json()["documents"] is None  # not started by the dashboard here
        core.docs = ix
        assert c.get("/api/status").json()["documents"] == {"files": 1, "with_text": 1, "passages": 1, "vectors": 1,
                                                            "reading": False}
        c.close()
    finally:
        d.stop()
        core.close()
