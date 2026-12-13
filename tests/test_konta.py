import ipaddress

import pytest

from firebird_sql_mcp.konta import RepoKont, blad_hasla, hash_hasla, sprawdz_haslo


def test_haslo_hash_i_weryfikacja():
    zapis = hash_hasla("MocneHaslo2026")
    assert sprawdz_haslo("MocneHaslo2026", zapis)
    assert not sprawdz_haslo("mocnehaslo2026", zapis)
    assert not sprawdz_haslo("cokolwiek", "")      # konto bez hasła (czeka na aktywację)
    assert not sprawdz_haslo("", zapis)


@pytest.mark.parametrize("h,ok", [
    ("Krotkie1", False), ("dlugiebezcyfrabc", False), ("DlugieBezCyfryAbc", False),
    ("wszystkiemale123", False), ("WSZYSTKIEDUZE123", False), ("PoprawneHaslo2026", True),
])
def test_sila_hasla(h, ok):
    assert (blad_hasla(h) is None) == ok


def test_rozne_hasla():
    assert "różnią" in blad_hasla("PoprawneHaslo2026", "PoprawneHaslo2027")


def test_repo_kont(tmp_path):
    repo = RepoKont(tmp_path / "u.toml")
    repo.dodaj("Jan.Kowalski", "sales", "Jan \"JK\" Kowalski", "jan@example.com")
    with pytest.raises(ValueError):
        repo.dodaj("jan.kowalski", "sales")
    with pytest.raises(ValueError):
        repo.dodaj("zły login!", "sales")
    u = repo.pobierz("JAN.KOWALSKI")
    assert u["login"] == "jan.kowalski" and u["haslo"] == "" and u["imie"] == 'Jan "JK" Kowalski'
    repo.zmien("jan.kowalski", rola="hr", aktywny=False, admin=True)
    u = repo.pobierz("jan.kowalski")
    assert (u["rola"], u["aktywny"], u["admin"]) == ("hr", False, True)
    assert oct((tmp_path / "u.toml").stat().st_mode & 0o777) == "0o600"
    repo.usun("jan.kowalski")
    assert repo.wczytaj() == []


def test_sieci_panelu_docker_gateway():
    sieci = [ipaddress.ip_network(n) for n in ["127.0.0.0/8", "172.30.0.1/32", "10.0.0.0/24"]]
    dozw = lambda ip: any(ipaddress.ip_address(ip) in n for n in sieci)  # noqa: E731
    assert dozw("172.30.0.1") and dozw("10.0.0.50") and dozw("127.0.0.1")
    assert not dozw("172.30.0.5")      # inny kontener (np. nginx z ruchem z internetu)
    assert not dozw("203.0.113.1")


def test_redirect_uri_dokladnie():
    from firebird_sql_mcp.auth import redirect_dozwolony
    assert redirect_dozwolony("https://claude.ai/api/mcp/auth_callback")
    assert redirect_dozwolony("http://localhost:33418/callback")
    assert redirect_dozwolony("http://127.0.0.1:6274/oauth/callback")
    for zly in ["http://localhost:1@evil.example/cb", "http://localhost:80@evil.example:80/",
                "https://claude.ai/api/mcp/auth_callback/../x", "https://claude.ai.evil.example/api/mcp/auth_callback",
                "http://localhost.evil.example:80/cb", "http://localhost/cb", "javascript:alert(1)",
                "http://localhost:99999/cb", "http://localhost:8080/cb?x=1"]:
        assert not redirect_dozwolony(zly), zly
