"""返送の宛名に使う司法書士事務所の一覧。

郵送用宛名リストのうち、敬称が「御中」の事務所だけを載せる。
個人の司法書士は載せず、見積書の宛名も付けない。
"""

from __future__ import annotations

import csv
from pathlib import Path

_PATH = Path(__file__).resolve().parent / "data" / "offices.csv"
_NONE = "宛名なし"


def office_names(path: Path | None = None) -> list[str]:
    """宛名に入れてよい事務所名。空欄と重複は除く。"""
    source = path or _PATH
    if not source.is_file():
        return []
    names: list[str] = []
    seen: set[str] = set()
    with source.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            name = str(row.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            names.append(name)
    return names


def addressee_choices(path: Path | None = None) -> list[str]:
    return [_NONE, *office_names(path)]


def office_name_for(choice: str, path: Path | None = None) -> str:
    """一覧の事務所ならその名前。それ以外は宛名なし。"""
    name = str(choice or "").strip()
    if name == "" or name == _NONE:
        return ""
    if name in office_names(path):
        return name
    return ""
