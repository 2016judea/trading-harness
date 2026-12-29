"""A watchlist in one call (connector/batch.py), and the empty-filings IndexError.
Offline, on test_connector's SEC and Treasury stubs."""
from __future__ import annotations

import io
import json
import threading
import time
import urllib.error

import pytest

from test_connector import HEALTHY, LOSS, TICKERS, offline, call, rpc, text  # noqa: F401  (puts api/ on the path)

import mcp  # noqa: E402
import sec_financials as sf
from connector import batch, tools

FILERS = ("as_reported_financials", "free_cash_flow_history")
PRICED = ("is_this_stock_undervalued", "growth_priced_into_stock")
P = {"HLTH": 20, "BRK-B": 35.5, "LOSS": 12}


@pytest.fixture(autouse=True)
def more_companies(monkeypatch, offline):  # noqa: F811
    """T03..T30 as healthy filers; NEWCO has facts but no annual figures (PSUS, 2026-12-29)."""
    t = {**TICKERS, **{str(i): {"cik_str": i + 1, "ticker": f"T{i:02d}", "title": f"Co {i}"}
                       for i in range(3, 31)},
         "90": {"cik_str": 900, "ticker": "NEWCO", "title": "New Listing"},
         "91": {"cik_str": 901, "ticker": "TRUST", "title": "Index Trust"}}
    pages = {sf.TICKERS: t, sf.FACTS.format(cik=2): LOSS, sf.FACTS.format(cik=900): {"facts": {"dei": {}, "us-gaap": {}}}}

    def get(url):
        if url == sf.FACTS.format(cik=901):
            raise sf.NoCompanyFacts("none")
        return pages.get(url, HEALTHY)
    monkeypatch.setattr(sf, "get", get)


def batch_args(name, tickers):
    if name in FILERS:
        return {"tickers": list(tickers)}
    return {"companies": [{"ticker": t, "price": P.get(t, 25), "price_date": "2026-12-28"} for t in tickers],
            "long_bond_pct": 5.0}


def single(name, t):
    return call(name, ticker=t, **({} if name in FILERS else {"price": P.get(t, 25), "long_bond_pct": 5.0}))


@pytest.mark.parametrize("name", FILERS + PRICED)
def test_three_or_fewer_carry_the_whole_single_result(name):
    r = call(name, **batch_args(name, ["HLTH", "BRK-B", "LOSS"]))
    s = r["structuredContent"]
    assert not r.get("isError") and s["detail"] == "full" and s["errors"] == s["not_done"] == []
    for row, t in zip(s["results"], ["HLTH", "BRK-B", "LOSS"]):
        one = single(name, t)
        if name in PRICED:
            assert (row.pop("price"), row.pop("price_date")) == (P[t], "2026-12-28")
        assert row == one["structuredContent"]
        assert text(one) in text(r)


@pytest.mark.parametrize("name", FILERS + PRICED)
def test_long_list_rows_equal_the_single_calls_and_are_compact(name):
    names = ["HLTH", "LOSS", "BRK-B"] + [f"T{i:02d}" for i in range(3, 25)]
    assert len(names) == tools.BATCH_CAP == 25
    r = call(name, **batch_args(name, names))
    s = r["structuredContent"]
    assert s["detail"] == "compact" and [x["ticker"] for x in s["results"]] == names
    years = {"as_reported_financials": 3, "free_cash_flow_history": 5}.get(name)
    for row in s["results"]:
        one = call(name, ticker=row["ticker"], **({"years": years} if years else {"price": row["price"], "long_bond_pct": 5.0}))
        for k, v in row.items():
            if k == "anchors":
                for a, b in zip(v, one["structuredContent"]["anchors"]):
                    assert a == {q: b[q] for q in a}
            elif k not in ("price", "price_date"):
                assert v == one["structuredContent"][k], k
    assert len(json.dumps(r)) < 25 * 2500
    assert "fewer" in text(r)


@pytest.mark.parametrize("name", FILERS + PRICED)
def test_one_bad_ticker_never_fails_the_list(name):
    r = call(name, **batch_args(name, ["HLTH", "ZZZZ", "NEWCO", "TRUST"]))
    s = r["structuredContent"]
    assert not r.get("isError")
    assert [x["ticker"] for x in s["results"]][0] == "HLTH"
    errs = {e["ticker"]: e["error"] for e in s["errors"]}
    assert "ZZZZ" in errs and "TRUST" in errs
    assert all("Something went wrong" not in e for e in errs.values())


@pytest.mark.parametrize("bad, words", [
    ({"ticker": "HLTH"}, "No share price"), ({"ticker": "HLTH", "price": 0}, "above 0"),
    ({"ticker": "HLTH", "price": True}, "above 0"), ({"ticker": "HLTH", "price": "20"}, "above 0"),
    ({"ticker": "", "price": 5}, "ticker"), ({"price": 5}, "ticker"), ("HLTH", "object"),
    ({"ticker": "HLTH", "price": 5, "price_date": "12/28/2026"}, "YYYY-MM-DD"),
    ({"ticker": "HLTH", "price": 5, "shares": 1}, "Unknown field")])
def test_a_bad_entry_is_its_own_error(bad, words):
    s = call("is_this_stock_undervalued", companies=[bad, {"ticker": "BRK-B", "price": 35.5}], long_bond_pct=5.0)["structuredContent"]
    assert [x["ticker"] for x in s["results"]] == ["BRK-B"]
    assert len(s["errors"]) == 1 and words in s["errors"][0]["error"]


def test_unexpected_exception_stays_on_its_ticker(monkeypatch, capsys):
    key, real, req = batch.TOOLS["free_cash_flow_history"]

    def boom(args):
        if args["ticker"] == "LOSS":
            raise IndexError("secret LOSS")
        return real(args)
    monkeypatch.setitem(batch.TOOLS, "free_cash_flow_history", (key, boom, req))
    s = call("free_cash_flow_history", tickers=["HLTH", "LOSS"])["structuredContent"]
    assert len(s["results"]) == 1 and s["errors"][0]["ticker"] == "LOSS"
    assert "secret" not in json.dumps(s) and "LOSS" not in capsys.readouterr().err


def test_out_of_time_goes_to_not_done_ready_to_resend(monkeypatch):
    key, real, req = batch.TOOLS["is_this_stock_undervalued"]
    gate = threading.Event()

    def slow(args):
        if args["ticker"] != "HLTH":
            gate.wait(5)
        return real(args)
    monkeypatch.setitem(batch.TOOLS, "is_this_stock_undervalued", (key, slow, req))
    monkeypatch.setattr(batch, "BUDGET_S", 0.4)
    sent = batch_args("is_this_stock_undervalued", ["HLTH"] + [f"T{i:02d}" for i in range(3, 12)])
    t0 = time.monotonic()
    out, s, info, err = tools.call("is_this_stock_undervalued", sent)
    took = time.monotonic() - t0
    gate.set()
    assert took < 2 and not err
    assert [x["ticker"] for x in s["results"]] == ["HLTH"]
    assert s["not_done"] == sent["companies"][1:]
    assert info["items"] == 10 and info["not_done"] == 9 and "Not done" in out


def test_no_bond_yield_refuses_the_list_once(monkeypatch):
    r = call("is_this_stock_undervalued", companies=[{"ticker": "HLTH", "price": 20}])   # Treasury is stubbed out
    assert r["isError"] and "bond" in text(r)


def test_one_or_the_other_and_repeats_and_cap():
    r = call("as_reported_financials", ticker="HLTH", tickers=["LOSS"])
    assert r["isError"] and "both" in text(r)
    for name in FILERS + PRICED:
        assert call(name)["isError"] and "'ticker' is required" in text(call(name))
    assert "'price' is required" in text(call("growth_priced_into_stock", ticker="HLTH"))
    s = call("as_reported_financials", tickers=["BRK.B", "brk-b", "HLTH"])["structuredContent"]
    assert s["requested"] == 2
    assert call("as_reported_financials", tickers=["HLTH"] * 26)["isError"]
    # An empty optional beside a complete single call is the single call.
    assert call("as_reported_financials", ticker="HLTH", tickers=None) == call("as_reported_financials", ticker="HLTH")


@pytest.mark.parametrize("n, asked, got", [(4, None, 3), (15, 10, 5), (16, 10, 3), (25, 2, 2)])
def test_years_shrink_as_the_list_grows(n, asked, got):
    s = call("as_reported_financials", tickers=[f"T{i:02d}" for i in range(3, 3 + n)],
             **({"years": asked} if asked else {}))["structuredContent"]
    assert [len(x["fiscal_years"]) for x in s["results"]] == [got] * n


def test_no_annual_figures_is_explained_not_an_index_error():
    for name in ("as_reported_financials", "free_cash_flow_history", "dividends_and_buybacks"):
        r = call(name, ticker="NEWCO")
        assert r["isError"] and "annual" in text(r)
    assert "new holding company" in text(call("as_reported_financials", ticker="NEWCO"))
    assert tools.call("as_reported_financials", {"ticker": "NEWCO"})[2]["err"] == "no_annual_figures"
    assert tools.call("as_reported_financials", {"ticker": "TRUST"})[2]["err"] == "no_company_facts"


def test_sec_404_on_company_facts_is_named(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("SEC_USER_AGENT", "test")

    def nope(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO())
    monkeypatch.setattr(sf.urllib.request, "urlopen", nope)
    with pytest.raises(sf.NoCompanyFacts):
        sf._fetch(sf.FACTS.format(cik=884394))
    with pytest.raises(urllib.error.HTTPError):
        sf._fetch(sf.TICKERS)


def test_sec_pulls_stay_under_ten_a_second_across_threads(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(sf, "_next_slot", 0.0)
    at = []
    ts = [threading.Thread(target=lambda: (sf._wait_for_slot(), at.append(time.monotonic()))) for _ in range(9)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert max(at) - min(at) >= 8 * sf.SEC_SPACING - 0.03
    assert 1 / sf.SEC_SPACING < 10


def test_log_carries_counts_and_never_a_ticker(monkeypatch):
    sent = []
    monkeypatch.delenv("TH_NO_ANALYTICS")

    class R:
        def read(self): return b""
    monkeypatch.setattr(mcp.urllib.request, "urlopen", lambda req, timeout=0: sent.append(req.data.decode()) or R())
    call("as_reported_financials", tickers=["HLTH", "LOSS", "ZZZZ"])
    call("as_reported_financials", ticker="HLTH")
    a, b = (json.loads(x)["properties"] for x in sent)
    assert (a["items"], a["not_done"]) == (3, 0) and b["items"] == 1
    assert not any(t in x for t in ("HLTH", "LOSS", "ZZZZ") for x in sent)


def test_descriptions_fit_the_client_limit():
    for t in rpc("tools/list")["result"]["tools"]:
        assert len(t["description"]) < 4096
    assert len(tools.SERVER_INSTRUCTIONS) < 4096
