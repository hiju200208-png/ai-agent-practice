from pathlib import Path

import pytest

from scripts.source_provenance import (
    chunk_provenance,
    source_manifest,
    validate_source_reference,
)


def test_manifest_is_deterministic_and_never_claims_upload(tmp_path: Path):
    pdf = tmp_path / "안전 지침.pdf"
    pdf.write_bytes(b"%PDF-1.4\nexample")
    a = source_manifest(pdf, document_id="fall-01")
    b = source_manifest(pdf, document_id="fall-01")
    assert a == b
    assert a["upload_status"] == "NOT_UPLOADED"
    assert a["storage_path"].startswith("documents/fall-01/")
    assert "%20" in a["storage_path"]


def test_chunk_preserves_existing_fields_and_page():
    original = {"id": "chunk-1", "page": 3, "content": "text"}
    enriched = chunk_provenance(original, document_id="fall-01")
    assert original == {"id": "chunk-1", "page": 3, "content": "text"}
    assert enriched["page_start"] == enriched["page_end"] == 3
    assert enriched["content"] == "text"


@pytest.mark.parametrize("page", [0, -1, None, "2", True])
def test_reject_invalid_page(page):
    with pytest.raises(ValueError):
        chunk_provenance({"id": "x", "page": page}, document_id="fall-01")


def test_reference_requires_matching_document(tmp_path: Path):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    manifest = source_manifest(pdf, document_id="fall-01")
    assert validate_source_reference(manifest, chunk_provenance({"id": "x", "page": 1}, document_id="fall-01"))
    assert not validate_source_reference(manifest, chunk_provenance({"id": "x", "page": 1}, document_id="other"))
