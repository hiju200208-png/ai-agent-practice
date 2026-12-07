from scripts.pdf_parsers import STRATEGIES, PARSERS
from scripts import eval_parsers

def test_student_parsers_exclude_optional_backend():
    assert set(STRATEGIES) == {'auto', 'pypdf', 'pypdfium2'}
    assert set(PARSERS) == {'pypdf', 'pypdfium2'}
    assert set(eval_parsers.STRATEGIES) == {'auto', 'pypdf', 'pypdfium2'}
