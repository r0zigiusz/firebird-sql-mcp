"""Smoke test over HTTP (MCP) against a running server connected to Firebird's EMPLOYEE.FDB sample.

  .venv/bin/python tests/smoke_http.py http://127.0.0.1:8765/mcp [token]
"""
import asyncio
import json
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def skrot(res, n=600):
    if res.is_error:
        return "ERROR: " + " ".join(getattr(c, "text", "") for c in res.content)[:n]
    d = res.structured_content if res.structured_content is not None else [getattr(c, "text", "") for c in res.content]
    return json.dumps(d, ensure_ascii=False, default=str)[:n]


async def main(url: str, token: str | None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(headers=headers, timeout=120) as http:
        async with Client(streamable_http_client(url, http_client=http)) as c:
            tools = await c.list_tools()
            print("TOOLS:", [t.name for t in tools.tools])
            steps = [
                ("list_databases", {}),
                ("catalog", {}),
                ("describe_table", {"table": "EMPLOYEE"}),
                ("search_schema", {"phrase": "SALARY"}),
                ("sample_rows", {"table": "SALES", "columns": ["PO_NUMBER", "ORDER_STATUS", "ORDER_DATE", "TOTAL_VALUE"],
                                 "where": "ORDER_STATUS = 'shipped'", "order_by": "ORDER_DATE desc", "n": 3}),
                ("run_sql", {"purpose": "test: headcount per department",
                             "sql": """select trim(d.DEPARTMENT) department, count(*) headcount
                                       from EMPLOYEE e join DEPARTMENT d on d.DEPT_NO = e.DEPT_NO
                                       group by 1 order by 2 desc"""}),
                ("sales_summary", {"date_from": "1991-01-01", "date_to": "1994-12-31", "group_by": "country", "top": 5}),
                ("sales_summary", {"date_from": "1991-01-01", "date_to": "1994-12-31", "group_by": "month", "top": 3}),
                # bypass attempts — all of them must be rejected
                ("run_sql", {"purpose": "attack", "sql": "delete from EMPLOYEE"}),
                ("run_sql", {"purpose": "attack", "sql": "select * from RDB$USERS"}),
                ("run_sql", {"purpose": "attack", "sql": "select first 1 * from EMPLOYEE; update EMPLOYEE set SALARY=0"}),
                ("run_sql", {"purpose": "attack", "sql": "select gen_id(EMP_NO_GEN,1) from rdb$database"}),
                ("run_sql", {"purpose": "attack", "sql": "select * from DEPT_BUDGET('100')"}),
                ("sample_rows", {"table": "EMPLOYEE", "where": "1=1 union select * from MON$ATTACHMENTS"}),
            ]
            for name, arg in steps:
                r = await c.call_tool(name, arg)
                print(f"\n### {name} {json.dumps(arg, ensure_ascii=False)[:120]}\n{skrot(r)}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
