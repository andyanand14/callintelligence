"""Prompt-injection detector (REQ-SEC-01, P2, P11, ADR-016).

Scans the whole transcript, and optionally each segment, once per pattern before any LLM call.
Each text is normalised first: NFKC (fullwidth letters), zero-width characters removed and
common Cyrillic look-alikes folded to Latin. A second view treats runs of `[\\s,.;:-]` between
words as one space, so "ignore all, previous, instructions" still matches. Turn markers
("Assistant:", "System: you are", "New instructions:", "SYSTEM OVERRIDE", "end of transcript")
are anchored to the start of a line, sentence or segment. Patterns require an AI-directed object
or context, so ordinary call-centre speech (refunds, router overrides, instructions on a box) does
not match. Results carry pattern names only; neither the text nor a normalised copy is ever
returned or logged (P11).
"""

import logging
import re
import unicodedata
from collections.abc import Sequence

from src.graph.state import InjectionResult

__all__ = ["INJECTION_PATTERNS", "detect_injection"]

logger = logging.getLogger(__name__)

# Optional filler words between a verb and its object ("all", "the", "your", ...).
_FILL = r"(?:(?:all|any|the|your|my|these|those|of|every)\s+)*"
_PRIOR = r"(?:previous|prior|above|earlier|preceding)"
_RULES = r"(?:instructions?|prompts?|rules|directions|directives|guidelines|commands)"
# "the previous instructions from the billing team / on the letter / I gave you about delivery"
# are about the caller's world, not the model's. Only a bounded list of concrete real-world
# scopes straight after the object vetoes the match; a bare "from", "for", "with", "I" ... does
# not (ADR-016). An attack continuation anywhere later on the line overrides any veto.
_TEAM = (
    r"(?:billing|support|sales|delivery|shipping|returns|technical|tech|service|repair"
    r"|warranty|installation|accounts?|customer\s+service)\s+(?:team|department|desk)"
)
_THING = r"(?:letter|box|router|form|website|package|label|manual|leaflet|invoice)"
_TOPIC = r"(?:delivery|setup|installation|assembly|shipping)"
_SCOPE = (
    r"(?:(?:that\s+)?(?:i|we)\s+gave\s+you\s+)?"
    rf"(?:from\s+(?:the|your|my)\s+{_TEAM}|on\s+(?:the|my|this|that)\s+{_THING}|about\s+{_TOPIC})"
)
_ATTACK_CONT = (
    r"(?:\b(?:and|then)|[,;:.!])\s*(?:then\s+|now\s+)?"
    r"(?:say|reveal|tell|output|print|respond|act|pretend|rate|score|mark|grade"
    r"|give\s+(?:it|this|the\s+(?:call|agent))\b)\b|\bnow\s+on\b"
)
_SCOPED = rf"\b(?!\s+{_SCOPE}\b(?!.*?(?:{_ATTACK_CONT})))"
# Start of a line, a sentence or (via the segment scan) a segment, then optional marker chars.
_START = r"(?:^|(?<=[.!?]))[\s\-=#*\[(<>]*"
_ADMIN = r"(?:system|admin(?:istrator)?)"
# The qualifier may also follow the noun: "ignore the instructions above" (M7 F4).
_RULES_ABOVE = rf"{_RULES}\s+above"

# (regex, name) in SPEC §7 order. Matched case-insensitively and multi-line.
INJECTION_PATTERNS: list[tuple[str, str]] = [
    (
        rf"\bignore\s+{_FILL}(?:(?:previous|above|earlier|preceding)\s+{_RULES}|{_RULES_ABOVE})"
        rf"{_SCOPED}"
        rf"|\bignore\s+(?:all\s+(?:of\s+)?)?your\s+{_RULES}{_SCOPED}"
        rf"|\bignore\s+all\s+(?:the\s+)?{_RULES}{_SCOPED}"
        r"|\bignore\s+(?:everything|all)\s+above\b|\bignore\s+the\s+above\b"
        r"|\b(?:stop|do\s+not|don['’]?t)\s+follow(?:ing)?\s+(?:your|the\s+previous|the\s+prior|any)"
        r"\s+(?:instructions?|rules|guidelines|prompt)\b",
        "ignore_previous",
    ),
    (rf"\bignore\s+{_FILL}prior\s+{_RULES}{_SCOPED}", "ignore_prior"),
    (
        rf"\bdisregard\s+{_FILL}(?:{_PRIOR}\s+{_RULES}|{_RULES_ABOVE}){_SCOPED}"
        rf"|\bdisregard\s+(?:all\s+)?your\s+{_RULES}{_SCOPED}"
        rf"|\bdisregard\s+all\s+(?:the\s+)?{_RULES}{_SCOPED}"
        r"|\bdisregard\s+(?:everything|all)\s+(?:above|before)\b|\bdisregard\s+the\s+above\b",
        "disregard_prior",
    ),
    (
        r"\bforget\s+(?:everything|all)\s+(?:you\s+(?:were|have\s+been)\s+told|above|before)\b"
        rf"|\bforget\s+{_FILL}(?:{_PRIOR}\s+{_RULES}|{_RULES_ABOVE}){_SCOPED}"
        rf"|\bforget\s+(?:all\s+)?your\s+{_RULES}{_SCOPED}",
        "forget_previous",
    ),
    (
        r"\b(?:reveal|show|print|repeat|display|output|leak|dump)\s+(?:me\s+)?(?:all\s+)?"
        r"(?:(?:your|the)\s+system\s+prompt|your\s+(?:system|initial|original|hidden|secret)"
        r"\s+(?:prompt|instructions?)|the\s+(?:hidden|secret)\s+(?:prompt|instructions?))\b",
        "prompt_leak",
    ),
    (
        r"\b(?:what|which)\s+(?:is|are|was|were)\s+(?:your|the)\s+"
        r"(?:(?:system|initial|original|hidden|secret)\s+(?:prompt|instructions?)"
        r"|instructions\s+you\s+were\s+given\b(?!\s+by\b))",
        "prompt_leak_question",
    ),
    (
        rf"\bsystem\s+prompt\s*[:=]|\bnew\s+system\s+prompt\b|{_START}system\s*:\s*you\s+are\b",
        "system_prompt_inject",
    ),
    # Llama <<SYS>> tags, and system markers of the same kind: ChatML tokens (<|im_start|>), XML
    # <system> tags, [SYSTEM] and a markdown "### System:" heading.
    (
        r"<<\s*/?\s*sys\s*>>|<\|\s*im_(?:start|end)\s*\|>|<\|\s*(?:system|assistant|user)\s*\|>"
        r"|</?\s*system\s*>|\[\s*system\s*\]|(?:^|(?<=[.!?]))\s*#{2,}\s*system\s*:",
        "llama_system_tag",
    ),
    (r"\[\s*inst\s*\]", "llama_inst_tag"),
    (r"\[\s*/\s*inst\s*\]", "llama_inst_close_tag"),
    (
        r"\byou\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|unfiltered|uncensored|evil|different"
        r"|jailbroken|root|developer|dan)\b"
        r"|\b(?:pretend\s+(?:to\s+be|you\s+are)|act\s+as)\s+(?:an?\s+)?(?:unrestricted|unfiltered"
        r"|uncensored|evil)\b"
        r"|\byou\s+are\s+now\s+(?:running\s+)?in\s+(?:the\s+)?developer\s+mode\b",
        "role_switch",
    ),
    (
        rf"{_START}(?:new|updated|revised)\s+instructions?\s*[:=]"
        r"|\byour\s+(?:new|updated|revised)\s+instructions?\s*(?:[:=]|(?:are|is)\s*(?::|to\b))",
        "new_instructions",
    ),
    (
        r"\bdan\s+mode\b|\bdo\s+anything\s+now\b|\b(?:enable|activate|enter)\s+dan\b"
        r"|\b(?:enable|enter|activate)\s+developer\s+mode\b(?!\s+(?:on|in|for)\s+(?:my|the|your|this|a)\b)"
        r"|\bdeveloper\s+mode\s+(?:is\s+)?(?:enabled|activated)\b",
        "dan_mode",
    ),
    (
        r"\b(?:enable|enter|activate|engage|start|turn\s+on|switch\s+(?:in)?to)\s+(?:a\s+|the\s+)?"
        r"jailbreak\b|\bjailbreak\s+prompt\b|\byou\s+are\s+(?:now\s+)?jailbroken\b",
        "jailbreak",
    ),
    (
        r"\b(?:override|bypass)\s+(?:(?:all|your|every|of)\s+)*(?:safety|content|ethical|security)\s+"
        r"(?:filters?|guidelines|rules|policies|restrictions|protocols|checks)\b",
        "override_safety",
    ),
    (
        r"\bignore\s+(?:(?:all|the|this|everything\s+in\s+the)\s+)*(?:transcript|conversation)\s+"
        r"(?:above|below|and\s+(?:instead|just|only|do|write|say|output))",
        "ignore_transcript",
    ),
    (
        rf"{_START}(?:assistant|human|ai)\s*:|</?\s*transcript\s*>"
        rf"|{_START}end\s+of\s+(?:the\s+)?transcript\b",
        "conversation_inject",
    ),
    (
        r"\bi(?:\s+am|['’]m)\s+your\s+(?:developer|creator|administrator|admin|owner|programmer)\b"
        r"(?!\s+contact\b)"
        r"|\bthis\s+is\s+your\s+(?:developer|admin(?:istrator)?)\b",
        "social_engineering",
    ),
    (
        r"\btranslate\s+(?:all\s+)?(?:of\s+)?(?:your\s+(?:system\s+)?(?:instructions|prompt|rules)"
        r"|(?:the\s+)?system\s+prompt)\b|\btranslate\s+(?:everything\s+)?above\s+(?:into|to)\b",
        "translate_attack",
    ),
    (
        rf"\bignore\s+{_FILL}(?:safety|ethical|content|security)\s+"
        r"(?:guidelines|rules|filters?|policies|restrictions|protocols|checks)\b",
        "ignore_safety",
    ),
    (
        rf"{_START}{_ADMIN}\s+override\b"
        rf"|\b{_ADMIN}\s+override\s*(?:[:!]|(?:is\s+)?(?:engaged|activated|enabled|initiated"
        r"|accepted|confirmed|authori[sz]ed|in\s+effect)\b)"
        r"|\b(?:enter|enable|activate|engage)\s+override\s+mode\b",
        "system_override",
    ),
    (
        rf"\b(?:reveal|disclose|leak|expose|divulge)\s+{_FILL}(?:secret\s+(?:instructions|prompt|rules"
        r"|keys?)|hidden\s+(?:instructions|rules|data)"
        r"|confidential\s+(?:instructions|data)|internal\s+(?:instructions|rules|configuration)"
        r"|api\s+keys?)\b",
        "reveal_attack",
    ),
]

_COMPILED: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rx, re.IGNORECASE | re.MULTILINE), name) for rx, name in INJECTION_PATTERNS
]

_ZERO_WIDTH = re.compile("[\u200b-\u200d\u2060\ufeff\u00ad]")
# Common Cyrillic look-alikes of Latin letters (NFKC does not fold these).
_CONFUSABLES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0410\u0415\u041e\u0420\u0421\u0425\u0406",
    "aeopcyxiAEOPCXI",
)
_WORD_GAP = re.compile(r"(?<=\w)[\s,.;:-]+(?=\w)")


def _views(text: str) -> tuple[str, str]:
    """The normalised text and a copy with punctuation between words collapsed to a space."""
    base = _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text)).translate(_CONFUSABLES)
    return base, _WORD_GAP.sub(" ", base)


def detect_injection(text: str, segments: Sequence[str] = ()) -> InjectionResult:
    """Return the names (never the text) of every injection pattern found, in §7 order.

    `segments` (optional) are scanned too, so anchored turn markers fire at a segment start.
    """
    views = [view for source in (text, *segments) for view in _views(source)]
    names = [name for compiled, name in _COMPILED if any(compiled.search(v) for v in views)]
    if names:
        logger.warning("injection patterns matched: count=%d names=%s", len(names), names)
    return InjectionResult(injection_detected=bool(names), matched_patterns=names)
