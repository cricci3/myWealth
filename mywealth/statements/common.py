"""Common statement row model, parsing helpers, classification, and import pipeline."""

from __future__ import annotations

import base64
import hashlib
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .. import accounts, categories, money, transactions
from ..db import Database, now_iso
from ..errors import ConflictError, ValidationError


@dataclass
class StatementRow:
    date: str | None
    amount: int | None
    currency: str
    description: str
    raw_type: str = ""
    raw_category: str = ""
    raw_account: str = ""
    external_id: str | None = None
    balance_after: int | None = None
    status: str = "completed"
    kind_hint: str = ""
    error: str | None = None
    source_index: int = 0
    counterparty: str = ""
    parent_index: int | None = None


def clean_header(value) -> str:
    return " ".join(str(value or "").replace("\ufeff", "").split()).casefold()


def parse_day(value) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        raise ValidationError("Data mancante.")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%d.%m.%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text.split(" ")[0], fmt).date().isoformat()
        except ValueError:
            continue
    raise ValidationError(f"Data non valida: '{text}'.")


def parse_minor(value, currency: str) -> int:
    if isinstance(value, bool) or value in (None, ""):
        raise ValidationError("Importo mancante.")
    text = str(value).strip().replace("−", "-").replace("\u00a0", "")
    if "," in text and "." in text:
        # Bank exports may use either European or US grouping/decimal marks.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValidationError(f"Importo non valido: '{text}'.") from None
    places = money.decimals(currency)
    if not value.is_finite() or -value.as_tuple().exponent > places:
        raise ValidationError(f"Importo non valido per la valuta {currency}.")
    return money.to_minor(value, currency)


def normalize_description(value: str) -> str:
    return " ".join(str(value or "").casefold().split())


def row_fingerprints(account_id: int, rows: list[StatementRow]) -> list[str]:
    """Create stable fingerprints, preserving identical occurrences within one file."""
    counts: Counter[tuple] = Counter()
    out = []
    for row in rows:
        if row.external_id:
            identity = ("external", row.external_id)
            occurrence = 1
            source = f"{account_id}|external|{row.external_id}"
        else:
            base = (row.date or "", row.amount, normalize_description(row.description))
            counts[base] += 1
            occurrence = counts[base]
            source = f"{account_id}|{row.date or ''}|{row.amount}|{normalize_description(row.description)}|{occurrence}"
        out.append(hashlib.sha256(source.encode("utf-8")).hexdigest())
    return out


def _decode_file(raw: str) -> bytes:
    if not isinstance(raw, str) or len(raw) > 30_000_000:
        raise ValidationError("File troppo grande o non valido.")
    try:
        return base64.b64decode(raw, validate=True)
    except (ValueError, TypeError, base64.binascii.Error):
        raise ValidationError("Contenuto file non valido (base64).") from None


def _account_for(conn, file: dict, row: StatementRow) -> int | None:
    raw = row.raw_account.strip()
    if not raw:
        try:
            account_id = int(file.get("account_id"))
        except (TypeError, ValueError):
            raise ValidationError("Scegli un conto per il file.") from None
        return accounts.account_row(conn, account_id)["id"]
    supplied = file.get("account_links") or {}
    try:
        account_id = supplied.get(raw)
    except AttributeError:
        raise ValidationError("Associazioni conto non valide.") from None
    if account_id is None:
        found = conn.execute(
            "SELECT account_id FROM statement_account_links WHERE format = ? AND raw_account = ?",
            (file["format"], raw),
        ).fetchone()
        account_id = found[0] if found else file.get("account_id")
    if account_id in (None, ""):
        raise ValidationError(f"Associa il conto o la carta '{raw}'.")
    return accounts.account_row(conn, account_id)["id"]


def inspect(db: Database, file: dict) -> dict:
    from . import intesa, revolut

    fmt = file.get("format")
    if fmt not in ("intesa", "revolut"):
        raise ValidationError("Formato estratto conto non supportato.")
    filename = str(file.get("filename") or "").lower()
    if not filename.endswith(".xlsx" if fmt == "intesa" else ".csv"):
        raise ValidationError("Formato file non valido per la banca scelta (Intesa: .xlsx; Revolut: .csv).")
    parser = intesa if fmt == "intesa" else revolut
    rows = parser.parse(_decode_file(file.get("content", "")))
    with db.connect() as conn:
        known = {(r["format"], r["raw_account"]): r["account_id"] for r in conn.execute(
            "SELECT format, raw_account, account_id FROM statement_account_links")}
    return {"raw_accounts": sorted({row.raw_account for row in rows if row.raw_account}),
            "links": {row.raw_account: known[(fmt, row.raw_account)] for row in rows
                      if row.raw_account and (fmt, row.raw_account) in known},
            "currencies": sorted({row.currency for row in rows if row.status == "completed"})}


def _category_id(conn, name: str, nature: str) -> int:
    row = conn.execute("SELECT id FROM categories WHERE name = ? AND nature = ? AND archived = 0", (name, nature)).fetchone()
    if not row:
        raise ValidationError(f"Categoria '{name}' ({nature}) non trovata.")
    return row[0]


def _classify(conn, fmt: str, row: StatementRow, amount: int, decision: dict | None = None) -> dict:
    default_kind = "expense" if amount < 0 else "income"
    if row.kind_hint == "fee":
        default_kind = "fee"
        amount = -abs(amount)
    kind = default_kind
    category_id = None
    ignored = False
    rules = conn.execute("SELECT * FROM statement_rules WHERE format = ? ORDER BY priority, id", (fmt,)).fetchall()
    fields = {
        "description": row.description,
        "bank_type": row.raw_type,
        "bank_category": row.raw_category,
        "counterparty": row.counterparty,
    }
    for rule in rules:
        actual = fields.get(rule["field"], "")
        matched = (rule["value"].casefold() in actual.casefold() if rule["comparison"] == "contains"
                   else rule["value"].casefold() == actual.casefold())
        if not matched:
            continue
        if rule["action"] == "ignore":
            ignored = True
        elif rule["action"] == "category":
            try:
                category_id = categories.check_category(conn, rule["action_value"],
                                                        "expense" if amount < 0 else "income")
            except ValidationError:
                category_id = None
        elif rule["action"] == "type":
            if rule["action_value"] in ("expense", "income", "fee"):
                kind = rule["action_value"]
            else:
                kind = "transfer_candidate"
        else:
            kind = "transfer_candidate"
        break
    if decision:
        if decision.get("exclude"):
            ignored = True
        if decision.get("kind"):
            kind = str(decision["kind"])
        if decision.get("description") is not None:
            row.description = " ".join(str(decision["description"]).split())[:transactions.MAX_DESCRIPTION]
        if decision.get("category_id") not in (None, ""):
            category_id = categories.check_category(
                conn, decision["category_id"], "expense" if kind in ("expense", "fee") else "income"
            )
    if kind not in ("expense", "income", "fee", "transfer_candidate"):
        raise ValidationError("Tipo di operazione non valido per M15a.")
    if (kind in ("expense", "fee") and amount > 0) or (kind == "income" and amount < 0):
        raise ValidationError("Il tipo scelto non corrisponde al segno dell'importo.")
    if row.kind_hint == "transfer_candidate":
        kind = "transfer_candidate"
    if kind == "fee" and row.kind_hint != "fee":
        raise ValidationError("Le commissioni devono provenire dalla voce Costo dell'estratto.")
    if kind == "fee":
        category_id = categories.system_category(conn, "fees")
    elif category_id is not None:
        category_id = categories.check_category(conn, category_id, "expense" if kind == "expense" else "income")
    elif category_id is None:
        mapped = None
        if row.raw_category:
            mapped = conn.execute(
                "SELECT category_id FROM statement_category_map WHERE format = ? AND bank_category = ?",
                (fmt, row.raw_category),
            ).fetchone()
        nature = "expense" if kind == "expense" else "income"
        if mapped:
            category_id = categories.check_category(conn, mapped[0], nature)
        elif row.raw_category.strip().casefold() == "rimborsi e storni" and amount > 0:
            category_id = _category_id(conn, "Rimborsi", "income")
        else:
            category_id = _category_id(conn, "Altro", nature)
    return {"kind": kind, "category_id": category_id, "amount": abs(amount), "ignored": ignored}


def _remember_decisions(conn, fmt: str, row: dict, decision: dict) -> None:
    if decision.get("remember_description") and decision.get("category_id"):
        value = " ".join(str(decision["remember_description"]).split())
        if value:
            conn.execute(
                "INSERT INTO statement_rules (format, priority, field, comparison, value, action, action_value)"
                " VALUES (?, 100, 'description', 'contains', ?, 'category', ?)",
                (fmt, value, str(decision["category_id"])),
            )


def _prepare(db: Database, file: dict, file_index: int, decisions: dict | None = None) -> list[dict]:
    from . import intesa, revolut

    fmt = file.get("format")
    parsers = {"intesa": intesa, "revolut": revolut}
    if fmt not in parsers:
        raise ValidationError("Formato estratto conto non supportato.")
    filename = str(file.get("filename") or "").lower()
    if not filename.endswith(".xlsx" if fmt == "intesa" else ".csv"):
        raise ValidationError("Formato file non valido per la banca scelta (Intesa: .xlsx; Revolut: .csv).")
    raw = _decode_file(file.get("content", ""))
    rows = parsers[fmt].parse(raw)
    if not rows:
        raise ValidationError("Nessuna riga nell'estratto conto.")
    if len(rows) > 20_000:
        raise ValidationError("Troppe righe nell'estratto conto (max 20000).")
    with db.connect() as conn:
        accounts_by_row = []
        row_errors = []
        for row in rows:
            try:
                account_id = _account_for(conn, file, row)
                account = accounts.account_row(conn, account_id)
                if account["archived"]:
                    raise ValidationError(f"Il conto '{account['name']}' è archiviato.")
                if account["behavior"] == "investment":
                    raise ValidationError("I movimenti di investimento non si importano con M15a.")
                if row.status == "completed" and account["currency"] != row.currency:
                    raise ValidationError(f"La valuta del conto ({account['currency']}) non coincide con quella del file ({row.currency}).")
                if row.status == "completed" and row.date and row.date < account["opened_on"]:
                    raise ValidationError(f"Data precedente all'apertura del conto '{account['name']}'.")
                accounts_by_row.append(account_id)
                row_errors.append(row.error)
            except ValidationError as exc:
                accounts_by_row.append(None)
                row_errors.append(str(exc))
        fingerprints = [None] * len(rows)
        per_account: dict[int, list[int]] = {}
        for i, account_id in enumerate(accounts_by_row):
            if account_id is not None:
                per_account.setdefault(account_id, []).append(i)
        for account_id, indexes in per_account.items():
            values = row_fingerprints(account_id, [rows[i] for i in indexes])
            for i, fingerprint in zip(indexes, values):
                fingerprints[i] = fingerprint
        out = []
        for i, row in enumerate(rows):
            decision = (decisions or {}).get((file_index, i))
            classification = None
            error = row_errors[i]
            status = "new"
            duplicate = False
            if decision and decision.get("exclude"):
                status, error = "skipped", None
            elif row.status != "completed":
                status = "skipped"
                error = None
            elif error:
                status = "error"
            elif row.amount is None or row.date is None:
                status, error = "error", row.error or "Data o importo non validi."
            elif row.amount == 0:
                status = "skipped"
            else:
                try:
                    classification = _classify(conn, fmt, row, row.amount, decision)
                    if classification["ignored"]:
                        status = "skipped"
                    elif classification["kind"] == "transfer_candidate":
                        status = "transfer_candidate"
                    else:
                        exists = conn.execute(
                            "SELECT 1 FROM statement_rows WHERE account_id = ? AND fingerprint = ?",
                            (accounts_by_row[i], fingerprints[i]),
                        ).fetchone()
                        duplicate = bool(exists) or any(
                            prior["account_id"] == accounts_by_row[i] and prior["fingerprint"] == fingerprints[i]
                            and prior["status"] == "new" for prior in out
                        )
                        status = "already_present" if duplicate else "new"
                except ValidationError as exc:
                    status, error = "error", str(exc)
            out.append({
                "file_index": file_index,
                "row_index": i,
                "account_id": accounts_by_row[i],
                "fingerprint": fingerprints[i],
                "date": row.date,
                "amount_minor": row.amount,
                "amount": money.fmt(abs(row.amount), row.currency) if row.amount is not None and row.currency else "",
                "currency": row.currency,
                "description": row.description,
                "raw_type": row.raw_type,
                "raw_category": row.raw_category,
                "raw_account": row.raw_account,
                "external_id": row.external_id,
                "balance_after_minor": row.balance_after,
                "status": status,
                "kind_hint": row.kind_hint,
                "kind": classification and classification["kind"],
                "category_id": classification and classification["category_id"],
                "error": error,
                "duplicate": duplicate,
            })
    return out


def _files(body: dict) -> list[dict]:
    files = body.get("files")
    if not isinstance(files, list) or not files:
        raise ValidationError("Seleziona almeno un file.")
    if any(not isinstance(file, dict) for file in files):
        raise ValidationError("Elenco file non valido.")
    return files


def preview(db: Database, body: dict) -> dict:
    files = _files(body)
    decisions = _decisions(body)
    rows = [row for i, file in enumerate(files) for row in _prepare(db, file, i, decisions)]
    seen = set()
    for row in rows:
        if row["status"] != "new":
            continue
        key = (row["account_id"], row["fingerprint"])
        if key in seen:
            row["status"] = "already_present"
            row["duplicate"] = True
        else:
            seen.add(key)
    counts = Counter(row["status"] for row in rows)
    return {"files": [{"index": i, "filename": f.get("filename", ""), "format": f.get("format")}
                       for i, f in enumerate(files)],
            "rows": rows, "counts": dict(counts),
            "can_confirm": counts.get("error", 0) == 0 and counts.get("transfer_candidate", 0) == 0}


def _decisions(body: dict) -> dict[tuple[int, int], dict]:
    raw = body.get("decisions", [])
    if not isinstance(raw, list):
        raise ValidationError("Decisioni anteprima non valide.")
    out = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValidationError("Decisione anteprima non valida.")
        try:
            key = (int(item["file_index"]), int(item["row_index"]))
        except (KeyError, TypeError, ValueError):
            raise ValidationError("Riferimento riga non valido.") from None
        if key in out:
            raise ValidationError("Decisione duplicata per una riga.")
        out[key] = item
    return out


def confirm(db: Database, body: dict) -> dict:
    files = _files(body)
    decisions = _decisions(body)
    rows = [row for i, file in enumerate(files) for row in _prepare(db, file, i, decisions)]
    errors = [row for row in rows if row["status"] == "error"]
    if errors:
        raise ValidationError("L'import contiene righe non valide: correggi o escludi gli errori nell'anteprima.")
    if any(row["status"] == "transfer_candidate" for row in rows):
        raise ValidationError("Trasferimenti da decidere: escludi le righe oppure attendi l'abbinamento dei trasferimenti.")
    seen = set()
    for row in rows:
        if row["status"] != "new":
            continue
        key = (row["account_id"], row["fingerprint"])
        if key in seen:
            row["status"] = "already_present"
        else:
            seen.add(key)
    if not any(row["status"] == "new" for row in rows):
        return {"imported": 0, "already_present": sum(r["status"] == "already_present" for r in rows),
                "skipped": sum(r["status"] == "skipped" for r in rows), "batches": []}
    inserted = 0
    duplicates = 0
    skipped = 0
    batch_ids = []
    now = now_iso()
    with db.transaction() as conn:
        # Recheck deduplication in the write transaction, then insert every account/file atomically.
        grouped: dict[tuple[int, int], list[dict]] = {}
        seen_fingerprints: set[tuple[int, str]] = set()
        for row in rows:
            if row["status"] == "already_present":
                duplicates += 1
                continue
            if row["status"] != "new":
                skipped += 1
                continue
            if conn.execute("SELECT 1 FROM statement_rows WHERE account_id = ? AND fingerprint = ?",
                            (row["account_id"], row["fingerprint"])).fetchone():
                duplicates += 1
                continue
            key = (row["account_id"], row["fingerprint"])
            if key in seen_fingerprints:
                duplicates += 1
                continue
            seen_fingerprints.add(key)
            grouped.setdefault((row["file_index"], row["account_id"]), []).append(row)
        for (file_index, account_id), selected in grouped.items():
            source = files[file_index]
            filename = str(source.get("filename") or "estratto")[:255]
            batch_id = conn.execute(
                "INSERT INTO statement_batches (created_at, account_id, filename, row_count, last_date) VALUES (?, ?, ?, ?, ?)",
                (now, account_id, filename, len(selected), max(row["date"] for row in selected)),
            ).lastrowid
            batch_ids.append(batch_id)
            for row in selected:
                amount = abs(row["amount_minor"])
                kind = row["kind"]
                tx_data = {
                    "kind": kind,
                    "date": row["date"],
                    "category_id": row["category_id"],
                    "description": row["description"][:transactions.MAX_DESCRIPTION],
                }
                if kind in ("expense", "fee"):
                    tx_data.update(from_account_id=account_id, from_amount=amount)
                elif kind == "income":
                    tx_data.update(to_account_id=account_id, to_amount=amount)
                else:
                    raise ValidationError("Tipo di operazione non supportato nell'importazione M15a.")
                if kind == "fee":
                    tx_id = transactions.write(conn, tx_data)
                else:
                    tx_id, _ = transactions.create_in(conn, {
                        "kind": kind, "date": row["date"], "account_id": account_id,
                        "amount": str(money.from_minor(amount, row["currency"])),
                        "category_id": row["category_id"], "description": row["description"][:transactions.MAX_DESCRIPTION],
                    })
                conn.execute("UPDATE transactions SET batch_id = ? WHERE id = ?", (batch_id, tx_id))
                conn.execute(
                    "INSERT INTO statement_rows (account_id, fingerprint, batch_id, transaction_id, imported_at, statement_date)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (account_id, row["fingerprint"], batch_id, tx_id, now, row["date"]),
                )
                inserted += 1
                decision = decisions.get((file_index, row["row_index"]), {})
                _remember_decisions(conn, source["format"], row, decision)
            conn.execute(
                "UPDATE accounts SET last_statement_date = (SELECT MAX(statement_date) FROM statement_rows WHERE account_id = ?)"
                " WHERE id = ?", (account_id, account_id),
            )
    return {"imported": inserted, "already_present": duplicates, "skipped": skipped, "batches": batch_ids}


def list_batches(db: Database, account_id: int | None = None) -> list[dict]:
    query = "SELECT b.*, a.name AS account_name FROM statement_batches b JOIN accounts a ON a.id = b.account_id"
    args = ()
    if account_id is not None:
        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            raise ValidationError("Conto non valido.") from None
        query += " WHERE b.account_id = ?"
        args = (account_id,)
    query += " ORDER BY b.id DESC"
    with db.connect() as conn:
        rows = conn.execute(query, args).fetchall()
    return [{"id": r["id"], "account_id": r["account_id"], "account_name": r["account_name"],
             "filename": r["filename"], "row_count": r["row_count"], "last_date": r["last_date"],
             "created_at": r["created_at"]} for r in rows]


def undo(db: Database, batch_id: int) -> dict:
    try:
        batch_id = int(batch_id)
    except (TypeError, ValueError):
        raise ValidationError("Lotto non valido.") from None
    with db.transaction() as conn:
        batch = conn.execute("SELECT * FROM statement_batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise ValidationError("Lotto non trovato.")
        latest = conn.execute("SELECT MAX(id) FROM statement_batches WHERE account_id = ?",
                              (batch["account_id"],)).fetchone()[0]
        if latest != batch_id:
            raise ConflictError("Si può annullare solo l'ultimo lotto importato per questo conto.")
        deleted = conn.execute("SELECT COUNT(*) FROM transactions WHERE batch_id = ?", (batch_id,)).fetchone()[0]
        conn.execute("DELETE FROM transactions WHERE batch_id = ?", (batch_id,))
        conn.execute("DELETE FROM statement_rows WHERE batch_id = ?", (batch_id,))
        conn.execute("DELETE FROM statement_batches WHERE id = ?", (batch_id,))
        last_date = conn.execute("SELECT MAX(statement_date) FROM statement_rows WHERE account_id = ?",
                                 (batch["account_id"],)).fetchone()[0]
        conn.execute("UPDATE accounts SET last_statement_date = ? WHERE id = ?",
                     (last_date, batch["account_id"]))
    return {"undone": batch_id, "deleted_transactions": deleted, "last_statement_date": last_date}


def category_maps(db: Database) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT m.format, m.bank_category, m.category_id, c.name AS category_name, c.nature"
                            " FROM statement_category_map m JOIN categories c ON c.id = m.category_id"
                            " ORDER BY m.format, m.bank_category").fetchall()
    return [dict(row) for row in rows]


def save_category_map(db: Database, data: dict) -> list[dict]:
    fmt = str(data.get("format") or "")
    bank_category = " ".join(str(data.get("bank_category") or "").split())
    if fmt not in ("intesa", "revolut") or not bank_category:
        raise ValidationError("Formato e categoria banca sono obbligatori.")
    try:
        category_id = int(data.get("category_id"))
    except (TypeError, ValueError):
        raise ValidationError("Scegli una categoria dell'app.") from None
    with db.transaction() as conn:
        category = conn.execute("SELECT nature FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not category:
            raise ValidationError("Categoria non trovata.")
        categories.check_category(conn, category_id, category[0])
        conn.execute("INSERT INTO statement_category_map VALUES (?, ?, ?) ON CONFLICT(format, bank_category)"
                     " DO UPDATE SET category_id = excluded.category_id", (fmt, bank_category, category_id))
    return category_maps(db)


def delete_category_map(db: Database, fmt: str, bank_category: str) -> list[dict]:
    with db.transaction() as conn:
        conn.execute("DELETE FROM statement_category_map WHERE format = ? AND bank_category = ?", (fmt, bank_category))
    return category_maps(db)


def rules(db: Database) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM statement_rules ORDER BY format, priority, id").fetchall()
    return [dict(row) for row in rows]


def save_rule(db: Database, data: dict) -> dict:
    fmt = str(data.get("format") or "")
    field = data.get("field")
    comparison = data.get("comparison")
    action = data.get("action")
    value = " ".join(str(data.get("value") or "").split())
    action_value = str(data.get("action_value") or "")
    try:
        priority = int(data.get("priority", 100))
    except (TypeError, ValueError):
        raise ValidationError("Priorità regola non valida.") from None
    if fmt not in ("intesa", "revolut") or field not in ("description", "bank_type", "bank_category", "counterparty"):
        raise ValidationError("Formato o campo regola non valido.")
    if comparison not in ("contains", "equals") or action not in ("category", "type", "destination_account", "ignore") or not value:
        raise ValidationError("Confronto, valore o azione regola non valido.")
    if action == "category":
        try:
            action_value = str(int(action_value))
        except ValueError:
            raise ValidationError("La regola deve indicare l'ID categoria.") from None
    if action == "type" and action_value not in ("expense", "income", "fee", "transfer"):
        raise ValidationError("Tipo di operazione non valido.")
    with db.transaction() as conn:
        cur = conn.execute("INSERT INTO statement_rules (format, priority, field, comparison, value, action, action_value)"
                           " VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (fmt, priority, field, comparison, value, action, action_value))
        row = conn.execute("SELECT * FROM statement_rules WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def delete_rule(db: Database, rule_id: int) -> None:
    with db.transaction() as conn:
        conn.execute("DELETE FROM statement_rules WHERE id = ?", (int(rule_id),))


def account_links(db: Database) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT l.format, l.raw_account, l.account_id, a.name AS account_name"
                            " FROM statement_account_links l JOIN accounts a ON a.id = l.account_id"
                            " ORDER BY l.format, l.raw_account").fetchall()
    return [dict(row) for row in rows]


def save_account_link(db: Database, data: dict) -> list[dict]:
    fmt = str(data.get("format") or "")
    raw_account = " ".join(str(data.get("raw_account") or "").split())
    if fmt not in ("intesa", "revolut") or not raw_account:
        raise ValidationError("Formato e valore conto/carta sono obbligatori.")
    with db.transaction() as conn:
        acc = accounts.account_row(conn, data.get("account_id"))
        if acc["archived"]:
            raise ValidationError("Non puoi associare un conto archiviato.")
        conn.execute("INSERT INTO statement_account_links VALUES (?, ?, ?) ON CONFLICT(format, raw_account)"
                     " DO UPDATE SET account_id = excluded.account_id", (fmt, raw_account, acc["id"]))
    return account_links(db)


def delete_account_link(db: Database, fmt: str, raw_account: str) -> list[dict]:
    with db.transaction() as conn:
        conn.execute("DELETE FROM statement_account_links WHERE format = ? AND raw_account = ?", (fmt, raw_account))
    return account_links(db)


def last_statement_dates(db: Database) -> dict[int, str | None]:
    with db.connect() as conn:
        return {row[0]: row[1] for row in conn.execute("SELECT id, last_statement_date FROM accounts")}
