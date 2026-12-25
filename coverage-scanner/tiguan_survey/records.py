"""Evidence files. Raw traffic, what each request returned, and decoded values never share a file.

raw.jsonl           every byte written to / notified by the adapter, with UTC and monotonic time
observations.jsonl  one line per request: outcome, reply bytes, and the raw.jsonl lines behind it
decoded.jsonl       interpreted values, each pointing at its observation and naming its formula source
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path


def utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Appender:
    def __init__(self, path: Path):
        self.path = path
        self.seq = 0
        torn = False
        if path.exists():
            data = path.read_bytes()
            self.seq, torn = data.count(b"\n"), bool(data) and not data.endswith(b"\n")
        self.file = open(path, "a", encoding="utf-8", newline="\n")
        if torn:   # power loss mid-line: close that line so later records stay readable
            self.file.write("\n")
            self.seq += 1

    def add(self, record: dict) -> int:
        self.seq += 1
        self.file.write(json.dumps({"seq": self.seq, "at": utc(), **record}, ensure_ascii=False) + "\n")
        self.file.flush()
        return self.seq


def read_lines(path: Path) -> list[dict]:
    out = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue   # a torn line; the file itself is never edited
    return out


class Records:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self._raw = Appender(self.folder / "raw.jsonl")
        self._obs = Appender(self.folder / "observations.jsonl")
        self._dec = Appender(self.folder / "decoded.jsonl")

    @property
    def raw_seq(self) -> int:
        return self._raw.seq

    def raw(self, direction: str, **fields) -> int:
        return self._raw.add({"mono_ns": time.monotonic_ns(), "dir": direction, **fields})

    def observation(self, **fields) -> int:
        return self._obs.add(fields)

    def decoded(self, **fields) -> int:
        return self._dec.add(fields)

    def observations(self) -> list[dict]:
        return read_lines(self.folder / "observations.jsonl")

    def decoded_rows(self) -> list[dict]:
        return read_lines(self.folder / "decoded.jsonl")

    def close(self) -> None:
        for a in (self._raw, self._obs, self._dec):
            a.file.close()
        hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(self.folder.glob("*.jsonl"))}
        (self.folder / "sha256.json").write_text(json.dumps(hashes, indent=1), encoding="utf-8")
