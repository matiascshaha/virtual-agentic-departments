"""Files in Slack: those that people attach are fetched when their message comes (R70), and those that agents send are put in the thread (R71)."""

from __future__ import annotations

import aiohttp
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from ..records.base import File

MOST_MB = 20  # for one file
SECONDS = 60


class CannotOpen(Exception):
    """Says why, for the person."""


async def fetch(web: AsyncWebClient, files: list[dict]) -> tuple[list[File], list[str]]:
    """The files that could be fetched, and for each other one what to tell the person."""
    fetched, problems = [], []
    for file in files:
        name = file.get("name") or file.get("title") or file["id"]
        try:
            fetched.append(File(file["id"], name, await _content(web, file)))
        except CannotOpen as e:
            problems.append(f"{name}: {e}")
        except SlackApiError as e:
            problems.append(f"{name}: Slack did not give it to me ({e.response['error']})")
        except (aiohttp.ClientError, TimeoutError, OSError) as e:
            problems.append(f"{name}: Slack did not give it to me ({type(e).__name__})")
    return fetched, problems


async def share(web: AsyncWebClient, channel: str, thread: str, files: list[File]) -> None:
    uploads = [{"filename": file.name, "title": file.name, "content": file.content} for file in files]
    await web.files_upload_v2(file_uploads=uploads, channel=channel, thread_ts=thread)


async def _content(web: AsyncWebClient, file: dict) -> bytes:
    if file.get("file_access") == "check_file_info":  # Slack leaves the details out for a file from another workspace
        file = (await web.files_info(file=file["id"]))["file"]
    url = file.get("url_private_download") or file.get("url_private")
    if file.get("is_external") or not url:
        raise CannotOpen("it is a link to a file outside Slack, so attach the file itself")
    if file.get("size", 0) > MOST_MB * 1024 * 1024:
        raise CannotOpen(f"it is over {MOST_MB} MB")
    headers = {"Authorization": f"Bearer {web.token}"}
    async with aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=SECONDS)) as session:
        async with session.get(url, headers=headers) as answer:
            answer.raise_for_status()
            if answer.content_type == "text/html" and file.get("mimetype") != "text/html":
                raise CannotOpen("Slack does not let me read files yet")  # it answers with its sign-in page
            return await answer.read()
