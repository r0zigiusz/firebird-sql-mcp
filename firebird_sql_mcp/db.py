"""Dostęp do kopii baz Firebird (2.5+): pula połączeń read-only, limit wierszy, timeout z anulowaniem."""
from __future__ import annotations

import codecs
import datetime as dt
import decimal
import logging
import queue
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import firebirdsql
from firebirdsql import consts as _fb_consts

from .config import Config, pasuje

log = logging.getLogger("firebird_sql_mcp.db")

# Starsze bazy (zwłaszcza z charset NONE) potrafią zawierać pojedyncze bajty spoza Windows-1250 (np. 0x98).
# Sterownik dekoduje w trybie "strict" — jeden taki bajt wywraca zapytanie i rozsynchronizowuje połączenie.
# Rejestrujemy kodek cp1250 zamieniający nieznane bajty na U+FFFD i podpinamy go pod WIN1250.
_CP1250 = codecs.lookup("cp1250")
KODEK_LAGODNY = "cp1250_lagodny"


def _znajdz_kodek(nazwa: str):
    if nazwa == KODEK_LAGODNY:
        return codecs.CodecInfo(name=KODEK_LAGODNY, encode=_CP1250.encode,
                                decode=lambda b, errors="strict": _CP1250.decode(b, "replace"))
    return None


codecs.register(_znajdz_kodek)
_fb_consts.charset_map["WIN1250"] = KODEK_LAGODNY


class BladBazy(RuntimeError):
    pass


class PrzekroczonyCzas(BladBazy):
    pass


@dataclass
class Wynik:
    kolumny: list[str]
    wiersze: list[list[Any]]
    obcieto: bool
    czas_s: float
    rok: int
    ukryte_kolumny: list[str] = field(default_factory=list)

    def jako_dict(self) -> dict[str, Any]:
        d = {"year": self.rok, "columns": self.kolumny, "rows": self.wiersze,
             "row_count": len(self.wiersze), "truncated": self.obcieto, "elapsed_s": round(self.czas_s, 3)}
        if self.ukryte_kolumny:
            d["hidden_columns"] = self.ukryte_kolumny
        return d


def _wartosc(v: Any) -> Any:
    if isinstance(v, str):
        return v.rstrip()
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        try:
            return bytes(v).decode("cp1250").rstrip()[:2000]
        except UnicodeDecodeError:
            return f"<blob {len(v)} B>"
    return v


_BLEDY_SIECI = ("network", "connection", "shutdown", "error writing data", "error reading data", "broken pipe",
                 "connection lost", "connection reset", "unavailable database", "i/o error", "lock time-out")


def _blad_polaczenia(e: BaseException) -> bool:
    if isinstance(e, (OSError, EOFError, ConnectionError)):
        return True
    t = str(e).lower()
    return any(x in t for x in _BLEDY_SIECI)


def _w_oknie(okno: str | None, teraz: dt.datetime | None = None) -> bool:
    """okno 'HH:MM-HH:MM' (czas lokalny), może przechodzić przez północ."""
    if not okno:
        return False
    od, do = (dt.time.fromisoformat(x.strip()) for x in okno.split("-"))
    t = (teraz or dt.datetime.now()).time()
    return od <= t < do if od <= do else (t >= od or t < do)


class _Polaczenie:
    def __init__(self, cfg: Config, plik: str):
        # Szybka próba TCP: przy niedostępnym serwerze błąd po 5 s zamiast po pełnym timeoucie gniazda.
        try:
            socket.create_connection((cfg.db_host, cfg.db_port), timeout=5).close()
        except OSError as e:
            raise ConnectionError(f"database server unreachable (network?): {e}") from e
        self.con = firebirdsql.connect(
            host=cfg.db_host, port=cfg.db_port, database=plik, user=cfg.db_user, password=cfg.db_password,
            charset=cfg.db_charset, readonly=True, timeout=cfg.timeout_s + 30,
        )
        cur = self.con.cursor()
        cur.execute("select current_connection from rdb$database")
        self.attachment_id = cur.fetchone()[0]
        cur.close()
        self.con.commit()
        self.uzyte = time.monotonic()
        self.zepsute = False
        self.anulowane = False

    def zamknij(self):
        try:
            self.con.close()
        except Exception:
            pass


class Bazy:
    """Pliki (np. roczne) jednej bazy z małą pulą połączeń na plik."""

    def __init__(self, cfg: Config, pliki: dict[int, str] | None = None, nazwa: str = "main"):
        self.cfg = cfg
        self.nazwa = nazwa
        self.pliki: dict[int, str] = dict(cfg.lata if pliki is None else pliki)
        self._pule: dict[int, queue.LifoQueue[_Polaczenie]] = {r: queue.LifoQueue() for r in self.pliki}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        # Sprzątacz: zamyka bezczynne połączenia, żeby nie blokować nocnego odtwarzania kopii (gbak -rep).
        threading.Thread(target=self._sprzataj_petla, name=f"{nazwa}-db-reaper", daemon=True).start()

    def _sprzataj_petla(self):
        while not self._stop.wait(15):
            self.zamknij_bezczynne()

    def zamknij_bezczynne(self, wszystkie: bool = False):
        limit = 0 if wszystkie or _w_oknie(self.cfg.okno_serwisowe) else self.cfg.bezczynnosc_s
        for pula in self._pule.values():
            zostaw = []
            while True:
                try:
                    p = pula.get_nowait()
                except queue.Empty:
                    break
                if time.monotonic() - p.uzyte >= limit:
                    p.zamknij()
                else:
                    zostaw.append(p)
            for p in zostaw:
                pula.put(p)

    def sprawdz_polaczenie(self) -> dict[int, str]:
        """Do /health: czy każda kopia odpowiada."""
        stan = {}
        for rok in self.lata:
            try:
                self.zapytanie("select 1 from rdb$database", rok=rok, _wewnetrzne=True)
                stan[rok] = "ok"
            except Exception as e:
                stan[rok] = str(e)[:200]
        return stan

    @property
    def lata(self) -> list[int]:
        return sorted(self.pliki)

    def rok_domyslny(self) -> int:
        return max(self.pliki)

    def _plik(self, rok: int | None) -> tuple[int, str]:
        rok = rok or self.rok_domyslny()
        if rok not in self.pliki:
            raise BladBazy(f"No file of database {self.nazwa} for year {rok}. "
                           f"Available years: {', '.join(map(str, self.lata))}.")
        return rok, self.pliki[rok]

    def _pobierz(self, rok: int, swieze: bool = False) -> _Polaczenie:
        if _w_oknie(self.cfg.okno_serwisowe):
            raise BladBazy(f"The database replica is being refreshed (maintenance window {self.cfg.okno_serwisowe}). "
                           "Try again afterwards.")
        pula = self._pule[rok]
        while not swieze:
            try:
                p = pula.get_nowait()
            except queue.Empty:
                break
            if time.monotonic() - p.uzyte > self.cfg.bezczynnosc_s:
                p.zamknij()
                continue
            return p
        try:
            return _Polaczenie(self.cfg, self.pliki[rok])
        except Exception as e:
            raise BladBazy(f"Cannot connect to database {self.nazwa} {rok}: "
                           f"{' '.join(str(e).split())[:300]}") from e

    def _oddaj(self, rok: int, p: _Polaczenie):
        if (p.zepsute or _w_oknie(self.cfg.okno_serwisowe)
                or self._pule[rok].qsize() >= self.cfg.max_rownoleglych):
            p.zamknij()
            return
        p.uzyte = time.monotonic()
        self._pule[rok].put(p)

    def _anuluj(self, rok: int, p: _Polaczenie):
        """Firebird 2.5 nie ma statement timeout — anulujemy przez MON$STATEMENTS z osobnego połączenia."""
        p.anulowane = True
        p.zepsute = True
        log.warning("Timeout — anuluję zapytanie (%s %s, attachment %s)", self.nazwa, rok, p.attachment_id)
        try:
            c = firebirdsql.connect(host=self.cfg.db_host, port=self.cfg.db_port, database=self.pliki[rok],
                                    user=self.cfg.db_user, password=self.cfg.db_password, charset=self.cfg.db_charset,
                                    timeout=15)
            cur = c.cursor()
            cur.execute("delete from mon$statements where mon$attachment_id = ? and mon$state = 1", (p.attachment_id,))
            c.commit()
            c.close()
        except Exception as e:  # np. baza w trybie read-only — wtedy zrywamy gniazdo
            log.warning("Anulowanie przez MON$ nie powiodło się (%s) — zrywam połączenie", e)
            try:
                p.con.sock.close()  # type: ignore[union-attr]
            except Exception:
                pass

    def zapytanie(self, sql: str, params: tuple | list = (), rok: int | None = None, limit: int | None = None,
                  kolumny_zabronione: list[str] | None = None, _wewnetrzne: bool = False) -> Wynik:
        """`_wewnetrzne=True` tylko dla zapytań serwera (metadane) — bez limitu wierszy."""
        rok, _ = self._plik(rok)
        if _wewnetrzne:
            limit = 10_000_000
        else:
            limit = max(1, min(limit or self.cfg.domyslnie_wierszy, self.cfg.max_wierszy))
        zabronione = [k.upper() for k in (kolumny_zabronione or [])]
        t0 = time.monotonic()
        for proba in (1, 2):
            p = self._pobierz(rok, swieze=proba == 2)
            timer = threading.Timer(self.cfg.timeout_s, self._anuluj, args=(rok, p))
            try:
                timer.start()
                cur = p.con.cursor()
                cur.execute(sql, tuple(params))
                opis = cur.description or []
                kolumny = [d[0].strip() for d in opis]
                rows = cur.fetchmany(limit + 1)
                cur.close()
                p.con.commit()
                break
            except Exception as e:
                p.zepsute = True
                if p.anulowane or time.monotonic() - t0 >= self.cfg.timeout_s:
                    raise PrzekroczonyCzas(
                        f"The query exceeded {self.cfg.timeout_s:.0f} s and was cancelled. Narrow the range "
                        "(dates, filters) and avoid correlated subqueries on non-indexed columns."
                    ) from e
                if proba == 1 and _blad_polaczenia(e):
                    log.warning("Zerwane połączenie (%s %s): %s — ponawiam na nowym", self.nazwa, rok, str(e)[:120])
                    continue
                raise BladBazy(_czytelny_blad(e)) from e
            finally:
                timer.cancel()
                self._oddaj(rok, p)
        idx = [i for i, k in enumerate(kolumny) if not pasuje(k, zabronione)]
        ukryte = [k for k in kolumny if pasuje(k, zabronione)]
        obcieto = len(rows) > limit
        wiersze = [[_wartosc(r[i]) for i in idx] for r in rows[:limit]]
        return Wynik([kolumny[i] for i in idx], wiersze, obcieto, time.monotonic() - t0, rok, ukryte)

    def zamknij(self):
        self._stop.set()
        for pula in self._pule.values():
            while not pula.empty():
                pula.get_nowait().zamknij()


def _czytelny_blad(e: Exception) -> str:
    txt = " ".join(str(e).split())
    return f"Firebird error: {txt[:800]}"
