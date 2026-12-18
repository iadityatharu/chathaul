"""Writes WhatsApp Business chat labels into the iPhone's Labels.sqlite (Core Data, like ChatStorage.sqlite).

Read from the owner's iPhone (WhatsApp Business 26.48, 97 labelled chats), 2026-12-16. Rows written this way were
accepted on that iPhone, 2026-12-18 (24 labels, 574 labelled chats); whether they reach linked devices is unverified:
* ZWASMBLABEL: one row per label. The user's own have ZTYPE 5, WhatsApp's lists (Unread, Groups, Favorites) 1 to 3.
* ZWASMBLABELEDENTITYPROXY: one row per labelled chat. ZENTITYKEY is the chat's Core Data URI,
  x-coredata://<Z_UUID of ChatStorage.sqlite>/WAChatSession/p<Z_PK>, ZCONTACTJID its ZCONTACTJID, ZPROXYID = Z_PK.
* Z_1PROXIES: which label is on which labelled chat. The "1" is the label entity's Z_ENT, "2" the proxy's.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterable

from .chatstorage import to_cocoa

LABELS = "Labels.sqlite"
OWN_LABEL = 5           # ZTYPE
CHAT = 1                # ZENTITYTYPE

_REQUIRED = {
    "Z_PRIMARYKEY": {"Z_ENT", "Z_NAME", "Z_MAX"},
    "ZWASMBLABEL": {"Z_PK", "Z_ENT", "Z_OPT", "ZCOLORID", "ZISACTIVE", "ZLABELID", "ZTYPE", "ZNAME"},
    "ZWASMBLABELEDENTITYPROXY": {"Z_PK", "Z_ENT", "Z_OPT", "ZENTITYTYPE", "ZPROXYID", "ZDATE", "ZCONTACTJID",
                                 "ZENTITYKEY"},
    "Z_1PROXIES": {"Z_1LABELS", "Z_2PROXIES"},
}


class LabelError(RuntimeError):
    pass


def _key(name: str | None) -> str:
    """Labels are the same if a person would read them the same. U+200E marks WhatsApp's own lists."""
    return " ".join((name or "").replace("‎", "").split()).casefold()


def _insert(conn: sqlite3.Connection, table: str, entity: str, values: dict) -> int:
    ent, top = conn.execute("SELECT Z_ENT, Z_MAX FROM Z_PRIMARYKEY WHERE Z_NAME=?", (entity,)).fetchone()
    highest = conn.execute(f"SELECT COALESCE(MAX(Z_PK), 0) FROM {table}").fetchone()[0]
    pk = max(top or 0, highest) + 1
    if table == "ZWASMBLABELEDENTITYPROXY":
        values = {**values, "ZPROXYID": pk}
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    row = {k: v for k, v in {"Z_PK": pk, "Z_ENT": ent, "Z_OPT": 1, **values}.items() if k in have}
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    conn.execute("UPDATE Z_PRIMARYKEY SET Z_MAX=? WHERE Z_NAME=?", (pk, entity))
    return pk


def _check_schema(conn: sqlite3.Connection) -> None:
    for table, cols in _REQUIRED.items():
        if cols - {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            raise LabelError("This version of WhatsApp Business stores labels in a way ChatHaul does not support")
    ents = dict(conn.execute("SELECT Z_NAME, Z_ENT FROM Z_PRIMARYKEY"))
    if (ents.get("WASMBLabel"), ents.get("WASMBLabeledEntityProxy")) != (1, 2):
        raise LabelError("This version of WhatsApp Business links labels to chats in a way ChatHaul does not support")


def merge(labels_db: str, chat_db: str, labels: Iterable[tuple[str, int | None, list[tuple[str, ...]]]]) -> dict:
    """Add labels, given as (name, colour, chats), where each chat is every JID it is known by.

    A label that exists by name is kept as it is, colour included, and only gets the chats it lacks. Nothing that is on
    the iPhone is removed or renamed. Returns counts only."""
    added = {"labels": 0, "assignments": 0, "unmatched": 0}
    chats = sqlite3.connect(f"file:{os.path.abspath(chat_db)}?mode=ro", uri=True)
    try:
        uuid = chats.execute("SELECT Z_UUID FROM Z_METADATA").fetchone()
        rows = chats.execute("SELECT Z_PK, ZCONTACTJID, ZCONTACTIDENTIFIER FROM ZWACHATSESSION "
                             "WHERE ZCONTACTJID IS NOT NULL").fetchall()
    finally:
        chats.close()
    if not uuid or not uuid[0]:
        raise LabelError("The chat database has no identity to link labels to")
    session = {jid: (pk, jid) for pk, jid, _ in rows}
    for pk, jid, other in rows:
        if other:
            session.setdefault(other, (pk, jid))

    conn = sqlite3.connect(labels_db)
    try:
        _check_schema(conn)
        own = {_key(n): pk for pk, n in conn.execute(
            "SELECT Z_PK, ZNAME FROM ZWASMBLABEL WHERE ZTYPE=? AND COALESCE(ZISACTIVE, 1)=1 ORDER BY Z_PK DESC",
            (OWN_LABEL,))}
        proxy = {jid: pk for jid, pk in conn.execute(
            "SELECT ZCONTACTJID, Z_PK FROM ZWASMBLABELEDENTITYPROXY WHERE ZENTITYTYPE=?", (CHAT,))}
        now = to_cocoa(int(time.time() * 1000))
        for name, color, members in labels:
            label = own.get(_key(name))
            if label is None:
                number = conn.execute("SELECT COALESCE(MAX(ZLABELID), 0) + 1 FROM ZWASMBLABEL").fetchone()[0]
                label = own[_key(name)] = _insert(conn, "ZWASMBLABEL", "WASMBLabel", {
                    "ZCOLORID": color or 0, "ZISACTIVE": 1, "ZISIMMUTABLE": 0, "ZLABELID": number, "ZORDERINDEX": 0,
                    "ZPREDEFINEDID": 0, "ZTYPE": OWN_LABEL, "ZNAME": name})
                added["labels"] += 1
            for jids in members:
                found = next((session[j] for j in jids if j in session), None)
                if not found:
                    added["unmatched"] += 1
                    continue
                pk, jid = found
                if jid not in proxy:
                    proxy[jid] = _insert(conn, "ZWASMBLABELEDENTITYPROXY", "WASMBLabeledEntityProxy", {
                        "ZENTITYTYPE": CHAT, "ZDATE": now, "ZCONTACTJID": jid,
                        "ZENTITYKEY": f"x-coredata://{uuid[0]}/WAChatSession/p{pk}"})
                added["assignments"] += conn.execute("INSERT OR IGNORE INTO Z_1PROXIES (Z_1LABELS, Z_2PROXIES) "
                                                     "VALUES (?, ?)", (label, proxy[jid])).rowcount
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
    finally:
        conn.close()
    return added


def check(labels_db: str, chat_db: str, before: str) -> list[str]:
    """Problems with a merged Labels.sqlite, as text without names. Empty means it may go to the iPhone."""
    conn = sqlite3.connect(f"file:{os.path.abspath(labels_db)}?mode=ro", uri=True)
    try:
        conn.execute("ATTACH ? AS chats", (os.path.abspath(chat_db),))
        conn.execute("ATTACH ? AS old", (os.path.abspath(before),))
        one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        bad = []
        if one("PRAGMA main.integrity_check") != "ok":
            bad.append("the label database is damaged")
        for what, sql in (
            ("labelled chats point to a missing chat", """SELECT COUNT(*) FROM main.ZWASMBLABELEDENTITYPROXY p
                WHERE ZENTITYTYPE=1 AND NOT EXISTS (SELECT 1 FROM old.ZWASMBLABELEDENTITYPROXY o WHERE o.Z_PK=p.Z_PK)
                AND NOT EXISTS (SELECT 1 FROM chats.ZWACHATSESSION s WHERE s.ZCONTACTJID=p.ZCONTACTJID
                AND p.ZENTITYKEY LIKE '%/p' || s.Z_PK)"""),
            ("label links lead nowhere", """SELECT COUNT(*) FROM main.Z_1PROXIES j
                WHERE NOT EXISTS (SELECT 1 FROM main.ZWASMBLABEL WHERE Z_PK=j.Z_1LABELS)
                OR NOT EXISTS (SELECT 1 FROM main.ZWASMBLABELEDENTITYPROXY WHERE Z_PK=j.Z_2PROXIES)"""),
            ("labels that were on the iPhone changed", """SELECT COUNT(*) FROM
                (SELECT Z_PK, ZNAME, ZCOLORID, ZTYPE FROM old.ZWASMBLABEL EXCEPT
                 SELECT Z_PK, ZNAME, ZCOLORID, ZTYPE FROM main.ZWASMBLABEL)"""),
            ("labelled chats that were on the iPhone are gone", """SELECT COUNT(*) FROM
                (SELECT Z_1LABELS, Z_2PROXIES FROM old.Z_1PROXIES EXCEPT
                 SELECT Z_1LABELS, Z_2PROXIES FROM main.Z_1PROXIES)"""),
        ):
            if n := one(sql):
                bad.append(f"{n} {what}")
        return bad
    finally:
        conn.close()
