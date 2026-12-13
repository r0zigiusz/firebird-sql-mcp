"""Zrzut schematu bazy Firebird — tylko odczyt tabel systemowych RDB$.

Użycie:
    .venv/bin/python tools/dump_schema.py            # schemat
    .venv/bin/python tools/dump_schema.py --counts   # + liczba wierszy (COUNT(*) na każdej tabeli, wolniej)

Wynik: schema/schema.json (pełny) oraz schema/SCHEMA.md (czytelny przegląd).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dbconf  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "schema"

FIELD_TYPES = {
    7: "SMALLINT", 8: "INTEGER", 10: "FLOAT", 12: "DATE", 13: "TIME", 14: "CHAR",
    16: "BIGINT", 23: "BOOLEAN", 24: "DECFLOAT(16)", 25: "DECFLOAT(34)", 26: "INT128",
    27: "DOUBLE PRECISION", 28: "TIME WITH TIME ZONE", 29: "TIMESTAMP WITH TIME ZONE",
    35: "TIMESTAMP", 37: "VARCHAR", 261: "BLOB",
}


def s(v):
    return v.strip() if isinstance(v, str) else v


def type_name(ftype, subtype, length, precision, scale, charlen, seglen):
    if ftype in (7, 8, 16, 26) and scale and scale < 0:
        return f"{'NUMERIC' if subtype == 1 else 'DECIMAL'}({precision},{-scale})"
    base = FIELD_TYPES.get(ftype, f"TYPE{ftype}")
    if ftype in (14, 37):
        return f"{base}({charlen or length})"
    if ftype == 261:
        return "BLOB TEXT" if subtype == 1 else f"BLOB SUB_TYPE {subtype}"
    return base


def q(cur, sql, *params):
    cur.execute(sql, params)
    cols = [d[0].lower() for d in cur.description]
    return [{c: s(v) for c, v in zip(cols, row)} for row in cur.fetchall()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--counts", action="store_true", help="policz wiersze w każdej tabeli")
    args = ap.parse_args()

    cfg = dbconf.load()
    print(f"Łączenie z {cfg['host']}:{cfg['port']}:{cfg['database']} jako {cfg['user']} …")
    con = dbconf.connect(cfg)
    cur = con.cursor()

    info = q(cur, """select rdb$get_context('SYSTEM','ENGINE_VERSION') as engine,
                            rdb$get_context('SYSTEM','DB_NAME') as db
                     from rdb$database""")[0]
    print(f"Firebird {info['engine']}")

    rels = q(cur, """
        select r.rdb$relation_name as name,
               case when r.rdb$view_blr is null then 'TABLE' else 'VIEW' end as kind,
               cast(r.rdb$description as varchar(2000)) as descr
        from rdb$relations r
        where coalesce(r.rdb$system_flag,0)=0
        order by 1""")

    cols = q(cur, """
        select rf.rdb$relation_name as rel, rf.rdb$field_name as col, rf.rdb$field_position as pos,
               rf.rdb$field_source as domain, coalesce(rf.rdb$null_flag, f.rdb$null_flag) as notnull,
               f.rdb$field_type as ftype, f.rdb$field_sub_type as subtype, f.rdb$field_length as len,
               f.rdb$field_precision as prec, f.rdb$field_scale as scale,
               f.rdb$character_length as charlen, f.rdb$segment_length as seglen,
               cast(rf.rdb$description as varchar(2000)) as descr,
               case when f.rdb$computed_blr is null then 0 else 1 end as computed
        from rdb$relation_fields rf
        join rdb$fields f on f.rdb$field_name = rf.rdb$field_source
        join rdb$relations r on r.rdb$relation_name = rf.rdb$relation_name
        where coalesce(r.rdb$system_flag,0)=0
        order by rf.rdb$relation_name, rf.rdb$field_position""")

    cons = q(cur, """
        select rc.rdb$relation_name as rel, rc.rdb$constraint_name as name,
               rc.rdb$constraint_type as ctype, sg.rdb$field_name as col,
               sg.rdb$field_position as pos, rc.rdb$index_name as idx,
               refc.rdb$const_name_uq as ref_uq
        from rdb$relation_constraints rc
        join rdb$index_segments sg on sg.rdb$index_name = rc.rdb$index_name
        left join rdb$ref_constraints refc on refc.rdb$constraint_name = rc.rdb$constraint_name
        where rc.rdb$constraint_type in ('PRIMARY KEY','FOREIGN KEY','UNIQUE')
        order by rc.rdb$relation_name, rc.rdb$constraint_name, sg.rdb$field_position""")

    uq_target = {r["name"]: (r["rel"], ) for r in cons if r["ctype"] in ("PRIMARY KEY", "UNIQUE")}
    uq_cols = defaultdict(list)
    for r in cons:
        if r["ctype"] in ("PRIMARY KEY", "UNIQUE"):
            uq_cols[r["name"]].append(r["col"])

    idx = q(cur, """
        select i.rdb$relation_name as rel, i.rdb$index_name as name, i.rdb$unique_flag as uniq,
               sg.rdb$field_name as col, sg.rdb$field_position as pos
        from rdb$indices i join rdb$index_segments sg on sg.rdb$index_name = i.rdb$index_name
        join rdb$relations r on r.rdb$relation_name = i.rdb$relation_name
        where coalesce(r.rdb$system_flag,0)=0
        order by 1,2,5""")

    procs = q(cur, """select rdb$procedure_name as name,
                             cast(rdb$description as varchar(2000)) as descr
                      from rdb$procedures where coalesce(rdb$system_flag,0)=0 order by 1""")
    gens = q(cur, """select rdb$generator_name as name from rdb$generators
                     where coalesce(rdb$system_flag,0)=0 order by 1""")
    views_src = {r["name"]: r["src"] for r in q(cur, """
        select rdb$relation_name as name, cast(rdb$view_source as varchar(32000)) as src
        from rdb$relations where rdb$view_blr is not null and coalesce(rdb$system_flag,0)=0""")}

    schema = {"engine": info["engine"], "relations": {}}
    for r in rels:
        schema["relations"][r["name"]] = {
            "kind": r["kind"], "description": r["descr"], "columns": [], "pk": [],
            "fks": [], "unique": [], "indexes": {},
        }
        if r["kind"] == "VIEW":
            schema["relations"][r["name"]]["source"] = views_src.get(r["name"])
    for c in cols:
        rel = schema["relations"].get(c["rel"])
        if rel is None:
            continue
        rel["columns"].append({
            "name": c["col"],
            "type": type_name(c["ftype"], c["subtype"], c["len"], c["prec"], c["scale"],
                              c["charlen"], c["seglen"]),
            "domain": None if (c["domain"] or "").startswith("RDB$") else c["domain"],
            "not_null": bool(c["notnull"]),
            "computed": bool(c["computed"]),
            "description": c["descr"],
        })
    grouped = defaultdict(list)
    for r in cons:
        grouped[(r["rel"], r["name"], r["ctype"], r["ref_uq"])].append(r["col"])
    for (rel, name, ctype, ref_uq), colz in grouped.items():
        if rel not in schema["relations"]:
            continue
        R = schema["relations"][rel]
        if ctype == "PRIMARY KEY":
            R["pk"] = colz
        elif ctype == "UNIQUE":
            R["unique"].append(colz)
        else:
            R["fks"].append({"name": name, "columns": colz,
                             "ref_table": uq_target.get(ref_uq, (None,))[0],
                             "ref_columns": uq_cols.get(ref_uq, [])})
    for r in idx:
        R = schema["relations"].get(r["rel"])
        if R is not None:
            R["indexes"].setdefault(r["name"], {"unique": bool(r["uniq"]), "columns": []})["columns"].append(r["col"])

    if args.counts:
        tables = [n for n, R in schema["relations"].items() if R["kind"] == "TABLE"]
        for i, n in enumerate(tables, 1):
            t0 = time.time()
            try:
                cur.execute(f'select count(*) from "{n}"')
                schema["relations"][n]["rows"] = cur.fetchone()[0]
            except Exception as e:  # brak uprawnień itp.
                schema["relations"][n]["rows"] = None
                schema["relations"][n]["rows_error"] = str(e)[:200]
            print(f"\r  count {i}/{len(tables)} {n[:40]:40s} {time.time()-t0:5.1f}s", end="", flush=True)
        print()

    schema["procedures"] = procs
    schema["generators"] = [g["name"] for g in gens]
    con.close()

    OUT.mkdir(exist_ok=True)
    (OUT / "schema.json").write_text(json.dumps(schema, ensure_ascii=False, indent=1, default=str),
                                     encoding="utf-8")

    R = schema["relations"]
    tables = [n for n in R if R[n]["kind"] == "TABLE"]
    views = [n for n in R if R[n]["kind"] == "VIEW"]
    md = [f"# Schemat bazy ({info['engine']})", "",
          f"Tabele: {len(tables)} · widoki: {len(views)} · procedury: {len(procs)} · "
          f"FK: {sum(len(R[n]['fks']) for n in R)}", "", "## Tabele", "",
          "| Tabela | Kolumn | Wierszy | PK | FK → | Opis |", "|---|---|---|---|---|---|"]
    for n in tables:
        t = R[n]
        fk = ", ".join(sorted({f["ref_table"] or "?" for f in t["fks"]}))
        md.append(f"| {n} | {len(t['columns'])} | {t.get('rows', '')} | {', '.join(t['pk'])} | "
                  f"{fk} | {(t['description'] or '').replace('|', '/')[:80]} |")
    md += ["", "## Widoki", ""] + [f"- {n}" for n in views]
    md += ["", "## Procedury", ""] + [f"- {p['name']}" for p in procs]
    md += ["", "## Kolumny", ""]
    for n in tables + views:
        t = R[n]
        md.append(f"### {n}{' (widok)' if t['kind'] == 'VIEW' else ''}")
        for c in t["columns"]:
            flags = (" PK" if c["name"] in t["pk"] else "") + (" NN" if c["not_null"] else "")
            d = f" — {c['description']}" if c["description"] else ""
            md.append(f"- `{c['name']}` {c['type']}{flags}{d}")
        md.append("")
    (OUT / "SCHEMA.md").write_text("\n".join(md), encoding="utf-8")
    print(f"Zapisano: {OUT/'schema.json'} i {OUT/'SCHEMA.md'} — {len(tables)} tabel, {len(views)} widoków")


if __name__ == "__main__":
    main()
