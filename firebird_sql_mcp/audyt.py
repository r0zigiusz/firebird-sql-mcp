"""Log audytowy (JSONL): kto, jakie narzędzie, z jakimi parametrami, wynik/błąd, czas."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any


class Audyt:
    def __init__(self, katalog: Path):
        self.plik = katalog / "audyt.jsonl"
        self._lock = threading.Lock()

    def zapisz(self, **wpis: Any) -> None:
        wpis = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **wpis}
        for k, v in list(wpis.items()):
            if isinstance(v, str) and len(v) > 4000:
                wpis[k] = v[:4000] + "…"
        with self._lock, self.plik.open("a", encoding="utf-8") as f:
            f.write(json.dumps(wpis, ensure_ascii=False, default=str) + "\n")
