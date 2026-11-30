import io

import pytest

from wakari import attachments, events, extract, pipeline, retrieve
from wakari.inbox import capture_event, scan

from conftest import SAMPLE


def minimal_pdf(text: str) -> bytes:
    """A one-page PDF with a line of text, built by hand so tests need no PDF writer."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + o + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


def docx_bytes(text: str) -> bytes:
    import docx

    d = docx.Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_extract_text_types():
    assert attachments.extract_text("a.txt", b"hello")[0] == "hello"
    text, method = attachments.extract_text("q.pdf", minimal_pdf("Quarterly invoice from Acme"))
    assert method == "pdf" and "Quarterly invoice from Acme" in text
    text, method = attachments.extract_text("n.docx", docx_bytes("Garden fence quote"))
    assert method == "docx" and "Garden fence quote" in text
    assert attachments.extract_text("x.zip", b"PK")[1] == "none"



def test_scan_skips_assets(tmp_path):
    (tmp_path / "note.md").write_text("x")
    (tmp_path / "note.assets").mkdir()
    (tmp_path / "note.assets" / "readme.md").write_text("x")
    assert [p.name for p in scan(tmp_path)] == ["note.md"]


def test_grounded_drops_invented_names():
    ex = extract.Extraction(people=[extract.Person("John Doe"), extract.Person("Priya Shah")],
                            organizations=[extract.Entity("Acme Ltd"), extract.Entity("Globex")],
                            places=[extract.Entity("Leeds"), extract.Entity("Chrissy's", existing="L1")])
    ex = extract.grounded(ex, "Priya thought Acme might go for it.")
    assert [p.name for p in ex.people] == ["Priya Shah"]
    assert [o.name for o in ex.organizations] == ["Acme Ltd"]
    assert ex.places == []  # even "matched" to a known entity, a name not in the text is dropped


NOTE = SAMPLE.replace('capture_app: "wakari-capture/0.1.0"\n', '''capture_app: "wakari-capture/0.1.0"
attachments:
  - "note.assets/invoice.pdf"
  - "note.assets/quote.docx"
  - "note.assets/screen.png"
  - "note.assets/missing.txt"
''') + "\n## Attachments\n\n- [invoice.pdf](note.assets/invoice.pdf)\n"


async def test_capture_with_attachments(conn, settings, models, tmp_path):
    settings.blob_dir = tmp_path / "blobs"
    inbox = settings.inbox_dir
    (inbox / "note.assets").mkdir()
    (inbox / "note.assets" / "invoice.pdf").write_bytes(minimal_pdf("Invoice total 420 pounds"))
    (inbox / "note.assets" / "quote.docx").write_bytes(docx_bytes("Fence quote from Hartley"))
    (inbox / "note.assets" / "screen.png").write_bytes(b"\x89PNG\r\n\x1a\nnot really")
    f = inbox / "note.md"
    f.write_text(NOTE)
    ev = events.validate(capture_event(f, inbox, f.read_bytes()))
    assert [a["path"] for a in ev["data"]["attachments"]][0] == "note.assets/invoice.pdf"
    pipeline.intake(conn, ev)
    assert await pipeline.run_one(conn, settings, models)

    rows = {r["name"]: r for r in conn.execute("SELECT * FROM attachments ORDER BY position").fetchall()}
    assert set(rows) == {"invoice.pdf", "quote.docx", "screen.png", "missing.txt"}
    assert "420 pounds" in rows["invoice.pdf"]["text"] and rows["invoice.pdf"]["extract_method"] == "pdf"
    assert "Hartley" in rows["quote.docx"]["text"]
    assert rows["missing.txt"]["error"].startswith("not readable")
    blob = settings.blob_dir / rows["invoice.pdf"]["blob_path"]
    assert blob.read_bytes() == (inbox / "note.assets" / "invoice.pdf").read_bytes()
    if not attachments.ocr_available():
        assert "OCR unavailable" in rows["screen.png"]["error"]
    # attachment text is searchable, and hits say which attachment they came from
    hits = await retrieve.search(conn, models.embedder, "invoice total", 5)
    assert hits[0].attachment == "invoice.pdf"
    # the extractor saw attachment text too
    assert "Fence quote from Hartley" in models.extractor.prompts[0]
    conn.commit()


@pytest.mark.skipif(not attachments.ocr_available(), reason="tesseract not installed")
def test_ocr_reads_a_screenshot():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (900, 120), "white")
    try:
        font = ImageFont.load_default(size=48)
    except TypeError:
        font = ImageFont.load_default()
    ImageDraw.Draw(img).text((20, 30), "Boiler service booked", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    text, method = attachments.extract_text("shot.png", buf.getvalue())
    assert method == "ocr" and "Boiler" in text


async def test_attachment_served_by_explorer(conn, settings, models, tmp_path):
    import psycopg.rows
    from psycopg_pool import ConnectionPool
    from starlette.testclient import TestClient

    from wakari.web.app import create_app

    settings.blob_dir = tmp_path / "blobs"
    (settings.inbox_dir / "note.assets").mkdir()
    (settings.inbox_dir / "note.assets" / "invoice.pdf").write_bytes(minimal_pdf("Invoice total 420 pounds"))
    f = settings.inbox_dir / "note.md"
    f.write_text(NOTE)
    pipeline.intake(conn, events.validate(capture_event(f, settings.inbox_dir, f.read_bytes())))
    assert await pipeline.run_one(conn, settings, models)
    conn.commit()
    doc_id = conn.execute("SELECT id FROM documents").fetchone()["id"]
    att_id = conn.execute("SELECT id FROM attachments WHERE name = 'invoice.pdf'").fetchone()["id"]
    pool = ConnectionPool(settings.database_url, min_size=1, max_size=2, open=True, kwargs={"row_factory": psycopg.rows.dict_row})
    with TestClient(create_app(settings, models, pool)) as c:
        page = c.get(f"/doc/{doc_id}").text
        assert f'href="/attachment/{att_id}"' in page and "missing.txt" in page
        r = c.get(f"/attachment/{att_id}")
        assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
        assert r.content.startswith(b"%PDF")
        assert "Not found" in c.get("/attachment/nope").text
    pool.close()
