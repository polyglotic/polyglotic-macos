"""Read-only inputs for parsers that reopen a Path for each pass."""

from io import BytesIO, TextIOWrapper
from pathlib import Path


def text_inputs(files: dict[str, bytes]) -> Path:
    """Keep decoding and newline handling in the real text stream."""

    class Inputs(Path):
        def open(
            self, mode="r", buffering=-1, encoding=None, errors=None, newline=None
        ):
            assert mode in ("r", "rt")
            return TextIOWrapper(
                BytesIO(files[self.name]),
                encoding=encoding,
                errors=errors,
                newline=newline,
            )

    return Inputs("inputs")


def text_input(text: str) -> Path:
    return text_inputs({"sample.txt": text.encode()}) / "sample.txt"
