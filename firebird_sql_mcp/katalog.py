"""Katalog schematu: struktura czytana na żywo z RDB$ (per rok) + opisy biznesowe z katalog/opisy*.toml."""
from __future__ import annotations

import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .db import Bazy

OPISY_KATALOG = Path(__file__).parent / "katalog"
OPISY_PLIK = OPISY_KATALOG / "opisy.toml"

_TYPY = {7: "SMALLINT", 8: "INTEGER", 10: "FLOAT", 12: "DATE", 13: "TIME", 14: "CHAR", 16: "BIGINT",
         27: "DOUBLE PRECISION", 35: "TIMESTAMP", 37: "VARCHAR", 261: "BLOB"}


def _typ(ftype, subtype, length, prec, scale, charlen) -> str:
    if ftype in (7, 8, 16) and scale and scale < 0:
        return f"NUMERIC({prec},{-scale})"
    base = _TYPY.get(ftype, f"TYP{ftype}")
    if ftype in (14, 37):
        return f"{base}({charlen or length})"
    if ftype == 261:
        return "BLOB TEXT" if subtype == 1 else "BLOB"
    return base


@dataclass
class Tabela:
    nazwa: str
    rodzaj: str  # TABLE / VIEW
    kolumny: list[dict[str, Any]] = field(default_factory=list)
    pk: list[str] = field(default_factory=list)
    indeksy: dict[str, list[str]] = field(default_factory=dict)
    fk: list[str] = field(default_factory=list)
    zrodlo_widoku: str | None = None


@dataclass
class Schemat:
    rok: int
    tabele: dict[str, Tabela]
    procedury: set[str]
    udf: set[str]


class Katalog:
    def __init__(self, bazy: Bazy, plik: Path | None = None):
        self.bazy = bazy
        self.plik = plik or OPISY_PLIK
        self.opisy = tomllib.loads(self.plik.read_text(encoding="utf-8"))
        self._schematy: dict[int, Schemat] = {}
        self._lock = threading.Lock()

    # --- opisy biznesowe ---
    def opis_tabeli(self, nazwa: str) -> dict[str, Any]:
        return self.opisy.get("tabele", {}).get(nazwa.upper(), {})

    # --- struktura ---
    def schemat(self, rok: int | None = None) -> Schemat:
        rok = rok or self.bazy.rok_domyslny()
        with self._lock:
            if rok not in self._schematy:
                self._schematy[rok] = self._wczytaj(rok)
            return self._schematy[rok]

    def _q(self, sql: str, rok: int) -> list[list[Any]]:
        return self.bazy.zapytanie(sql, rok=rok, _wewnetrzne=True).wiersze

    def _wczytaj(self, rok: int) -> Schemat:
        tabele: dict[str, Tabela] = {}
        for nazwa, widok, src in self._q("""
            select trim(rdb$relation_name), case when rdb$view_blr is null then 0 else 1 end,
                   cast(substring(rdb$view_source from 1 for 4000) as varchar(4000))
            from rdb$relations where coalesce(rdb$system_flag,0)=0""", rok):
            tabele[nazwa] = Tabela(nazwa, "VIEW" if widok else "TABLE", zrodlo_widoku=src)
        for rel, col, ftype, sub, ln, prec, scale, clen, nn in self._q("""
            select trim(rf.rdb$relation_name), trim(rf.rdb$field_name), f.rdb$field_type, f.rdb$field_sub_type,
                   f.rdb$field_length, f.rdb$field_precision, f.rdb$field_scale, f.rdb$character_length,
                   coalesce(rf.rdb$null_flag, f.rdb$null_flag, 0)
            from rdb$relation_fields rf join rdb$fields f on f.rdb$field_name = rf.rdb$field_source
            order by rf.rdb$relation_name, rf.rdb$field_position""", rok):
            if rel in tabele:
                tabele[rel].kolumny.append({"nazwa": col, "typ": _typ(ftype, sub, ln, prec, scale, clen),
                                            "not_null": bool(nn)})
        for rel, idx, uniq, kol in self._q("""
            select trim(i.rdb$relation_name), trim(i.rdb$index_name), coalesce(i.rdb$unique_flag,0),
                   trim(s.rdb$field_name)
            from rdb$indices i join rdb$index_segments s on s.rdb$index_name = i.rdb$index_name
            where coalesce(i.rdb$system_flag,0)=0 and coalesce(i.rdb$index_inactive,0)=0
            order by i.rdb$relation_name, i.rdb$index_name, s.rdb$field_position""", rok):
            if rel in tabele:
                tabele[rel].indeksy.setdefault(idx, []).append(kol)
        for rel, ctype, kol, cname in self._q("""
            select trim(rc.rdb$relation_name), trim(rc.rdb$constraint_type), trim(s.rdb$field_name),
                   trim(rc.rdb$constraint_name)
            from rdb$relation_constraints rc join rdb$index_segments s on s.rdb$index_name = rc.rdb$index_name
            where rc.rdb$constraint_type in ('PRIMARY KEY','FOREIGN KEY')
            order by rc.rdb$relation_name, s.rdb$field_position""", rok):
            if rel in tabele:
                if ctype == "PRIMARY KEY":
                    tabele[rel].pk.append(kol)
                else:
                    tabele[rel].fk.append(f"{kol} ({cname})")
        procedury = {r[0] for r in self._q("select trim(rdb$procedure_name) from rdb$procedures", rok)}
        udf = {r[0] for r in self._q(
            "select trim(rdb$function_name) from rdb$functions where coalesce(rdb$system_flag,0)=0", rok)}
        return Schemat(rok, tabele, procedury, udf)

    # --- wyszukiwanie ---
    def szukaj(self, fraza: str, rok: int | None = None, widoczne=lambda n: True, limit: int = 60) -> list[dict]:
        f = fraza.strip().upper()
        if not f:
            return []
        wyniki: list[dict] = []
        sch = self.schemat(rok)
        for t in sch.tabele.values():
            if not widoczne(t.nazwa):
                continue
            op = self.opis_tabeli(t.nazwa)
            opk = {k.upper(): v for k, v in op.get("kolumny", {}).items()}
            if f in t.nazwa or f in op.get("opis", "").upper():
                wyniki.append({"tabela": t.nazwa, "kolumna": None, "opis": op.get("opis")})
            for k in t.kolumny:
                kn = k["nazwa"]
                if f in kn or f in str(opk.get(kn, "")).upper():
                    wyniki.append({"tabela": t.nazwa, "kolumna": kn, "typ": k["typ"], "opis": opk.get(kn)})
        for z in self.opisy.get("zasady", []):
            if f in z["tresc"].upper() or f in z["nazwa"].upper():
                wyniki.append({"zasada": z["nazwa"]})
        # opisane tabele najpierw
        wyniki.sort(key=lambda w: (w.get("opis") is None, w.get("tabela") or ""))
        return wyniki[:limit]
