"""Stan serwera w SQLite: klienci/tokeny OAuth, zaproszenia, sesje panelu, aktywność użytkowników."""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from pathlib import Path


def h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Stan:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("pragma journal_mode=wal")
        self.lock = threading.Lock()
        self.db.executescript("""
            create table if not exists klienci(client_id text primary key, dane text not null, utworzono real);
            create table if not exists transakcje(txn text primary key, client_id text, params text, wygasa real);
            create table if not exists kody(kod text primary key, dane text, wygasa real);
            create table if not exists tokeny(hash text primary key, rodzaj text, client_id text, login text,
                                              scopes text, wygasa integer, resource text, para text);
            create table if not exists zaproszenia(hash text primary key, login text not null, wygasa real,
                                                   utworzono real, kto text);
            create table if not exists sesje_admin(hash text primary key, login text not null, csrf text not null,
                                                   wygasa real);
            create table if not exists aktywnosc(login text primary key, ostatnio real, liczba integer default 0,
                                                 ostatnie_logowanie real);
        """)

    def ex(self, sql, *a):
        with self.lock:
            return self.db.execute(sql, a).fetchall()

    # --- aktywność ---
    def odnotuj_uzycie(self, login: str) -> None:
        self.ex("insert into aktywnosc(login, ostatnio, liczba) values(?, ?, 1) "
                "on conflict(login) do update set ostatnio = excluded.ostatnio, liczba = liczba + 1",
                login, time.time())

    def odnotuj_logowanie(self, login: str) -> None:
        self.ex("insert into aktywnosc(login, ostatnie_logowanie, liczba) values(?, ?, 0) "
                "on conflict(login) do update set ostatnie_logowanie = excluded.ostatnie_logowanie",
                login, time.time())

    def aktywnosc(self) -> dict[str, tuple]:
        return {r[0]: (r[1], r[2], r[3]) for r in self.ex("select login, ostatnio, liczba, ostatnie_logowanie from aktywnosc")}

    # --- sesje OAuth ---
    def wyloguj_wszedzie(self, login: str) -> int:
        n = self.ex("select count(*) from tokeny where login = ? and rodzaj = 'refresh'", login)[0][0]
        self.ex("delete from tokeny where login = ?", login)
        return n

    def liczba_sesji(self) -> dict[str, int]:
        return {r[0]: r[1] for r in self.ex(
            "select login, count(*) from tokeny where rodzaj = 'refresh' and wygasa > ? group by login", int(time.time()))}

    # --- zaproszenia ---
    def nowe_zaproszenie(self, token: str, login: str, ttl_s: int, kto: str) -> None:
        self.ex("delete from zaproszenia where login = ?", login)
        self.ex("insert into zaproszenia values(?,?,?,?,?)", h(token), login, time.time() + ttl_s, time.time(), kto)

    def zaproszenie(self, token: str) -> str | None:
        r = self.ex("select login from zaproszenia where hash = ? and wygasa > ?", h(token), time.time())
        return r[0][0] if r else None

    def zuzyj_zaproszenie(self, login: str) -> None:
        self.ex("delete from zaproszenia where login = ?", login)

    def oczekujace_zaproszenia(self) -> dict[str, float]:
        return {r[0]: r[1] for r in self.ex("select login, wygasa from zaproszenia where wygasa > ?", time.time())}

    def sprzataj(self) -> None:
        t = time.time()
        self.ex("delete from transakcje where wygasa < ?", t)
        self.ex("delete from kody where wygasa < ?", t)
        self.ex("delete from tokeny where wygasa < ?", int(t))
        self.ex("delete from zaproszenia where wygasa < ?", t)
        self.ex("delete from sesje_admin where wygasa < ?", t)
