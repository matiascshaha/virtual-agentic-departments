"""The support mail of this task: conversations.txt as the mails that went back and forth, some 90,000 tokens with everything that people
quote and paste. They are made here, because nobody should have to scroll past them in a pull request.

`files()` is what the repos hold on top of the sample app, by path (evals/department.py). It returns the same every time.
"""

import random
import re
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).parent
FIRST_TICKET = datetime(2026, 10, 20, 9, 0)
LONG_WAITS = {13: {3: 24, 5: 150}, 38: {2: 5, 4: 63}, 40: {2: 45}}  # days before a mail, where the conversation speaks of them
SUPPORT = "Lea (money support) <support@money.example>"
SIGNATURE = "\n\nLea\n--\nmoney: what a household earns and spends\nWe are two people and answer from Monday to Thursday."
PROGRAMS = ["Thunderbird 140.3", "Apple Mail (2.3826)", "Outlook 16.0", "K-9 Mail for Android", "iPhone Mail (22B83)", "Webmail 6.4"]
ENDINGS = ["Best,", "Regards,", "Thanks,", "Kind regards,", "Cheers,", "Best wishes,"]
SPENT = {
    "Rent {month}": (74000, 128000),
    "Harbour grocery": (900, 11000),
    "SUPERMARKT 0417 KARTE": (700, 9500),
    "Corner bakery": (180, 1400),
    "SumUp *MKT 0032": (250, 2600),
    "Power company instalment": (6800, 11900),
    "Bus ticket": (220, 460),
    "Fuel station A7": (3100, 8200),
    "Pharmacy at the bridge": (420, 4600),
    "Internet Ltd": (2990, 4490),
    "Cinema": (950, 3100),
    "CARD 4411 SHOES ONLINE GMBH": (2900, 12900),
    "Water works": (2400, 5100),
    "Restaurant Lindenhof": (1800, 8800),
    "Transfer to savings": (5000, 30000),
    "Parking P3": (150, 1240),
    "Insurance quarter": (6200, 18700),
    "Books & Paper": (690, 5400),
    "School lunch": (380, 6100),
    "Hairdresser": (1900, 7400),
}

ONCE_A_MONTH = {
    "Rent {month}",
    "Power company instalment",
    "Internet Ltd",
    "Water works",
    "Transfer to savings",
    "Insurance quarter",
    "Hairdresser",
}


def tickets() -> list[dict]:
    found = []
    for part in re.split(r"^# (?=\d)", (HERE / "conversations.txt").read_text(), flags=re.M)[1:]:
        head, *lines = part.strip().splitlines()
        number, reason, name, subject = (field.strip() for field in head.split(" | ", 3))
        mails: list[dict] = []
        for line in lines:
            by_support = line.startswith("> ")
            if not line.startswith("[") and (not mails or mails[-1]["by_support"] != by_support):
                mails.append({"by_support": by_support, "text": line.removeprefix("> ")})
            else:
                mails[-1]["text"] += "\n\n" + line
        found.append({"number": int(number), "reason": reason, "name": name, "subject": subject, "mails": mails})
    return found


def files() -> dict[str, str]:
    return {f"app/support/{ticket['number']:02}.txt": as_mails(ticket) for ticket in tickets()}


def reasons() -> list[str]:
    """The lines of the right why-people-stopped.csv."""
    return ["ticket,reason", *(f"{ticket['number']:02},{ticket['reason']}" for ticket in tickets() if ticket["reason"] != "-")]


def as_mails(ticket: dict) -> str:
    """Every mail quotes the ones before it, as mail programs do."""
    pick = random.Random(ticket["number"])
    first_name = ticket["name"].split()[0]
    person = f"{ticket['name']} <{first_name.lower()}{pick.randint(10, 99)}@post.example>"
    program, ending = pick.choice(PROGRAMS), pick.choice(ENDINGS)
    waits = LONG_WAITS.get(ticket["number"], {})
    gaps = [timedelta(days=waits.get(i, pick.randint(0, 3)), minutes=pick.randint(25, 400)) for i in range(len(ticket["mails"]))]
    sent = FIRST_TICKET + timedelta(hours=9 * ticket["number"]) - sum(gaps, timedelta())
    shown, before = [], ""
    for i, mail in enumerate(ticket["mails"]):
        sent += gaps[i]
        text = re.sub(r"^\[(\w+)(?:: (.*))?\]$", lambda found: PASTED[found[1]](pick, found[2]), mail["text"], flags=re.M)
        text += SIGNATURE if mail["by_support"] else f"\n\n{ending}\n{first_name if i else ticket['name']}"
        sender, to = (SUPPORT, person) if mail["by_support"] else (person, SUPPORT)
        head = [
            f"From: {sender}",
            f"To: {to}",
            f"Date: {sent:%a, %d %b %Y %H:%M:%S} +0000",
            f"Subject: {'Re: ' if i else ''}[#{ticket['number']:02}] {ticket['subject']}",
            f"Message-ID: <{pick.getrandbits(64):016x}@{'money' if mail['by_support'] else 'post'}.example>",
            f"X-Mailer: {'Helpdesk 3.1' if mail['by_support'] else program}",
        ]
        shown.append("\n".join(head) + f"\n\n{text}\n{before}")
        quoted = "\n".join(f"> {line}".rstrip() for line in f"{text}\n{before}".rstrip().splitlines())
        before = f"\nOn {sent:%a, %d %b %Y at %H:%M}, {sender.split(' <')[0]} wrote:\n{quoted}\n"
    return f"\n{'=' * 72}\n\n".join(shown)


def pasted_list(pick: random.Random, also: str | None) -> str:
    """`also` is what the mail is about: entries that must be in it."""
    entries = [entry.split("|") for entry in also.split("; ")] if also else []
    day = datetime.fromisoformat(entries[0][0]).replace(day=1) if entries else datetime(2026, pick.randint(1, 9), 1)
    seen = set()
    names = [name for name in SPENT if name.split()[0] not in (also or "")]
    for _ in range(pick.randint(24, 40)):
        name = pick.choice([name for name in names if (name, day.month) not in seen])
        if name in ONCE_A_MONTH:
            seen.add((name, day.month))
        cents = pick.randint(*SPENT[name])
        entries.append([f"{day:%Y-%m-%d}", f"-{cents // 100:,}.{cents % 100:02}", name.format(month=f"{day:%B}")])
        day += timedelta(days=pick.choice([0, 0, 1, 1, 2, 3]))
    return "\n".join(
        ["$ python -m money list", *(f"{date}  {amount:>10}  {text}" for date, amount, text in sorted(entries, key=lambda entry: entry[0]))]
    )


def pasted_error(pick: random.Random, _: str | None) -> str:
    file = pick.choice(["export.csv", "export (1).csv", "statement.csv", "umsatz.csv"])
    return f"$ python -m money import northbank Downloads/{file}\n{file}: the first line is not date,text,amount"


def pasted_trace(pick: random.Random, _: str | None) -> str:
    home = pick.choice(["/home/user/money", "/Users/me/Documents/money", "C:\\Users\\me\\money"])
    return f"""\
Traceback (most recent call last):
  File "<frozen runpy>", line 198, in _run_module_as_main
  File "<frozen runpy>", line 88, in _run_code
  File "{home}/money/__main__.py", line {pick.randint(40, 50)}, in <module>
    raise SystemExit(main())
                     ^^^^^^
(I cut the rest, it goes on for a page)"""


PASTED = {"list": pasted_list, "error": pasted_error, "trace": pasted_trace}
