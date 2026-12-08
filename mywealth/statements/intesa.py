"""Read Intesa Sanpaolo's 'Lista Operazione' workbook without changing it."""

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO

from ..errors import ValidationError
from .common import StatementRow, clean_header, parse_day, parse_minor

FORMAT = "intesa"
REQUIRED = ("Data", "Operazione", "Dettagli", "Conto o carta", "Contabilizzazione", "Categoria", "Valuta", "Importo")


def matches(header: list[str]) -> bool:
    return set(map(clean_header, REQUIRED)) <= set(map(clean_header, header))


def parse(raw: bytes) -> list[StatementRow]:
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ValidationError("Per leggere i file Excel installa openpyxl con 'uv sync'.") from None
    try:
        workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True)
        if "Lista Operazione" not in workbook.sheetnames:
            raise ValidationError("Questo file non sembra un estratto Intesa: manca il foglio Lista Operazione.")
        sheet = workbook["Lista Operazione"]
        iterator = sheet.iter_rows(values_only=True)
        header = next(iterator, None)
        if not header or not matches(header):
            present = set(map(clean_header, header or ()))
            missing = [name for name in REQUIRED if clean_header(name) not in present]
            raise ValidationError("Questo file non sembra un estratto Intesa: mancano le colonne " + ", ".join(missing) + ".")
        columns = {clean_header(value): index for index, value in enumerate(header)}

        def cell(values, key):
            index = columns[clean_header(key)]
            value = values[index] if index < len(values) else None
            return value if value is not None else ""

        result = []
        for number, values in enumerate(iterator, start=2):
            if not any(value is not None and str(value).strip() for value in values):
                continue
            status = str(cell(values, "Contabilizzazione")).strip().upper()
            currency = str(cell(values, "Valuta")).strip().upper()
            error = None
            day = amount = None
            if status == "CONTABILIZZATO":
                try:
                    day = parse_day(cell(values, "Data"))
                    amount = parse_minor(cell(values, "Importo"), currency)
                except ValidationError as exc:
                    error = str(exc)
            result.append(StatementRow(
                date=day, amount=amount, currency=currency,
                description=str(cell(values, "Dettagli") or cell(values, "Operazione")).strip(),
                raw_type=str(cell(values, "Operazione")).strip(),
                raw_category=str(cell(values, "Categoria")).strip(),
                raw_account=str(cell(values, "Conto o carta")).strip(),
                status="completed" if status == "CONTABILIZZATO" else status or "unknown",
                kind_hint="transfer_candidate" if "compravendita titoli" in str(cell(values, "Operazione")).casefold() else "",
                error=error, source_index=number,
            ))
        return result
    except ValidationError:
        raise
    except (OSError, ValueError, KeyError, StopIteration):
        raise ValidationError("File Excel Intesa non valido o danneggiato.") from None
