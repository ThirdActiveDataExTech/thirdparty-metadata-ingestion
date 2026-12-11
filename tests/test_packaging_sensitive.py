"""패키지 비밀값 검사 (C5, 2026-12-11) — 찾으면 만들지 않고, 오류에는 위치·종류만 담는다."""

import json

import pytest

from src.packaging import builder, sensitive as S, signing

# 시험용 가짜 값들 — 형식만 맞춘 것이다(실제 키가 아니다)
FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"
FAKE_GOOGLE = "AIza" + "B" * 35
FAKE_GH = "ghp_" + "c" * 36
FAKE_PEM = "-----BEGIN " + "PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----"


@pytest.fixture
def key():
    priv, _ = signing.generate()
    return signing.load_private_key(priv.decode())


def _src(tmp_path, csv_body="id,title,url\n1,가,https://example.org/a\n", jsonld='{"@id":"urn:test:ds"}'):
    d = tmp_path / "src"
    d.mkdir()
    (d / "metadata.jsonld").write_text(jsonld, encoding="utf-8")
    (d / "items.csv").write_text(csv_body, encoding="utf-8")
    return d


class TestScanValue:
    @pytest.mark.parametrize("text,kind", [
        ("http://apis.data.go.kr/x?serviceKey=abcDEF123456&type=json", "URL 쿼리 serviceKey"),
        ("https://x.io/v1?api_key=zzzzzzzz", "URL 쿼리 api_key"),
        ("https://x.io/cb#?access_token=eyJabcdef", "URL 쿼리 access_token"),
        (f"키 {FAKE_AWS} 노출", "AWS 액세스 키"),
        (FAKE_GOOGLE, "Google API 키"),
        (FAKE_GH, "GitHub 토큰"),
        (FAKE_PEM, "PEM 비밀키"),
    ])
    def test_찾는다(self, text, kind):
        assert kind in S.scan_value(text)

    @pytest.mark.parametrize("text", [
        "https://news.example.com/article?id=123&page=2",
        "https://x.io/?token=",                         # 값이 없음
        "https://x.io/?token=abc",                      # 값이 너무 짧음
        "API 키 발급 방법을 설명합니다",                   # 설명 문장
        "AKIA로 시작하는 글",
    ])
    def test_무해한_값은_넘어간다(self, text):
        assert S.scan_value(text) == []


class TestScanObject:
    def test_비밀값_이름의_항목(self):
        f = S.scan_object({"a": {"api_key": "x"}, "b": [{"password": "y"}]}, "meta")
        assert [x["where"] for x in f] == ["meta:a.api_key", "meta:b[0].password"]

    def test_비어_있거나_무해한_이름은_넘어간다(self):
        assert S.scan_object({"token_count": 5, "secret": None, "keywords": ["a"], "password": ""}, "m") == []

    def test_값_안의_URL도_본다(self):
        f = S.scan_object({"landing_page": "https://x.io/?serviceKey=abcdefgh"}, "manifest.reference")
        assert f == [{"where": "manifest.reference:landing_page", "kind": "URL 쿼리 serviceKey"}]


class TestBuild:
    def test_깨끗하면_만든다(self, tmp_path, key):
        builder.build_package("urn:test:ds", _src(tmp_path), tmp_path / "p.zip", ed25519_key=key)
        assert (tmp_path / "p.zip").exists()

    def test_아이템_CSV에_키가_섞이면_멈추고_값은_말하지_않는다(self, tmp_path, key):
        body = "id,url\n1,https://e.org/a\n2,http://apis.data.go.kr/f?serviceKey=SECRETVALUE99\n"
        with pytest.raises(S.SensitiveDataError) as e:
            builder.build_package("urn:test:ds", _src(tmp_path, body), tmp_path / "p.zip", ed25519_key=key)
        assert "data/items.csv:3행 url열" in str(e.value) and "SECRETVALUE99" not in str(e.value)
        assert not (tmp_path / "p.zip").exists()

    def test_CSV_열_이름이_비밀값이면_멈춘다(self, tmp_path, key):
        with pytest.raises(S.SensitiveDataError, match="비밀값 이름의 열"):
            builder.build_package("urn:test:ds", _src(tmp_path, "id,api_key\n1,abc\n"), tmp_path / "p.zip",
                                  ed25519_key=key)

    def test_JSON_LD와_메타데이터_절도_본다(self, tmp_path, key):
        with pytest.raises(S.SensitiveDataError, match="metadata.jsonld"):
            builder.build_package("urn:test:ds", _src(tmp_path, jsonld=json.dumps({"x": FAKE_PEM})),
                                  tmp_path / "p.zip", ed25519_key=key)
        other = tmp_path / "b"
        other.mkdir()
        with pytest.raises(S.SensitiveDataError, match="manifest.source:credential"):
            builder.build_package("urn:test:ds", _src(other), tmp_path / "q.zip", ed25519_key=key,
                                  source={"credential": "x"})

    def test_내부_전송용은_검사를_끌_수_있다(self, tmp_path, key):
        body = "id,url\n1,https://e.org/?token=abcdefgh\n"
        builder.build_package("urn:test:ds", _src(tmp_path, body), tmp_path / "p.zip", ed25519_key=key,
                              check_sensitive=False)
        assert (tmp_path / "p.zip").exists()

    def test_찾은_곳은_10개까지만(self, tmp_path):
        body = "id,url\n" + "".join(f"{i},https://e.org/?token=abcdefgh{i}\n" for i in range(50))
        with pytest.raises(S.SensitiveDataError) as e:
            S.check(_src(tmp_path, body), "data", {})
        assert len(e.value.findings) == S.MAX_FINDINGS and "외 5곳" in str(e.value)


def test_에이전트_번들은_검사하지_않는다():
    import inspect
    from src.agent import bundle
    assert "check_sensitive=False" in inspect.getsource(bundle)
