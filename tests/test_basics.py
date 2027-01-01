"""DB 기초: what can be checked without a MariaDB. Whether every result is what a real server gives is checked by `scripts/basics_sql.py check`."""
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "dboc" / "static"
BASE = STATIC / "basics"
INDEX = json.loads((BASE / "index.json").read_text("utf-8"))
UNITS = [u for p in INDEX["parts"] for u in p["units"]]
READY = [u["id"] for u in UNITS if u.get("ready")]
JS = (STATIC / "basics.js").read_text("utf-8")
COURSE_JS = "\n".join([JS, *(p.read_text("utf-8") for p in BASE.rglob("*.js"))])
APP = (STATIC / "app.js").read_text("utf-8")
SQL = {p.name: p.read_text("utf-8") for p in (BASE / "sql").glob("*.sql")}


def unit(i):
    return json.loads((BASE / "units" / f"{i}.json").read_text("utf-8"))


WITH_SQL = [i for i in READY if unit(i).get("db")]


def results(i):
    return json.loads((BASE / "results" / f"{i}.json").read_text("utf-8"))


def walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk(v)


def flat(sql):
    return re.sub(r"\s+", " ", sql).strip()


def used(doc):
    return {d[k] for d in walk(doc) for k in ("ex", "ex2", "inner", "outer") if isinstance(d.get(k), str)}


def block(i, kind, n=0):
    return [b for b in unit(i)["blocks"] if b["type"] == kind][n]


def table(i, ex, step=0):
    return results(i)["examples"][ex][step]


# ---------- contents ----------
def test_the_contents_has_seventeen_units_in_order():
    assert [u["id"] for u in UNITS if not u.get("modelOnly")] == WITH_SQL
    assert [p["id"] for p in INDEX["parts"]] == ["T", "S"]
    assert [[u["no"] for u in p["units"]] for p in INDEX["parts"]] == [[f"{n:02d}" for n in range(1, k + 1)] for k in (7, 10)]
    for p in INDEX["parts"]:
        assert all(u["id"] == p["id"] + u["no"] for u in p["units"])
    titles = {u["id"]: u["title"] for u in UNITS}
    assert titles["S02"] == "SELECT로 찾기" and titles["S06"] == "서브쿼리와 WITH"


def test_the_units_that_can_be_opened_lead_to_each_other():
    assert READY[:7] == [f"T{n:02d}" for n in range(1, 8)]
    titles = {u["id"]: f"{'이론' if u['id'][0] == 'T' else 'SQL'} {u['no']} {u['title']}" for u in UNITS}
    for a, b in zip(READY, READY[1:]):
        assert unit(a)["next"]["href"] == f"#/basics/{b}" and unit(a)["next"]["title"] == titles[b], a


def test_a_unit_that_is_not_ready_has_no_link_and_no_files():
    assert not [u["id"] for u in UNITS if not u.get("ready") and ("href" in u or (BASE / "units" / f"{u['id']}.json").exists())]
    assert {p.stem for p in (BASE / "units").glob("*.json")} == set(READY)
    assert {p.stem for p in (BASE / "results").glob("*.json")} == set(WITH_SQL), "a unit without SQL has no results, and says so by having no db"
    assert re.search(r"u\.ready \? `<li><a href=", JS), "only a ready unit is drawn as a link"
    links = {d["href"] for i in READY for d in walk(unit(i)) if "href" in d}
    allowed = {"#/basics", "#/basics/lab"} | {f"#/basics/{i}" for i in READY}
    assert links <= allowed | {s["href"] for s in INDEX["ops"]["steps"]}


def test_the_way_to_operations_leads_to_screens_that_exist():
    arch = (STATIC / "arch-data.js").read_text("utf-8")
    for s in INDEX["ops"]["steps"]:
        m = re.fullmatch(r"#/explore/([\w-]+):([\w-]+)", s["href"])
        assert m, s["href"]
        assert f'id: "{m[1]}"' in arch, s["href"]
        assert m[2] == "learn" or f'id: "{m[2]}"' in arch, s["href"]
        named = re.findall(r"SQL (\d\d)", s["from"])
        assert named and all(any(u["id"] == f"S{n}" for u in UNITS) for n in named), "every card says what it stands on"
    said = " ".join(s["from"] for s in INDEX["ops"]["steps"])
    assert all(w in said for w in ("트랜잭션", "권한", "인덱스", "백업", "RPO·RTO", "동시 접속"))


# ---------- the lessons and their results ----------
@pytest.mark.parametrize("i", WITH_SQL)
def test_every_example_is_shown_and_numbered_without_a_gap(i):
    ex = results(i)["examples"]
    assert used(unit(i)) == set(ex)
    assert list(ex) == [f"{i}-{n:02d}" for n in range(1, len(ex) + 1)]


@pytest.mark.parametrize("i", READY)
def test_a_lesson_has_every_part_it_must_have(i):
    doc = unit(i)
    kinds = [b["type"] for b in doc["blocks"]]
    assert doc["id"] == i and doc["goal"] and doc["next"]["href"] and kinds[-1] == "more" and doc["blocks"][-1]["refs"]
    if i[0] == "T":
        quiz = next(b for b in doc["blocks"] if b["type"] == "quiz")["items"]
        assert "confuse" in kinds and len(quiz) == 2 and sum(bool(q.get("interview")) for q in quiz) == 1
    else:
        tries = next(b for b in doc["blocks"] if b["type"] == "try")["items"]
        assert "mistake" in kinds and len(tries) == 2 and all(t["ex"] for t in tries)
    for b in doc["blocks"]:
        assert re.search(rf"^  {b['type']}: \(b\) =>", JS, re.M), f"basics.js draws no {b['type']}"


def test_every_clause_is_explained_where_it_first_appears():
    clause = re.compile(r"^\s*(SELECT|FROM|(?:(?:LEFT|RIGHT|INNER|CROSS) )?JOIN|ON|WHERE|GROUP BY|HAVING|ORDER BY|INSERT INTO|VALUES|UPDATE|SET|DELETE FROM|CREATE (?:TEMPORARY )?TABLE|FOREIGN KEY|EXCEPT|UNION(?: ALL)?|WITH)\b")
    known = set()
    for i in WITH_SQL:
        doc, ex = unit(i), results(i)["examples"]
        reads = {k: [x for x, _ in v] for k, v in doc.get("reads", {}).items()}
        for b in doc["blocks"]:
            if b["type"] == "join":
                reads |= {k["ex"]: [x for x, _ in b["reads"] if any(flat(x) in flat(table(i, y["ex"])["sql"]) for y in b["kinds"])] for k in b["kinds"]}
                assert len(reads[b["kinds"][0]["ex"]]) == len(b["reads"]), "a clause none of the four has"
        own = {m[1] for v in reads.values() for x in v if (m := clause.match(flat(x)))} | {"SET" for v in reads.values() for x in v if "SET " in x}
        for k, v in doc.get("reads", {}).items():
            for x, says in v:
                assert says and any(flat(x) in flat(s.get("sql") or s["sh"]) for s in ex[k]), (i, k, x)
        for k, steps in ex.items():
            for line in (ln for s in steps for ln in s.get("sql", "").split("\n")):
                if (m := clause.match(flat(line))) and m[1] not in known | own:
                    raise AssertionError(f"{k}: nobody explains {m[1]}")
        known |= own
    join = {x.split(" ")[0] for x, _ in block("S05", "join")["reads"]}
    assert {"SELECT", "FROM", "INNER", "LEFT", "RIGHT", "CROSS", "ON", "ORDER"} <= join, "the JOIN unit explains all of it again"
    assert "별명" in dict(block("S05", "join")["reads"])["FROM employees AS e"]


WORDS = """DISTINCT|LIKE|IN \\(|BETWEEN|LIMIT|OFFSET|IS NULL|IS NOT NULL|COALESCE|OR|DESC|COUNT\\(|SUM\\(|AVG\\(|MIN\\(|MAX\\(|GROUP_CONCAT\\(|EXISTS|NOT IN|WITH|UNION|START TRANSACTION|COMMIT|ROLLBACK|
SAVEPOINT|SET SESSION|ALTER TABLE|DROP TABLE|TRUNCATE TABLE|CREATE INDEX|CREATE DATABASE|DROP DATABASE|DROP INDEX|SHOW INDEX|SHOW DATABASES|SHOW TABLES|SHOW CREATE TABLE|SHOW GRANTS|DESCRIBE|USE|EXPLAIN|ANALYZE|
CREATE USER|DROP USER|IDENTIFIED BY|GRANT|REVOKE|PREPARE|EXECUTE|PRIMARY KEY|REFERENCES|UNIQUE|NOT NULL|DEFAULT|CHECK|AUTO_INCREMENT|ON DELETE|ON UPDATE|DECIMAL|BIGINT|TIMESTAMP|DATETIME|VARCHAR|TEXT|DATE""".replace("\n", "").split("|")


def test_every_new_word_is_explained_in_the_sql_part():
    """Finer than the clauses above: in PART 02 each keyword is said in the unit where it first stands in a statement."""
    known = set()
    for i in [u for u in WITH_SQL if u[0] == "S"]:
        doc, ex = unit(i), results(i)["examples"]
        said = " ; ".join(flat(x) for v in doc.get("reads", {}).values() for x, _ in v) + " ; ".join(x for b in doc["blocks"] for x, _ in b.get("reads", []))
        for w in WORDS:
            pat = re.compile(r"(?<![\w@'])" + w + (r"(?![\w'])" if w[-1] not in "(" else ""))
            here = [k for k, steps in ex.items() for s in steps if pat.search(flat(s.get("sql", "") + s.get("sh", "")))]
            if here and w not in known:
                assert pat.search(said), f"{here[0]}: nobody explains {w}"
                known.add(w)


def test_exam_words_stand_beside_the_easy_words():
    for i in READY:
        text = (BASE / "units" / f"{i}.json").read_text("utf-8")
        assert re.search(r"table\)", text), i
        if i not in ("T01", "T02", "T07"):
            assert "row)" in text and "column)" in text, i
    for w in ("부분 함수 종속", "이행 함수 종속", "완전 함수 종속"):
        assert w in JS + (BASE / "units" / "T06.json").read_text("utf-8"), w
    t06 = (BASE / "units" / "T06.json").read_text("utf-8")
    assert all(w in t06 for w in ("결정자", "종속자", "슈퍼키", "다치 종속", "조인 종속", "무손실 분해"))
    assert all(w in (BASE / "units" / "T04.json").read_text("utf-8") for w in ("유일성", "최소성", "사용자 정의 무결성", "자연키", "대리키"))


def test_one_word_is_written_one_way():
    for p in [STATIC / "basics.js", *BASE.rglob("*.*")]:
        assert not re.search(r"기본키|외래키", p.read_text("utf-8")), f"{p.name}: 기본 키, 외래 키"


def fks(tables):
    return {(t["name"], c, to) for t in tables for c, to in t.get("fk", {}).items()}


def test_the_relation_drawing_is_what_the_server_says():
    t = table("T05", "T05-05")
    at = [t["columns"].index(c) for c in ("TABLE_NAME", "COLUMN_NAME", "REFERENCED_TABLE_NAME")]
    real = {tuple(r[k] for k in at) for r in t["rows"]}
    three = next(s for s in block("T06", "norm")["stages"] if s["id"] == "3nf")
    assert fks(block("T05", "erd")["tables"]) == fks(three["tables"]) == real
    for i, tables in [("T05", block("T05", "erd")["tables"])] + [("T06", s["tables"]) for s in block("T06", "norm")["stages"]]:
        names = [x["name"] for x in tables]
        for x in tables:
            cols = table(i, x["ex"])["columns"]
            assert set(x["key"]) | set(x.get("fk", {})) <= set(cols)
            keys = [tuple(r[cols.index(c)] for c in x["key"]) for r in table(i, x["ex"])["rows"]]
            assert len(set(keys)) == len(keys), (x["name"], "the key does not tell the lines apart")
            for c, to in x.get("fk", {}).items():
                assert abs(names.index(to) - names.index(x["name"])) == 1, "a line is drawn only between neighbours"
                other = tables[names.index(to)]
                there = table(i, other["ex"])
                col = there["columns"].index(other["key"][0])
                assert {r[cols.index(c)] for r in table(i, x["ex"])["rows"]} <= {r[col] for r in there["rows"]}
    # the lines of the drawing grow with the steps
    assert [len(fks(s["tables"])) for s in block("T06", "norm")["stages"]] == [0, 0, 2, 3]


def test_the_key_boxes_hold_what_the_table_gives():
    t, nest = table("T04", "T04-01"), block("T04", "nest")
    cols = t["columns"]
    unique = {"student_id", "email"}          # the declared rules, not only the three lines
    supers = {frozenset(c for k, c in enumerate(cols) if n >> k & 1) for n in range(1, 2 ** len(cols))}
    supers = {s for s in supers if s & unique}
    for s in supers:
        assert len({tuple(r[cols.index(c)] for c in s) for r in t["rows"]}) == len(t["rows"])
    drawn = [{frozenset(x.strip("{}").split(", ")) for x in la["sets"]} for la in nest["layers"]]
    assert drawn[0] == supers and drawn[1] == {s for s in supers if not any(o < s for o in supers)} and drawn[2] == {frozenset({"student_id"})}
    create = SQL["academy.sql"]
    students = create[create.index("CREATE TABLE hacknyang_academy_lab.students"):].split(";")[0]
    assert "PRIMARY KEY (student_id)" in students and re.search(r"UNIQUE KEY \w+ \(email\)", students) and re.search(r"email +VARCHAR\(100\) +NOT NULL", students)


def test_the_parts_of_a_table_are_where_the_buttons_say():
    b = block("T03", "parts")
    kinds = {k["id"]: k for k in b["kinds"]}
    assert {"table", "degree", "cardinality", "null"} <= set(kinds)
    for k in b["kinds"]:
        assert 1 <= len(k["mark"]) <= len(b["tables"]) and any(k["mark"]) and k["says"]
        for t, m in zip(b["tables"], k["mark"]):
            got = table("T03", t["ex"])
            assert set(m.get("cols", [])) <= set(got["columns"]) and all(r < len(got["rows"]) for r in m.get("rows", []))
    dept = table("T03", "T03-02")
    words = {r[2]: r[3] for r in block("T03", "grid")["grid"]["rows"]}
    assert f"{len(dept['columns'])}입니다" in words["차수 (degree)"] and f"{len(dept['rows'])}입니다" in words["카디널리티 (cardinality)"]


def test_the_rules_that_are_broken_and_the_one_that_is_not():
    codes = {e: results("T04")["examples"][e][0]["error"]["code"] for e in results("T04")["examples"] if "error" in results("T04")["examples"][e][0]}
    assert sorted(codes.values()) == [1048, 1062, 1366, 1451, 1452, 4025]
    put, seen = results("T04")["examples"]["T04-08"]          # a foreign key may be empty where the column allows it
    assert put["changed"] == 1 and "NULL" in put["sql"]
    assert any(r[0] == "11" and r[2] is None for r in seen["rows"])
    one = results("T05")["examples"]["T05-08"]
    assert "UNIQUE" in one[0]["sql"] and one[1]["changed"] == 1 and one[2]["error"]["code"] == 1062


@pytest.mark.parametrize("i,b", [("T05", b) for b in unit("T05")["blocks"] if b["type"] == "links"] + [("S05", d["chain"]) for d in walk(unit("S05")) if "chain" in d])
def test_the_joined_lines_can_be_drawn(i, b):
    assert len(b["on"]) == len(b["tables"]) - 1
    for k, (x, y) in enumerate(b["on"]):
        left, right = table(i, b["tables"][k]["ex"]), table(i, b["tables"][k + 1]["ex"])
        a, c = [r[left["columns"].index(x)] for r in left["rows"]], [r[right["columns"].index(y)] for r in right["rows"]]
        assert set(a) & set(c) and (k or set(c) <= set(a))
        if len(b["tables"]) == 2:
            assert set(a) - set(c), "one customer without an order is shown too"
    assert all(set(t["show"]) <= set(table(i, t["ex"])["columns"]) for t in b["tables"])


def test_the_eight_kinds_say_the_same_five_things():
    g = block("T07", "grid")["grid"]
    assert g["columns"] == ["종류", "담는 모양", "관계형과 다른 점", "장점", "제품과 쓰는 곳", "주의할 점"]
    assert [r[0] for r in g["rows"]] == ["관계형", "문서형", "키-값", "그래프", "와이드 컬럼", "시계열", "벡터", "분산 SQL"] and all(all(r) for r in g["rows"])


def test_the_page_has_no_number_that_only_looks_like_a_result():
    for i in READY:
        for d in walk(unit(i)):
            if "rows" in d and any(re.fullmatch(r"\d+", c) for r in d["rows"] if isinstance(r, list) for c in r):
                assert "SQL로 돌린 결과가 아닙니다" in d.get("note", ""), (i, "a table typed by hand says so")


@pytest.mark.parametrize("path", [*sorted((BASE / "results").glob("*.json")), ROOT / "tests" / "basics_facts.json"], ids=lambda p: p.stem)
def test_result_files_have_one_shape(path):
    doc = json.loads(path.read_text("utf-8"))
    assert re.fullmatch(r"MariaDB 11\.8\.\d+", doc["server"]) and re.fullmatch(r"\d{4}-\d\d-\d\d", doc["made"])
    for ex, steps in doc["examples"].items():
        assert steps, ex
        for s in steps:
            assert len({"rows", "changed", "done", "error", "exit"} & set(s)) == 1, (ex, s)
            assert s.get("sql") or s.get("sh"), ex
            if "rows" in s:
                assert all(len(r) == len(s["columns"]) for r in s["rows"]), ex
                # an empty value is null; the four letters would be a text
                assert not [c for r in s["rows"] for c in r if c == "NULL"], ex
                assert all(c is None or isinstance(c, str) for r in s["rows"] for c in r), ex
                if len(s["rows"]) > 1:
                    # `loose`: a lesson shows what happens without ORDER BY, and the page says that the order may differ
                    # EXECUTE runs the statement that PREPARE named: that one is looked at
                    asked = next(x["sql"] for x in steps if x.get("sql", "").startswith("PREPARE")) if s["sql"].startswith("EXECUTE") else s["sql"]
                    assert re.search(r"ORDER\s+BY|EXPLAIN|SHOW|DESCRIBE|CHECKSUM TABLE", asked) or s.get("loose"), (ex, "rows without ORDER BY")
            if "error" in s:
                assert isinstance(s["error"]["code"], int) and s["error"]["message"], ex


def test_splitting_the_table_loses_nothing():
    flat, joined = table("T06", "T06-02"), table("T06", "T06-14")
    assert flat["columns"] == joined["columns"] and flat["rows"] == joined["rows"]
    norm = next(b for b in unit("T06")["blocks"] if b["type"] == "norm")
    for stage in norm["stages"][1:]:
        for t in stage["tables"]:
            got = table("T06", t["ex"])
            at = [flat["columns"].index(c) for c in got["columns"]]
            assert sorted(got["rows"]) == sorted(map(list, {tuple(r[k] for k in at) for r in flat["rows"]})), (stage["id"], t["name"])
            for d in t["deps"]:      # the drawn rule must hold in the lines under it
                a, seen = got["columns"].index(d["from"]), {}
                for r in got["rows"]:
                    to = [r[got["columns"].index(c)] for c in d["to"]]
                    assert seen.setdefault(r[a], to) == to, (stage["id"], d)


def test_join_results_are_what_the_two_tables_say():
    b = next(b for b in unit("S05")["blocks"] if b["type"] == "join")
    emp, dept = table("S05", b["left"]["ex"])["rows"], table("S05", b["right"]["ex"])["rows"]
    both = {(e[0], d[0]) for e in emp for d in dept if e[2] == d[0]}
    left, right = {(e[0], None) for e in emp if e[2] is None}, {(None, d[0]) for d in dept if d[0] not in {e[2] for e in emp}}
    want = {"inner": both, "left": both | left, "right": both | right, "cross": {(e[0], d[0]) for e in emp for d in dept}}
    for k in b["kinds"]:
        t = table("S05", k["ex"])
        got = [(r[t["columns"].index("emp_id")], r[t["columns"].index("dept_id")]) for r in t["rows"]]
        assert len(got) == len(set(got)) and set(got) == want[k["id"]], k["id"]
    assert {k["id"]: len(want[k["id"]]) for k in b["kinds"]} == {"inner": 8, "left": 10, "right": 9, "cross": 60}


def test_the_table_that_gets_smaller_is_cut_from_the_whole_table():
    b = block("S02", "sift")
    whole, key = table("S02", b["table"]["ex"]), b["table"]["key"]
    lines = {r[whole["columns"].index(key)]: r for r in whole["rows"]}
    size = []
    for s in b["steps"]:
        t = table("S02", s["ex"])
        for r in t["rows"]:
            assert r == [lines[r[t["columns"].index(key)]][whole["columns"].index(c)] for c in t["columns"]], s["id"]
        size.append(len(t["rows"]) * len(t["columns"]))
    assert size == sorted(size, reverse=True) and len(set(size)) == 4 and [s["id"] for s in b["steps"]] == ["all", "columns", "where", "order", "limit"]


def test_the_steps_of_a_statement_are_in_order_and_add_up():
    b = block("S04", "order")
    assert [s["label"].split(" ", 1)[1] for s in b["stages"]] == ["FROM·JOIN", "WHERE", "GROUP BY", "HAVING", "SELECT", "DISTINCT", "ORDER BY", "LIMIT"]
    whole = table("S04", b["whole"])
    assert table("S04", b["stages"][-1]["ex"]) == whole and "옵티마이저" in b["after"][0]
    for s in b["stages"]:
        assert not s.get("word") or any(ln.startswith(s["word"]) for ln in whole["sql"].split("\n")), s["id"]
    rows = {s["id"]: table("S04", s["ex"])["rows"] for s in b["stages"]}
    kept = [r for r in rows["from"] if r[3] != "취소"]
    assert rows["where"] == kept
    groups = {}
    for r in kept:
        groups.setdefault(r[1], []).append(r)
    want = [[c, ", ".join(x[0] for x in g), str(len(g)), str(sum(int(x[2]) for x in g))] for c, g in sorted(groups.items())]
    assert rows["group"] == want and rows["having"] == [w for w in want if int(w[2]) >= 2]
    assert rows["select"] == [[c, n, s] for c, _, n, s in rows["having"]] == rows["distinct"]
    assert rows["order"] == sorted(rows["select"], key=lambda r: -int(r[2])) and rows["limit"] == rows["order"][:3]


def test_the_inner_statement_is_the_one_in_the_brackets():
    b = block("S06", "inner")
    assert [k["id"] for k in b["kinds"]] == ["value", "in", "exists", "notexists"]
    for k in b["kinds"]:
        inner, outer = table("S06", k["inner"]), table("S06", k["outer"])
        if k.get("asks"):
            yes = {r[0] for r in inner["rows"] if r[1] == "1"}
            want = [r[0] for r in inner["rows"] if (r[0] in yes) == (k["id"] == "exists")]
            assert [r[0] for r in outer["rows"]] == want and "(SELECT" in inner["sql"]
        else:
            alone = re.sub(r" ORDER BY .*", "", flat(inner["sql"]).rstrip(";"))
            assert f"({alone})" in flat(outer["sql"]), k["id"]
    a = [Decimal(r[2]) for r in table("S06", "S06-02")["rows"]]
    assert all(x > Decimal(table("S06", "S06-01")["rows"][0][0]) for x in a)
    assert {r[0] for r in table("S06", "S06-03")["rows"]} == {r[0] for r in table("S06", "S06-04")["rows"]}


def test_the_two_sessions_say_what_each_statement_gave():
    b = block("S07", "duo")
    for s in b["scenes"]:
        run = results("S07")["examples"][s["ex"]]
        assert len(run) == len(s["steps"]) and {x["who"] for x in run} == {"A", "B"}, s["id"]
        last = {}
        for x, says in zip(run, s["steps"]):
            if "rows" in x:
                last[x["who"]] = x["rows"][0][0]
            assert {w: says["sees"].get(w) for w in last} == last and not set(says["sees"]) - {"saved", "lock", *last}, (s["id"], says)
        assert s["steps"][-1]["sees"]["saved"] == run[-1]["rows"][0][0] and "lock" not in s["steps"][-1]["sees"]
        # what is saved changes only when somebody commits, or changes a line outside a transaction
        for n in range(1, len(run)):
            if s["steps"][n]["sees"]["saved"] != s["steps"][n - 1]["sees"]["saved"]:
                assert flat(run[n]["sql"]) == "COMMIT;" or (run[n]["who"] == "B" and run[n].get("changed")), (s["id"], n + 1)
        assert bool(s.get("until")) == any(x.get("waited") for x in run)
    levels = {s["id"]: s["level"] for s in b["scenes"]}
    assert "REPEATABLE READ" in levels["rr"] and "READ COMMITTED" in levels["rc"] and "REPEATABLE READ" in levels["wait"]
    assert table("S07", "S07-14")["rows"] == [["1", "REPEATABLE-READ"]]


def test_a_statement_that_is_split_over_two_places_is_shown_whole():
    for i in WITH_SQL:
        picks = {}
        for d in walk(unit(i)):
            if "pick" in d:
                picks.setdefault(d["ex"], []).extend(d["pick"])
        assert all(sorted(p) == list(range(len(results(i)["examples"][ex]))) for ex, p in picks.items()), i


def test_the_four_tables_are_made_parents_first_and_hold_the_same_lines():
    made = [flat(s["sql"]) for s in results("S08")["examples"]["S08-04"]]
    names = [re.match(r"CREATE TABLE my_(\w+)", q)[1] for q in made]
    assert sorted(names) == ["courses", "enrollments", "instructors", "students"]
    for n, q in enumerate(made):
        assert all(p in names[:n] for p in re.findall(r"REFERENCES my_(\w+)", q)), q
    joined, whole = table("S08", "S08-05", -1), table("T06", "T06-14")
    at = [whole["columns"].index(c) for c in joined["columns"]]
    assert joined["rows"] == [[r[k] for k in at] for r in whole["rows"]]


def test_what_the_index_unit_says_about_each_plan():
    def plan(ex):
        s = next(x for x in results("S09")["examples"][ex] if x["sql"].startswith("EXPLAIN"))
        assert s["vary"] == ["rows"] and len(s["rows"]) == 1, ex
        return dict(zip(s["columns"], s["rows"][0]))
    want = {"S09-02": ("ALL", None), "S09-03": ("ref", "ix_city"), "S09-04": ("range", "ix_date_amount"), "S09-05": ("ALL", None), "S09-07": ("ALL", None), "S09-09": ("ALL", None),
            "S09-10": ("ALL", None), "S09-11": ("range", "ix_city"), "S09-12": ("ref", "ix_date"), "S09-13": ("const", "PRIMARY"), "S09-15": ("index", "uq_dept_name")}
    assert {k: (plan(k)["type"], plan(k)["key"]) for k in want} == want
    assert plan("S09-09")["possible_keys"] == "ix_city" and plan("S09-15")["Extra"] == "Using index"
    said = {r[0] for b in unit("S09")["blocks"] if b["type"] == "tabs" for t in b["tabs"] if "grid" in t for r in t["grid"]["rows"]}
    assert said == {t for t, _ in want.values()}
    # a time is never one number: it was run seven times more, and the page says where
    timed = {ex: sorted(map(float, s["ms"]))[3] for ex, steps in results("S09")["examples"].items() for s in steps if len(s.get("ms", ())) == 7}
    assert set(timed) == {"S09-02", "S09-03", "S09-14"} and timed["S09-02"] > 2 * timed["S09-03"] and "CPU 4개" in json.dumps(unit("S09"), ensure_ascii=False)
    size = table("S09", "S09-08", -1)["rows"][0]
    assert int(size[2]) > int(size[1]) / 2 and table("S09", "S09-08", 1)["rows"][0][2] == "0"


def test_accounts_backup_and_what_is_left_after_a_deletion():
    ex, doc = results("S10")["examples"], unit("S10")
    code = lambda k, i: ex[k][i].get("error", {}).get("code")
    assert code("S10-02", -1) == code("S10-07", -2) == code("S10-08", -2) == 1142 and ex["S10-06"][-2]["changed"] == 12
    # after the restore the four tables are what they were
    first, last = ex["S10-05"][0]["rows"], ex["S10-05"][-1]["rows"]
    assert len(first) == 4 and first == last and ex["S10-05"][3]["rows"] == [["0"]] and ex["S10-05"][5]["rows"] == [["12"]]
    assert len({r[1] for r in ex["S10-09"][3]["rows"]}) == 1
    # who signs in stands in the results, and every account an example leaves behind is one the runner removes
    assert {s["user"] for steps in ex.values() for s in steps if "user" in s} == {"lab_reader", "lab_app", "lab_hr"}
    fate = next(b for b in doc["blocks"] if b["type"] == "fate")
    assert [s["left"] for s in fate["steps"]] == [[12, 12, 12], [12, 0, 12], [12, 0, 0], [12, 12, 12]] and [p["name"] for p in fate["places"]][1:] == ["Primary", "Replica"]
    assert "위의 실습과 같게" in fate["lead"] and "설명을 위한 그림" in fate["lead"]
    grids = {t["label"]: t["grid"]["rows"] for b in doc["blocks"] if b["type"] == "tabs" for t in b["tabs"] if "grid" in t}
    assert [r[0] for r in grids["여섯 가지 상황"]] == ["프로세스 종료", "서버 장애", "저장장치 장애", "실수로 삭제", "잘못된 UPDATE", "네트워크 장애"]
    assert [r[0] for r in grids["여덟 가지 낱말"]] == ["Backup", "Restore", "Replication", "Failover", "Galera", "ProxySQL", "RPO", "RTO"]


def test_a_student_is_told_which_database_an_example_is_typed_in():
    """The review before 1.5.0 typed the course in order: the first SQL failed, because nothing said which of the two databases it needs."""
    for i in WITH_SQL:
        doc = results(i)
        assert sorted(x for ids in doc["use"].values() for x in ids) == sorted(doc["examples"]), i
        assert set(doc["use"]) <= {"hacknyang_company_lab", "hacknyang_academy_lab"}, i
    js = (STATIC / "basics.js").read_text("utf-8")
    assert js.count("${dbHTML(id)}") == 2 and "처음 자료에서</b> 돌렸습니다" in js
    says = {f["name"]: f["does"] for f in json.loads((STATIC / "basics" / "index.json").read_text("utf-8"))["lab"]["files"]}
    assert "이론 01, 03~06" in says["academy.sql"] and "이론 03~05" in says["company.sql"]
    assert {i for i in WITH_SQL if "hacknyang_academy_lab" in results(i)["use"]} == {"T01", "T03", "T04", "T05", "T06", "S08"}
    assert {i for i in WITH_SQL if i[0] == "T" and "hacknyang_company_lab" in results(i)["use"]} == {"T03", "T04", "T05"}


# ---------- sources ----------
def test_every_source_was_read_and_says_what_it_proves():
    refs, papers = set(INDEX["lab"]["refs"]), set()
    for u in READY:
        m = unit(u)["blocks"][-1]
        assert len(set(m["refs"])) == len(m["refs"]) and INDEX["refs"][m["refs"][0]]["url"].startswith("https://"), u
        refs |= set(m["refs"])
        papers |= set(m.get("first", []))
    assert refs | papers == set(INDEX["refs"]), "every source is used, and every one that is used is described"
    # a paper only says where a thing first came from: one last line, never on top
    assert papers == {k for k, r in INDEX["refs"].items() if r.get("kind") == "paper"} and not refs & papers and "처음 나온 곳" in JS
    plain = {"http://www.bkent.net/Doc/simple5.htm"}        # the author's own page has no https
    for r in INDEX["refs"].values():
        assert r["url"].startswith("https://") or r["url"] in plain
        assert r["t"] and r["prod"] and r["checked"] and re.fullmatch(r"\d{4}-\d\d-\d\d", r["date"])


# ---------- the files a student downloads ----------
LAB_DBS = {"hacknyang_company_lab", "hacknyang_academy_lab"}


def code_of(text):
    return re.sub(r"--[^\n]*", "", text)


def test_the_lab_page_lists_every_file():
    assert {f["name"] for f in INDEX["lab"]["files"]} == {p.name for p in (BASE / "sql").iterdir()} == set(SQL) | {"lab-guide.txt"}
    assert set(SQL) == {"company.sql", "company-reset.sql", "academy.sql", "academy-reset.sql", "index-lab.sql"}
    assert {f["name"] for f in INDEX["lab"]["files"] if f.get("erases")} == {n for n in SQL if "reset" in n}


def test_the_practice_guide_says_what_the_page_says():
    guide, lab = (BASE / "sql" / "lab-guide.txt").read_text("utf-8"), INDEX["lab"]
    for code in [s["code"] for s in lab["steps"]] + [lab["again"]["code"], lab["undo"]["code"]]:
        assert all(f"    {line}" in guide for line in code.split("\n")), code
    assert all(n in guide for n in SQL) and "운영 DB" in guide and "되돌릴 수 없습니다" in guide and "맨 아래 ERROR 줄만" in guide
    # every file the guide sources inside the container is copied into it first, the reset files too
    put = set(re.findall(r"docker cp (\S+) hacknyang-db-lab:/tmp/", guide))
    assert set(re.findall(r"source /tmp/(\S+)", guide)) <= put == set(SQL)
    # where the docker commands were run, and the one line that was run differently
    for said in (guide, lab["ran"]):
        assert all(w in said for w in ("2026-12-30", "다른 컴퓨터", "11.8.10", "비밀번호를 직접 치는 줄만 다르게")), "the guide says where it was tried"
    assert not re.search(r"(?<![\d.])(?!127\.0\.0\.1)\d+\.\d+\.\d+\.\d+", guide)


@pytest.mark.parametrize("name", sorted(SQL))
def test_a_practice_file_touches_only_its_own_database(name):
    code = code_of(SQL[name])
    names = set(re.findall(r"hacknyang_[a-z_]+", code))
    assert len(names) == 1 and names <= LAB_DBS and set(re.findall(r"DATABASE (?:IF (?:NOT )?EXISTS )?`?(\w+)", code, re.A)) <= names
    assert not re.search(r"\b(GRANT|REVOKE|CREATE\s+USER|DROP\s+USER|ALTER\s+USER|SET\s+PASSWORD|SET\s+GLOBAL|LOAD\s+DATA|OUTFILE|DUMPFILE|INSTALL)\b", code, re.I)
    assert not re.search(r"\b(mysql|sys|performance_schema)\s*\.", code, re.I)
    assert all(m.endswith("@example.com") for m in re.findall(r"[\w.+-]+@[\w.-]+", code))
    assert SQL[name].startswith("--"), "the top of the file says what it does"
    if "reset" in name:
        does = [c.strip() for c in code.split(";") if c.strip() and not c.strip().startswith(("SET NAMES", "SELECT '"))]
        assert does == [f"DROP DATABASE IF EXISTS {names.pop()}"]
        assert "지워지는 것" in SQL[name].split("DROP DATABASE")[0], "the top says what is lost"
    else:
        assert not re.search(r"\b(DROP|DELETE|TRUNCATE|REPLACE|UPDATE)\b", code, re.I)
        assert "'만들었습니다" in code.split("END IF //")[-2], "it says it made something only where it did"
        assert "SIGNAL" in code and code.index("SIGNAL") < min(code.index(w) for w in ("CREATE DATABASE", "CREATE TABLE") if w in code), "it looks before it changes anything"


def test_the_practice_server_is_not_open_to_the_network():
    lab = json.dumps(INDEX["lab"], ensure_ascii=False)
    assert "-p 127.0.0.1:" in lab and not re.search(r"-p \d+:\d+", lab)
    assert "mariadb:11.8" in lab and "fmt(L.ran)" in JS and "운영 DB" in JS


# ---------- it shows files and does nothing else ----------
def test_the_course_never_talks_to_the_api_or_a_server():
    assert not re.search(r"/api/|\bapi\b\s*[(,}]|WebSocket|EventSource|XMLHttpRequest|sendBeacon", COURSE_JS)
    assert len(re.findall(r"\bfetch\(", COURSE_JS)) == 1 and 'fetch(BASE + path, { credentials: "omit" })' in JS and 'const BASE = "/static/basics/"' in JS
    call = re.search(r"viewBasics\(v, arg, \{([^}]*)\}\)", APP)
    assert {w.strip() for w in call[1].split(",")} == {"esc", "page", "toast"}, "the course is not given the api"
    assert not [p.name for p in (ROOT / "dboc").rglob("*.py") if "basics" in p.read_text("utf-8")], "no server code belongs to the course"


def test_the_course_is_loaded_only_when_it_is_opened():
    page = (STATIC / "index.html").read_text("utf-8")
    assert "basics" not in page and 'import("/static/basics.js")' in APP and not re.search(r"^import .*basics", APP, re.M)
    assert '["학습·설계", "academy", [["basics", "DB 기초"],' in APP


def test_the_course_stays_inside_the_content_policy():
    css = (STATIC / "basics.css").read_text("utf-8")
    assert not re.search(r"\sstyle=|\son\w+=\"|javascript:|document\.(querySelector|getElementById)", COURSE_JS)
    assert not re.search(r"https?://|@import|@font-face|url\(", css) and not re.search(r"https?://", COURSE_JS)
    for name in sorted(p.name for p in BASE.rglob("*.json")):
        text = next(BASE.rglob(name)).read_text("utf-8")
        assert not re.search(r"<\w+[^>]*>|javascript:", text), f"{name}: the lessons are plain text, the page does the drawing"


def test_the_page_says_the_results_were_made_before():
    assert "지금 실행한 것이 아니고" in JS and "${e(res.server)}" in JS and "${e(res.made)}" in JS
    assert "달라질 수 있음" in JS
