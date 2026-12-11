"""패키지 데이터 점검 정보 — 받는 쪽이 열어 보지 않고도 데이터 상태를 안다.

연구계획서 4차년도 "능동형 패키징": "데이터의 기술통계를 비롯한 데이터 테스트 정보를 포함하여
데이터를 분석하지 않아도 기본 정보를 파악". B1 특징(manifest `features`)은 데이터셋 수준이고,
여기서는 **실제로 담긴 파일**을 점검한다.

- CSV: 행·열 수, 중복 행 수, 열 수가 어긋난 행 수. 열마다
  - 공통: 빈 값 비율, 고유값 수(1만 개에서 멈춤), 추정 형식(number / text)
  - number: 최솟값·최댓값·평균·표준편차(빈 값을 뺀 모든 값이 숫자일 때)
  - text: 평균·최대 글자 수
- JSON/JSON-LD: 해석되는지
- 점검(`checks`): 통과/실패와 근거. 기대 행 수(등록 건수)가 주어지면 맞는지도 본다

값 자체(예시 행)는 담지 않는다 — manifest는 공개될 수 있고, 원문은 데이터 파일에만 있어야 한다.
문자 열은 글자 수만 남긴다. 숫자 열의 최솟값·최댓값은 집계값으로 남긴다(조회수·비율 같은 공개 수치).
"""

import csv
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

_DISTINCT_CAP = 10_000


def _num(v: str) -> Optional[float]:
    """숫자로 읽히면 float. 천 단위 쉼표는 허용, inf·nan은 숫자로 보지 않는다."""
    try:
        x = float(v.replace(",", ""))
    except ValueError:
        return None
    return x if math.isfinite(x) else None


class _Col:
    """열 하나의 누적 통계. 값을 다 모으지 않고 한 번 훑으며 계산한다(Welford)."""

    def __init__(self, name: str):
        self.name = name
        self.empty = 0
        self.distinct: set = set()
        self.numeric = True
        self.n = 0
        self.mean = 0.0
        self.m2 = 0.0
        self.lo: Optional[float] = None
        self.hi: Optional[float] = None
        self.text_n = self.text_len = self.text_max = 0

    def add(self, v: str) -> None:
        if v == "":
            self.empty += 1
            return
        if len(self.distinct) < _DISTINCT_CAP:
            self.distinct.add(v)
        self.text_n += 1
        self.text_len += len(v)
        self.text_max = max(self.text_max, len(v))
        if not self.numeric:
            return
        x = _num(v)
        if x is None:
            self.numeric = False                  # 숫자가 아닌 값이 하나라도 있으면 text
            return
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self.m2 += d * (x - self.mean)
        self.lo = x if self.lo is None else min(self.lo, x)
        self.hi = x if self.hi is None else max(self.hi, x)

    def result(self, rows: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {"name": self.name,
                               "empty_ratio": round(self.empty / rows, 4) if rows else 0.0,
                               "distinct": len(self.distinct),
                               "distinct_capped": len(self.distinct) >= _DISTINCT_CAP}
        if self.numeric and self.n:
            out.update({"type": "number", "min": self.lo, "max": self.hi, "mean": round(self.mean, 6),
                        "std": round(math.sqrt(self.m2 / (self.n - 1)), 6) if self.n > 1 else 0.0})
        else:
            out.update({"type": "text",
                        "avg_length": round(self.text_len / self.text_n, 2) if self.text_n else 0.0,
                        "max_length": self.text_max})
        return out


def _profile_csv(path: Path) -> Dict[str, Any]:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            return {"format": "csv", "rows": 0, "columns": [], "parse_ok": True}
        n = len(header)
        cols = [_Col(h) for h in header]
        seen_rows: set = set()
        dup = rows = ragged = 0
        for row in reader:
            rows += 1
            if len(row) != n:
                ragged += 1
            key = hash(tuple(row))
            if key in seen_rows:
                dup += 1
            else:
                seen_rows.add(key)
            for i, c in enumerate(cols):
                c.add(row[i] if i < len(row) else "")
    return {"format": "csv", "rows": rows, "columns": [c.result(rows) for c in cols], "duplicate_rows": dup,
            "ragged_rows": ragged, "header_unique": len(set(header)) == n, "parse_ok": True}


def _profile_json(path: Path) -> Dict[str, Any]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {"format": "json", "parse_ok": False}
    kind = type(obj).__name__
    size = len(obj) if isinstance(obj, (list, dict)) else None
    return {"format": "json", "parse_ok": True, "top_level": kind, "top_level_size": size}


def profile(source_dir: Path, data_prefix: str, expected_rows: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """`source_dir` 파일들을 점검한다. expected_rows: {상대경로: 기대 행 수}."""
    files: Dict[str, Any] = {}
    checks: List[Dict[str, Any]] = []
    for path in sorted(Path(source_dir).rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source_dir).as_posix()
        name = f"{data_prefix}/{rel}"
        suffix = path.suffix.lower()
        try:
            if suffix == ".csv":
                p = _profile_csv(path)
            elif suffix in (".json", ".jsonld"):
                p = _profile_json(path)
            else:
                continue
        except (UnicodeDecodeError, csv.Error) as e:
            p = {"format": suffix.lstrip("."), "parse_ok": False, "error": type(e).__name__}
        files[name] = p
        checks.append({"name": "형식 해석", "target": name, "passed": bool(p.get("parse_ok"))})
        if p.get("format") == "csv" and p.get("parse_ok"):
            checks.append({"name": "열 이름 중복 없음", "target": name, "passed": bool(p["header_unique"])})
            checks.append({"name": "행마다 열 수 일치", "target": name, "passed": p["ragged_rows"] == 0,
                           "detail": f"어긋난 행 {p['ragged_rows']}"})
            want = (expected_rows or {}).get(rel)
            if want is not None:
                checks.append({"name": "등록 건수와 행 수 일치", "target": name,
                               "passed": p["rows"] == want, "detail": f"행 {p['rows']} / 등록 {want}"})
    return {"files": files, "checks": checks,
            "passed": sum(c["passed"] for c in checks), "failed": sum(not c["passed"] for c in checks)}


#: 검증 화면에 돌려줄 열 통계 상한 — 열이 아주 많은 표가 응답을 부풀리지 않게
_SUMMARY_FILES = 5
_SUMMARY_COLUMNS = 40
_COLUMN_KEYS = ("name", "type", "empty_ratio", "distinct", "distinct_capped",
                "min", "max", "mean", "std", "avg_length", "max_length")


def column_summary(q: Dict[str, Any]) -> List[Dict[str, Any]]:
    """manifest `quality`에서 표 파일별 행 수와 열 통계만 추린다(검증 화면용).

    통계를 넣기 전에 만든 패키지는 열에 `type`이 없다 — 있는 키만 돌려준다.
    """
    out = []
    for name, p in sorted((q.get("files") or {}).items()):
        if p.get("format") != "csv" or not p.get("parse_ok"):
            continue
        cols = p.get("columns") or []
        out.append({"file": name, "rows": p.get("rows"), "duplicate_rows": p.get("duplicate_rows"),
                    "column_count": len(cols), "columns_truncated": len(cols) > _SUMMARY_COLUMNS,
                    "columns": [{k: c[k] for k in _COLUMN_KEYS if k in c} for c in cols[:_SUMMARY_COLUMNS]]})
        if len(out) >= _SUMMARY_FILES:
            break
    return out


def summarize(q: Dict[str, Any]) -> str:
    return f"점검 {q['passed'] + q['failed']}건 — 통과 {q['passed']} · 실패 {q['failed']}"
