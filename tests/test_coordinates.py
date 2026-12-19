import pytest

from codeatlas.analysis.python_analyzer import analyze_python
from codeatlas.source.coordinates import EncodingError, LineIndex, decode_source


def test_plan_example_crlf_and_unicode():
    data = "a\r\nβ\n".encode()  # the example from plan section S04
    idx = LineIndex.from_bytes(data)
    assert idx.line_starts == (0, 3)  # the final empty line at 6 is not citable
    assert data[3:5].decode() == "β"
    assert idx.span_lines(3, 5) == (2, 2)
    assert idx.line_count == 2


def test_last_line_derives_from_end_minus_one():
    data = b"one\ntwo\nthree"
    idx = LineIndex.from_bytes(data)
    assert idx.span_lines(0, 8) == (1, 2)  # [0,8) ends right after "two\n"
    assert idx.line_span(3, 3) == (8, 13)


def test_invalid_spans_rejected():
    idx = LineIndex.from_bytes(b"abc")
    for span in [(2, 2), (-1, 2), (0, 4)]:
        with pytest.raises(ValueError):
            idx.span_lines(*span)


def test_bom_and_encoding():
    assert decode_source(b"\xef\xbb\xbfx = 1\n") == "x = 1\n"
    with pytest.raises(EncodingError):
        decode_source(b"caf\xe9")


def test_python_spans_are_byte_exact_with_bom_crlf_and_astral_chars():
    src = "\ufeffdef f():\r\n    return '😀'\r\n\r\ndef g():\r\n    return f()\r\n".encode("utf-8")
    res = analyze_python(src)
    g = next(s for s in res["symbols"] if s["name"] == "g")
    assert src[g["start"]:g["end"]].decode() == "def g():\r\n    return f()"
    assert (g["start_line"], g["end_line"]) == (4, 5)
    call = res["calls"][0]
    assert src[call["start"]:call["end"]] == b"f"
