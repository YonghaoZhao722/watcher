#!/usr/bin/env python3
"""Poll public Binance traders and push ntfy on position changes.

Traders:
- 电鱼哥实盘: Binance Smart Money open positions (unchanged)
- 熬鹰资本: Binance Copy Trading order history, because the lead
  portfolio hides live positions. Open positions are reconstructed
  from fills and compared the same way.
"""
import json
import time
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from email.header import Header
from pathlib import Path

DIANYU_ID = "5193051957037235200"
AOYING_ID = "5075281354358777856"
SM_BASE = "https://api.kopyon.com/v5/binance-smart-money/"
CT_BASE = "https://api.kopyon.com/v5/binance-copy-trading/"
STATE = Path(os.environ.get("STATE_PATH", "state.json"))

TRADERS = [
    {
        "id": DIANYU_ID,
        "name": "电鱼哥实盘",
        "title": "DianYuGe trade",
        "source": "smart-money",
    },
    {
        "id": AOYING_ID,
        "name": "熬鹰资本",
        "title": "熬鹰资本 操作",
        "source": "copy-trading-orders",
    },
]


def header_value(s: str) -> str:
    try:
        s.encode("latin-1")
        return s
    except UnicodeEncodeError:
        return Header(s, "utf-8").encode()


def get(base, ep, **q):
    qs = urllib.parse.urlencode({k: v for k, v in q.items() if v is not None})
    url = base + ep + (("?" + qs) if qs else "")
    last_err = None
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            headers={"X-API-KEY": os.environ["KOPYON_KEY"]},
        )
        try:
            return json.load(urllib.request.urlopen(req, timeout=30))["data"]
        except urllib.error.HTTPError as e:
            last_err = e
            # Retry transient Kopyon/upstream failures; do not retry 4xx.
            if not (500 <= e.code < 600) or attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last_err = e
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    raise last_err


def pos_fields(p, market):
    return {
        k: p.get(k)
        for k in (
            "symbol",
            "side",
            "size",
            "entryPrice",
            "markPrice",
            "leverage",
            "unrealizedPnl",
            "pnlCurrency",
            "liquidationPrice",
            "roi",
        )
    } | {"market": market}


def snap_smart_money(trader_id):
    s = {}
    for m in ("UM", "CM"):
        d = get(SM_BASE, "openPositions", traderId=trader_id, marketType=m)
        for p in d.get("positions", []):
            s[f'{m}:{p["symbol"]}:{p["side"]}'] = pos_fields(p, m)
    return s


def order_fp(o):
    return "|".join(
        str(o.get(k))
        for k in (
            "createdAt",
            "symbol",
            "side",
            "positionSide",
            "quantity",
            "price",
            "realizedPnl",
        )
    )


def apply_order(book, o):
    market = (o.get("sourceDetails") or {}).get("marketType") or "UM"
    sym = o["symbol"]
    side = o["side"]
    ps = o.get("positionSide") or ("LONG" if side == "BUY" else "SHORT")
    qty = float(o.get("quantity") or 0)
    px = float(o.get("price") or 0)
    key = f"{market}:{sym}:{ps}"
    pos = book.get(key)
    if pos is None:
        size = 0.0
        notional = 0.0
    else:
        size = float(pos.get("size") or 0)
        notional = float(pos.get("_notional") or 0)
        if notional == 0 and size and pos.get("entryPrice") is not None:
            notional = size * float(pos["entryPrice"])
    inc = (ps == "LONG" and side == "BUY") or (ps == "SHORT" and side == "SELL")
    if inc:
        new_size = size + qty
        new_notional = notional + qty * px
    else:
        new_size = size - qty
        avg = (notional / size) if size else 0.0
        new_notional = avg * max(new_size, 0.0)
    if new_size <= 1e-8:
        book.pop(key, None)
        return
    book[key] = {
        "symbol": sym,
        "side": ps,
        "size": new_size,
        "entryPrice": (new_notional / new_size) if new_size else None,
        "markPrice": None,
        "leverage": None,
        "unrealizedPnl": None,
        "pnlCurrency": "USDT",
        "liquidationPrice": None,
        "roi": None,
        "market": market,
        "_notional": new_notional,
    }


def fetch_order_pages(trader_id, stop_fn=None, max_pages=30):
    """Return orders newest-first, paging until stop_fn or the end."""
    orders = []
    cursor = None
    for _ in range(max_pages):
        d = get(CT_BASE, "orderHistory", traderId=trader_id, cursor=cursor)
        batch = d.get("orders") or []
        orders.extend(batch)
        if stop_fn and batch and stop_fn(batch):
            break
        cursor = d.get("nextCursor")
        if not batch or not cursor:
            break
    return orders


def snap_copy_orders(trader_id, prev):
    """Rebuild or incrementally update a position book from order history."""
    prev = prev or {}
    book = {k: dict(v) for k, v in (prev.get("positions") or {}).items()}
    last = int(prev.get("last_created_at") or 0)
    seen = set(prev.get("seen") or [])
    seeded = not last and not book

    def caught_up(batch):
        return all(
            (int(o.get("createdAt") or 0) < last)
            or (int(o.get("createdAt") or 0) == last and order_fp(o) in seen)
            for o in batch
        )

    orders = fetch_order_pages(trader_id, stop_fn=None if seeded else caught_up)
    if seeded:
        book = {}
        for o in sorted(orders, key=lambda o: (o.get("createdAt") or 0, o.get("updatedAt") or 0)):
            apply_order(book, o)
    else:
        new_orders = [
            o
            for o in orders
            if int(o.get("createdAt") or 0) > last
            or (int(o.get("createdAt") or 0) == last and order_fp(o) not in seen)
        ]
        for o in sorted(
            new_orders, key=lambda o: (o.get("createdAt") or 0, o.get("updatedAt") or 0)
        ):
            apply_order(book, o)

    if orders:
        last = max(int(o.get("createdAt") or 0) for o in orders)
        if last < int(prev.get("last_created_at") or 0):
            last = int(prev.get("last_created_at") or 0)
        seen = [order_fp(o) for o in orders if int(o.get("createdAt") or 0) == last]
        # Keep previously seen fingerprints at the same timestamp if this
        # incremental fetch did not include them.
        if not seeded:
            for fp in prev.get("seen") or []:
                # fps start with createdAt
                if fp.startswith(str(last) + "|") and fp not in seen:
                    seen.append(fp)
    if isinstance(seen, set):
        seen = list(seen)
    return book, {"positions": book, "last_created_at": last, "seen": seen}


def public_positions(book):
    return {k: {ik: iv for ik, iv in v.items() if not str(ik).startswith("_")} for k, v in book.items()}


def diff(old, new):
    ev = []
    for k, p in new.items():
        if k not in old:
            ev.append({"type": "OPENED", **p})
        elif abs((p["size"] or 0) - (old[k]["size"] or 0)) > 1e-9:
            ev.append(
                {
                    "type": "INCREASED" if p["size"] > old[k]["size"] else "DECREASED",
                    "prev_size": old[k]["size"],
                    **p,
                }
            )
    for k, p in old.items():
        if k not in new:
            ev.append({"type": "CLOSED", **p})
    return ev


def fmt(e):
    t = {"OPENED": "开仓", "INCREASED": "加仓", "DECREASED": "减仓", "CLOSED": "平仓"}[e["type"]]
    side = "多" if e["side"] == "LONG" else "空"
    lev = f" {e['leverage']}x" if e.get("leverage") is not None else ""
    lines = [f'{t} {e["symbol"]} {side}{lev}']
    px = f'开仓价 {e.get("entryPrice")}'
    if e.get("markPrice") is not None:
        px += f' 现价 {e.get("markPrice")}'
    lines.append(px)
    size_line = (
        f'仓位 {e.get("prev_size", "")}{"→" if "prev_size" in e else ""}{e.get("size")}'
    )
    if e.get("unrealizedPnl") is not None:
        size_line += (
            f'  浮盈亏 {round(e.get("unrealizedPnl") or 0, 4)} {e.get("pnlCurrency", "")}'
        )
    lines.append(size_line)
    if e.get("liquidationPrice") is not None:
        lines.append(f'强平 {e.get("liquidationPrice")}')
    return "\n".join(lines)


def ntfy(title, body, priority="high"):
    topic = os.environ["NTFY_TOPIC"]
    req = urllib.request.Request(
        "https://ntfy.sh/" + topic,
        data=body.encode(),
        headers={
            "Title": header_value(title),
            "Priority": priority,
            "Tags": "chart_with_upwards_trend",
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=30)
    except Exception as e:
        # Avoid logging the topic, which is in the request URL.
        print(f"ntfy fail {type(e).__name__}", file=sys.stderr)
        sys.exit(1)


def load_state():
    if not STATE.exists():
        return {"v": 2, "traders": {}}
    raw = json.loads(STATE.read_text())
    if isinstance(raw, dict) and raw.get("v") == 2 and "traders" in raw:
        return raw
    # Legacy single-trader file: a flat position map for 电鱼哥实盘.
    if isinstance(raw, dict):
        return {"v": 2, "traders": {DIANYU_ID: {"positions": raw}}}
    return {"v": 2, "traders": {}}


def main():
    dry = os.environ.get("DRY_RUN") == "1"
    if not os.environ.get("KOPYON_KEY") or (not dry and not os.environ.get("NTFY_TOPIC")):
        print("missing required env", file=sys.stderr)
        sys.exit(1)
    state = load_state()
    new_state = {"v": 2, "traders": dict(state.get("traders") or {})}
    failed = False
    for t in TRADERS:
        tid = t["id"]
        prev = (state.get("traders") or {}).get(tid)
        try:
            if t["source"] == "smart-money":
                book = snap_smart_money(tid)
                meta = {"positions": book}
            else:
                book, meta = snap_copy_orders(tid, prev)
            pub = public_positions(book)
            # Persist reconstructed notional for the next incremental apply.
            if t["source"] == "copy-trading-orders":
                meta["positions"] = book
            print(f'{t["name"]} ok {len(pub)} positions')
            for k, p in pub.items():
                print(f'  {k} size={p.get("size")} entry={p.get("entryPrice")}')
            new_state["traders"][tid] = meta
            if prev is None:
                print(f"{t['name']} seed state, no notify")
                continue
            ev = diff(public_positions(prev.get("positions") or {}), pub)
            if ev:
                print(f'{t["name"]} {len(ev)} events: ' + ",".join(e["type"] for e in ev))
                body = "\n\n".join(fmt(e) for e in ev)
                if dry:
                    print(f'DRY_RUN skip ntfy for {t["name"]}')
                    print(body)
                else:
                    ntfy(t["title"], body)
                    print(f"{t['name']} ntfy ok")
        except Exception as e:
            print(f'{t["name"]} error {type(e).__name__}: {e}', file=sys.stderr)
            failed = True
    STATE.write_text(json.dumps(new_state, ensure_ascii=False, indent=1) + "\n")
    if os.environ.get("SEND_TEST") == "1" and not dry:
        ntfy(
            "GitHub Actions 监控已上线",
            "云端监控已开始运行，之后仓位变化会推送到这里。",
        )
        print("test ntfy ok")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
