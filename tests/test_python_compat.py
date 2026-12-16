"""Regression: the code base must keep running on Python 3.11.

Python 3.12 (PEP 701) started to accept f-strings that re-use their own quote character inside a replacement field,
e.g. f"{"Owner":<22}". Python 3.11 rejects that with a SyntaxError, which used to take down ``python -m
src.run_pipeline`` and abort the whole pytest collection on 3.11.
"""
from __future__ import annotations

import io
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY_FILES = sorted(p for d in ("src", "tests") for p in (ROOT / d).rglob("*.py"))


def _same_quote_nesting(text: str) -> list[tuple[int, int]]:
    """Positions of string literals that re-use the quote of the f-string they sit in (3.12+ tokenizer only)."""
    stack: list[str] = []
    offenders: list[tuple[int, int]] = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.FSTRING_START:
            quote = tok.string.lstrip("rRfFbBuU")
            if stack and quote[0] == stack[-1][0]:
                offenders.append(tok.start)
            stack.append(quote)
        elif tok.type == tokenize.FSTRING_END:
            stack.pop()
        elif tok.type == tokenize.STRING and stack:
            if tok.string.lstrip("rRbBuU")[0] == stack[-1][0]:
                offenders.append(tok.start)
    return offenders


@pytest.mark.skipif(sys.version_info < (3, 12), reason="the 3.12 tokenizer exposes f-string internals")
def test_no_fstring_reuses_its_own_quote_character():
    offenders = {}
    for path in PY_FILES:
        found = _same_quote_nesting(path.read_text(encoding="utf-8-sig"))
        if found:
            offenders[path.relative_to(ROOT).as_posix()] = found
    assert offenders == {}, f"Python 3.11 cannot parse these f-strings: {offenders}"


def test_every_module_compiles_on_the_running_interpreter():
    for path in PY_FILES:
        compile(path.read_bytes(), str(path), "exec")
