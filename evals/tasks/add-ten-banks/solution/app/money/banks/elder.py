import html
import re
from datetime import UTC, datetime, timedelta

from . import BadFile

TIME = re.compile(r"(\d{8})(\d{6})?(?:\.\d+)?(?:\[([-+]?[\d.]+)(?::\w+)?\])?")


def read(raw: bytes) -> list[dict]:
    text = raw.decode("cp1252", "replace")
    if "<OFX>" not in text:
        raise BadFile("there is no <OFX> in it")
    entries: dict[str, tuple[datetime, dict]] = {}
    for block in re.findall(r"<STMTTRN>(.*?)</STMTTRN>", text, re.S):
        fields = {tag: html.unescape(value).strip() for tag, value in re.findall(r"<(\w+)>([^\r\n]*)", block)}
        time = _time(fields["DTPOSTED"])
        entry = {"date": time.date().isoformat(), "text": _text(fields), "cents": _cents(fields["TRNAMT"])}
        entries.setdefault(fields["FITID"], (time, entry))
    return [entry for _, entry in sorted(entries.values(), key=lambda found: found[0])]


def _time(text: str) -> datetime:
    if not (found := TIME.fullmatch(text)):
        raise BadFile(f"{text!r} is not a time")
    day, clock, offset = found.groups()
    return datetime.strptime(day + (clock or "000000"), "%Y%m%d%H%M%S").replace(tzinfo=UTC) - timedelta(hours=float(offset or 0))


def _text(fields: dict[str, str]) -> str:
    name, memo = fields.get("NAME", ""), fields.get("MEMO", "")
    return memo if memo.startswith(name) else f"{name} {memo}".strip()


def _cents(amount: str) -> int:
    euros, _, cents = amount.lstrip("+-").replace(",", ".").partition(".")
    value = int(euros or 0) * 100 + int(f"{cents:0<2}")
    return -value if amount.startswith("-") else value
