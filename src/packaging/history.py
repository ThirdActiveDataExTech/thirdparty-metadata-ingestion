"""패키지 데이터 버전 사슬 — 받은 패키지가 몇 번째 데이터이고 직전과 무엇이 달라졌는지 (C5 · 4차년도).

연구계획서 4차년도: "데이터 히스토리와 데이터 리니지 정보 등을 함께 패키징하여 **데이터의 수정 사항을
파악**할 수 있는 패키징". `diff.py`는 패키지 두 개를 손에 쥔 사람이 비교하는 도구이고, 여기서는
**패키지 하나만 받아도** 이전 버전과의 관계를 알 수 있게 manifest에 `history` 절을 넣는다(형식 1.2).

## 버전은 내용으로 정한다

포털 패키지는 내려받을 때마다 새로 만든다 — 만든 시각·서명이 매번 달라 manifest 해시로 버전을 이으면
같은 데이터를 두 번 받은 사람의 패키지끼리도 사슬이 끊긴다. 그래서 **데이터 파일 체크섬을 묶은 내용
해시**(`content_sha256`)로 판단한다.

- 직전 버전과 내용 해시가 같으면 같은 데이터 버전이다(번호 그대로)
- 다르면 다음 번호를 붙이고, 그 버전으로 처음 만든 manifest를 `package_data_version`에 남긴다
  (다음 버전의 변경 요약과 포털 버전 비교가 이것을 쓴다)

내용이 예전 버전으로 되돌아가도(A→B→A) 새 번호를 붙인다. 이력은 "언제 무엇이 바뀌었나"의 기록이다.

## history 절

    data_version     이 패키지의 데이터 버전 번호(1부터)
    content_sha256   이 패키지 데이터 파일의 내용 해시
    issued_at        이 데이터 버전을 처음 발급한 시각
    previous         직전 버전 {data_version, content_sha256, issued_at} — 첫 버전이면 null
    versions         지난 버전들(오래된 것부터, 최대 50개)
    changes          직전 버전 대비 변경 요약(파일·행·열·새 수집 실행·레퍼런스)

받는 쪽은 예전에 받은 패키지를 `verify --previous`로 함께 주면, 그 패키지의 내용 해시가
`previous.content_sha256`과 같은지(= 사슬로 이어지는지) 확인할 수 있다.

## 테이블이 없을 때

`package_data_version`은 마이그레이션(`sql/migration_2026_12_11_package_data_version.sql`)으로 만든다.
없으면 히스토리 없이 지금처럼(형식 1.1) 만든다 — 히스토리를 못 붙였다고 내려받기를 막지 않는다.
"""

import hashlib
import json
import logging
from typing import Any, Dict, List, Optional

from src.packaging import diff as D

logger = logging.getLogger(__name__)

TABLE = "package_data_version"
MIGRATION = "sql/migration_2026_12_11_package_data_version.sql"
MAX_VERSIONS = 50
#: DB에 남기는 manifest에서 뺄 절 — 복원 정보는 파일마다 블록 해시가 길고 비교에 쓰지 않는다
_STRIP = ("recovery",)
_UNDEFINED_TABLE = "42P01"


def content_sha256(files: List[Dict[str, Any]]) -> str:
    """데이터 파일 (경로, 체크섬) 목록의 해시. 만든 시각·서명과 무관하다."""
    body = json.dumps(sorted((f["path"], f["sha256"]) for f in files), separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _entry(row) -> Dict[str, Any]:
    seq, digest, issued = row[0], row[1], row[2]
    return {"data_version": seq, "content_sha256": digest,
            "issued_at": issued.isoformat() if hasattr(issued, "isoformat") else issued}


def _missing_table(exc: Exception) -> bool:
    return getattr(exc, "pgcode", None) == _UNDEFINED_TABLE or TABLE in str(exc)


def resolve(conn, dataset_id: str, digest: str) -> Optional[Dict[str, Any]]:
    """이번 패키지의 데이터 버전을 정한다. 테이블이 없으면 None(히스토리 없이 만든다).

    반환: {"data_version", "issued_at"(새 버전이면 None), "is_new", "previous": 행 | None,
           "previous_manifest": dict | None, "versions": [지난 버전들]}
    """
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT seq, content_sha256, issued_at FROM {TABLE} "
                    f"WHERE dataset_id = %s ORDER BY seq DESC LIMIT %s", (dataset_id, MAX_VERSIONS + 1))
        rows = cur.fetchall()
    except Exception as e:                        # noqa: BLE001
        # 실패한 SELECT는 트랜잭션을 ERROR 상태로 남긴다 — 되돌려야 뒤따르는 쿼리가 산다
        try:
            conn.rollback()
        except Exception:                         # noqa: BLE001
            pass
        if _missing_table(e):
            logger.warning("패키지 히스토리: %s 테이블이 없다 — 히스토리 없이 만든다. %s 적용 필요",
                           TABLE, MIGRATION)
            return None
        raise
    finally:
        cur.close()

    latest = rows[0] if rows else None
    if latest is not None and latest[1] == digest:
        current, prev, older = _entry(latest), (rows[1] if len(rows) > 1 else None), rows[1:]
        is_new = False
    else:
        current = {"data_version": (latest[0] + 1) if latest else 1, "content_sha256": digest, "issued_at": None}
        prev, older = latest, rows
        is_new = True
    previous_manifest = None
    if prev is not None:
        cur = conn.cursor()
        cur.execute(f"SELECT manifest FROM {TABLE} WHERE dataset_id = %s AND seq = %s", (dataset_id, prev[0]))
        got = cur.fetchone()
        cur.close()
        previous_manifest = got[0] if got else None
    return {"data_version": current["data_version"], "issued_at": current["issued_at"], "is_new": is_new,
            "previous": _entry(prev) if prev is not None else None, "previous_manifest": previous_manifest,
            "versions": [_entry(r) for r in reversed(older[:MAX_VERSIONS])]}


def summary(d: Dict[str, Any]) -> Dict[str, Any]:
    """diff 결과를 manifest에 담을 크기로 줄인다."""
    return {
        "files_added": d["files"]["added"], "files_removed": d["files"]["removed"],
        "files_changed": [f["path"] for f in d["files"]["changed"]],
        "tables": [{"path": t["path"], "rows_before": t["rows_before"], "rows_after": t["rows_after"],
                    "columns_added": t["columns_added"], "columns_removed": t["columns_removed"]}
                   for t in d["tables"]
                   if t["rows_before"] != t["rows_after"] or t["columns_added"] or t["columns_removed"]],
        "new_collection_runs": len(d["new_collection_runs"]),
        "reference_changed": sorted(d["reference_changes"]),
        "checks_changed": len(d["check_changes"]),
    }


def section(info: Dict[str, Any], draft: Dict[str, Any], digest: str) -> Dict[str, Any]:
    """`resolve()` 결과와 새 manifest 초안으로 history 절을 만든다."""
    changes = None
    prev_man = info.get("previous_manifest")
    if prev_man:
        try:
            changes = summary(D.diff_manifests(prev_man, draft))
        except (D.DiffError, KeyError, TypeError) as e:
            logger.warning("패키지 히스토리: 직전 버전과 비교 실패 — 변경 요약 없이 만든다: %s", e)
    return {"data_version": info["data_version"], "content_sha256": digest,
            "issued_at": info["issued_at"] or draft["created_at"],
            "previous": info["previous"], "versions": info["versions"], "changes": changes}


def record(conn, dataset_id: str, manifest: Dict[str, Any]) -> bool:
    """새 데이터 버전을 남긴다. 같은 번호가 이미 있으면(동시에 받은 경우) 남기지 않는다."""
    h = manifest.get("history") or {}
    stored = {k: v for k, v in manifest.items() if k not in _STRIP}
    cur = conn.cursor()
    try:
        cur.execute(
            f"INSERT INTO {TABLE} (dataset_id, seq, content_sha256, issued_at, manifest) "
            f"VALUES (%s, %s, %s, %s, %s::jsonb) ON CONFLICT (dataset_id, seq) DO NOTHING",
            (dataset_id, h["data_version"], h["content_sha256"], h["issued_at"],
             json.dumps(stored, ensure_ascii=False, default=str)))
        inserted = cur.rowcount == 1
        conn.commit()
    except Exception:                             # noqa: BLE001
        conn.rollback()
        raise
    finally:
        cur.close()
    if not inserted:
        logger.warning("패키지 히스토리: %s 데이터 버전 %s가 이미 있다(동시 발급) — 남기지 않았다",
                       dataset_id, h["data_version"])
    return inserted


class Tracker:
    """패키지 하나를 만드는 동안의 히스토리 처리. `builder.build_package(history_fn=tracker)` 뒤
    `tracker.commit(manifest)`. **어떤 실패도 패키지 만들기를 막지 않는다** — 히스토리 없이 1.1로 만든다.
    """

    def __init__(self, conn, dataset_id: str):
        self.conn, self.dataset_id = conn, dataset_id
        self.info: Optional[Dict[str, Any]] = None

    def __call__(self, draft: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            digest = content_sha256(draft["files"])
            self.info = resolve(self.conn, self.dataset_id, digest)
            return section(self.info, draft, digest) if self.info else None
        except Exception as e:                    # noqa: BLE001
            logger.warning("패키지 히스토리 실패(히스토리 없이 만든다) %s: %s", self.dataset_id, e)
            self.info = None
            try:
                self.conn.rollback()
            except Exception:                     # noqa: BLE001
                pass
            return None

    def commit(self, manifest: Dict[str, Any]) -> bool:
        """새 데이터 버전이면 기록한다. 기록했으면 True."""
        if not manifest.get("history") or not (self.info or {}).get("is_new"):
            return False
        try:
            return record(self.conn, self.dataset_id, manifest)
        except Exception as e:                    # noqa: BLE001
            logger.warning("패키지 데이터 버전 기록 실패 %s: %s", self.dataset_id, e)
            return False


def list_versions(conn, dataset_id: str) -> Optional[List[Dict[str, Any]]]:
    """포털 버전 이력. 최근 것부터. 테이블이 없으면 None."""
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT seq, content_sha256, issued_at, manifest FROM {TABLE} "
                    f"WHERE dataset_id = %s ORDER BY seq DESC LIMIT %s", (dataset_id, MAX_VERSIONS))
        rows = cur.fetchall()
    except Exception as e:                        # noqa: BLE001
        try:
            conn.rollback()
        except Exception:                         # noqa: BLE001
            pass
        if _missing_table(e):
            return None
        raise
    finally:
        cur.close()
    out = []
    for seq, digest, issued, man in rows:
        h = (man or {}).get("history") or {}
        tables = {p: {"rows": f.get("rows"), "columns": len(f.get("columns") or [])}
                  for p, f in ((man or {}).get("quality") or {}).get("files", {}).items() if f.get("format") == "csv"}
        out.append({**_entry((seq, digest, issued)), "file_count": (man or {}).get("file_count"),
                    "total_bytes": (man or {}).get("total_bytes"), "tables": tables,
                    "collection_runs": len(((man or {}).get("lineage") or {}).get("collection_runs") or []),
                    "changes": h.get("changes")})
    return out


def load_manifest(conn, dataset_id: str, seq: int) -> Optional[Dict[str, Any]]:
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT manifest FROM {TABLE} WHERE dataset_id = %s AND seq = %s", (dataset_id, seq))
        row = cur.fetchone()
    finally:
        cur.close()
    return row[0] if row else None


def verify_link(current: Dict[str, Any], previous: Dict[str, Any]) -> Dict[str, Any]:
    """현재 manifest가 주어진 이전 패키지(검증 통과한 manifest)를 잇는지.

    반환 {"status", "linked", "note"}. status:
      previous  직전 버전이다            linked=True
      older     직전은 아니고 지난 버전 중 하나  linked=True
      same      같은 데이터 버전이다      linked=None(잇는 관계가 아니다 — 문제도 아니다)
      no_history 이 패키지에 history 절이 없다 linked=None
      other_dataset / unknown           linked=False(사슬 밖 — 다른 데이터이거나 바뀐 패키지)
    """
    h = current.get("history")
    if not h:
        return {"status": "no_history", "linked": None, "note": "이 패키지에는 히스토리 절이 없습니다(형식 1.1 이하)"}
    if previous.get("dataset_id") != current.get("dataset_id"):
        return {"status": "other_dataset", "linked": False, "note": "이전 패키지의 데이터셋이 다릅니다"}
    got = content_sha256(previous.get("files") or [])
    if got == h.get("content_sha256"):
        return {"status": "same", "linked": None, "note": f"같은 데이터 버전({h.get('data_version')})입니다"}
    prev = h.get("previous") or {}
    if prev.get("content_sha256") == got:
        return {"status": "previous", "linked": True,
                "note": f"직전 데이터 버전({prev.get('data_version')})과 이어집니다"}
    for v in h.get("versions") or []:
        if v.get("content_sha256") == got:
            return {"status": "older", "linked": True,
                    "note": f"지난 데이터 버전({v.get('data_version')})과 이어집니다(중간 버전이 있습니다)"}
    return {"status": "unknown", "linked": False,
            "note": "이전 패키지가 이 패키지의 버전 이력에 없습니다 — 다른 데이터이거나 바뀐 패키지입니다"}
