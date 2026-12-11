"""패키지 데이터 버전 사슬 (C5 · 4차년도 데이터 히스토리, 2026-12-11).

핵심: 내려받을 때마다 새로 만드는 패키지라도 **데이터가 같으면 같은 버전**이고, 바뀌면 다음 버전이
직전 버전을 내용 해시로 가리킨다. 이력 테이블이 없으면 히스토리 없이(1.1) 만든다.
"""

import json
from datetime import datetime, timezone

import pytest

from src.packaging import builder, history as H, signing, verify as V


class _MissingTable(Exception):
    pgcode = "42P01"


class _Cur:
    def __init__(self, db):
        self.db, self.rows, self.rowcount = db, [], 0

    def execute(self, sql, params=()):
        if self.db.missing:
            raise _MissingTable(f'relation "{H.TABLE}" does not exist')
        t = self.db.table
        if sql.startswith("INSERT"):
            ds, seq, digest, issued, man = params
            if any(r["dataset_id"] == ds and r["seq"] == seq for r in t):
                self.rowcount = 0
                return
            t.append({"dataset_id": ds, "seq": seq, "content_sha256": digest,
                      "issued_at": datetime.fromisoformat(issued), "manifest": json.loads(man)})
            self.rowcount = 1
        elif sql.startswith("SELECT manifest"):
            ds, seq = params
            self.rows = [(r["manifest"],) for r in t if r["dataset_id"] == ds and r["seq"] == seq]
        elif sql.startswith("SELECT seq"):
            ds, limit = params
            mine = sorted((r for r in t if r["dataset_id"] == ds), key=lambda r: -r["seq"])[:limit]
            with_man = "manifest" in sql
            self.rows = [(r["seq"], r["content_sha256"], r["issued_at"]) + ((r["manifest"],) if with_man else ())
                         for r in mine]
        else:
            raise AssertionError(sql)

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def close(self):
        pass


class _Conn:
    def __init__(self, missing=False):
        self.table, self.missing, self.rollbacks = [], missing, 0

    def cursor(self):
        return _Cur(self)

    def commit(self):
        pass

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture
def key():
    priv, _ = signing.generate()
    return signing.load_private_key(priv.decode())


def _src(tmp_path, name, rows):
    d = tmp_path / name
    d.mkdir()
    (d / "metadata.jsonld").write_text('{"@id":"urn:test:ds"}', encoding="utf-8")
    (d / "items.csv").write_text("id,title,views\n" + "".join(f"{i},t{i},{i * 10}\n" for i in range(1, rows + 1)),
                                 encoding="utf-8")
    return d


def _build(tmp_path, conn, key, src, name, dataset="urn:test:ds"):
    t = H.Tracker(conn, dataset)
    out = tmp_path / f"{name}.zip"
    man = builder.build_package(dataset, src, out, ed25519_key=key, history_fn=t)
    t.commit(man)
    return out, man


class TestContentHash:
    def test_경로와_체크섬만_본다(self):
        a = [{"path": "data/a", "sha256": "1", "bytes": 1}, {"path": "data/b", "sha256": "2"}]
        assert H.content_sha256(a) == H.content_sha256(list(reversed(a)))
        assert H.content_sha256(a) != H.content_sha256([a[0], {"path": "data/b", "sha256": "3"}])


class TestChain:
    def test_첫_패키지는_버전_1이고_형식_1_2(self, tmp_path, key):
        conn = _Conn()
        _, man = _build(tmp_path, conn, key, _src(tmp_path, "v1", 3), "p1")
        h = man["history"]
        assert man["manifest_version"] == "1.2" and h["data_version"] == 1 and h["previous"] is None
        assert h["changes"] is None and len(conn.table) == 1 and "recovery" not in conn.table[0]["manifest"]

    def test_같은_데이터를_다시_받으면_같은_버전(self, tmp_path, key):
        conn = _Conn()
        src = _src(tmp_path, "v1", 3)
        _, a = _build(tmp_path, conn, key, src, "p1")
        _, b = _build(tmp_path, conn, key, src, "p2")
        assert b["history"]["data_version"] == 1 and len(conn.table) == 1
        assert b["history"]["issued_at"] == a["history"]["issued_at"]       # 처음 발급 시각을 유지

    def test_데이터가_바뀌면_다음_버전이_직전을_가리킨다(self, tmp_path, key):
        conn = _Conn()
        _, a = _build(tmp_path, conn, key, _src(tmp_path, "v1", 3), "p1")
        _, b = _build(tmp_path, conn, key, _src(tmp_path, "v2", 5), "p2")
        h = b["history"]
        assert h["data_version"] == 2 and h["previous"]["content_sha256"] == a["history"]["content_sha256"]
        assert h["changes"]["tables"] == [{"path": "data/items.csv", "rows_before": 3, "rows_after": 5,
                                           "columns_added": [], "columns_removed": []}]
        assert [v["data_version"] for v in h["versions"]] == [1]
        _, c = _build(tmp_path, conn, key, _src(tmp_path, "v3", 6), "p3")
        assert c["history"]["data_version"] == 3 and [v["data_version"] for v in c["history"]["versions"]] == [1, 2]

    def test_되돌아가도_새_번호(self, tmp_path, key):
        conn = _Conn()
        v1 = _src(tmp_path, "v1", 3)
        _build(tmp_path, conn, key, v1, "p1")
        _build(tmp_path, conn, key, _src(tmp_path, "v2", 4), "p2")
        _, c = _build(tmp_path, conn, key, v1, "p3")
        assert c["history"]["data_version"] == 3

    def test_동시에_같은_번호를_남기면_하나만(self, tmp_path, key):
        conn = _Conn()
        _, man = _build(tmp_path, conn, key, _src(tmp_path, "v1", 3), "p1")
        assert H.record(conn, "urn:test:ds", man) is False and len(conn.table) == 1

    def test_테이블이_없으면_히스토리_없이_1_1로_만든다(self, tmp_path, key):
        conn = _Conn(missing=True)
        out, man = _build(tmp_path, conn, key, _src(tmp_path, "v1", 3), "p1")
        assert man["manifest_version"] == "1.1" and "history" not in man and conn.rollbacks >= 1
        assert V.verify_package(out).ok

    def test_DB_오류도_내려받기를_막지_않는다(self, tmp_path, key):
        class Broken(_Conn):
            def cursor(self):
                raise RuntimeError("연결 끊김")
        _, man = _build(tmp_path, Broken(), key, _src(tmp_path, "v1", 3), "p1")
        assert "history" not in man


class TestVerifyLink:
    @pytest.fixture
    def chain(self, tmp_path, key):
        conn = _Conn()
        p1, _ = _build(tmp_path, conn, key, _src(tmp_path, "v1", 3), "p1")
        p1b, _ = _build(tmp_path, conn, key, _src(tmp_path, "v1b", 3), "p1b")       # 같은 데이터, 다시 받음
        p2, _ = _build(tmp_path, conn, key, _src(tmp_path, "v2", 5), "p2")
        p3, _ = _build(tmp_path, conn, key, _src(tmp_path, "v3", 6), "p3")
        other, _ = _build(tmp_path, _Conn(), key, _src(tmp_path, "o", 9), "o")       # 다른 이력의 같은 데이터셋
        return {"p1": p1, "p1b": p1b, "p2": p2, "p3": p3, "other": other}

    def test_직전_버전과_이어진다_다시_받은_패키지도(self, chain):
        for prev in ("p1", "p1b"):
            r = V.verify_package(chain["p2"], previous=chain[prev])
            assert r.ok and r.history_link["status"] == "previous" and r.history_link["linked"] is True

    def test_지난_버전도_이어진다(self, chain):
        r = V.verify_package(chain["p3"], previous=chain["p1"])
        assert r.ok and r.history_link["status"] == "older"

    def test_같은_버전은_문제가_아니다(self, tmp_path, chain):
        r = V.verify_package(chain["p1b"], previous=chain["p1"])
        assert r.ok and r.history_link["status"] == "same" and r.history_link["linked"] is None

    def test_이력에_없는_패키지는_실패(self, chain):
        r = V.verify_package(chain["p3"], previous=chain["other"])
        assert not r.ok and r.history_link["linked"] is False

    def test_검증_안_되는_이전_패키지는_실패(self, tmp_path, chain):
        bad = tmp_path / "bad.zip"
        bad.write_bytes(b"not a zip")
        r = V.verify_package(chain["p2"], previous=bad)
        assert not r.ok and r.history_link is None

    def test_history_절은_서명_범위_안이다(self, tmp_path, chain):
        import zipfile
        src, out = chain["p2"], tmp_path / "forged.zip"
        with zipfile.ZipFile(src) as z, zipfile.ZipFile(out, "w") as w:
            for n in z.namelist():
                data = z.read(n)
                if n == "manifest.json":
                    m = json.loads(data)
                    m["history"]["previous"]["content_sha256"] = "0" * 64
                    data = json.dumps(m).encode()
                w.writestr(n, data)
        assert not V.verify_package(out).ok


class TestListAndCompare:
    def test_버전_이력과_비교(self, tmp_path, key, monkeypatch):
        from fastapi.testclient import TestClient
        from src.api import manage
        from src.api.main import app
        conn = _Conn()
        _build(tmp_path, conn, key, _src(tmp_path, "v1", 3), "p1")
        _build(tmp_path, conn, key, _src(tmp_path, "v2", 5), "p2")
        monkeypatch.setattr(manage, "get_conn", lambda: conn)
        monkeypatch.setattr(manage, "ensure_visible", lambda cur, ds, user: None)
        c = TestClient(app)
        r = c.get("/v1/console/datasets/urn:test:ds/package/versions").json()
        assert r["provisioned"] and [v["data_version"] for v in r["items"]] == [2, 1]
        assert r["items"][0]["tables"]["data/items.csv"] == {"rows": 5, "columns": 3}
        assert r["items"][0]["changes"]["tables"][0]["rows_after"] == 5
        d = c.get("/v1/console/datasets/urn:test:ds/package/compare?base=1&target=2").json()
        assert d["data_version_before"] == 1 and d["files"]["changed"][0]["path"] == "data/items.csv"
        views = next(x for x in d["column_stats"] if x["column"] == "views")
        assert views["changes"]["max"] == {"before": 30.0, "after": 50.0}
        assert c.get("/v1/console/datasets/urn:test:ds/package/compare?base=1&target=9").status_code == 404
        assert c.get("/v1/console/datasets/urn:test:ds/package/compare?base=1&target=1").status_code == 400

    def test_테이블이_없으면_provisioned_false(self, monkeypatch):
        from fastapi.testclient import TestClient
        from src.api import manage
        from src.api.main import app
        monkeypatch.setattr(manage, "get_conn", lambda: _Conn(missing=True))
        monkeypatch.setattr(manage, "ensure_visible", lambda cur, ds, user: None)
        r = TestClient(app).get("/v1/console/datasets/urn:test:ds/package/versions").json()
        assert r == {"dataset_id": "urn:test:ds", "provisioned": False, "items": []}


class TestItemsOrder:
    class _C:
        def __init__(self, pk, rows):
            self.pk, self.data, self.sql, self.rows, self.description = pk, rows, [], [], None

        def execute(self, sql, params=()):
            self.sql.append(sql)
            if "pg_index" in sql:
                self.rows = [(c,) for c in self.pk]
            else:
                self.description = [("id",), ("title",)]
                self.rows = list(self.data)

        def fetchall(self):
            return self.rows

    def test_기본_키_순으로_정렬한다(self):
        import io
        from src.api import manage
        c = self._C(["id"], [(1, "a"), (2, "b")])
        manage._write_items_csv(c, "meta_news", "ds", io.StringIO())
        assert c.sql[-1].endswith("ORDER BY id")

    def test_기본_키가_없으면_값으로_정렬한다(self):
        import io
        from src.api import manage
        c, fh = self._C([], [(2, "b"), (1, None)]), io.StringIO()
        manage._write_items_csv(c, "meta_feature", "ds", fh)
        assert fh.getvalue().splitlines()[1:] == ["1,", "2,b"] and "ORDER BY" not in c.sql[-1]
