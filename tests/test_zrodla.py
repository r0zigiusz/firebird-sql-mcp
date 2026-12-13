"""Multiple databases, role access to databases, replica-marker safeguard, lenient WIN1250 decoding."""
import pytest

from firebird_sql_mcp import config
from firebird_sql_mcp.db import KODEK_LAGODNY
from firebirdsql.consts import charset_map

BAZA = """
[serwer]
public_url = "http://127.0.0.1:8765"
stan_dir = "{stan}"
[auth]
tryb = "brak"
rola_bez_auth = "full"
[baza]
host = "127.0.0.1"
plik_hasla = "{haslo}"
[baza.lata]
2026 = "/data/employee-RO.fdb"
[bazy.archive]
opis = "Archive"
[bazy.archive.lata]
2026 = "{plik_archiwum}"
[role.sales]
narzedzia = ["*"]
tabele = ["SALES", "CUSTOMER"]
[role.analyst]
bazy = ["main", "archive"]
narzedzia = ["*"]
tabele = ["*"]
[role.full]
bazy = ["*"]
narzedzia = ["*"]
tabele = ["*"]
"""


def wczytaj(tmp_path, tekst=BAZA, plik_archiwum="/data/archive2026-RO.fdb"):
    haslo = tmp_path / "db.env"
    haslo.write_text("FB_USER=X\nFB_PASSWORD=Y\n")
    haslo.chmod(0o600)
    p = tmp_path / "config.toml"
    p.write_text(tekst.format(stan=tmp_path / "stan", haslo=haslo, plik_archiwum=plik_archiwum))
    return config.wczytaj(p)


def test_databases_and_roles(tmp_path):
    cfg = wczytaj(tmp_path)
    assert sorted(cfg.zrodla) == ["archive", "main"]
    assert cfg.zrodla["archive"].lata == {2026: "/data/archive2026-RO.fdb"}
    assert cfg.zrodla["main"].lata == cfg.lata
    assert cfg.role["sales"].bazy == ["main"]          # default: main database only
    assert not cfg.role["sales"].ma_baze("archive")
    assert cfg.role["analyst"].ma_baze("archive")
    assert cfg.role["full"].ma_baze("archive") and cfg.role["full"].ma_baze("main")


def test_refuses_file_without_replica_marker(tmp_path):
    with pytest.raises(SystemExit, match="znacznika kopii"):
        wczytaj(tmp_path, plik_archiwum="/data/archive2026.fdb")


def test_custom_replica_marker(tmp_path):
    tekst = BAZA.replace("[role.sales]", "[bezpieczenstwo]\nznacznik_kopii = \"_replica\"\n[role.sales]")
    tekst = tekst.replace("-RO.fdb", "_replica.fdb")
    cfg = wczytaj(tmp_path, tekst, plik_archiwum="/data/archive_replica.fdb")
    assert cfg.znacznik_kopii == "_replica"


def test_role_with_unknown_database(tmp_path):
    tekst = BAZA.replace('bazy = ["main", "archive"]', 'bazy = ["main", "hr"]')
    with pytest.raises(SystemExit, match="nieznane bazy"):
        wczytaj(tmp_path, tekst)


def test_lenient_win1250_decoding():
    assert charset_map["WIN1250"] == KODEK_LAGODNY
    assert bytes([0x41, 0x98, 0xB9]).decode(KODEK_LAGODNY) == "A�ą"
    assert "zażółć".encode(KODEK_LAGODNY) == "zażółć".encode("cp1250")


def test_always_forbidden_minimum(tmp_path):
    cfg = wczytaj(tmp_path)  # config without a [bezpieczenstwo] section
    for t in ("RDB$RELATIONS", "MON$STATEMENTS", "SRV$X"):
        assert config.pasuje(t, cfg.tabele_zabronione), t
    for k in ("HASLO", "SMTP_PASS", "IBPASSWORD", "RTOKEN", "API_SECRET", "ENCRYPTIONDATAJSON", "PIN"):
        assert config.pasuje(k, cfg.kolumny_zabronione), k
    for k in ("FULL_NAME", "SALARY", "PINEAPPLE", "QTY_ORDERED"):
        assert not config.pasuje(k, cfg.kolumny_zabronione), k
