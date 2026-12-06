"""Sentence embeddings on our own server: all-MiniLM-L6-v2 (Apache 2.0) through ONNX Runtime.

Nothing is sent anywhere and nothing is billed. The model files are downloaded once, at build
time, from a pinned commit and checked against pinned checksums; the server never downloads at
run time. ONNX Runtime instead of PyTorch keeps the image ~800 MB smaller and uses ~150 MB of
memory. Vectors are 384 numbers, mean-pooled and normalised, as sentence-transformers does, so
a dot product is the cosine similarity.

    python -m app.cli download-model --to /models/minilm
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
DIMENSIONS = 384
MAX_TOKENS = 128  # questions are short; longer input is cut


@dataclass(frozen=True)
class ModelFile:
    path: str  # in the model repository
    name: str  # saved as
    size: int
    sha256: str | None = None  # for Git LFS files
    git_sha1: str | None = None  # for small files kept in Git itself


FILES = (
    ModelFile(
        "onnx/model.onnx",
        "model.onnx",
        90405214,
        sha256="6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
    ),
    ModelFile(
        "tokenizer.json",
        "tokenizer.json",
        466247,
        git_sha1="cb202bfe2e3c98645018a6d12f182a434c9d3e02",
    ),
)


class ModelCheckFailed(Exception):
    pass


def _check(file: ModelFile, data: bytes) -> None:
    if len(data) != file.size:
        raise ModelCheckFailed(f"{file.name}: {len(data)} bytes, expected {file.size}")
    if file.sha256 is not None:
        found = hashlib.sha256(data).hexdigest()
        if found != file.sha256:
            raise ModelCheckFailed(f"{file.name}: sha256 {found}, expected {file.sha256}")
    if file.git_sha1 is not None:
        found = hashlib.sha1(  # noqa: S324 - Git's own object id, not used for security alone
            b"blob %d\0" % len(data) + data
        ).hexdigest()
        if found != file.git_sha1:
            raise ModelCheckFailed(f"{file.name}: git sha1 {found}, expected {file.git_sha1}")


def is_downloaded(target: Path) -> bool:
    return all(
        (target / f.name).is_file() and (target / f.name).stat().st_size == f.size for f in FILES
    )


def download(target: Path, http: httpx.Client) -> list[str]:
    """Fetch the pinned model files into `target`, checking each. Returns the names fetched."""
    target.mkdir(parents=True, exist_ok=True)
    fetched = []
    for file in FILES:
        dest = target / file.name
        if dest.is_file():
            try:
                _check(file, dest.read_bytes())
                continue
            except ModelCheckFailed:
                pass  # a partial or different file: fetch again
        url = f"https://huggingface.co/{MODEL_NAME}/resolve/{REVISION}/{file.path}"
        response = http.get(url, follow_redirects=True, timeout=120)
        response.raise_for_status()
        _check(file, response.content)
        partial = dest.with_suffix(dest.suffix + ".part")
        partial.write_bytes(response.content)
        partial.replace(dest)
        fetched.append(file.name)
    return fetched


class Embedder(Protocol):
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class MiniLM:
    """all-MiniLM-L6-v2 on the CPU. Loading takes about a second; each question a few ms."""

    name = f"all-MiniLM-L6-v2@{REVISION[:8]}"

    def __init__(self, model_dir: Path, threads: int = 1) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        for file in FILES:
            if not (model_dir / file.name).is_file():
                raise FileNotFoundError(
                    f"{model_dir / file.name} is missing: run python -m app.cli download-model"
                )
        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MAX_TOKENS)
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(model_dir / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self.inputs = {i.name for i in self.session.get_inputs()}

    def embed(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        encoded = self.tokenizer.encode_batch(texts)
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feeds["token_type_ids"] = np.array([e.type_ids for e in encoded], dtype=np.int64)
        tokens = self.session.run(None, feeds)[0]  # (texts, tokens, 384)
        weights = mask[:, :, None].astype(np.float32)
        pooled = (tokens * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        norms = np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
        vectors: list[list[float]] = (pooled / norms).tolist()
        return vectors


def vector_literal(vector: list[float]) -> str:
    """pgvector's text form, for binding as a parameter and casting with ::vector."""
    return "[" + ",".join(f"{x:.7f}" for x in vector) + "]"
