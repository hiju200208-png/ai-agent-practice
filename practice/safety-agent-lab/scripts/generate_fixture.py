"""Generate synthetic course PDFs and stable reference questions."""
import hashlib
import json
from pathlib import Path
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
CATEGORIES = ("fall", "equipment", "management", "accidents")

def generate():
    folder = ROOT / "data" / "fixtures"
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for cat in CATEGORIES:
        key = cat.upper()
        for variant, suffix in (("v1","01"),("v2","02"),("extra","99")):
            name = f"{cat}-{variant}.pdf"
            path = folder / name
            if not path.exists():
                with pymupdf.open() as pdf:
                    pdf.set_metadata({"subject": "SAFETY_AGENT_SYNTHETIC_FIXTURE"})
                    page = pdf.new_page()
                    page.insert_text((45,70), f"Fictional classroom data - no work authorization.\nCategory: {cat}\nLab code: LAB-{key}-{suffix}")
                    pdf.new_page()
                    if variant == "extra":
                        pdf[1].insert_text((45,70), "X")
                    pdf.save(path, no_new_id=True)
            rows.append(dict(document_id=f"LAB-{key}"+("-EXTRA" if variant=="extra" else ""),category=cat,
                             variant=variant,file=name,sha256=hashlib.sha256(path.read_bytes()).hexdigest(),pages=2))
    (folder/"broken.pdf").write_bytes(b"synthetic invalid PDF")
    (folder/"manifest.json").write_text(json.dumps(rows,indent=2)+"\n",encoding="utf-8")
    return rows

if __name__ == "__main__":
    print(f"Synthetic PDF variants: {len(generate())}; manifest: data/fixtures/manifest.json")
