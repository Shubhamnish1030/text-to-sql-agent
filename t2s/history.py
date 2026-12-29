"""A log of the questions that were asked, one JSON object per line.

The file is plain JSON Lines, so it can be searched with grep or loaded with
any tool. It keeps the question, the answer and the SQL, not the result rows:
those can be large, and they can be had again by running the SQL.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def history_entry(res, database: str, when: datetime | None = None) -> dict[str, Any]:
    """What is kept about one answered question (``res`` is an AgentResult)."""
    when = when or datetime.now().astimezone()
    return {
        "time": when.isoformat(timespec="seconds"),
        "database": database,
        "question": res.question,
        "ok": res.ok,
        "answer": res.answer,
        "sql": res.sql,
        "rows": len(res.result.rows) if res.result else None,
        "model_calls": res.turns,
        "input_tokens": res.input_tokens,
        "output_tokens": res.output_tokens,
    }


def append_history(path: str | Path, res, database: str, when: datetime | None = None) -> None:
    """Add one question to the end of the history file, creating the file and its folder if needed."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(history_entry(res, database, when), ensure_ascii=False) + "\n")


def read_history(path: str | Path, last: int | None = None) -> list[dict[str, Any]]:
    """The entries of a history file, oldest first; only the ``last`` few if given.

    A missing file is an empty history. A line that is not a JSON object (a
    half-written line after a crash, a stray edit) is skipped instead of
    making the rest of the file unreadable.
    """
    path = Path(path).expanduser()
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries[-last:] if last else entries


def format_entry(entry: dict[str, Any]) -> str:
    """One history entry as a few lines of text: when and what was asked, then the SQL and the answer."""
    when = str(entry.get("time", "?"))[:16].replace("T", " ")
    mark = "" if entry.get("ok", True) else "  [no answer]"
    lines = [f"{when}  {entry.get('database', '?')}  {entry.get('question', '')}{mark}"]
    if entry.get("sql"):
        lines.append("    " + " ".join(str(entry["sql"]).split()))
    if entry.get("answer"):
        lines.append("    " + " ".join(str(entry["answer"]).split()))
    return "\n".join(lines)
