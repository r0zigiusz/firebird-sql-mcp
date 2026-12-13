"""Wspólny wygląd stron HTML (logowanie, aktywacja konta, panel administracyjny)."""
from __future__ import annotations

from html import escape as e

CSS = """
:root{--bg:#f4f5f7;--karta:#fff;--tekst:#111827;--cichy:#6b7280;--linia:#e5e7eb;--akcent:#1f2937;--akcent-t:#fff;
--ok:#047857;--ok-bg:#ecfdf5;--zly:#b91c1c;--zly-bg:#fef2f2;--ostr:#92400e;--ostr-bg:#fffbeb;--pole:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#0f1115;--karta:#181b22;--tekst:#e5e7eb;--cichy:#9ca3af;--linia:#2a2f3a;
--akcent:#e5e7eb;--akcent-t:#111827;--ok:#34d399;--ok-bg:#0b2a20;--zly:#f87171;--zly-bg:#2a1214;--ostr:#fbbf24;--ostr-bg:#2a2110;--pole:#11141a}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);color:var(--tekst)}
a{color:inherit}.srodek{min-height:100vh;display:grid;place-items:center;padding:16px}
.karta{background:var(--karta);border:1px solid var(--linia);border-radius:14px;padding:28px;width:min(420px,100%)}
.karta.szeroka{width:min(760px,100%)}h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:24px 0 8px}
.sub{color:var(--cichy);margin:0 0 18px;font-size:14px}label{display:block;font-size:13px;margin:12px 0 4px;color:var(--cichy)}
input,select,textarea{width:100%;padding:9px 10px;border:1px solid var(--linia);border-radius:8px;font:inherit;background:var(--pole);color:var(--tekst)}
textarea{min-height:190px;font-size:13px}
button,.przycisk{display:inline-block;padding:9px 14px;border:0;border-radius:8px;background:var(--akcent);color:var(--akcent-t);
font:inherit;font-weight:600;cursor:pointer;text-decoration:none}
button.pelny{width:100%;margin-top:18px;padding:11px}button.drugi,.przycisk.drugi{background:transparent;color:var(--tekst);border:1px solid var(--linia)}
button.niebezp{background:var(--zly);color:#fff}button.maly{padding:4px 9px;font-size:12px;font-weight:500}
.kom{padding:10px 12px;border-radius:8px;font-size:14px;margin:0 0 14px}.kom.zly{background:var(--zly-bg);color:var(--zly)}
.kom.ok{background:var(--ok-bg);color:var(--ok)}.kom.ostr{background:var(--ostr-bg);color:var(--ostr)}
header.gora{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap;padding:14px 20px;
border-bottom:1px solid var(--linia);background:var(--karta)}header.gora nav{display:flex;gap:14px;align-items:center;font-size:14px}
main{max-width:1180px;margin:0 auto;padding:20px 16px}
.tabela{width:100%;overflow-x:auto;background:var(--karta);border:1px solid var(--linia);border-radius:12px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--linia);vertical-align:top}
th{font-size:12px;color:var(--cichy);font-weight:600;text-transform:uppercase;letter-spacing:.03em}tr:last-child td{border-bottom:0}
.znak{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;border:1px solid var(--linia)}
.znak.ok{color:var(--ok);background:var(--ok-bg);border-color:transparent}.znak.zly{color:var(--zly);background:var(--zly-bg);border-color:transparent}
.znak.ostr{color:var(--ostr);background:var(--ostr-bg);border-color:transparent}
.akcje{display:flex;gap:6px;flex-wrap:wrap}.akcje form{margin:0}.cichy{color:var(--cichy);font-size:13px}
.siatka{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;align-items:end}
.kod{font-family:ui-monospace,Menlo,monospace;font-size:12px;word-break:break-all}
details summary{cursor:pointer;color:var(--cichy);font-size:13px}
"""


def strona(tytul: str, tresc: str) -> str:
    return (f'<!doctype html><html lang="pl"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{e(tytul)}</title><style>{CSS}</style></head>'
            f'<body>{tresc}</body></html>')


def komunikat(tekst: str, rodzaj: str = "zly") -> str:
    return f'<p class="kom {rodzaj}">{e(tekst)}</p>' if tekst else ""
