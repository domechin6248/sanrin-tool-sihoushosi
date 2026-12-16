"""見積書を作るボタンを押した順に、見積番号を振る。"""

from __future__ import annotations

from pathlib import Path

SEQUENCE_PATH = Path(__file__).resolve().parent / "data" / "quote_seq.txt"


def next_quote_no(path: Path | None = None) -> str:
    """次の見積番号。S-001 から1つずつ増える。"""
    sequence = path or SEQUENCE_PATH
    sequence.parent.mkdir(parents=True, exist_ok=True)
    current = 0
    if sequence.is_file():
        text = sequence.read_text(encoding="utf-8").strip()
        if text.isdigit():
            current = int(text)
    current += 1
    sequence.write_text(f"{current}\n", encoding="utf-8")
    return f"S-{current:03d}"
