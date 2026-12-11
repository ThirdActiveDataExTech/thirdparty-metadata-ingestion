"""패키지에 비밀값이 섞였는지 — 찾으면 만들지 않는다 (C5).

패키지는 받는 쪽 손에 영원히 남고 서명까지 붙는다. 비밀번호·API 키·토큰이 한 번 들어가면 되돌릴 수 없다.
manifest에 담는 메타데이터는 이미 고른 컬럼만 넣지만(`scripts/package_dataset.lineage_context`), 아래 경로로는
여전히 섞일 수 있다.

- 관리자가 등록한 데이터셋 설명·접근 URL에 키가 붙은 주소(`…?serviceKey=…`)를 적은 경우
- 아이템 테이블의 URL 열에 인증 쿼리가 남은 경우
- 메타데이터 객체에 `password`·`api_key` 같은 이름의 항목이 들어온 경우

## 찾는 것

    키 이름      password·secret·api_key·access_token·private_key·credential·service_key 등
    URL 쿼리     serviceKey=·api_key=·access_token=·token=·client_secret=·password= 뒤에 값 6자 이상
    알려진 형식  PEM 비밀키 머리줄, AWS 액세스 키 ID(AKIA…), Google API 키(AIza…), GitHub 토큰(ghp_…),
                Slack 토큰(xox…-)

## 찾으면

**조용히 지우지 않고 멈춘다.** 지우면 데이터가 원본과 달라지고, 비밀값이 DB에 남아 있다는 사실도 묻힌다.
오류에는 **위치와 종류만** 담는다(값은 절대 담지 않는다) — 관리자가 원본을 고친 뒤 다시 만든다.
"""

import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List

#: 항목 이름이 이것을 담으면 비밀값으로 본다(대소문자 무시)
_KEY = re.compile(r"(password|passwd|passphrase|secret|api[_-]?key|apikey|access[_-]?token|auth[_-]?token"
                  r"|refresh[_-]?token|bearer|private[_-]?key|credential|service[_-]?key)", re.I)
#: 이름이 정확히 이것이면 비밀값으로 본다(부분 일치는 token_count 같은 무해한 이름이 많다)
_KEY_EXACT = {"token", "pwd", "authorization", "auth"}
#: 값 안의 URL 인증 쿼리
_URL_PARAM = re.compile(r"[?&](servicekey|api[_-]?key|apikey|access[_-]?token|auth[_-]?token|token"
                        r"|client[_-]?secret|secret|password|passwd)=([^&#\s\"'<>]{6,})", re.I)
_FORMATS = (
    ("PEM 비밀키", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("AWS 액세스 키", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Google API 키", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("GitHub 토큰", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("Slack 토큰", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
)
#: 위치를 몇 개까지 알릴지 — 다 나열하면 오류문이 데이터 덤프가 된다
MAX_FINDINGS = 10


class SensitiveDataError(ValueError):
    """비밀값으로 보이는 항목이 있다. 메시지에는 위치·종류만 있다."""

    def __init__(self, findings: List[Dict[str, str]]):
        self.findings = findings
        where = ", ".join(f"{f['where']}({f['kind']})" for f in findings[:5])
        more = f" 외 {len(findings) - 5}곳" if len(findings) > 5 else ""
        super().__init__(f"비밀값으로 보이는 항목이 있어 패키지를 만들지 않았습니다 — {where}{more}. "
                         f"원본 메타데이터·데이터에서 지운 뒤 다시 만들어 주세요")


def scan_value(text: str) -> List[str]:
    """문자열 하나에서 찾은 종류(값은 돌려주지 않는다)."""
    kinds = [f"URL 쿼리 {m.group(1)}" for m in _URL_PARAM.finditer(text)]
    kinds += [name for name, rx in _FORMATS if rx.search(text)]
    return kinds


def _secret_key(k: Any) -> bool:
    k = str(k)
    return k.lower().strip() in _KEY_EXACT or bool(_KEY.search(k))


def scan_object(obj: Any, where: str) -> List[Dict[str, str]]:
    """dict·list를 훑는다. 비밀값 이름의 항목은 값이 비어 있지 않을 때만 잡는다."""
    out: List[Dict[str, str]] = []

    def walk(o: Any, path: str) -> None:
        if len(out) >= MAX_FINDINGS:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                p = f"{path}.{k}" if path else str(k)
                if _secret_key(k) and v not in (None, "", [], {}):
                    out.append({"where": f"{where}:{p}", "kind": "비밀값 이름의 항목"})
                    continue
                walk(v, p)
        elif isinstance(o, (list, tuple)):
            for i, v in enumerate(o):
                walk(v, f"{path}[{i}]")
        elif isinstance(o, str):
            for kind in scan_value(o):
                out.append({"where": f"{where}:{path}", "kind": kind})

    walk(obj, "")
    return out[:MAX_FINDINGS]


def _scan_csv(path: Path, where: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None) or []
        secret_cols = {i for i, h in enumerate(header) if _secret_key(h)}
        for line, row in enumerate(reader, start=2):
            for i, v in enumerate(row):
                if not v:
                    continue
                col = header[i] if i < len(header) else f"#{i + 1}"
                if i in secret_cols:
                    out.append({"where": f"{where}:{line}행 {col}열", "kind": "비밀값 이름의 열"})
                for kind in scan_value(v):
                    out.append({"where": f"{where}:{line}행 {col}열", "kind": kind})
                if len(out) >= MAX_FINDINGS:
                    return out
    return out


def scan_files(source_dir: Path, data_prefix: str) -> List[Dict[str, str]]:
    """패키지에 담을 파일들. CSV는 열 이름·값, JSON은 항목 이름·값, 그 밖의 텍스트는 값만 본다."""
    out: List[Dict[str, str]] = []
    for path in sorted(Path(source_dir).rglob("*")):
        if not path.is_file() or len(out) >= MAX_FINDINGS:
            continue
        where = f"{data_prefix}/{path.relative_to(source_dir).as_posix()}"
        suffix = path.suffix.lower()
        try:
            if suffix == ".csv":
                out += _scan_csv(path, where)
            elif suffix in (".json", ".jsonld"):
                out += scan_object(json.loads(path.read_text(encoding="utf-8")), where)
            elif suffix in (".txt", ".md", ".jsonl", ".tsv", ".xml", ".yaml", ".yml"):
                for kind in scan_value(path.read_text(encoding="utf-8", errors="replace")):
                    out.append({"where": where, "kind": kind})
        except (ValueError, UnicodeDecodeError, csv.Error):
            # 해석이 안 되는 파일은 값만 훑는다 — 형식 오류는 quality 점검이 따로 알린다
            for kind in scan_value(path.read_bytes().decode("utf-8", errors="replace")):
                out.append({"where": where, "kind": kind})
    return out[:MAX_FINDINGS]


def check(source_dir: Path, data_prefix: str, sections: Dict[str, Any]) -> None:
    """패키지에 담을 메타데이터 절과 파일을 훑는다. 찾으면 SensitiveDataError."""
    findings: List[Dict[str, str]] = []
    for name, value in sections.items():
        if value:
            findings += scan_object(value, f"manifest.{name}")
    findings += scan_files(source_dir, data_prefix)
    if findings:
        raise SensitiveDataError(findings[:MAX_FINDINGS])
