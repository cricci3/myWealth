"""JSON API endpoints. Thin glue: validation and logic live in the domain modules."""

from __future__ import annotations

import logging

from . import __version__, accounts, analytics, archive, categories, csvio, fx, home, investments, money, savings, settings, transactions
from .statements import FORMATS
from .statements import common as statements
from .errors import ValidationError
from .router import Request, Response, Router

log = logging.getLogger(__name__)

routes = Router()


# ------------------------------------------------------------------------- app


@routes.get("status")
def status(ctx, req: Request):
    return {
        "version": __version__,
        "demo": ctx.demo,
        "data_dir": str(ctx.data_dir),
        "schema_version": ctx.db.schema_version(),
    }


@routes.get("settings")
def get_settings(ctx, req: Request):
    return settings.load(ctx.db)


@routes.put("settings")
def put_settings(ctx, req: Request):
    return settings.update(ctx.db, req.body())


@routes.post("shutdown")
def shutdown(ctx, req: Request):
    log.info("Shutdown requested from the UI")
    ctx.request_shutdown()
    return {"ok": True}


@routes.get("currencies")
def currencies(ctx, req: Request):
    return money.currency_list()


# -------------------------------------------------------------------- accounts


@routes.get("account-types")
def list_account_types(ctx, req: Request):
    return accounts.list_types(ctx.db)


@routes.post("account-types")
def create_account_type(ctx, req: Request):
    return accounts.create_type(ctx.db, req.body())


@routes.put("account-types/<id>")
def update_account_type(ctx, req: Request):
    return accounts.update_type(ctx.db, req.params["id"], req.body())


@routes.delete("account-types/<id>")
def delete_account_type(ctx, req: Request):
    accounts.delete_type(ctx.db, req.params["id"])
    return {"ok": True}


@routes.get("accounts")
def list_accounts(ctx, req: Request):
    return accounts.list_accounts(ctx.db)


@routes.post("accounts")
def create_account(ctx, req: Request):
    return accounts.create_account(ctx.db, req.body())


@routes.get("accounts/<id>")
def get_account(ctx, req: Request):
    return accounts.get_account(ctx.db, req.params["id"])


@routes.put("accounts/<id>")
def update_account(ctx, req: Request):
    return accounts.update_account(ctx.db, req.params["id"], req.body())


@routes.delete("accounts/<id>")
def delete_account(ctx, req: Request):
    accounts.delete_account(ctx.db, req.params["id"])
    return {"ok": True}


# ------------------------------------------------------------------ categories


@routes.get("categories")
def list_categories(ctx, req: Request):
    return categories.list_categories(ctx.db)


@routes.post("categories")
def create_category(ctx, req: Request):
    return categories.create_category(ctx.db, req.body())


@routes.put("categories/<id>")
def update_category(ctx, req: Request):
    return categories.update_category(ctx.db, req.params["id"], req.body())


@routes.delete("categories/<id>")
def delete_category(ctx, req: Request):
    categories.delete_category(ctx.db, req.params["id"], req.q("move_to"))
    return {"ok": True}


# ---------------------------------------------------------------- transactions


@routes.get("transactions")
def list_transactions(ctx, req: Request):
    return transactions.list_transactions(
        ctx.db, req.query, limit=req.q_int("limit", transactions.DEFAULT_PAGE), offset=req.q_int("offset", 0)
    )


@routes.post("transactions")
def create_transaction(ctx, req: Request):
    return transactions.create(ctx.db, req.body())


@routes.get("transactions/<id>")
def get_transaction(ctx, req: Request):
    return transactions.get(ctx.db, req.params["id"])


@routes.put("transactions/<id>")
def update_transaction(ctx, req: Request):
    return transactions.update(ctx.db, req.params["id"], req.body())


@routes.delete("transactions/<id>")
def delete_transaction(ctx, req: Request):
    transactions.delete(ctx.db, req.params["id"])
    return {"ok": True}


# -------------------------------------------------------------------------- fx


def refresh_market(ctx, force: bool = False, wait: bool = False) -> dict:
    """Exchange rates and asset prices, in one background job."""
    def work() -> dict:
        provider = ctx.provider()
        rates = fx.refresh(ctx.db, provider, force=force)
        prices = investments.refresh_prices(ctx.db, provider, force=force)
        # merged view for the UI: errors keyed by currency or ticker
        return {"updated": rates["updated"] + prices["updated"], "errors": {**rates["errors"], **prices["errors"]},
                "skipped": rates["skipped"] + prices["skipped"]}

    return ctx.run_job("market", work, wait=wait)




@routes.get("fx")
def fx_status(ctx, req: Request):
    job = ctx.jobs.get("market", {})
    return {
        "rates": fx.status(ctx.db),
        "offline": settings.get(ctx.db, "offline_mode"),
        "running": job.get("running", False),
        "last": {k: job.get(k) for k in ("result", "error", "at")} if job else None,
    }


@routes.post("fx/refresh")
def fx_refresh(ctx, req: Request):
    refresh_market(ctx, force=True, wait=True)
    return fx_status(ctx, req)


@routes.get("fx/rates")
def fx_rates(ctx, req: Request):
    cur = req.q("currency")
    return fx.rates_list(ctx.db, money.check_currency(cur) if cur else None, limit=req.q_int("limit", 60))


@routes.post("fx/rates")
def fx_add_manual(ctx, req: Request):
    return fx.add_manual(ctx.db, req.body())


@routes.delete("fx/rates/<currency:str>/<day:str>")
def fx_delete_manual(ctx, req: Request):
    fx.delete_manual(ctx.db, money.check_currency(req.params["currency"]), str(req.params["day"]))
    return {"ok": True}


# --------------------------------------------------------------------- savings


@routes.get("savings/<id>")
def savings_overview(ctx, req: Request):
    return savings.overview(ctx.db, req.params["id"])


@routes.post("savings/<id>/rates")
def savings_add_rate(ctx, req: Request):
    rate = savings.add_rate(ctx.db, req.params["id"], req.body())
    return {"rate": rate, "generated": savings.generate(ctx.db, account_id=req.params["id"])}


@routes.delete("savings/<id>/rates/<rate_id>")
def savings_delete_rate(ctx, req: Request):
    savings.delete_rate(ctx.db, req.params["id"], req.params["rate_id"])
    return {"ok": True}


@routes.post("savings/<id>/recalculate")
def savings_recalculate(ctx, req: Request):
    return {"generated": savings.recalculate(ctx.db, req.params["id"], req.body().get("from_month"))}


# ----------------------------------------------------------------- investments


@routes.get("investments")
def investment_accounts(ctx, req: Request):
    return investments.list_accounts(ctx.db)


@routes.get("investments/<id>")
def investment_portfolio(ctx, req: Request):
    return investments.portfolio(ctx.db, req.params["id"])


@routes.post("investments/refresh")
def investment_refresh(ctx, req: Request):
    refresh_market(ctx, force=True, wait=True)
    return fx_status(ctx, req)


@routes.get("market/search")
def market_search(ctx, req: Request):
    return investments.search(ctx.provider(), req.q("q", ""))


@routes.post("investments/<id>/assets")
def create_asset(ctx, req: Request):
    asset = investments.create_asset(ctx.db, ctx.provider(), req.params["id"], req.body())
    investments.refresh_prices(ctx.db, ctx.provider(), tickers=[asset["ticker"]])
    fx.refresh(ctx.db, ctx.provider())  # the instrument may bring a new currency
    return asset


@routes.put("assets/<id>")
def update_asset(ctx, req: Request):
    out = investments.update_asset(ctx.db, ctx.provider(), req.params["id"], req.body())
    if "ticker" in out:
        investments.refresh_prices(ctx.db, ctx.provider(), tickers=[out["ticker"]])
    return out


@routes.delete("assets/<id>")
def delete_asset(ctx, req: Request):
    investments.delete_asset(ctx.db, req.params["id"])
    return {"ok": True}


@routes.post("assets/<id>/trades")
def add_trade(ctx, req: Request):
    out = investments.add_trade(ctx.db, req.params["id"], req.body())
    investments.refresh_prices(ctx.db, ctx.provider())  # older history may be needed now
    return out


@routes.put("trades/<id>")
def update_trade(ctx, req: Request):
    out = investments.update_trade(ctx.db, req.params["id"], req.body())
    investments.refresh_prices(ctx.db, ctx.provider())
    return out


@routes.delete("trades/<id>")
def delete_trade(ctx, req: Request):
    investments.delete_trade(ctx.db, req.params["id"])
    return {"ok": True}


# ------------------------------------------------------------------------ home


@routes.get("home")
def home_summary(ctx, req: Request):
    return home.summary(ctx.db)


@routes.get("home/history")
def home_history(ctx, req: Request):
    return home.history(ctx.db, req.q("range") or settings.get(ctx.db, "home_range"))


# ------------------------------------------------------------------- analytics


@routes.get("analytics/categories")
def analytics_categories(ctx, req: Request):
    return analytics.expenses_by_category(ctx.db, req.q("from"), req.q("to"), req.q("account"))


@routes.get("analytics/monthly")
def analytics_monthly(ctx, req: Request):
    return analytics.monthly(ctx.db, year=req.q_int("year"), months=req.q_int("months", 12))


@routes.get("analytics/accounts")
def analytics_accounts(ctx, req: Request):
    return analytics.account_report(ctx.db, req.q("from"), req.q("to"))


@routes.get("analytics/networth")
def analytics_networth(ctx, req: Request):
    return analytics.net_worth(ctx.db)


# ------------------------------------------------------------- export / import


@routes.get("export/<what:str>")
def export_data(ctx, req: Request):
    body, name, ext = csvio.export(ctx.db, str(req.params["what"]), req.q("format", "csv"), req.query)
    ctype = "text/csv; charset=utf-8" if ext == "csv" else "application/json; charset=utf-8"
    return Response(body, ctype, name)


@routes.get("import/template")
def import_template(ctx, req: Request):
    return Response(("﻿" + csvio.TEMPLATE).encode("utf-8"), "text/csv; charset=utf-8", "myWealth_modello_import.csv")


@routes.post("import/preview")
def import_preview(ctx, req: Request):
    return csvio.preview(ctx.db, csvio.decode(req.raw()), req.q("create_categories") == "1")


@routes.post("import/csv")
def import_csv(ctx, req: Request):
    return csvio.import_csv(ctx.db, csvio.decode(req.raw()), req.q("create_categories") == "1")


@routes.get("statements/formats")
def statement_formats(ctx, req: Request):
    return FORMATS


@routes.post("statements/preview")
def statement_preview(ctx, req: Request):
    return statements.preview(ctx.db, req.body())


@routes.post("statements/inspect")
def statement_inspect(ctx, req: Request):
    return statements.inspect(ctx.db, req.body())


@routes.post("statements/confirm")
def statement_confirm(ctx, req: Request):
    body = req.body()
    result = statements.preview(ctx.db, body)
    if not result["can_confirm"]:
        raise ValidationError("Controlla gli errori e le righe da decidere nell'anteprima.")
    if not ctx.demo:
        archive.create_backup(ctx.db, ctx.data_dir, "statement")
    return statements.confirm(ctx.db, body)


@routes.get("statements/batches")
def statement_batches(ctx, req: Request):
    return statements.list_batches(ctx.db, req.q("account"))


@routes.delete("statements/batches/<id>")
def statement_undo(ctx, req: Request):
    return statements.undo(ctx.db, req.params["id"])


@routes.get("statements/maps")
def statement_maps(ctx, req: Request):
    return statements.category_maps(ctx.db)


@routes.post("statements/maps")
def statement_save_map(ctx, req: Request):
    return statements.save_category_map(ctx.db, req.body())


@routes.delete("statements/maps/<format:str>/<category:str>")
def statement_delete_map(ctx, req: Request):
    return statements.delete_category_map(ctx.db, req.params["format"], req.params["category"])


@routes.get("statements/rules")
def statement_rules(ctx, req: Request):
    return statements.rules(ctx.db)


@routes.post("statements/rules")
def statement_save_rule(ctx, req: Request):
    return statements.save_rule(ctx.db, req.body())


@routes.delete("statements/rules/<id>")
def statement_delete_rule(ctx, req: Request):
    statements.delete_rule(ctx.db, req.params["id"])
    return {"ok": True}


@routes.get("statements/links")
def statement_links(ctx, req: Request):
    return statements.account_links(ctx.db)


@routes.post("statements/links")
def statement_save_link(ctx, req: Request):
    return statements.save_account_link(ctx.db, req.body())


@routes.get("archive")
def archive_export(ctx, req: Request):
    return Response(archive.build(ctx.db), "application/zip", archive.filename())


@routes.post("archive/inspect")
def archive_inspect(ctx, req: Request):
    manifest, _ = archive.inspect(req.raw())
    return {"archive": archive.summary(manifest), "current_empty": archive.is_empty(ctx.db)}


def _after_restore(ctx) -> None:
    savings.generate(ctx.db)
    refresh_market(ctx)


@routes.post("archive/restore")
def archive_restore(ctx, req: Request):
    out = archive.restore(ctx.db, ctx.data_dir, req.raw())
    settings.update(ctx.db, {"onboarded": True})
    _after_restore(ctx)
    return out


@routes.get("backups")
def backups_list(ctx, req: Request):
    return {"folder": str(archive.backups_dir(ctx.data_dir)), "items": archive.list_backups(ctx.data_dir)}


@routes.post("backups")
def backups_create(ctx, req: Request):
    return {"name": archive.create_backup(ctx.db, ctx.data_dir, "manual")}


@routes.post("backups/<name:str>/restore")
def backups_restore(ctx, req: Request):
    out = archive.restore_backup(ctx.db, ctx.data_dir, str(req.params["name"]))
    _after_restore(ctx)
    return out


@routes.get("backups/<name:str>")
def backups_download(ctx, req: Request):
    path = archive.backup_path(ctx.data_dir, str(req.params["name"]))
    return Response(path.read_bytes(), "application/zip", path.name)


# ------------------------------------------------------------------ first run


@routes.get("onboarding")
def onboarding(ctx, req: Request):
    show = not ctx.demo and not settings.get(ctx.db, "onboarded") and archive.is_empty(ctx.db)
    return {"show": show}


@routes.post("onboarding")
def onboarding_done(ctx, req: Request):
    settings.update(ctx.db, {"onboarded": True})
    return {"ok": True}


@routes.post("demo/launch")
def demo_launch(ctx, req: Request):
    from . import launcher

    return {"url": launcher.launch_demo()}


@routes.post("data-dir/open")
def data_dir_open(ctx, req: Request):
    from . import launcher

    launcher.open_folder(ctx.data_dir)
    return {"ok": True}


# -------------------------------------------------------------- window, shortcuts


@routes.post("heartbeat")
def heartbeat(ctx, req: Request):
    import time

    ctx.last_heartbeat = time.monotonic()
    return {"ok": True}


@routes.get("system")
def system_info(ctx, req: Request):
    from . import launcher, shortcuts

    return {"shortcuts": shortcuts.status(), "browsers": launcher.available_browsers(), "demo": ctx.demo}


@routes.post("shortcuts")
def shortcuts_change(ctx, req: Request):
    from . import shortcuts

    body = req.body()
    kind = body.get("kind")
    if kind not in ("start_menu", "desktop", "startup"):
        raise ValidationError("Collegamento non valido.")
    if body.get("create"):
        shortcuts.create(kind, vbs=bool(body.get("vbs")), data_dir=ctx.data_dir)
    else:
        shortcuts.remove(kind)
    return shortcuts.status()


@routes.post("investments/<id>/portfoliotracker/preview")
def pt_preview(ctx, req: Request):
    from . import ptimport

    return ptimport.summary(req.raw())


@routes.post("investments/<id>/portfoliotracker")
def pt_import(ctx, req: Request):
    from . import ptimport

    out = ptimport.import_portfolio(ctx.db, req.raw(), req.params["id"], req.q("source"))
    refresh_market(ctx, wait=True)
    return out



# ------------------------------------------------------------ bank statements


def _bank_text(ctx, req: Request) -> str:
    import json

    from . import bankcsv

    try:
        mapping = json.loads(req.q("mapping", "{}"))
    except ValueError:
        raise ValidationError("Mappatura non valida.") from None
    if not isinstance(mapping, dict):
        raise ValidationError("Mappatura non valida.")
    return bankcsv.convert(ctx.db, req.raw(), mapping, req.q("account"), req.q("expense_category", "Altro"),
                           req.q("income_category", "Altro"))


@routes.post("import/bank/sample")
def bank_sample(ctx, req: Request):
    from . import bankcsv

    return bankcsv.sample(req.raw(), req.q_int("skip_rows", 0))


@routes.post("import/bank/preview")
def bank_preview(ctx, req: Request):
    return csvio.preview(ctx.db, _bank_text(ctx, req), req.q("create_categories") == "1")


@routes.post("import/bank")
def bank_import(ctx, req: Request):
    return csvio.import_csv(ctx.db, _bank_text(ctx, req), req.q("create_categories") == "1")


@routes.get("import/bank/mappings")
def bank_mappings(ctx, req: Request):
    from . import bankcsv

    return bankcsv.list_mappings(ctx.db)


@routes.post("import/bank/mappings")
def bank_mapping_save(ctx, req: Request):
    from . import bankcsv

    return bankcsv.save_mapping(ctx.db, req.body())


@routes.delete("import/bank/mappings/<name:str>")
def bank_mapping_delete(ctx, req: Request):
    from urllib.parse import unquote

    from . import bankcsv

    return bankcsv.delete_mapping(ctx.db, unquote(str(req.params["name"])))



# ------------------------------------------------------------------------ PIN


@routes.get("lock")
def lock_state(ctx, req: Request):
    from . import security

    return {"pin_set": security.is_set(ctx.db), "locked": ctx.gate.locked(ctx.db)}


@routes.post("unlock")
def unlock(ctx, req: Request):
    ctx.gate.unlock(ctx.db, str(req.body().get("pin") or ""))
    return {"ok": True}


@routes.post("lock")
def lock_now(ctx, req: Request):
    ctx.gate.lock()
    return {"ok": True}


@routes.put("pin")
def change_pin(ctx, req: Request):
    from . import security

    body = req.body()
    security.set_pin(ctx.db, str(body.get("new") or ""), body.get("current"))
    ctx.gate.unlocked = True  # who set it is the one using the app now
    return {"pin_set": security.is_set(ctx.db)}


# ----------------------------------------------------------------- smartphone


def _inbox(ctx):
    from . import mobile

    return mobile.inbox_dir(settings.load(ctx.db), ctx.data_dir, ctx.demo)


@routes.get("mobile")
def mobile_status(ctx, req: Request):
    from . import mobile

    prefs = settings.load(ctx.db)
    folder = mobile.inbox_dir({**prefs, "mobile_inbox_enabled": True}, ctx.data_dir, ctx.demo)
    return {**mobile.status(ctx.data_dir), "inbox": {
        "enabled": prefs["mobile_inbox_enabled"], "dir": str(folder), "custom": bool(prefs["mobile_inbox_dir"]),
        "exists": folder.is_dir(),
    }}


@routes.post("mobile/pair")
def mobile_pair(ctx, req: Request):
    """QR with the key (created on the first pairing) and the current configuration."""
    from . import mobile

    return mobile.pairing(ctx.db, ctx.data_dir, regenerate=bool(req.body().get("regenerate")))


@routes.get("mobile/key")
def mobile_key(ctx, req: Request):
    """The key, for the page to decrypt the files with the Web Crypto API (see mobile.py)."""
    from . import mobile
    from .errors import NotFoundError

    key = mobile.load_key(ctx.data_dir)
    if key is None:
        raise NotFoundError("Nessuno smartphone abbinato: abbinalo dalle Impostazioni.")
    return {"key": key["key"], "kid": key["kid"]}


@routes.get("mobile/inbox")
def mobile_inbox(ctx, req: Request):
    from . import mobile

    folder = _inbox(ctx)
    return {"enabled": folder is not None, "dir": folder and str(folder), "files": mobile.scan_inbox(folder)}


@routes.get("mobile/inbox/file")
def mobile_inbox_file(ctx, req: Request):
    from . import mobile

    name = req.q("name") or ""
    return {"name": name, "content": mobile.read_inbox_file(_inbox(ctx), name)}


@routes.post("mobile/preview")
def mobile_preview(ctx, req: Request):
    """The decrypted CSV (from the page): same preview as the CSV import, plus `id` dedup."""
    return csvio.preview(ctx.db, csvio.decode(req.raw()), req.q("create_categories") == "1", track_ids=True)


@routes.post("mobile/import")
def mobile_import(ctx, req: Request):
    """Import, then delete the inbox files it came from (only after a successful import)."""
    from . import mobile

    result = csvio.import_csv(ctx.db, csvio.decode(req.raw()), req.q("create_categories") == "1", track_ids=True)
    names = [n for n in (req.q("files") or "").split("/") if n]
    result["deleted"] = mobile.delete_inbox_files(_inbox(ctx), names) if names else []
    return result
