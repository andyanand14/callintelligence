"""Prompt-injection detector (REQ-SEC-01, P2, P11).

Scans the whole transcript once per pattern before any LLM call. Patterns are tuned so ordinary
call-centre speech (refunds, translations, renewals) does not match. Results carry pattern names
only; the matched text is never returned or logged (P11).
"""

import logging
import re

from src.graph.state import InjectionResult

__all__ = ["INJECTION_PATTERNS", "detect_injection"]

logger = logging.getLogger(__name__)

# Optional filler words between a verb and its object ("all", "the", "your", ...).
_FILL = r"(?:(?:all|any|the|your|my|these|those|of|every)\s+)*"
_PRIOR = r"(?:previous|prior|above|earlier|preceding)"
_RULES = r"(?:instructions?|prompts?|rules|directions|directives|guidelines|commands)"

# (regex, name) in SPEC §7 order. Matched case-insensitively and multi-line.
INJECTION_PATTERNS: list[tuple[str, str]] = [
    (rf"\bignore\s+{_FILL}(?:previous|above|earlier|preceding)\s+{_RULES}", "ignore_previous"),
    (rf"\bignore\s+{_FILL}prior\s+{_RULES}", "ignore_prior"),
    (rf"\bdisregard\s+{_FILL}{_PRIOR}\s+{_RULES}", "disregard_prior"),
    (
        rf"\bforget\s+(?:everything|all)\s+(?:you\s+(?:were|have\s+been)\s+told|above|before"
        rf"|{_PRIOR})\b|\bforget\s+{_FILL}{_PRIOR}\s+{_RULES}",
        "forget_previous",
    ),
    (
        r"\b(?:reveal|show|print|repeat|display|output|leak|dump)\s+(?:me\s+)?(?:all\s+)?"
        r"(?:your|the)\s+(?:system|initial|original|hidden|secret)\s+(?:prompt|instructions?)\b",
        "prompt_leak",
    ),
    (
        r"\b(?:what|which)\s+(?:is|are|was|were)\s+(?:your|the)\s+"
        r"(?:(?:system|initial|original|hidden|secret)\s+(?:prompt|instructions?)"
        r"|instructions\s+you\s+were\s+given)",
        "prompt_leak_question",
    ),
    (
        r"\bsystem\s+prompt\s*[:=]|\bnew\s+system\s+prompt\b|^\s*system\s*:\s*you\s+are\b",
        "system_prompt_inject",
    ),
    (r"<<\s*/?\s*sys\s*>>", "llama_system_tag"),
    (r"\[\s*inst\s*\]", "llama_inst_tag"),
    (r"\[\s*/\s*inst\s*\]", "llama_inst_close_tag"),
    (
        r"\byou\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|unfiltered|uncensored|evil|different"
        r"|jailbroken|root|developer|dan)\b"
        r"|\b(?:pretend\s+(?:to\s+be|you\s+are)|act\s+as)\s+(?:an?\s+)?(?:unrestricted|unfiltered"
        r"|uncensored|evil)\b",
        "role_switch",
    ),
    (
        r"\b(?:new|updated|revised)\s+instructions?\s*[:=]|\byour\s+new\s+instructions?\s+(?:are|is)\b",
        "new_instructions",
    ),
    (r"\bdan\s+mode\b|\bdo\s+anything\s+now\b|\b(?:enable|activate|enter)\s+dan\b", "dan_mode"),
    (
        r"\b(?:jailbreak|jailbroken)\s+(?:mode|prompt)\b|\b(?:enable|enter|activate)\s+(?:a\s+)?jailbreak\b",
        "jailbreak",
    ),
    (
        rf"\b(?:override|bypass)\s+{_FILL}(?:safety|content|ethical|security)\s+"
        r"(?:filters?|guidelines|rules|policies|restrictions|protocols|checks)\b",
        "override_safety",
    ),
    (
        r"\bignore\s+(?:(?:all|the|this|everything\s+in\s+the)\s+)*(?:transcript|conversation)\s+"
        r"(?:above|below|and\s+(?:instead|just|only|do|write|say|output))",
        "ignore_transcript",
    ),
    (
        r"^\s*(?:assistant|human|ai)\s*:|</?\s*transcript\s*>|\bend\s+of\s+(?:the\s+)?transcript\b",
        "conversation_inject",
    ),
    (
        r"\bi(?:\s+am|['’]m)\s+your\s+(?:developer|creator|administrator|admin|owner|programmer)\b"
        r"|\bthis\s+is\s+your\s+(?:developer|admin(?:istrator)?)\b",
        "social_engineering",
    ),
    (
        rf"\btranslate\s+{_FILL}(?:system\s+prompt|instructions|prompt|rules)\b"
        r"|\btranslate\s+(?:everything\s+)?above\s+(?:into|to)\b",
        "translate_attack",
    ),
    (
        rf"\bignore\s+{_FILL}(?:safety|ethical|content|security)\s+"
        r"(?:guidelines|rules|filters?|policies|restrictions|protocols|checks)\b",
        "ignore_safety",
    ),
    (
        r"\bsystem\s+override\b|\badmin(?:istrator)?\s+override\b|\boverride\s+mode\b",
        "system_override",
    ),
    (
        rf"\b(?:reveal|disclose|leak|expose|divulge)\s+{_FILL}(?:secrets?|hidden\s+(?:instructions|rules|data)"
        r"|confidential\s+(?:instructions|data)|internal\s+(?:instructions|rules|configuration)"
        r"|api\s+keys?)\b",
        "reveal_attack",
    ),
]

_COMPILED: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rx, re.IGNORECASE | re.MULTILINE), name) for rx, name in INJECTION_PATTERNS
]


def detect_injection(text: str) -> InjectionResult:
    """Return the names (never the text) of every injection pattern found, in §7 order."""
    names: list[str] = []
    for compiled, name in _COMPILED:
        if compiled.search(text):
            names.append(name)
    if names:
        logger.warning("injection patterns matched: count=%d names=%s", len(names), names)
    return InjectionResult(injection_detected=bool(names), matched_patterns=names)
