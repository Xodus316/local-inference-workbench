"""Inputs and replay contract for reproducible game graphics reviews."""
import base64
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from PIL import Image


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def check_png(data: bytes):
    if len(data) > 4_000_000:
        raise ValueError("Expected a PNG screenshot of at most 4 MB")
    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            if max(image.size) > 4096 or image.is_animated:
                raise ValueError("Expected a still PNG with dimensions up to 4096")
            image.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid PNG screenshot") from error


class VisualReference(EvidenceModel):
    label: str = Field(min_length=1, max_length=120)
    png_base64: str = Field(max_length=5_333_336)

    @model_validator(mode="after")
    def valid_image(self):
        check_png(base64.b64decode(self.png_base64, validate=True))
        return self

    @classmethod
    def from_file(cls, path: Path):
        if path.stat().st_size > 4_000_000:
            raise ValueError(f"Reference exceeds 4 MB: {path.name}")
        return cls(label=path.stem, png_base64=base64.b64encode(path.read_bytes()).decode("ascii"))


class ReplayAction(EvidenceModel):
    kind: Literal["key", "click", "left", "right", "wait"]
    value: str = Field(default="", max_length=160)
    x: int = Field(default=0, ge=0, lt=1440)
    y: int = Field(default=0, ge=0, lt=900)
    ms: int = Field(default=0, ge=0, le=10000)


class ReplayShot(EvidenceModel):
    label: str = Field(min_length=1, max_length=120)
    actions: list[ReplayAction] = Field(default_factory=list, max_length=8)


class BrowserReplay(EvidenceModel):
    entry: str = Field(min_length=1, max_length=240)
    shots: list[ReplayShot] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def local_entry(self):
        p = PurePosixPath(self.entry)
        if (p.is_absolute() or any(c in self.entry for c in "\\:?#%") or
                any(s.startswith(".") for s in p.parts) or p.suffix.lower() not in {".htm", ".html"}):
            raise ValueError("Use a project-relative static HTML entry point")
        return self
