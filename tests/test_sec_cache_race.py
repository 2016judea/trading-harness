"""Concurrent fetches of one URL in one process must all succeed.

Before 2026-12-21 the cache wrote to "<key>.<pid>.tmp"; threads share a pid, so the
first os.replace moved the file and the others raised FileNotFoundError. That was
the live growth_priced_into_stock failure (PostHog, 2026-12-15 and 2026-12-20).
"""
import threading
import time

import sec_financials as S


def test_concurrent_get_same_url(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "CACHE", str(tmp_path))
    calls = []

    def fake_fetch(url):
        calls.append(url)
        time.sleep(0.05)
        return {"rows": list(range(20000))}

    monkeypatch.setattr(S, "_fetch", fake_fetch)
    errors, results = [], []

    def run():
        try:
            results.append(S.get("https://example.test/companyfacts/CIK1.json"))
        except Exception as e:  # pragma: no cover - the failure being guarded
            errors.append(type(e).__name__)

    threads = [threading.Thread(target=run) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(results) == 12 and all(r["rows"][-1] == 19999 for r in results)
    assert len(calls) == 1                       # one SEC pull, not twelve
    assert not list(tmp_path.glob("*.tmp"))      # no temp files left behind


def test_unwritable_cache_still_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "CACHE", str(tmp_path / "missing-dir"))
    monkeypatch.setattr(S, "_fetch", lambda url: {"ok": 1})
    assert S.get("https://example.test/x.json") == {"ok": 1}
