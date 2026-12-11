-- ═══════════════════════════════════════════════════════════════
-- 2026-12-11 신뢰 패키지 데이터 버전 이력 테이블 신설 — package_data_version
--
-- 정본: sql/package_data_version.sql (이 파일은 운영 DB 적용용, DROP 없음)
-- 근거: 연구계획서 4차년도 데이터 히스토리 패키징(C5). 코드: src/packaging/history.py
--
-- 적용 전에도 패키지 내려받기는 그대로 된다(히스토리 절 없이 형식 1.1). 적용 뒤 내려받는 패키지부터
-- 형식 1.2(history 절)가 되고, 데이터셋별 첫 내려받기가 데이터 버전 1이 된다.
--
-- 영향: 새 테이블만 만든다. 공용 테이블(dcat_dataset 등)의 구조는 바꾸지 않는다(ADR-014).
--   dcat_dataset을 참조하는 FK를 거는 동안 dcat_dataset에 짧게 SHARE ROW EXCLUSIVE 잠금이 잡힌다
--   (읽기는 막지 않고, 같은 순간의 쓰기만 잠깐 기다린다). lock_timeout으로 오래 기다리지 않게 한다.
-- 되돌리기: DROP TABLE package_data_version;  (다른 테이블이 이 테이블을 참조하지 않는다)
-- ═══════════════════════════════════════════════════════════════
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS package_data_version (
    id              BIGSERIAL PRIMARY KEY,
    dataset_id      TEXT NOT NULL REFERENCES dcat_dataset(dataset_id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL CHECK (seq >= 1),
    content_sha256  TEXT NOT NULL,
    issued_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    manifest        JSONB NOT NULL,
    UNIQUE (dataset_id, seq)
);

COMMENT ON TABLE package_data_version IS
    '신뢰 패키지 데이터 버전 이력. 내용 해시가 바뀔 때만 새 행. C5 4차년도 데이터 히스토리(2026-12-11)';

COMMIT;
