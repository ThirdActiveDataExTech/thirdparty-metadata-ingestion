"""원천 형식 변화에 따른 파이프라인 자동 구성 변경 (C4 목표선 · 4차년도).

연구계획서 4차년도: "메타데이터(데이터 스키마, 형식, 소스)의 변화를 분석하여 **자동으로 파이프라인을 구성
및 변경**하는 기술". 드리프트 감지(`drift.py`)는 "스펙이 읽는 경로가 지금 안 온다"와 대체 후보까지 낸다.
여기서는 그 후보 중 **확실한 것만** 골라 매핑을 고친다.

## 확실하다고 보는 것 (둘 중 하나)

1. **잎 이름이 같은 경로가 하나뿐이다** — `snippet.publishedAt`이 `snippet.published_at`이나
   `meta.publishedAt`으로 옮겨 감(대소문자·밑줄 무시). 이름까지 같으면 같은 값을 다른 자리로 옮긴 것으로
   본다. 지금 오는 경로 **전체**에서 찾되, 이미 다른 매핑이 읽는 경로는 세지 않는다(`info.title`이
   `title`로 옮겨 갔고 `snippet.title`은 다른 컬럼이 읽는 중이면 `title` 하나뿐이다)
2. **전체 경로 유사도 1위가 0.8 이상이고 2위보다 0.15 이상 높다**(후보가 하나면 0.8 이상).
   예: `place_name` → `place.name`(0.95) vs `place.district`(0.61)

둘 다 아니면 고치지 않는다 — 의미가 같은지는 사람이 봐야 한다(`drift.suggest` 머리말과 같은 원칙).
고른 후보도 **이미 다른 매핑이 읽는 경로면 쓰지 않는다**(두 컬럼에 같은 값이 들어간다).

## 모드 — 스펙의 `auto_remap`

    propose (기본)  고친 매핑과 고친 스펙(YAML)을 결과로 돌려준다. 이번 수집은 원래 매핑대로
    apply           이번 수집부터 고친 매핑으로 정규화한다(해당 컬럼이 조용히 비는 것을 막는다).
                    스펙 파일은 바꾸지 않는다 — 제안 YAML을 사람이 확인해 반영한다
    off             아무것도 하지 않는다

## 관문 — 고치지 못한 깨짐이 키·필수 컬럼이면 그 회차는 적재하지 않는다 (`guard`)

드리프트 감지는 관측이라 수집을 멈추지 않는다. 그런데 아래 경로가 깨진 채 적재하면 "성공"으로
기록되면서 데이터가 망가진다. 그래서 **이 경로들만은** 확실히 고치지 못했으면 적재 전에 멈춘다.

    식별자(id_field·fields.id)     모든 행이 "식별자 없음"으로 버려지는데 실행은 성공(0건)으로 남는다
    충돌 키 컬럼(target.conflict_key) NULL끼리는 충돌로 보지 않아(PostgreSQL) 실행마다 중복 행이 쌓인다
    필수 컬럼(target.required)      ON CONFLICT DO UPDATE가 기존의 멀쩡한 값을 NULL로 덮어쓴다

모드와 무관하다. `apply`로 고쳤으면 통과하고, `propose`·`off`라서 고칠 경로를 찾고도 적용하지 않았으면
멈춘다(원래 매핑으로는 위 고장이 그대로 난다). 그 밖의 컬럼이 깨진 것은 지금처럼 기록만 한다 —
원래 비어 올 수 있는 컬럼까지 막으면 수집이 자주 멈추고 경보가 무뎌진다.
"""

import copy
import difflib
from typing import Any, Dict, List, Optional

import yaml

from src.pipeline_engine import drift

MODES = ("off", "propose", "apply")
STRONG_RATIO = 0.8
#: 1위가 2위보다 이만큼 이상 닮아야 고른다 — 비슷한 후보 둘 중 하나를 찍지 않는다
MARGIN = 0.15


def _leaf(path: str) -> str:
    return drift._key(path.split(".")[-1].replace(drift.LIST_MARK, ""))


def to_dig(path: str) -> str:
    """관측 표기(`items[].title`) → 스펙 표기(`items.0.title`)."""
    return path.replace(drift.LIST_MARK + ".", ".0.").replace(drift.LIST_MARK, ".0")


def pick(broken: str, candidates: List[str]) -> Optional[str]:
    """깨진 경로 하나의 확실한 대체 경로. 없으면 None."""
    same_leaf = [c for c in candidates if _leaf(c) == _leaf(broken)]
    if len(same_leaf) == 1:
        return same_leaf[0]
    if len(same_leaf) > 1:
        return None                                # 같은 이름이 여러 곳 — 고르지 않는다
    scored = sorted(((difflib.SequenceMatcher(None, drift._key(broken), drift._key(c)).ratio(), c)
                     for c in candidates), reverse=True)
    if scored and scored[0][0] >= STRONG_RATIO and (len(scored) == 1 or scored[0][0] - scored[1][0] >= MARGIN):
        return scored[0][1]
    return None


def plan(source_spec: Dict[str, Any], drift_result: Dict[str, Any]) -> Dict[str, Any]:
    """드리프트 결과로 고칠 매핑을 정한다. {"changes": [...], "unresolved": [...], "spec": 고친 스펙 | None}"""
    broken = drift_result.get("broken_mappings") or []
    suggestions = drift_result.get("suggestions") or {}
    if not broken:
        return {"changes": [], "unresolved": [], "spec": None}
    observed = drift_result.get("fields") or []          # 지금 오는 핵심 경로 전체(없으면 제안만 본다)
    fields: Dict[str, Any] = dict(source_spec.get("fields") or {})
    in_use = {drift.normalize_spec_path(v) for v in fields.values() if isinstance(v, str)}
    idf0 = source_spec.get("id_field")
    if isinstance(idf0, str):
        in_use.add(drift.normalize_spec_path(idf0))
    changes, unresolved = [], []
    new_spec = copy.deepcopy(source_spec)
    for path in broken:
        same_leaf = [c for c in observed if _leaf(c) == _leaf(path) and c not in in_use]
        choice = same_leaf[0] if len(same_leaf) == 1 else pick(path, suggestions.get(path, []))
        if choice is None or choice in in_use:
            unresolved.append({"path": path, "candidates": suggestions.get(path, []),
                               "reason": "이미 다른 매핑이 읽는 경로" if choice else "확실한 후보 없음"})
            continue
        new_path = to_dig(choice)
        for target, src in fields.items():
            if isinstance(src, str) and drift.normalize_spec_path(src) == path:
                new_spec["fields"][target] = new_path
                changes.append({"field": target, "from": src, "to": new_path})
        idf = source_spec.get("id_field")
        if isinstance(idf, str) and drift.normalize_spec_path(idf) == path:
            new_spec["id_field"] = new_path
            changes.append({"field": "id_field", "from": idf, "to": new_path})
        in_use.add(choice)
    return {"changes": changes, "unresolved": unresolved, "spec": new_spec if changes else None}


def critical_paths(source_spec: Dict[str, Any], target: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """깨지면 그 회차를 적재하지 않는 원천 경로(관측 표기) → 역할."""
    fields = source_spec.get("fields") or {}
    target = target or {}
    out: Dict[str, str] = {}

    def add(src: Any, role: str) -> None:
        if isinstance(src, str) and src:
            out.setdefault(drift.normalize_spec_path(src), role)

    add(source_spec.get("id_field"), "식별자(id_field)")
    add(fields.get("id"), "식별자(fields.id)")
    key = target.get("conflict_key")
    if key:
        add(fields.get(key), f"충돌 키 컬럼 {key}")
    for col in target.get("required") or []:
        add(fields.get(col), f"필수 컬럼 {col}")
    return out


def guard(source_spec: Dict[str, Any], target: Optional[Dict[str, Any]],
          drift_result: Optional[Dict[str, Any]], healed: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """적재를 멈춰야 하면 {"paths": [...], "reason": …}, 아니면 None.

    source_spec은 **고치기 전** 스펙이다(깨진 경로·미해결 경로가 원래 표기라서).
    """
    broken = set((drift_result or {}).get("broken_mappings") or [])
    if not broken:
        return None
    applied = bool(healed and healed.get("applied"))
    if applied:
        broken = {u["path"] for u in healed.get("unresolved") or []}
    crit = critical_paths(source_spec, target)
    hit = [p for p in sorted(broken) if p in crit]
    if not hit:
        return None
    fixable = set() if applied else {drift.normalize_spec_path(c["from"]) for c in (healed or {}).get("changes") or []}
    held = [p for p in hit if p in fixable]
    lost = [p for p in hit if p not in fixable]
    parts = []
    if lost:
        parts.append("확실한 대체 경로가 없음: " + ", ".join(f"{crit[p]} ← {p}" for p in lost))
    if held:
        mode = (healed or {}).get("mode", "off")
        parts.append(f"고칠 경로는 찾았으나 auto_remap: {mode}라 적용하지 않음: "
                     + ", ".join(f"{crit[p]} ← {p}" for p in held))
    return {"paths": [{"path": p, "role": crit[p], "fixable": p in fixable} for p in hit],
            "reason": "키·필수 컬럼의 원천 경로가 깨져 이번 회차는 적재하지 않습니다 — " + " / ".join(parts)}


def apply_to_adapter(adapter: Any, new_spec: Dict[str, Any]) -> None:
    """어댑터의 매핑만 바꾼다(이번 실행 메모리 안). 스펙 파일은 건드리지 않는다."""
    adapter.spec = new_spec
    if hasattr(adapter, "_fields"):
        adapter._fields = dict(new_spec.get("fields") or {})
    if hasattr(adapter, "_id_field"):
        adapter._id_field = new_spec.get("id_field")


def heal(adapter: Any, mode: str, drift_result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """러너가 부른다. 고칠 것이 없으면 None."""
    if mode not in MODES:
        raise ValueError(f"auto_remap은 {MODES} 중 하나여야 합니다: {mode!r}")
    if mode == "off" or not drift_result.get("broken_mappings"):
        return None
    p = plan(getattr(adapter, "spec", {}) or {}, drift_result)
    out = {"mode": mode, "changes": p["changes"], "unresolved": p["unresolved"], "applied": False}
    if p["spec"] is not None:
        out["proposed_spec_yaml"] = yaml.safe_dump(p["spec"], allow_unicode=True, sort_keys=False)
        if mode == "apply":
            apply_to_adapter(adapter, p["spec"])
            out["applied"] = True
    return out
