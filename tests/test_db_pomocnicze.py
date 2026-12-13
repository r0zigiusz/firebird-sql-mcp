import datetime as dt

from firebird_sql_mcp.db import _blad_polaczenia, _w_oknie


def t(h, m):
    return dt.datetime(2026, 11, 3, h, m)


def test_okno_w_nocy():
    assert _w_oknie("02:00-03:30", t(2, 0))
    assert _w_oknie("02:00-03:30", t(3, 29))
    assert not _w_oknie("02:00-03:30", t(3, 30))
    assert not _w_oknie("02:00-03:30", t(12, 0))


def test_okno_przez_polnoc():
    assert _w_oknie("23:30-01:00", t(23, 45))
    assert _w_oknie("23:30-01:00", t(0, 30))
    assert not _w_oknie("23:30-01:00", t(1, 0))


def test_brak_okna():
    assert not _w_oknie(None, t(2, 30))


def test_rozpoznanie_bledow_sieci():
    assert _blad_polaczenia(ConnectionResetError())
    assert _blad_polaczenia(RuntimeError("Error writing data to the connection"))
    assert not _blad_polaczenia(RuntimeError("Dynamic SQL Error SQL error code = -206 Column unknown"))
