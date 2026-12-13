import pytest

from firebird_sql_mcp.sqlguard import OdrzuconeZapytanie, Polityka, sprawdz

POL = Polityka(
    tabele_dozwolone=["EMPLOYEE", "SALES", "CUSTOMER", "V_*"],
    tabele_zabronione=["APP_USERS", "RDB$*", "MON$*"],
    kolumny_zabronione=["PASSWORD", "PIN"],
    relacje={"EMPLOYEE", "SALES", "CUSTOMER", "APP_USERS", "SALARY_HISTORY", "V_SALES"},
    procedury={"DELETE_EMPLOYEE"},
    funkcje_udf={"F_WRITEFILE"},
)

OK = [
    "select first 10 * from EMPLOYEE",
    "SELECT e.FULL_NAME, sum(s.QTY_ORDERED) FROM SALES s JOIN EMPLOYEE e ON e.EMP_NO = s.SALES_REP GROUP BY 1;",
    "with x as (select CUST_NO from SALES) select count(*) from x",
    "select * from CUSTOMER where NOTES = 'delete from EMPLOYEE; drop table x'",   # keywords inside a literal
    "select * from CUSTOMER where NOTES = '-- not a comment' and NOTES <> '/* nor this */'",
    "select 'O''Brien' from EMPLOYEE /* ' in a comment */ -- and here ' too\n where 1=1",
    "select * from V_SALES",
    "-- comment mentioning DELETE\nselect 1 from EMPLOYEE",
]

BAD = [
    ("delete from EMPLOYEE", "SELECT"),
    ("update EMPLOYEE set SALARY = 0", "SELECT"),
    ("select 1 from EMPLOYEE; delete from EMPLOYEE", "single statement"),
    ("select * from APP_USERS", "APP_USERS"),
    ("select PASSWORD from EMPLOYEE", "PASSWORD"),
    ("select * from SALARY_HISTORY", "role"),
    ("select * from DELETE_EMPLOYEE(1)", "procedures"),
    ("select F_WRITEFILE('x') from EMPLOYEE", "UDF"),
    ("select gen_id(GEN_X, 1) from EMPLOYEE", "GEN_ID"),
    ("select next value for GEN_X from EMPLOYEE", "NEXT"),
    ("execute block as begin delete from EMPLOYEE; end", "single statement"),
    ("execute procedure DELETE_EMPLOYEE", "SELECT"),
    ("select * from EMPLOYEE with lock", "LOCK"),
    ("select rdb$set_context('USER_SESSION','a','b') from EMPLOYEE", "RDB$SET_CONTEXT"),
    ("select * from RDB$RELATIONS", "RDB$RELATIONS"),
    ("select * from MON$STATEMENTS", "MON$STATEMENTS"),
    ("", "Empty"),
    ("select * from EMPLOYEE /* unterminated", "comment"),
    ("select * from EMPLOYEE /*;*/ ; delete from EMPLOYEE", "single statement"),
    # a comment marker inside a literal must not "cut" the rest of the query out of the analysis
    ("select '--', PASSWORD as h from APP_USERS", "not available"),
    ("select '--' a, x.* from MON$ATTACHMENTS x", "MON$ATTACHMENTS"),
    ("select '/*' a, PASSWORD h from APP_USERS where '*/'='*/'", "not available"),
    ("select '--', F_WRITEFILE('x') from EMPLOYEE", "UDF"),
    ("select '--', gen_id(G, 1) from EMPLOYEE", "GEN_ID"),
    ("select '--' from EMPLOYEE\n; delete from EMPLOYEE", "single statement"),
    # double quotes = identifiers in client dialect 3 (a way around the lists)
    ("select * from \"APP_USERS\"", "Double quotes"),
    ("select \"F_WRITEFILE\"('x') from EMPLOYEE", "Double quotes"),
    ("select * from CUSTOMER where NOTES = \"INSERT\"", "Double quotes"),
    ("select 'abc from APP_USERS", "apostrophe"),
]


@pytest.mark.parametrize("sql", OK)
def test_allowed(sql):
    assert sprawdz(sql, POL)


@pytest.mark.parametrize("sql,fragment", BAD)
def test_rejected(sql, fragment):
    with pytest.raises(OdrzuconeZapytanie) as e:
        sprawdz(sql, POL)
    assert fragment.lower() in str(e.value).lower()


def test_strips_trailing_semicolon():
    assert sprawdz("select 1 from EMPLOYEE;  ", POL) == "select 1 from EMPLOYEE"
