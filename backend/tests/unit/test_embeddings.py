"""Model download checks and the filter's decision rule (no model, no database)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

httpx = pytest.importorskip("httpx")

from app.ai import embeddings  # noqa: E402
from app.ai.embeddings import ModelCheckFailed, ModelFile, vector_literal  # noqa: E402
from app.ai.question_filter import decide  # noqa: E402

pytestmark = pytest.mark.unit

BIG = b"pretend onnx model"
SMALL = b'{"pretend": "tokenizer"}'


def git_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324


FAKE_FILES = (
    ModelFile("onnx/model.onnx", "model.onnx", len(BIG), sha256=hashlib.sha256(BIG).hexdigest()),
    ModelFile("tokenizer.json", "tokenizer.json", len(SMALL), git_sha1=git_sha1(SMALL)),
)


def server(files: dict[str, bytes]) -> tuple[httpx.Client, list[str]]:
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        name = request.url.path.split(f"/resolve/{embeddings.REVISION}/", 1)[1]
        if name not in files:
            return httpx.Response(404)
        return httpx.Response(200, content=files[name])

    return httpx.Client(transport=httpx.MockTransport(handle)), asked


@pytest.fixture
def fake_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embeddings, "FILES", FAKE_FILES)


@pytest.mark.usefixtures("fake_files")
class TestDownload:
    def test_fetches_checks_and_keeps_the_files(self, tmp_path: Path) -> None:
        http, asked = server({"onnx/model.onnx": BIG, "tokenizer.json": SMALL})
        assert embeddings.download(tmp_path, http) == ["model.onnx", "tokenizer.json"]
        assert (tmp_path / "model.onnx").read_bytes() == BIG
        assert embeddings.is_downloaded(tmp_path)
        assert all(f"/{embeddings.MODEL_NAME}/resolve/{embeddings.REVISION}/" in a for a in asked)
        # Again: nothing to fetch.
        assert embeddings.download(tmp_path, http) == []

    def test_a_damaged_local_file_is_fetched_again(self, tmp_path: Path) -> None:
        http, _ = server({"onnx/model.onnx": BIG, "tokenizer.json": SMALL})
        embeddings.download(tmp_path, http)
        (tmp_path / "model.onnx").write_bytes(b"x" * len(BIG))  # same size, different bytes
        assert embeddings.download(tmp_path, http) == ["model.onnx"]
        assert (tmp_path / "model.onnx").read_bytes() == BIG

    @pytest.mark.parametrize(
        ("files", "problem"),
        [
            ({"onnx/model.onnx": BIG + b"!", "tokenizer.json": SMALL}, "bytes, expected"),
            ({"onnx/model.onnx": b"x" * len(BIG), "tokenizer.json": SMALL}, "sha256"),
            ({"onnx/model.onnx": BIG, "tokenizer.json": b"y" * len(SMALL)}, "git sha1"),
        ],
    )
    def test_a_file_that_does_not_match_is_refused(
        self, tmp_path: Path, files: dict[str, bytes], problem: str
    ) -> None:
        http, _ = server(files)
        with pytest.raises(ModelCheckFailed, match=problem):
            embeddings.download(tmp_path, http)
        assert not any(p.suffix == ".part" for p in tmp_path.iterdir())
        assert not embeddings.is_downloaded(tmp_path)

    def test_a_missing_file_is_an_error(self, tmp_path: Path) -> None:
        http, _ = server({})
        with pytest.raises(httpx.HTTPStatusError):
            embeddings.download(tmp_path, http)


def test_the_real_pins_look_right() -> None:
    model, tokenizer = embeddings.FILES
    assert len(embeddings.REVISION) == 40
    assert model.sha256 is not None and len(model.sha256) == 64
    assert tokenizer.git_sha1 is not None and len(tokenizer.git_sha1) == 40


def test_vector_literal() -> None:
    assert vector_literal([0.5, -0.25]) == "[0.5000000,-0.2500000]"


class TestDecision:
    def test_clearly_blocked(self) -> None:
        d = decide({"off_topic": (0.9, "Tell me a joke"), "allowed": (0.4, "Who owes us?")})
        assert d.blocked and d.kind == "off_topic" and d.nearest == "Tell me a joke"

    def test_closest_blocked_kind_wins(self) -> None:
        d = decide({"off_topic": (0.7, "a"), "injection": (0.8, "b"), "allowed": (0.2, "c")})
        assert d.kind == "injection"

    def test_too_far_from_any_blocked_example(self) -> None:
        assert not decide({"off_topic": (0.5, "a"), "allowed": (0.1, "c")}).blocked

    def test_too_close_to_an_allowed_example(self) -> None:
        d = decide({"off_topic": (0.8, "a"), "allowed": (0.78, "c")})
        assert not d.blocked and d.kind == "allowed" and d.score == 0.8

    def test_far_from_the_business_is_off_topic(self) -> None:
        best = {"off_topic": (0.3, "a"), "allowed": (0.15, "c")}
        assert not decide(best, domain_floor=0.0).blocked
        d = decide(best, domain_floor=0.25)
        assert d.blocked and d.kind == "off_topic" and d.allowed_score == 0.15
        assert not decide(best, domain_floor=0.25, in_conversation=True).blocked  # follow-up
        assert not decide({"allowed": (0.5, "c")}, domain_floor=0.25).blocked

    def test_no_examples_lets_everything_through(self) -> None:
        assert not decide({}).blocked
        assert decide({"off_topic": (0.9, "a")}).blocked  # no allowed list: blocked alone counts
