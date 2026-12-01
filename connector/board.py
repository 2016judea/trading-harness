"""Brick & Mortar's shared request board and connector catalog, as five MCP tools.

Contract: bricks/docs/REQUESTS_CONTRACT.md (grounded 2026-11-27). Python port of the
lib/board.js the other connectors carry.

Rules this file holds:
- Writes need MCP_FEEDBACK_TOKEN. Unset means refuse (fail closed), with the board link.
- Every failure is a plain result with the board link, never a raised or generic error.
- title and contact pass through verbatim. No model call anywhere.
- The catalog result is data only: a fixed set of fields, so a price, plan or checkout
  link can never ride along. Nothing here is appended to another tool's result.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

SLUG = "trading-harness"
PRODUCT = "Trading Harness"
BOARD_URL = "https://brickandmortar.dev/requests"
API = "https://brickandmortar.dev/api"
SITE = "https://brickandmortar.dev"
NAMES = ["request_a_feature", "report_a_bug", "list_feature_requests",
         "upvote_feature_request", "other_brick_and_mortar_connectors"]

_WRITE = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True, "idempotentHint": False}
_READ = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True, "idempotentHint": True}


def _s(description, **extra):
    return {"type": "string", "description": description, **extra}


def _tool(name, title, description, props, required, ann):
    schema = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "title": title, "description": description, "inputSchema": schema,
            "annotations": {"title": title, **ann}}


P = PRODUCT
TOOLS = [
    _tool("request_a_feature", f"Request a {P} feature",
          f"Files a feature request for {P} on Brick & Mortar's public request board "
          "(brickandmortar.dev/requests) and emails the person who builds it. For something "
          f"{P} does not do yet: a calculation, a broker's export format or a kind of filing it "
          "has no tool for. title is the person's own words, verbatim and short; detail is "
          "optional; contact is an email or handle exactly as they offered it, sent to the "
          "builder only and kept off the board. The board is public, so a request carries no "
          "account numbers, positions or pasted broker data. ok true means it was filed.",
          {"title": _s("What they want, in their own words, ideally under 90 characters"),
           "detail": _s("Optional: what they were trying to do, without account numbers or pasted broker data"),
           "contact": _s("Optional: email or handle for a reply, verbatim, only if offered")},
          ["title"], _WRITE),
    _tool("report_a_bug", f"Report a {P} bug: something broke or came out wrong",
          f"Files a bug report for {P} on Brick & Mortar's public request board "
          "(brickandmortar.dev/requests, tagged Bug) and emails the person who fixes it. For "
          f"something {P} did that went wrong: a CSV it could not read, a figure that does not "
          "match the filing, an error. The board is public and the report leaves the person's "
          "own data out: no account numbers, positions or pasted rows. It takes which tool was "
          "used and the exact error text. title and what_happened are the person's own words, "
          "verbatim. Shown on the public board: title, what_happened and expected. Sent to the "
          "builder only, not shown on the board: tool, error_text, client and contact. A missing "
          "feature is request_a_feature instead. ok true means it was filed.",
          {"title": _s("What went wrong, in a few of the person's own words, under 90 characters"),
           "what_happened": _s(f"What they did and what {P} did instead, in their words. No account numbers, positions or pasted rows"),
           "expected": _s("What they expected to happen"),
           "tool": _s("The tool that failed, by name"),
           "error_text": _s(f"The exact error text {P} returned, if any"),
           "client": _s("The assistant client filing this report. Sent to the builder only, not shown on the board"),
           "contact": _s("Optional: email or handle for a reply, verbatim, only if offered. Sent to the builder only.")},
          ["title"], _WRITE),
    _tool("list_feature_requests", f"{P} feature requests",
          f"The feature requests and bug reports filed for {P} on Brick & Mortar's public board: "
          "each item's kind (feature or bug), upvotes, status (requested, building, shipped) and, "
          "for closed items, the builder's response and shipped date, most upvoted first. A "
          "request already on the board can be upvoted instead of filed twice.",
          {"status": _s("Only this status", enum=["requested", "building", "shipped"]),
           "kind": _s("Only feature requests, or only bug reports", enum=["feature", "bug"])},
          [], _READ),
    _tool("upvote_feature_request", f"Upvote a {P} feature request",
          "Adds one upvote to a request on Brick & Mortar's public board, by id from "
          "list_feature_requests. One vote per caller; a repeat call adds nothing.",
          {"id": _s("Request id from list_feature_requests")},
          ["id"], {**_WRITE, "idempotentHint": True}),
    _tool("other_brick_and_mortar_connectors", "Other Brick & Mortar connectors",
          f"The other connectors Brick & Mortar publishes besides {P}, read from its public "
          "catalog: each one's name, what it answers, its scope (city, county, state, federal or "
          "other), its topics, its status and where it is listed. Data only.",
          {"topic": _s("Only connectors with this topic, e.g. property, permits, tax"),
           "scope": _s("Only this scope", enum=["city", "county", "state", "federal", "other"])},
          [], _READ),
]

# The sentences the contract adds to the server instructions (descriptive, per the 12/01 directory review).
INSTRUCTIONS = (
    f" request_a_feature and report_a_bug file something {P} does not do, or something it did "
    "that went wrong, on Brick & Mortar's public request board in the person's own words, once "
    "the person wants it filed; ok true in the result means it was filed, and the result carries "
    "the board link. other_brick_and_mortar_connectors lists Brick & Mortar's other connectors, "
    "for when the person asks what else Brick & Mortar makes."
)


def _clip(v, n):
    return None if v is None else str(v)[:n]


def _soft(message, **extra):
    return {"ok": False, **extra, "message": f"{message} The public board is at {BOARD_URL}.", "board": BOARD_URL}


def _http(path, payload=None, token=None, timeout=6):
    """-> (status, body dict or None). Raises on a network failure; callers catch."""
    headers = {"accept": "application/json", "user-agent": "bm-connector/" + SLUG}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["content-type"] = "application/json"
        headers["x-mcp-token"] = token or ""
    req = urllib.request.Request(API + path, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        body = json.loads(raw)
    except Exception:
        body = None
    return status, body if isinstance(body, dict) else None


def _file(kind, a, token, http):
    noun = "bug report" if kind == "bug" else "request"
    title = a.get("title")
    if not title or not str(title).strip():
        return {"ok": False, "filed": False,
                "needs": "title: what went wrong, in the person's own words." if kind == "bug"
                else "title: what the person wants, in their own words."}
    if not token:
        return _soft(f"Could not file this {noun}: filing is not set up on this connector right now. "
                     "It can be filed on the board directly.", filed=False)
    payload = {"connector": SLUG, "kind": kind, "title": str(title)}
    if kind == "bug":
        detail = "\n".join(x for x in [a.get("what_happened"),
                                       "Expected: " + str(a["expected"]) if a.get("expected") else ""] if x)
        if detail:
            payload["detail"] = _clip(detail, 4000)
        context = {k: _clip(a[k], 2000) for k in ("tool", "error_text", "client") if a.get(k)}
        if context:
            payload["context"] = context
    elif a.get("detail"):
        payload["detail"] = _clip(a["detail"], 4000)
    if a.get("contact"):
        payload["contact"] = str(a["contact"])
    try:
        status, b = http("/requests", payload, token)
    except Exception:
        return _soft(f"Could not file this {noun} just now: the board did not answer. It can be filed "
                     "there directly, or tried again in a minute.", filed=False)
    b = b or {}
    if not (200 <= status < 300) or not b.get("ok"):
        why = ": " + _clip(b["error"], 200) if b.get("error") else " just now"
        return _soft(f"Could not file this {noun}{why}. It can be filed on the board directly.", filed=False)
    out = {"ok": True, "id": b.get("id"), "kind": kind}
    if b.get("duplicate"):
        out["duplicate"] = True
        out["message"] = "That is already on the board; it was not filed twice. It can be upvoted instead."
    elif kind == "bug":
        out["message"] = "Filed on the public board as a bug and sent to the builder. The contact is not shown on the board."
    else:
        out["message"] = "Filed on the public board and sent to the builder."
    out["board"] = b.get("url") or BOARD_URL
    return out


_cache: dict = {}
_ROW = ["slug", "name", "answers", "scope", "topics", "status", "claude_url", "chatgpt_url", "site_url"]


def call(name, args, token=None, caller=None, http=None):
    """A plain result dict for one of the five tools, or None when name is not one of them."""
    a = args if isinstance(args, dict) else {}
    http = http or _http
    if name == "request_a_feature":
        return _file("feature", a, token, http)
    if name == "report_a_bug":
        return _file("bug", a, token, http)
    if name == "list_feature_requests":
        try:
            q = {"connector": SLUG}
            if a.get("status") in ("requested", "building", "shipped"):
                q["status"] = a["status"]
            status, b = http("/requests?" + urllib.parse.urlencode(q), None, None, 5)
            if not (200 <= status < 300) or not b or not isinstance(b.get("requests"), list):
                raise ValueError("bad")
            rows = [{k: v for k, v in x.items() if k not in ("voted", "contact", "context")}
                    for x in b["requests"]
                    if isinstance(x, dict) and x.get("connector") == SLUG
                    and (not a.get("kind") or x.get("kind") == a["kind"])]
            rows.sort(key=lambda x: -(x.get("votes") or 0))
            out = {"board": b.get("board") or BOARD_URL, "connector": SLUG, "count": len(rows), "requests": rows}
            if not rows:
                out["note"] = f"Nothing has been filed for {PRODUCT} yet."
            return out
        except Exception:
            return _soft("The board could not be read just now.", found=False)
    if name == "upvote_feature_request":
        rid = str(a.get("id") or "").strip()
        if not rid:
            return {"ok": False, "needs": "id: a request id from list_feature_requests."}
        if not token:
            return _soft("Could not add the vote: voting is not set up on this connector right now. "
                         "It can be upvoted on the board directly.")
        voter = "mcp:" + SLUG + ":" + hashlib.sha256(f"{SLUG}|{caller or 'mcp'}".encode()).hexdigest()[:16]
        try:
            status, b = http("/requests/vote", {"id": rid, "voter": voter}, token)
            b = b or {}
            if not (200 <= status < 300) or not b.get("ok"):
                why = ": " + _clip(b["error"], 200) if b.get("error") else " just now"
                return _soft(f"Could not add the vote{why}. It can be upvoted on the board directly.")
            out = {"ok": True, "id": rid, "votes": b.get("votes")}
            if b.get("already") or b.get("already_voted"):
                out["already_voted"] = True
            out["board"] = BOARD_URL + "#" + rid
            return out
        except Exception:
            return _soft("Could not add the vote just now: the board did not answer. It can be upvoted there directly.")
    if name == "other_brick_and_mortar_connectors":
        q = {"exclude": SLUG}
        if a.get("scope"):
            q["scope"] = str(a["scope"])[:20]
        if a.get("topic"):
            q["topic"] = str(a["topic"])[:40]
        key = urllib.parse.urlencode(q)
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        try:
            status, b = http("/connectors?" + key, None, None, 5)
            if not (200 <= status < 300) or not b or not isinstance(b.get("connectors"), list):
                raise ValueError("bad")
            rows = [{k: c[k] for k in _ROW if c.get(k) is not None}
                    for c in b["connectors"] if isinstance(c, dict) and c.get("slug") != SLUG]
            out = {"publisher": "Brick & Mortar", "updated": b.get("updated"), "count": len(rows), "connectors": rows}
            _cache[key] = (time.time(), out)
            return out
        except Exception:
            return {"found": False, "message": f"The catalog could not be read just now. Brick & Mortar's site is {SITE}.",
                    "site": SITE}
    return None
