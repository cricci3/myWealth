"""Parser for Revolut's CSV statement export."""

from __future__ import annotations

import csv
import io

from ..errors import ValidationError
from .common import StatementRow, clean_header, parse_day, parse_minor

FORMAT = "revolut"
REQUIRED = ("Tipo", "Prodotto", "Data di inizio", "Data di completamento", "Descrizione", "Importo", "Costo",
            "Valuta", "State", "Saldo")


def _table(raw: bytes) -> list[list[str]]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("cp1252")
        except UnicodeDecodeError:
            raise ValidationError("Codifica CSV non valida (usa UTF-8 o Windows-1252).") from None
    sample = "\n".join(text.splitlines()[:20])
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;").delimiter
    except csv.Error:
        delimiter = "," if sample.count(",") >= sample.count(";") else ";"
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _header_index(cells: list[str]) -> dict[str, int]:
    return {clean_header(name): index for index, name in enumerate(cells)}


def matches(header: list[str]) -> bool:
    names = set(_header_index(header))
    return all(clean_header(name) in names for name in REQUIRED)


def _decimal_or_error(value: str, currency: str) -> tuple[int | None, str | None]:
    try:
        return parse_minor(value, currency), None
    except ValidationError as exc:
        return None, str(exc)


def parse(raw: bytes) -> list[StatementRow]:
    rows = [row for row in _table(raw) if any(cell for cell in row)]
    if not rows:
        raise ValidationError("Il file Revolut è vuoto.")
    header = _header_index(rows[0])
    if not matches(rows[0]):
        missing = [name for name in REQUIRED if clean_header(name) not in header]
        raise ValidationError("Questo file non sembra un estratto Revolut: mancano le colonne " + ", ".join(missing) + ".")

    def cell(values: list[str], name: str) -> str:
        index = header[clean_header(name)]
        return values[index] if index < len(values) else ""

    out: list[StatementRow] = []
    for index, values in enumerate(rows[1:], start=1):
        currency = cell(values, "Valuta").strip().upper()
        date_value = None
        error = None
        try:
            date_value = parse_day(cell(values, "Data di inizio"))
        except ValidationError as exc:
            error = str(exc)
        try:
            from ..money import check_currency

            currency = check_currency(currency)
        except ValidationError as exc:
            error = error or str(exc)
            currency = currency or "EUR"
        amount, amount_error = _decimal_or_error(cell(values, "Importo"), currency)
        error = error or amount_error
        status_text = cell(values, "State").strip().casefold()
        completed = status_text in ("completato", "completed")
        balance, balance_error = _decimal_or_error(cell(values, "Saldo"), currency)
        # A bad balance does not invalidate an otherwise valid operation; reconciliation is M15b.
        fee, fee_error = _decimal_or_error(cell(values, "Costo"), currency)
        kind = "transfer_candidate" if cell(values, "Tipo").strip().casefold() == "cambia valuta" else ""
        out.append(StatementRow(
            date=date_value,
            amount=amount,
            currency=currency,
            description=cell(values, "Descrizione").strip(),
            raw_type=cell(values, "Tipo").strip(),
            raw_category=cell(values, "Prodotto").strip(),
            external_id=None,
            balance_after=balance if not balance_error else None,
            status="completed" if completed else status_text or "unknown",
            kind_hint=kind,
            error=error if completed else None,
            source_index=index,
        ))
        if completed and fee_error:
            out[-1].error = out[-1].error or f"Costo non valido: {fee_error}"
        if completed and fee not in (None, 0) and amount not in (None, 0):
            # Cost is an expense charged to the account regardless of the bank's sign convention.
            out.append(StatementRow(
                date=date_value,
                amount=-abs(fee),
                currency=currency,
                description=(cell(values, "Descrizione").strip() or cell(values, "Tipo").strip()) + " (commissione)",
                raw_type="Commissione",
                raw_category="Commissioni bancarie",
                external_id=None,
                status="completed",
                kind_hint="fee",
                error=error,
                source_index=index,
                parent_index=len(out) - 1,
            ))
    return out
