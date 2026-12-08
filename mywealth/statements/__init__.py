"""Local bank statement parsers and the common import pipeline."""

from . import intesa, revolut
from .common import StatementRow

PARSERS = {"intesa": intesa, "revolut": revolut}
FORMATS = {
    "intesa": "Intesa Sanpaolo",
    "revolut": "Revolut",
}

__all__ = ["FORMATS", "PARSERS", "StatementRow"]
