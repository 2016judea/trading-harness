"""A watchlist in one call, for the four tools people were walking one ticker at a time.

PostHog, 2026-12-15 to 12-29: as_reported_financials in runs of about 20, 25 and 13, and
is_this_stock_undervalued ten or more in a row. Each ticker here runs the single-ticker
tool itself and the row is cut from that tool's own result, so a watchlist row cannot
disagree with the single call.

One ticker's failure is that ticker's `error`. Anything the time budget doesn't reach is
returned in `not_done`, in the form it was sent, ready to send again. SEC's rate limit is
kept one level down, in sec_financials._fetch, where every pull passes.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait

from . import inputs
from . import themes as D
from . import tools as T

WORKERS = 4          # SEC pulls and JSON parsing overlap; more threads only wait on the limiter
BUDGET_S = 25.0      # answered well inside the function's 60 s
FULL_UP_TO = 3       # this many come back as the whole single-ticker result
COMPACT_YEARS = 3
COMPACT_YEARS_MAX = 5
# as_reported_financials has 20-odd lines a year: 25 tickers came to 66 KB at 5 years and
# 45 KB at 3 (live, 2026-12-29), so past this many tickers it stays at COMPACT_YEARS.
LONG_LIST = 15

# tool -> (list argument, single-ticker function, single-call required arguments)
TOOLS = {
    "as_reported_financials": ("tickers", T.as_reported_financials, ("ticker",)),
    "free_cash_flow_history": ("tickers", D._fcf, ("ticker",)),
    "is_this_stock_undervalued": ("companies", D._undervalued, ("ticker", "price")),
    "growth_priced_into_stock": ("companies", D._growth_priced_in, ("ticker", "price")),
}


def check(name, args):
    """One ticker or a list, not both and not neither. Drops an empty optional."""
    key, _, single = TOOLS[name]
    if args.get(key) in (None, "", []) and any(args.get(k) not in (None, "") for k in single):
        args.pop(key, None)
    if args.get(key) in (None, "", []):
        for k in single:
            if args.get(k) in (None, ""):
                raise T.ToolError(f"{name}: '{k}' is required (or '{key}', a list, for a watchlist).")
        return
    for k in single:
        if args.get(k) in (None, ""):
            args.pop(k, None)
    extra = [k for k in single if k in args]
    if extra:
        raise T.ToolError(f"{name}: '{key}' takes the place of {' and '.join(repr(k) for k in extra)}; "
                          "the call carried both.")


def size(name, args):
    v = args.get(TOOLS[name][0])
    return len(v) if isinstance(v, list) else 1


# ------------------------------------------------------------------ one item

def _item(name, raw):
    """-> the single call's own arguments, or ToolError in words."""
    if TOOLS[name][0] == "tickers":
        raw = {"ticker": raw}
        extra = set()
    elif isinstance(raw, dict):
        extra = set(raw) - {"ticker", "price", "price_date"}
    else:
        raise T.ToolError("Each company is an object with a ticker and a price.")
    t = raw.get("ticker")
    if not isinstance(t, str) or not t.strip() or len(t) > 12:
        raise T.ToolError("The ticker must be text, 1 to 12 characters.")
    if extra:
        raise T.ToolError(f"Unknown field {', '.join(sorted(map(repr, extra)))}; a company takes "
                          "ticker, price and price_date.")
    out = {"ticker": t.strip()}
    if TOOLS[name][0] == "companies":
        p = raw.get("price")
        if p is None:
            raise T.ToolError("No share price given. This server has no price feed.")
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p) or p <= 0:
            raise T.ToolError("The price must be a number above 0.")
        out["price"] = p
        d = raw.get("price_date")
        if d not in (None, ""):
            try:
                if dt.date.fromisoformat(d).isoformat() != d:
                    raise ValueError
            except (TypeError, ValueError):
                raise T.ToolError("price_date must be a date written YYYY-MM-DD.")
    return out


def _label(raw):
    """What identifies this entry in errors: the caller's own values, unchanged."""
    if isinstance(raw, dict):
        return {k: raw[k] for k in ("ticker", "price", "price_date") if k in raw}
    return {"ticker": raw}


def _norm(raw):
    d = _label(raw)
    if isinstance(d.get("ticker"), str):
        d["ticker"] = d["ticker"].strip().upper().replace(".", "-")
    return repr(sorted(d.items(), key=lambda kv: kv[0])) + ("" if isinstance(raw, (str, dict)) else "?")


def _one(name, raw, shared, deadline):
    """-> None if the budget is spent, else ("ok", text, structured) or ("error", message)."""
    if time.monotonic() >= deadline:
        return None
    try:
        text, s, _ = TOOLS[name][1]({**shared, **_item(name, raw)})
        return "ok", text, s
    except (T.ToolError, inputs.InputError) as e:
        return "error", str(e)
    except Exception as e:  # noqa: BLE001 - one ticker never takes the list down
        tb = e.__traceback__
        while tb and tb.tb_next:
            tb = tb.tb_next
        where = f"{os.path.basename(tb.tb_frame.f_code.co_filename)}:{tb.tb_lineno}" if tb else "?"
        print(f"tool {name} (watchlist) raised {type(e).__name__} at {where}", file=sys.stderr)
        return "error", "Something went wrong reading this company's filings; the others are unaffected."


# ------------------------------------------------------------------ rows

def _pick(s, keys):
    return {k: s[k] for k in keys if k in s}


def _compact(name, s):
    if name == "as_reported_financials":
        out = _pick(s, ("ticker", "name", "cik", "fiscal_years", "values", "ttm", "sec_filings_url"))
        if out.get("ttm") is None:
            out.pop("ttm", None)
        return out
    if name == "free_cash_flow_history":
        return _pick(s, ("ticker", "name", "rows", "sec_filings_url"))
    out = _pick(s, ("ticker", "name", "cik", "refused", "refusal_reason", "flags", "latest_fiscal_year",
                    "normalised_owner_earnings", "midpoint_per_share", "margin_of_safety", "reverse_dcf"))
    if s.get("anchors"):
        out["anchors"] = [_pick(a, ("anchor", "per_share", "price_vs_value_pct")) for a in s["anchors"]]
    return out


def _n(v, div=1e6):
    return "" if v is None else "%.1f" % (v / div)


def _table(cols, rows):
    return ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + \
           ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]


def _text(name, rows):
    if name == "as_reported_financials":
        keys = []
        for r in rows:
            keys += [k for k in r["values"] if k not in keys]
        body = []
        for r in rows:
            for fy in r["fiscal_years"]:
                body.append([r["ticker"], fy] + [_n(r["values"].get(k, {}).get(str(fy))) for k in keys])
            if r.get("ttm"):
                body.append([r["ticker"], "TTM"] + [_n((r["ttm"].get(k) or {}).get("value")) for k in keys])
        return ["As reported on annual filings, in millions (shares_diluted: millions of shares), in the "
                "currency each company reports in.", ""] + _table(["ticker", "fiscal year"] + keys, body)
    if name == "free_cash_flow_history":
        return ["Free cash flow (operating cash flow - capital expenditure), as reported on annual "
                "filings, in millions, in the currency each company reports in.", ""] + _table(
            ["ticker", "fiscal year", "cfo", "capex", "free_cash_flow"],
            [[r["ticker"], x["fiscal_year"], _n(x.get("cfo")), _n(x.get("capex")), _n(x.get("free_cash_flow"))]
             for r in rows for x in r["rows"]])

    valued = [r for r in rows if not r.get("refused") and r.get("anchors")]
    returns = [8, 9, 10, 12]

    def growth(r, q):
        g = next((x["implied_owner_earnings_growth"] for x in r.get("reverse_dcf") or []
                  if x["required_return_pct"] == q), None)
        return "" if g is None else f"{g * 100:.1f}%"

    def anchor(r, letter):
        a = next((a for a in r["anchors"] if a["anchor"].startswith(f"({letter})")), None)
        if not a or a.get("per_share") is None:
            return ""
        gap = a.get("price_vs_value_pct")
        return f"${a['per_share']:,.2f}" + ("" if gap is None else f" ({gap:+.1f}%)")

    def mid(r):
        return "" if r.get("midpoint_per_share") is None else f"${r['midpoint_per_share']:,.2f}"

    def base(r):
        return [r["ticker"], f"${r['price']:,.2f}", r.get("price_date") or "not given"]

    out = []
    if valued and name == "growth_priced_into_stock":
        out = ["Owner-earnings growth a year, for 10 years, that each price requires (reverse DCF), by "
               "required return; the last column is the midpoint value per share.", ""] + _table(
            ["ticker", "price", "price date"] + [f"at {q}%" for q in returns] + ["midpoint"],
            [base(r) + [growth(r, q) for q in returns] + [mid(r)] for r in valued])
    elif valued:
        out = ["Value per share on three anchors; in brackets, how far the price sits above (+) or below "
               "(-) that value.", ""] + _table(
            ["ticker", "price", "price date", "(a) bond-equivalent", "(b) two-stage DCF",
             "(c) DCF, latest year", "midpoint", "growth required at 10%"],
            [base(r) + [anchor(r, x) for x in "abc"] + [mid(r), growth(r, 10)] for r in valued])
    refused = [r for r in rows if r.get("refused")]
    if refused:
        out += [""] * bool(out) + ["Refused (no durable owner earnings to value):"] + [
            f"- {r['ticker']}: {r.get('refusal_reason')}" for r in refused]
    unpriced = [r for r in rows if not r.get("refused") and not r.get("anchors")]
    if unpriced:
        out += [""] * bool(out) + ["No value per share could be computed: " +
                                   ", ".join(r["ticker"] for r in unpriced) + "."]
    flags = [f"- {r['ticker']}: {f}" for r in rows if not r.get("refused") for f in r.get("flags") or []]
    return out + (["", "Flags:"] + flags if flags else [])


OMITTED = {
    "as_reported_financials": "XBRL tags, filing accession numbers and earlier years",
    "free_cash_flow_history": "XBRL tags, filing accession numbers and earlier years",
    "is_this_stock_undervalued": "yearly owner-earnings history, return on capital, enterprise value and "
                                 "the sensitivity table",
    "growth_priced_into_stock": "yearly owner-earnings history, return on capital, enterprise value and "
                                "the sensitivity table",
}


def run(name, args):
    key, single, _ = TOOLS[name]
    if args.get(key) is None:
        return single(args)

    seen, items = set(), []
    for raw in args[key]:
        k = _norm(raw)
        if k not in seen:
            seen.add(k)
            items.append(raw)
    shared = {k: v for k, v in args.items() if k != key and v is not None}
    compact = len(items) > FULL_UP_TO
    if compact and key == "tickers":
        wide = name == "as_reported_financials"
        default = COMPACT_YEARS if wide else COMPACT_YEARS_MAX
        most = COMPACT_YEARS if wide and len(items) > LONG_LIST else COMPACT_YEARS_MAX
        shared["years"] = min(int(shared.get("years") or default), most)
    if key == "companies":     # one yield for the whole list, fetched before the clock starts
        T._sec(lambda: T._bond(shared))

    deadline = time.monotonic() + BUDGET_S
    pool = ThreadPoolExecutor(max_workers=min(WORKERS, len(items)))
    futures = [pool.submit(_one, name, raw, shared, deadline) for raw in items]
    wait(futures, timeout=BUDGET_S)
    done = [f.result() if f.done() and not f.cancelled() else None for f in futures]
    pool.shutdown(wait=False, cancel_futures=True)

    results, errors, not_done, texts, inputs_used, note = [], [], [], [], None, None
    for raw, r in zip(items, done):
        if r is None:
            not_done.append(raw)
        elif r[0] == "error":
            errors.append({**_label(raw), "error": r[1]})
        else:
            s = r[2]
            if s.get("inputs"):
                inputs_used = inputs_used or {k: v for k, v in s["inputs"].items() if k != "price"}
                note = note or s.get("calibration_note")
            row = _compact(name, s) if compact else dict(s)
            if key == "companies":
                row["price"] = raw["price"]
                row["price_date"] = raw.get("price_date") or None
            results.append(row)
            texts.append(r[1] + (f"\n\nPrice date given: {raw['price_date']}."
                                 if key == "companies" and raw.get("price_date") else ""))

    out = {"detail": "compact" if compact else "full", "requested": len(items), "results": results,
           "errors": errors, "not_done": not_done}
    head = f"{len(results)} of {len(items)} answered"
    if errors:
        head += f", {len(errors)} with an error"
    if not_done:
        head += f", {len(not_done)} not reached in time"
    lines = [head + "."]
    if compact and results:
        out["omitted"] = OMITTED[name] + "; a call with 3 or fewer returns them"
        lines += [""] + _text(name, results)
        if key == "tickers":
            out["units"] = "the currency each company reports in; shares_diluted in shares"
            lines += ["", f"Most recent {shared['years']} fiscal years each. A blank cell: the filing "
                          "doesn't carry that line for that year."]
        if inputs_used:
            out["inputs"] = inputs_used
            out["calibration_note"] = note
            b = inputs_used["long_bond"]
            lines += ["", f"Same inputs for all: {b['pct']}% long bond ({b.get('date') or b['source']}), "
                          f"{inputs_used['growth_pct']}% growth, {inputs_used['hurdle_pct']}% required return, "
                          f"{inputs_used['terminal_pct']}% terminal growth. {note}"]
        lines += ["", f"Left out of these rows: {out['omitted']}."]
    elif texts:
        lines += ["", "\n\n---\n\n".join(texts)]
    if errors:
        lines += ["", "Errors:"] + [f"- {e.get('ticker')}: {e['error']}" for e in errors]
    if not_done:
        lines += ["", "Not done (out of time, nothing read for these): " +
                  ", ".join(str(_label(r).get("ticker")) for r in not_done) + "."]
    if compact or not texts:
        lines += ["", T.NOT_ADVICE]
    return "\n".join(lines), out, {"items": len(items), "not_done": len(not_done), "n_tickers": len(items)}
