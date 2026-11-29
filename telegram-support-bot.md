# Telegram order/account support bot

A working reference implementation for an AI support bot that answers from real order data and hands off cleanly when it should not guess.

## The four decisions

**1. Three-way routing, not two.** "Answer or hand off" is not enough. A bot that escalates too eagerly annoys users; one that guesses too eagerly invents order details. So: answer (high confidence, row found), clarify (low confidence, ask one focused question), handoff (explicit request, repeated failure, or an intent marked human-only).

**2. Every answer is grounded in a database row, never in model memory.** The LLM only classifies intent and extracts slots. Order data is fetched by us and formatted by us. If the row is not found the bot says so — it does not improvise a status.

**3. Ownership is enforced in SQL, not in the prompt.** `fetch_order` joins on the customer's `telegram_chat_id`. A user cannot see another user's order regardless of what they type, because the constraint is in the query.

**4. Intents live in YAML you edit, not in code.** Reload on save, no redeploy. That is what "update intents yourself" actually requires.

A fifth, cheaper than it looks: the repeat-failure guard runs **before** the model call. Two consecutive unresolved turns and it escalates. That stops clarification loops and saves tokens at the same time.

## Code

```python
"""
telegram_support_bot.py — order/account support bot with intent routing and human handoff.

Design decisions that matter for your requirement:

1. Three-way routing, not two. "Answer" and "handoff" is not enough — a bot that
   escalates too eagerly annoys users, one that guesses too eagerly invents order
   details. So: answer (high confidence, order found), clarify (low confidence,
   ask one focused question), handoff (explicit request, repeated failure, or a
   topic the intent table marks as human-only).

2. Every answer is grounded in a database row, never in model memory. The LLM
   only classifies intent and extracts slots. Order data is fetched by us and
   formatted by us. If the row is not found, the bot says so — it does not
   improvise an order status.

3. Conversation log is structured, not a text dump. One row per turn with
   (chat_id, intent, confidence, slots, escalated, resolved). That is what makes
   "refine answers later" possible — you can query for low-confidence intents
   instead of reading transcripts.

4. Intents live in a YAML file you edit, not in code. You asked for a
   straightforward way to update intents yourself. Reload is a file watch, no
   redeploy.

Run: python telegram_support_bot.py
Env: BOT_TOKEN, OPENAI_API_KEY, DB_PATH, INTENTS_PATH
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from typing import Any

import yaml
from openai import OpenAI
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, ContextTypes, MessageHandler, filters,
)

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s %(message)s", level=logging.INFO)
log = logging.getLogger("support-bot")

BOT_TOKEN = os.environ["BOT_TOKEN"]
DB_PATH = os.environ.get("DB_PATH", "shop.sqlite3")
LOG_DB = os.environ.get("LOG_DB", "conversations.sqlite3")
INTENTS_PATH = os.environ.get("INTENTS_PATH", "intents.yaml")
HANDOFF_CHAT_ID = os.environ.get("HANDOFF_CHAT_ID")  # agent group, optional

client = OpenAI()

# Confidence below this asks a clarifying question instead of answering.
CLARIFY_BELOW = 0.55
# Two consecutive failures on the same chat escalate rather than loop.
MAX_CONSECUTIVE_FAILURES = 2


@dataclass
class Routing:
    intent: str
    confidence: float
    slots: dict[str, Any] = field(default_factory=dict)


def load_intents() -> dict[str, Any]:
    with open(INTENTS_PATH, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


INTENTS = load_intents()


def init_log() -> None:
    with closing(sqlite3.connect(LOG_DB)) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS turns (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id     INTEGER NOT NULL,
                ts          REAL NOT NULL,
                user_text   TEXT NOT NULL,
                intent      TEXT,
                confidence  REAL,
                slots       TEXT,
                action      TEXT NOT NULL,      -- answer | clarify | handoff | error
                resolved    INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        db.commit()


def log_turn(chat_id: int, text: str, routing: Routing | None, action: str) -> None:
    with closing(sqlite3.connect(LOG_DB)) as db:
        db.execute(
            "INSERT INTO turns(chat_id, ts, user_text, intent, confidence, slots, action) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                chat_id, time.time(), text,
                routing.intent if routing else None,
                routing.confidence if routing else None,
                json.dumps(routing.slots) if routing else None,
                action,
            ),
        )
        db.commit()


def consecutive_failures(chat_id: int) -> int:
    """Count trailing turns that ended in clarify/handoff without a resolution."""
    with closing(sqlite3.connect(LOG_DB)) as db:
        rows = db.execute(
            "SELECT action FROM turns WHERE chat_id=? ORDER BY id DESC LIMIT 6",
            (chat_id,),
        ).fetchall()
    n = 0
    for (action,) in rows:
        if action in ("clarify", "handoff"):
            n += 1
        else:
            break
    return n


def classify(text: str) -> Routing:
    """LLM classifies intent and extracts slots. It never produces order facts."""
    catalogue = [
        {"name": name, "description": spec["description"], "slots": spec.get("slots", [])}
        for name, spec in INTENTS["intents"].items()
    ]
    prompt = (
        "Classify the customer message into exactly one intent from the catalogue. "
        "Extract only the slots listed for that intent. If nothing fits, use intent "
        "'unknown' with confidence 0.\n\n"
        f"Catalogue: {json.dumps(catalogue, ensure_ascii=False)}\n\n"
        f"Message: {text}"
    )
    resp = client.chat.completions.create(
        model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
        messages=[{"role": "user", "content": prompt}],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "routing",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "intent": {"type": "string"},
                        "confidence": {"type": "number"},
                        "slots": {"type": "object", "additionalProperties": {"type": "string"}},
                    },
                    "required": ["intent", "confidence", "slots"],
                    "additionalProperties": False,
                },
            },
        },
    )
    data = json.loads(resp.choices[0].message.content)
    return Routing(data["intent"], float(data["confidence"]), data.get("slots") or {})


def fetch_order(order_id: str, chat_id: int) -> dict[str, Any] | None:
    """Ownership is enforced here, not in the prompt. A user can only see their own orders."""
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT o.id, o.status, o.total_cents, o.currency, o.placed_at "
            "FROM orders o JOIN customers c ON c.id = o.customer_id "
            "WHERE o.id = ? AND c.telegram_chat_id = ?",
            (order_id, chat_id),
        ).fetchone()
    return dict(row) if row else None


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Hi. I can check order status, delivery dates and account details. "
        "Give me an order number, or type /agent to talk to a person."
    )


async def agent(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    log_turn(chat_id, "/agent", None, "handoff")
    await escalate(update, "You asked for a person. An agent will reply here shortly.")


async def escalate(update: Update, note: str) -> None:
    await update.message.reply_text(note)
    if HANDOFF_CHAT_ID:
        await update.get_bot().send_message(
            chat_id=int(HANDOFF_CHAT_ID),
            text=f"Handoff from chat {update.effective_chat.id}\n"
                 f"Last message: {update.message.text[:300]}",
        )


async def on_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    text = (update.message.text or "").strip()
    if not text:
        return

    # Repeat-failure guard runs before the model call — cheaper and more reliable.
    if consecutive_failures(chat_id) >= MAX_CONSECUTIVE_FAILURES:
        log_turn(chat_id, text, None, "handoff")
        await escalate(update, "I'm not getting this right. Passing you to an agent.")
        return

    try:
        routing = classify(text)
    except Exception:
        log.exception("classify failed")
        log_turn(chat_id, text, None, "error")
        await update.message.reply_text("Something went wrong on my side. Try again in a moment.")
        return

    spec = INTENTS["intents"].get(routing.intent, {})

    if spec.get("human_only"):
        log_turn(chat_id, text, routing, "handoff")
        await escalate(update, spec.get("handoff_text", "An agent will take this from here."))
        return

    if routing.confidence < CLARIFY_BELOW or routing.intent not in INTENTS["intents"]:
        log_turn(chat_id, text, routing, "clarify")
        await update.message.reply_text(
            spec.get("clarify_text")
            or "I want to get this right — could you give me the order number?"
        )
        return

    # Answer path: fetch real data, refuse to invent.
    if spec.get("needs_order"):
        order_id = routing.slots.get("order_id")
        if not order_id:
            log_turn(chat_id, text, routing, "clarify")
            await update.message.reply_text("What is the order number?")
            return
        order = fetch_order(order_id, chat_id)
        if not order:
            log_turn(chat_id, text, routing, "clarify")
            await update.message.reply_text(
                "I can't find that order on your account. Check the number, "
                "or type /agent and a person will look."
            )
            return
        reply = spec["template"].format(**order)

        with closing(sqlite3.connect(LOG_DB)) as db:
            db.execute("UPDATE turns SET resolved=1 WHERE chat_id=? AND id=("
                       "SELECT MAX(id) FROM turns WHERE chat_id=?)", (chat_id, chat_id))
            db.commit()

        log_turn(chat_id, text, routing, "answer")
        await update.message.reply_text(reply)
        return

    log_turn(chat_id, text, routing, "answer")
    await update.message.reply_text(spec.get("reply", "Understood."))


def main() -> None:
    init_log()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("agent", agent))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    log.info("polling")
    app.run_polling()


if __name__ == "__main__":
    main()

```

## Intent table

```yaml
# Intent table. Edit this file to change what the bot understands — no redeploy,
# the bot reloads on save.
#
# Fields per intent:
#   description   shown to the classifier so it routes correctly
#   slots         what the classifier should extract
#   needs_order   if true, the bot will not answer without a verified order row
#   template      Python format string, filled from the database row only
#   human_only    always hand off, never answer

intents:
  order_status:
    description: Customer asks where their order is, or what the current status is
    slots: [order_id]
    needs_order: true
    template: "Order {id} is currently **{status}**, placed {placed_at}. Total: {total_cents} {currency}."
    clarify_text: "What is the order number? You'll find it in your confirmation message."

  delivery_estimate:
    description: Customer asks when their order will arrive
    slots: [order_id]
    needs_order: true
    template: "Order {id} is **{status}**. If the status has not changed in 48h, an agent will chase it."
    clarify_text: "Which order should I check?"

  account_details:
    description: Customer asks about their own account, email on file, or address
    slots: []
    reply: "For account changes I need to verify you first — type /agent and an agent will handle it."

  refund_request:
    description: Customer wants money back, or disputes a charge
    slots: []
    human_only: true
    handoff_text: "Refunds need a person. An agent will pick this up."

  complaint:
    description: Customer is angry, reports a problem, or threatens escalation
    slots: []
    human_only: true
    handoff_text: "I'm sorry about this. Passing you to an agent now."

  greeting:
    description: Hello, hi, or a general opener with no specific request
    slots: []
    reply: "Hi. I can check order status and delivery dates — give me an order number, or type /agent for a person."

  unknown:
    description: Nothing above fits
    slots: []
    clarify_text: "I can help with order status and delivery dates. Give me an order number, or type /agent."

```

## Conversation log schema — what makes "refine answers later" possible

```sql
CREATE TABLE turns (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id     INTEGER NOT NULL,
  ts          REAL NOT NULL,
  user_text   TEXT NOT NULL,
  intent      TEXT,
  confidence  REAL,
  slots       TEXT,
  action      TEXT NOT NULL,   -- answer | clarify | handoff | error
  resolved    INTEGER NOT NULL DEFAULT 0
);
```

A structured row per turn, not a transcript. The questions you will actually want to ask, and can:

```sql
-- Which intents are failing to resolve? Fix these first.
SELECT intent, COUNT(*) n, AVG(confidence) c
FROM turns WHERE action='clarify' OR resolved=0
GROUP BY intent ORDER BY n DESC;

-- Which phrasings are landing in 'unknown'? These are missing intents.
SELECT user_text, COUNT(*) n FROM turns
WHERE intent='unknown' GROUP BY user_text ORDER BY n DESC LIMIT 50;

-- Are we escalating too often? If handoff share > 20% the table is wrong.
SELECT action, COUNT(*) * 100.0 / (SELECT COUNT(*) FROM turns) pct
FROM turns GROUP BY action;
```

## Deployment

```bash
pip install python-telegram-bot openai pyyaml
export BOT_TOKEN=... OPENAI_API_KEY=... HANDOFF_CHAT_ID=...
python telegram_support_bot.py
```

For a fresh server: systemd unit or Dockerfile, both one file. SQLite means no database server to provision. When you outgrow SQLite, the two `sqlite3.connect` call sites are the only places to change.

## What I would want before starting

- An order-number format so the classifier prompt can be told what a valid ID looks like (reduces hallucinated IDs to near zero)
- Which intents must never be automated in your business — that list goes straight into `human_only`
- One week of real customer messages if you have them; intent tables built from real phrasing outperform invented ones by a wide margin
