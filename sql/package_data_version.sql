-- ═══════════════════════════════════════════════════════════════
-- package_data_version : 신뢰 패키지 데이터 버전 이력 [신규, 모비젠 전용]
--
-- 연구계획서 4차년도 "데이터 히스토리와 데이터 리니지 정보 등을 함께 패키징하여 데이터의 수정 사항을
-- 파악할 수 있는 패키징"(C5). 포털 패키지는 내려받을 때마다 새로 만들므로, 데이터 파일 내용 해시가
-- 직전과 달라질 때만 새 버전 행을 남긴다(src/packaging/history.py).
--
-- manifest: 그 버전으로 처음 발급한 manifest(복원 정보 절 제외). 다음 버전의 변경 요약과
-- 포털 버전 비교(/v1/datasets/{id}/package/versions)가 이것을 쓴다. 데이터 값은 담지 않는다
-- (manifest에는 체크섬·행 수·열 통계·수집 이력·레퍼런스만 있다).
-- 와이즈넛 적재 대상이 아니다(공용 테이블을 바꾸지 않는다, ADR-014).
-- ═══════════════════════════════════════════════════════════════
DROP TABLE IF EXISTS package_data_version CASCADE;

CREATE TABLE package_data_version (
    id              BIGSERIAL PRIMARY KEY,
    dataset_id      TEXT NOT NULL REFERENCES dcat_dataset(dataset_id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL CHECK (seq >= 1),      -- 데이터 버전 번호(데이터셋마다 1부터)
    content_sha256  TEXT NOT NULL,                          -- 데이터 파일 (경로, 체크섬) 목록의 해시
    issued_at       TIMESTAMPTZ NOT NULL DEFAULT now(),     -- 이 버전을 처음 발급한 시각
    manifest        JSONB NOT NULL,
    UNIQUE (dataset_id, seq)
);

COMMENT ON TABLE package_data_version IS
    '신뢰 패키지 데이터 버전 이력. 내용 해시가 바뀔 때만 새 행. C5 4차년도 데이터 히스토리(2026-12-11)';
