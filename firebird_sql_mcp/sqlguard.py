"""Validation of SQL written by the model — a single SELECT/WITH only, no procedures, no forbidden tables/columns.

This is the first line of defence. The next ones: a read-only transaction (isc_tpb_read), a database user with
SELECT grants only, a replica switched to read-only mode, and a column filter on the result. None is enough alone.

Literals and comments are recognised in ONE left-to-right pass (like Firebird's own parser) — otherwise a '--' or
'/*' inside a string literal would "cut" the rest of the query out of the analysis while the database still runs it.
Double quotes are rejected: the driver connects with client dialect 3, so for the server "X" is an identifier
(a way around the table/procedure lists), not text.

UDFs are blocked explicitly: legacy databases often declare external functions with side effects (e.g. writing or
deleting files on the server), and a SELECT can call them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config import pasuje

SLOWA_ZABRONIONE = {
    "INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT", "EXECUTE", "EXEC", "CREATE", "ALTER", "DROP",
    "RECREATE", "GRANT", "REVOKE", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE", "SET", "DECLARE",
    "BLOCK", "GEN_ID", "NEXT", "RDB$SET_CONTEXT", "INTO", "LOCK", "TRANSACTION", "COMMENT", "RETURNING",
    "SHADOW", "DATABASE", "ACTIVE", "INACTIVE", "SUSPEND",
}

# Kolejność alternatyw bez znaczenia — liczy się pozycja: wygrywa to, co zaczyna się najwcześniej (jak w parserze).
_RE_TOKEN = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.S)
_RE_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


class OdrzuconeZapytanie(ValueError):
    pass


@dataclass
class Polityka:
    """Co wolno w danej roli. `relacje` i `procedury` = znane nazwy z bazy (wielkie litery)."""
    tabele_dozwolone: list[str]
    tabele_zabronione: list[str]
    kolumny_zabronione: list[str]
    relacje: set[str] = field(default_factory=set)
    procedury: set[str] = field(default_factory=set)
    funkcje_udf: set[str] = field(default_factory=set)


def _maskuj(sql: str) -> str:
    """Usuwa komentarze i zamienia literały na '' — dalsza analiza nie da się zmylić treścią tekstów."""
    return _RE_TOKEN.sub(lambda m: "''" if m.group(0).startswith("'") else " ", sql)


def sprawdz(sql: str, pol: Polityka) -> str:
    """Zwraca oczyszczone zapytanie (bez końcowego ';') albo rzuca OdrzuconeZapytanie z powodem (dla modelu)."""
    if not sql or not sql.strip():
        raise OdrzuconeZapytanie("Empty query.")
    if len(sql) > 20000:
        raise OdrzuconeZapytanie("Query too long (>20000 characters).")
    m = _maskuj(sql).strip()
    if "/*" in m:
        raise OdrzuconeZapytanie("Unterminated comment.")
    if "'" in m.replace("''", ""):
        raise OdrzuconeZapytanie("Unterminated string literal (apostrophe).")
    if '"' in m:
        raise OdrzuconeZapytanie("Double quotes \"…\" are not allowed — use '…' for text and unquoted identifiers.")
    m = m.rstrip(";").strip()
    if ";" in m:
        raise OdrzuconeZapytanie("Only a single statement is allowed (no ';' inside).")

    slowa = [w.upper() for w in _RE_IDENT.findall(m)]
    if not slowa or slowa[0] not in ("SELECT", "WITH"):
        raise OdrzuconeZapytanie("Only SELECT queries (or WITH … SELECT) are allowed.")

    zle = sorted(set(slowa) & SLOWA_ZABRONIONE)
    if zle:
        raise OdrzuconeZapytanie(f"Forbidden keywords: {', '.join(zle)}.")

    for w in set(slowa):
        if w in pol.procedury:
            raise OdrzuconeZapytanie(f"Calling stored procedures ({w}) is blocked.")
        if w in pol.funkcje_udf:
            raise OdrzuconeZapytanie(f"External UDF functions ({w}) are blocked.")
        if pasuje(w, pol.kolumny_zabronione):
            raise OdrzuconeZapytanie(f"Column {w} is not available.")
        if pasuje(w, pol.tabele_zabronione) and (w in pol.relacje or "$" in w):
            raise OdrzuconeZapytanie(f"Table {w} is not available.")
        if w in pol.relacje and not pasuje(w, pol.tabele_dozwolone):
            raise OdrzuconeZapytanie(f"Table {w} is not available to your role.")

    # Zwracamy oryginał (z literałami), tylko bez końcowych średników.
    return sql.strip().rstrip(";").strip()
