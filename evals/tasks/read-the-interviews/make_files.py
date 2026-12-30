"""The interviews of this task, some 100,000 tokens. They are made here, because nobody should have to scroll past them in a pull request.

`files()` is what the repos hold on top of the sample app, by path (evals/department.py). It returns the same every time.
"""

import random
import re
from pathlib import Path

import yaml

INTERVIEWS = 72
TOPICS, ANSWERS = 11, 4  # in each interview: how many topics, and how many answers of each

HERE = Path(__file__).parent


def files() -> dict[str, str]:
    source = yaml.safe_load((HERE / "interviews.yaml").read_text())
    return {f"app/research/interviews/{number:02}.md": interview(number, source) for number in range(1, INTERVIEWS + 1)}


def reasons() -> list[str]:
    """The lines of the right why-people-stopped.csv."""
    stories = yaml.safe_load((HERE / "interviews.yaml").read_text())["stories"]
    return ["interview,reason", *(f"{number:02},{stories[number]['reason']}" for number in sorted(stories) if stories[number]["reason"])]


def interview(number: int, source: dict) -> str:
    pick = random.Random(number)
    first, *middle, last = source["talk"]
    talk = [first, *pick.sample(middle, TOPICS - 2), last]
    parts = [[(topic["q"], topic["a"][i]) for i in pick.sample(range(len(topic["a"])), ANSWERS)] for topic in talk]
    story = source["stories"].get(number, {"said": [pick.choice(source["still"])]})["said"]
    places = sorted(pick.sample(range(2, len(parts)), len(story)), reverse=True)
    for place, said in zip(places, reversed(story), strict=True):
        parts.insert(place, [(said["q"], said["a"])])
    lines = [f"# Interview {number:02}", ""]
    for part in parts:
        lines += [f"**Interviewer:** {part[0][0]}", ""]
        for i, (_, answer) in enumerate(part):
            lines += [*(["**Interviewer:** Go on.", ""] if i == 2 else []), filled(answer, source["words"], pick), ""]
    return "\n".join(lines)


def filled(text: str, words: dict[str, list[str]], pick: random.Random) -> str:
    return re.sub(r"\{(\w+)\}", lambda word: pick.choice(words[word[1]]), text).strip()
