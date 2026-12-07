import tempfile
import unittest
from pathlib import Path
from lesson18_lab import documents,split,FixtureEmbeddings,search,retrieve,CHAIN,evaluate,manifest,pdf_documents,hangul_ratio

def synthetic_pdf(path, text="Harness 10 8"):
    # one-page synthetic PDF (no real document); xref offsets are computed so both parsers read it cleanly
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out)); out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode() + b"".join(f"{x:010d} 00000 n \n".encode() for x in offsets)
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    Path(path).write_bytes(bytes(out))

class Lesson18Tests(unittest.TestCase):
    def test_documents(self):
        self.assertEqual(len(documents()),3)
        self.assertTrue(all(d.metadata["page"]>=1 for d in documents()))
    def test_split_metadata(self):
        chunks=split(documents(),12,3)
        self.assertTrue(all("version" in d.metadata and "page" in d.metadata for d in chunks))
        self.assertEqual(len({d.metadata["chunk_id"] for d in chunks}),len(chunks))
    def test_split_invalid(self):
        with self.assertRaises(ValueError): split(documents(),10,10)
    def test_embedding(self):
        e=FixtureEmbeddings()
        self.assertEqual(len(e.embed_query("안전대")),len(e.embed_documents(["안전대"])[0]))
    def test_search(self):
        self.assertEqual(search("안전대 실제 수량")[0][0].metadata["document_id"],"FALL-01")
    def test_retrieve(self):
        self.assertTrue(retrieve("안전대 필요 수량"))
    def test_unknown(self):
        self.assertEqual(search("날씨"),[])
    def test_composite(self):
        r=CHAIN.invoke({"question":"안전대 실제 수량과 관리 절차"})
        self.assertFalse(r["abstained"])
        self.assertEqual(len(r["sources"]),2)
    def test_insufficient(self):
        self.assertTrue(CHAIN.invoke({"question":"안전대 실제 수량과 관리 절차","k":1})["abstained"])
    def test_ambiguous(self):
        self.assertTrue(CHAIN.invoke({"question":"안전대 수량"})["abstained"])
    def test_evaluate(self):
        self.assertEqual(len(evaluate()["results"]),5)
        self.assertEqual(evaluate()["model_api_calls"],0)
    def test_approval(self):
        with self.assertRaises(ValueError): pdf_documents("missing.pdf","X","v1")
    def test_pdf_parsers(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "synthetic.pdf"
            synthetic_pdf(p)
            for parser in ("pypdf", "pypdfium2"):
                docs = pdf_documents(p, "SYN-01", "v1", approved=True, parser=parser)
                self.assertEqual([x.metadata["page"] for x in docs], [1])
                self.assertEqual(docs[0].metadata["parser"], parser)
                self.assertIn("Harness 10 8", docs[0].page_content)
            with self.assertRaises(ValueError): pdf_documents(p, "SYN-01", "v1", approved=True, parser="ocr")
    def test_hangul_ratio(self):
        self.assertEqual(hangul_ratio("안전대 10"), 0.6)
        self.assertEqual(hangul_ratio("   "), 0.0)
    def test_manifest(self):
        self.assertEqual(manifest(),{"unchanged":["A"],"new":["C"],"changed":["B"],"removed":["D"]})
