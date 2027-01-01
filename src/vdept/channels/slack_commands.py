"""What a person can write in Slack that is done at once, by code and without an agent: pick the model (R74), follow a pull request (R75),
start fresh (R76) and take a side question to a thread of its own (R77).

Only a whole sentence counts. Anything else goes to an agent, so nothing a person writes gets lost here.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from ..department.config import MODELS, model_name

PLEASE = r"(?:(?:please|now|then|and|ok(?:ay)?|hey)[\s,]+|(?:can|could|would)\s+you\s+(?:please\s+)?)*"
THERE = r"(?:[\s,]+(?:for|in|on)\s+(?:this|that|the|it)(?:\s+(?:whole|same))?(?:\s+(?:thread|request|task|one|conversation|work|job))?|[\s,]+from\s+now\s+on|[\s,]+(?:instead|now|please|here|again))*"
SWITCH = r"(?:use|switch\s+(?:back\s+)?to|change\s+to|go\s+(?:back\s+)?to|run(?:\s+(?:this|it))?\s+(?:on|with)|work\s+(?:on\s+(?:this|it)\s+)?with)"
MODEL = rf"(?:(?:the\s+)?(?:latest\s+|newest\s+)?(?:claude[\s-]+)?(?P<name>{'|'.join(MODELS)})(?:[\s-]+(?P<version>\d+(?:[.-]\d+)?))?|(?:the\s+|your\s+)?(?P<default>default|usual|normal)\s+model)"
PICK = re.compile(
    rf"(?:^|(?<=[.!?:;])\s+|\n\s*){PLEASE}{SWITCH}\s+{MODEL}(?:\s+model)?{THERE}\s*"
    rf"(?:[.!?:;]+(?=\s|$)|$|(?=\n)|(?P<goes_on>,|\b(?:and|to)\b(?!\s+(?:{'|'.join(MODELS)})\b)))",
    re.IGNORECASE,
)

LINK = r"<?https?://github\.com/(?P<linked>[\w.-]+/[\w.-]+)/pull/(?P<linked_number>\d+)[^\s>|]*(?:\|[^>]*)?>?"
REPO = r"[\w.-]*[\w-](?:/[\w.-]*[\w-])?"
NUMBER = rf"(?:(?P<before>{REPO})?\s*#(?P<number>\d+)|(?P<bare>\d+))(?:\s+(?:in|of|on|from)\s+(?P<after>{REPO}))?"
PULL = rf"(?:(?:the|this|that|my|our)\s+)?(?:(?P<says_pull>pr|pull\s+request)\s+)?(?:{LINK}|{NUMBER})"
AND_TELL = r"(?:[\s,]+(?:for\s+(?:me|us)|please|closely))*(?:[\s,]+(?:and\s+)?(?:then\s+)?(?:tell|ping|tag|notify|message|let|keep|say|report|post)\s+(?:(?!\b(?:fix|merge|review|change|close|then)\b)[^\n])*)?"
FOLLOW = re.compile(rf"{PLEASE}(?:follow|watch|subscribe\s+to|keep\s+an\s+eye\s+on)\s+{PULL}{AND_TELL}[\s.!]*", re.IGNORECASE)
UNFOLLOW = re.compile(
    rf"{PLEASE}(?:unfollow|unsubscribe(?:\s+from)?|stop\s+(?:following|watching))(?:\s+(?:{PULL}|it|this|that|all|everything))?[\s.!]*",
    re.IGNORECASE,
)
STOP_WORDS = r"(?:please\s+)?stop(?:\s+(?:it|this|now|work|the work|everything|please))*[\s.!]*"
HERE = r"(?:\s+(?:to\s+)?(?:me|us|everyone|messages))?(?:\s+(?:here|in\s+(?:this|the)\s+channel))?"
ANSWER = r"(?:answer|respond|reply)"
TAG = r"(?:tag|mention|@-?mention)"
LISTEN = re.compile(
    rf"!listen(?:\s+on)?[\s.!]*|{PLEASE}{ANSWER}{HERE}\s+(?:even\s+)?(?:without\s+(?:a\s+|me\s+|us\s+)?{TAG}(?:ging|ing)?|(?:when|if)\s+(?:nobody|no\s+one)\s+{TAG}s)(?:\s+you)?[\s.!]*",
    re.IGNORECASE,
)
QUIET = re.compile(
    rf"!listen\s+off[\s.!]*|{PLEASE}only\s+{ANSWER}{HERE}\s+(?:when|if)\s+(?:(?:i|we|someone|somebody|people)\s+{TAG}s?\s+you|you(?:\s+are|'re|’re)\s+{TAG}(?:g?ed))[\s.!]*",
    re.IGNORECASE,
)
RESTART = re.compile(r"!restart[\s.!]*", re.IGNORECASE)
FORK = re.compile(r"!fork\b\s*(?:<#(?P<channel>\w+)(?:\|[^>]*)?>)?\s*(?P<what>.*)", re.IGNORECASE | re.DOTALL)


def plain(text: str) -> str:
    """What the person typed: Slack wraps links in <...|...> and escapes &, < and >."""
    return html.unescape(re.sub(r"<((?:https?|mailto):[^|>]+)(?:\|[^>]*)?>", r"\1", text)).strip()


@dataclass
class Pick:
    """Which model a person asked for."""

    rest: str  # the message without it
    model: str | None = None  # None: each agent's own again
    problem: str = ""  # for the person, when there is no such model


def picked_model(text: str) -> Pick | None:
    # A sentence that goes on after the name counts only at the start. Later, it can be about the product: "Use Haiku to answer customers."
    found = next((one for one in PICK.finditer(text) if one.start() == 0 or not one["goes_on"]), None)
    if found is None:
        return None
    rest = text if found["goes_on"] else f"{text[: found.start()].rstrip()}\n{text[found.end() :].lstrip()}".strip()
    if found["default"]:
        return Pick(rest)
    model = MODELS[found["name"].lower()]
    version = (found["version"] or "").replace("-", ".")
    if version and version not in (model_name(model).split()[-1], model_name(model).split()[-1].partition(".")[0]):
        names = [model_name(one) for one in MODELS.values()]
        asked = f"{found['name'].capitalize()} {version}"
        return Pick(rest, problem=f"I don't have {asked}, so the model stays as it is. I can use {', '.join(names[:-1])} or {names[-1]}.")
    return Pick(rest, model)


@dataclass
class PullAsked:
    repo: str  # empty when the person gave only a number
    number: str


def pull_to_follow(text: str) -> PullAsked | None:
    found = FOLLOW.fullmatch(text.strip())
    if found is None or not (found["linked"] or found["says_pull"] or found["before"] or found["after"] or found["number"]):
        return None
    return _pull(found)


def pull_to_unfollow(text: str) -> tuple[bool, PullAsked | None]:
    """Whether that is what the person asks, and which one. None: all of this thread's."""
    found = UNFOLLOW.fullmatch(text.strip())
    return found is not None, _pull(found) if found and (found["linked"] or found["number"] or found["bare"]) else None


def is_about_models(question: str) -> bool:
    """Whether "use Sonnet" can be the answer to it."""
    return bool(re.search(rf"\b(?:models?|claude|{'|'.join(MODELS)})\b", question, re.IGNORECASE))


def _pull(found: re.Match) -> PullAsked:
    if found["linked"]:
        return PullAsked(found["linked"], found["linked_number"])
    return PullAsked(found["before"] or found["after"] or "", found["number"] or found["bare"])
