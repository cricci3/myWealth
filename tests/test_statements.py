"""Bank statement tests use synthetic repository fixtures and temporary SQLite databases."""

import base64
from io import BytesIO
from pathlib import Path

import pytest

from mywealth import accounts
from mywealth.statements import common, intesa, revolut
from mywealth.errors import ValidationError
from tests.helpers import make_account

FIXTURES = Path(__file__).parent / "fixtures" / "statements"


def _file(raw, fmt, account, filename):
    return {"format": fmt, "filename": filename, "account_id": account["id"],
            "content": base64.b64encode(raw).decode("ascii")}


def test_revolut_parser_and_duplicate_undo(db):
    account = make_account(db, "Conto test", "EUR", "100")
    raw = (FIXTURES / "revolut.csv").read_bytes()
    parsed = revolut.parse(raw)
    assert [r.amount for r in parsed] == [-1250, -1250, -700, -900, -100]
    assert parsed[0].date == "2025-01-10"
    assert parsed[2].status != "completed"
    assert parsed[-1].kind_hint == "fee"
    body = {"files": [_file(raw, "revolut", account, "revolut.csv")]}
    report = common.preview(db, body)
    assert report["counts"] == {"new": 4, "skipped": 1}
    assert common.confirm(db, body)["imported"] == 4
    assert accounts.get_account(db, account["id"])["balance_minor"] == 6500
    assert common.preview(db, body)["counts"] == {"already_present": 4, "skipped": 1}
    assert common.confirm(db, body)["imported"] == 0
    batch = common.list_batches(db)[0]
    assert batch["row_count"] == 4
    assert common.undo(db, batch["id"])["deleted_transactions"] == 4
    assert accounts.get_account(db, account["id"])["last_statement_date"] is None


def test_wrong_bank_header_and_transfer_not_silent(db):
    account = make_account(db, "Conto prova", "EUR", "100")
    raw = (FIXTURES / "revolut.csv").read_bytes()
    assert not intesa.matches(raw.decode().splitlines()[0].split(","))
    csv = raw + b"Cambia valuta,Carta,2025-01-15,2025-01-15,Cambio,-10,0,EUR,COMPLETATO,55\n"
    report = common.preview(db, {"files": [_file(csv, "revolut", account, "bank.csv")]})
    assert report["counts"]["transfer_candidate"] == 1
    assert not report["can_confirm"]


def test_revolut_api_demo(server):
    _, client = server
    status, formats = client.json("GET", "/api/statements/formats")
    assert status == 200 and formats["revolut"] == "Revolut"


def test_intesa_synthetic_workbook(db):
    from openpyxl import Workbook

    account = make_account(db, "Conto test", "EUR", "100")
    book = Workbook()
    sheet = book.active
    sheet.title = "Lista Operazione"
    sheet.append(["Data", "Operazione", "Dettagli", "Conto o carta", "Contabilizzazione", "Categoria ", "Valuta", "Importo"])
    sheet.append(["05/01/2025", "Pagamento", "Libreria fittizia", "Carta di prova", "CONTABILIZZATO", "Libri", "EUR", -7.5])
    sheet.append(["06/01/2025", "Pagamento", "In attesa", "Carta di prova", "PENDENTE", "Libri", "EUR", -2])
    output = BytesIO()
    book.save(output)
    rows = intesa.parse(output.getvalue())
    assert [(r.amount, r.status) for r in rows] == [(-750, "completed"), (None, "PENDENTE")]
    file = _file(output.getvalue(), "intesa", account, "intesa.xlsx")
    file["account_links"] = {"Carta di prova": account["id"]}
    report = common.preview(db, {"files": [file]})
    assert report["counts"] == {"new": 1, "skipped": 1}
    assert common.confirm(db, {"files": [file]})["imported"] == 1
    assert accounts.get_account(db, account["id"])["last_statement_date"] == "2025-01-05"


def test_wrong_format_and_currency_are_rejected(db):
    account = make_account(db, "Conto prova", "USD", "100")
    raw = (FIXTURES / "revolut.csv").read_bytes()
    # The currency mismatch is a per-row error in the preview, never a write.
    report = common.preview(db, {"files": [_file(raw, "revolut", account, "bank.csv")]})
    assert report["counts"]["error"] == 4
    assert not report["can_confirm"]
    with pytest.raises(ValidationError, match="non sembra un estratto Revolut"):
        revolut.parse(b"Data,Importo\n2025-01-01,5\n")
