"""household: finalization nudges and per-turn tool limits (fork A3).

From the fork's utils/runtime.py, unchanged: the announced-step and
empty-reply prompts, the consecutive-exec-failure limit and the guard
against list items nobody asked for. Applied by ``HouseholdNudgeHook``.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any

from loguru import logger

from nanobot.utils.runtime import is_blank_text

_MAX_CONSECUTIVE_EXEC_ERRORS = 3


# A final reply that only says what the model is about to do. A reply with no
# tool call ends the turn, so the sentence becomes the whole answer: on
# 2026-11-09 and 11-10 the morning greeting was delivered as "Let me get a
# forecast for low/high and rain." and "Let me get the weather.", with nothing
# looked up. The model is asked once to act or answer instead.
ANNOUNCED_STEP_PROMPT = (
    "[Your last reply ended by saying what you were about to do, with no tool "
    "call beside it, so that step has not been done by that reply. If it needs "
    "doing now, make the call now. If it is already done, or it is meant for "
    "later or waits on the person, reply with the final answer exactly as they "
    "should read it.]"
)

_ANNOUNCED_STEP_MAX_CHARS = 240
_ACTION_VERBS_EN = (
    "get|check|look|fetch|find|search|pull|grab|try|see|read|open|run|call|use|"
    "query|calculate|compute|write|create|make|send|set|turn|load|list|verify|"
    "confirm|review|inspect|retrieve|gather|figure"
)
_ACTION_VERBS_ES = (
    "buscar|revisar|consultar|ver|mirar|obtener|averiguar|leer|abrir|ejecutar|"
    "correr|chequear|comprobar|verificar|calcular|crear|escribir|enviar|mandar|"
    "preparar|traer|sacar|cargar|listar|probar|intentar|fijarme|pedir|armar"
)
_ANNOUNCED_STEP_RES = (
    re.compile(
        r"^(?:[a-z ]{0,20}[,:]\s+|ok(?:ay)?\s+|now\s+|next\s+|first\s+|so\s+)?"
        r"(?:let me|i'll|i will|i'm going to|i am going to|going to)\s+"
        r"(?:now\s+|also\s+|quickly\s+|first\s+)?(?:" + _ACTION_VERBS_EN + r")\b"
    ),
    re.compile(
        r"^(?:[a-z ]{0,20}[,:]\s+|ok\s+|ahora\s+|primero\s+|bueno\s+)?"
        r"(?:voy a|dejame|permiteme|vamos a|ahora voy a)\s+(?:" + _ACTION_VERBS_ES + r")\b"
    ),
)


# A promise about later, or one that waits on the person, is an answer: "I'll
# send you a message then", "once you confirm", "mañana a las 7". Nudging it
# would ask for the call now -- a second reminder, or a change a read-only plan
# step must not make.
_LATER_OR_CONDITIONAL_RE = re.compile(
    r"\b(?:then|later|tonight|tomorrow|tomorrow's|every|each|again|soon|"
    r"once|(?:when|if|after|until) (?:you|they|he|she|we)\b|at \d|in (?:a|an|\d+) (?:few )?(?:min|minute|hour|day|moment)|"
    r"confirm|go-ahead|approve|say (?:yes|so)|"
    r"luego|despues|mas tarde|esta noche|manana|cada|otra vez|de nuevo|pronto|"
    r"cuando|si (?:me|lo|la|vos|usted|queres|quieres|confirm)|a las \d|en (?:un|unos|\d+) |"
    r"confirm|aprob|autoriz)"
)


def announces_next_step(content: str | None) -> bool:
    """True when *content* is a short reply whose last sentence only announces
    an action ("Let me get the weather.", "Voy a buscar el pronóstico.").

    Narrow on purpose: a long reply, one that ends on a question, or one ending
    "let me know ..." is an answer, and asking again would cost a model call
    for nothing.
    """
    if is_blank_text(content):
        return False
    text = re.sub(r"[*_`]+", "", content).strip()
    if len(text) > _ANNOUNCED_STEP_MAX_CHARS or text.endswith("?"):
        return False
    sentences = [s.strip() for s in re.split(r"[.!\n…]+", text) if s.strip()]
    if not sentences:
        return False
    last = _fold(sentences[-1]).strip(" \t\"'*_-:,")
    if last.startswith("let me know") or _LATER_OR_CONDITIONAL_RE.search(last):
        return False
    return any(rx.search(last) for rx in _ANNOUNCED_STEP_RES)


EMPTY_REPLY_PROMPT = (
    "[Your last reply reached the person empty: you worked out what to do, "
    "but sent no tool call and no answer. If something needs doing, make the "
    "call now. Otherwise reply with the final answer exactly as they should "
    "read it, in their language.]"
)


def build_empty_reply_message() -> dict[str, str]:
    """Ask a model that thought but answered nothing to act or answer."""
    return {"role": "user", "content": EMPTY_REPLY_PROMPT}


def build_announced_step_message() -> dict[str, str]:
    """Ask the model to act on the step it announced, or answer."""
    return {"role": "user", "content": ANNOUNCED_STEP_PROMPT}



def repeated_exec_error(tool_name: str, counts: dict[str, int]) -> str | None:
    """Refuse further exec calls after consecutive exec failures in one turn.

    The streak is recorded by :func:`record_exec_outcome`. Once it reaches the
    threshold, every later exec call is refused so the model can answer with
    what it already knows; other tools keep working.
    """
    if tool_name != "exec":
        return None
    streak = counts.get("exec", 0)
    if streak < _MAX_CONSECUTIVE_EXEC_ERRORS:
        return None
    logger.warning(
        "Blocking exec after {} consecutive failures in this turn",
        streak,
    )
    return (
        "Error: exec failed several times in a row in this turn. "
        "Report the last error and answer with what you already know; "
        "do not keep trying shell workarounds."
    )


def record_exec_outcome(tool_name: str, failed: bool, counts: dict[str, int]) -> None:
    """Update the consecutive-exec-failure streak for this turn.

    A failure is what the runner treats as one (an exception, or a result
    starting with ``"Error"``). A command that exits non-zero comes back as
    output plus ``Exit code: N`` and is not a failure.
    """
    if tool_name != "exec":
        return
    if failed:
        counts["exec"] = counts.get("exec", 0) + 1
    else:
        counts["exec"] = 0


# --- items nobody asked for ---------------------------------------------------
#
# 10 Sep 2026, ornith-1.5:9b, asked "¿qué tareas tengo pendientes para hoy?".
# Unsure whether Home Assistant was answering, it tested the connection the way
# a developer would: HassListAddItem("test connectivity"), then
# HassListAddItem("connectivity probe", "[Read] Shopping List"). Neither landed
# only because it named lists that do not exist. The family's shopping list is
# not a scratch pad, and a read-only question must not leave writes behind.
#
# The rule is narrow on purpose: an item added to a list has to share a word
# with the conversation -- what anyone said, including Alfred's own earlier
# replies, so "agregá todo eso" after a recipe still works. It refuses the
# invented item, not the feature.
_LIST_ADD_TOOL_SUFFIXES = ("HassListAddItem", "todo_add_item")
_ITEM_WORD_RE = re.compile(r"\w{3,}", re.UNICODE)
_ITEM_STOPWORDS = frozenset((
    "the", "and", "for", "with", "con", "los", "las", "del", "una", "uno",
    "por", "que", "para", "mas", "sin",
))


def _fold(text: str) -> str:
    """Casefolded, without accents: "Jamón" and "jamon" are the same word."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def conversation_text(messages: list[dict[str, Any]]) -> str:
    """What was said in *messages*: user and assistant text, nothing else."""
    parts = []
    for message in messages or []:
        if message.get("role") not in ("user", "assistant"):
            continue
        content = message.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            # Text blocks only; a photo beside them is not something said.
            parts.extend(b["text"] for b in content
                         if isinstance(b, dict) and isinstance(b.get("text"), str))
    return "\n".join(parts)


def _mentioned(word: str, folded_conversation: str) -> bool:
    if word in folded_conversation:
        return True
    # Plurals and diminutives: "huevos" for a person who said "huevo",
    # "tomates" for "tomate". Only on long words, so a four-letter stem never
    # matches half the dictionary.
    return len(word) >= 6 and word[:-2] in folded_conversation


# A `message` call that only tells the person how it is going: text, to the
# chat the turn is in, nothing attached. Two or three of those keep somebody
# company through a long turn; on 2026-12-05 the Designer, unable to make an
# upload come out right, sent twenty ("Listo.", "Ya.", "Un momento.", then "."
# seven times) before the repetition guard ended the turn -- every one a push
# to the person's phone, and none of them doing anything. Past the limit a
# note is refused, not delivered, and the refusal says what to do instead.
MAX_PROGRESS_NOTES = 3
# Refused notes after the limit before the turn is ended as stuck.
PROGRESS_NOTES_BEFORE_STUCK = MAX_PROGRESS_NOTES + 3


def is_progress_note(tool_name: str, arguments: dict[str, Any]) -> bool:
    """A `message` with only text for the current chat: no file, no buttons,
    no other channel or chat (those reach somebody else, and are the work)."""
    if tool_name != "message":
        return False
    args = arguments or {}
    return not any(args.get(k) for k in ("media", "buttons", "channel", "chat_id"))


def progress_note_error(tool_name: str, arguments: dict[str, Any], counts: dict[str, int]) -> str | None:
    """Count this turn's progress notes; refuse the ones past the limit."""
    if not is_progress_note(tool_name, arguments):
        return None
    counts["notes"] = counts.get("notes", 0) + 1
    if counts["notes"] <= MAX_PROGRESS_NOTES:
        return None
    logger.warning("Refused progress note {} of the turn: {!r}", counts["notes"],
                   str((arguments or {}).get("content") or "")[:80])
    return (
        f"Error: not sent. You have already sent {MAX_PROGRESS_NOTES} progress messages "
        "in this turn and every one reached the person's phone. Send no more of them: "
        "make the call that does the next step, or end the turn with your final answer "
        "-- and if something is not working, say what in that answer."
    )


def duplicate_message_error(tool_name: str, arguments: dict[str, Any], sent: set[str]) -> str | None:
    """Refuse a message identical to one this turn already sent.

    A design turn ended by sending its closing message about twenty times,
    each one delivered, until the repeat guard cut it at the eighth identical
    call (2026-12-05). The same words twice in one turn are never news."""
    if tool_name != "message":
        return None
    args = arguments or {}
    text = " ".join(str(args.get("content") or "").split()).casefold()
    if not text:
        return None
    # The same words to another chat, or with another file, are another message.
    key = json.dumps([text, str(args.get("channel") or ""), str(args.get("chat_id") or ""),
                      sorted(map(str, args.get("media") or []))])
    if key not in sent:
        sent.add(key)
        return None
    logger.warning("Refused a repeated message in one turn: {!r}", text[:80])
    return (
        "Error: not sent. This exact message was already sent in this turn and reached "
        "the person. Do not send it again: if the work is done, end the turn now."
    )


def unrequested_list_item_error(
    tool_name: str,
    arguments: dict[str, Any],
    messages: list[dict[str, Any]],
) -> str | None:
    """Refuse adding a list item that shares no word with the conversation."""
    if not str(tool_name or "").endswith(_LIST_ADD_TOOL_SUFFIXES):
        return None
    item = str((arguments or {}).get("item") or (arguments or {}).get("summary") or "").strip()
    words = {w for w in _ITEM_WORD_RE.findall(_fold(item))} - _ITEM_STOPWORDS
    if not words:
        return None                         # "té", "sal": too short to judge
    conversation = _fold(conversation_text(messages))
    if any(_mentioned(w, conversation) for w in words):
        return None
    logger.warning("Refused list item nobody asked for: {} {!r}", tool_name, item[:80])
    return (
        f"Error: nobody in this conversation asked to add \"{item}\" to a list, so it "
        "was not added. Add only what the person named. To check that a list is "
        "reachable, read it -- never write a test item into the family's lists."
    )
