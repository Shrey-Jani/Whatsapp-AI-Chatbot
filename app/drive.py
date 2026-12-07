"""Copy each finished client file (summary + every slip, as one PDF) into the firm's Google Drive.

Ravi clicks Connect on the dashboard and Allow on Google's screen; Google then gives us a
refresh token, which we keep ENCRYPTED in the settings table. The permission asked for is
drive.file, so the bot can only touch the folder and files it created itself - never the rest
of his Drive. His Drive-for-desktop app then mirrors that folder onto his computer.

Everything here is a no-op until GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are set and a refresh
token is stored, and a Drive failure never reaches the client's conversation.
"""
import asyncio
import hmac
import json
import logging
import re
import secrets
import time
from urllib.parse import urlencode

import httpx
from sqlalchemy import delete, select

from .config import settings
from .models import Client, DriveFile, Setting, Submission
from .security import digits, protect_secret, reveal_secret

log = logging.getLogger("taxbot")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
FILES_URL = "https://www.googleapis.com/drive/v3/files"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_NAME = "Tax Clients"
STATE_TTL = 600                    # seconds the Connect link stays valid

K_TOKEN, K_FOLDER, K_STATE, K_ERROR = ("drive_refresh_token", "drive_folder_id",
                                       "drive_oauth_state", "drive_last_error")

_access = {"token": None, "exp": 0.0}      # short-lived access token, memory only
_tasks: set = set()                        # keeps background syncs from being garbage-collected


class DriveError(Exception):
    """A failure talking to Google, already phrased so it can be shown to staff."""


def configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=60)           # tests swap this for a MockTransport client


def _why(r: httpx.Response) -> str:
    """Google's own reason for a refusal. Never includes the request, so no secret can leak."""
    try:
        j = r.json()
        err = j.get("error")
        if isinstance(err, dict):                  # Drive API errors
            return f"{err.get('message', 'error')} ({err.get('status') or r.status_code})"
        return f"{err} - {j.get('error_description', '')}".strip(" -")    # token endpoint
    except Exception:
        return f"HTTP {r.status_code}"


# ---- settings-table storage -----------------------------------------------------------------

async def _get(db, key: str):
    row = await db.get(Setting, key)
    return row.value if row else None


async def _set(db, key: str, value: str) -> None:
    row = await db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


async def _del(db, key: str) -> None:
    row = await db.get(Setting, key)
    if row is not None:
        await db.delete(row)


# ---- connecting: OAuth ----------------------------------------------------------------------

async def new_state(db) -> str:
    """A one-time random value tied to this Connect click. The callback address is public (Google
    redirects the browser there with no password header), so this is what proves the return
    trip really started from the dashboard."""
    state = secrets.token_urlsafe(24)
    await _set(db, K_STATE, json.dumps({"s": state, "exp": int(time.time()) + STATE_TTL}))
    await db.commit()
    return state


async def check_state(db, given: str | None) -> bool:
    """True once, for the matching unexpired state; any other attempt (or reuse) is refused."""
    raw = await _get(db, K_STATE)
    if not raw or not given:
        return False
    await _del(db, K_STATE)                        # single use, even if it turns out wrong
    await db.commit()
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    return time.time() <= data.get("exp", 0) and hmac.compare_digest(str(given), str(data.get("s", "")))


def auth_url(state: str) -> str:
    # access_type=offline + prompt=consent are what make Google return a refresh token.
    return AUTH_URL + "?" + urlencode({
        "client_id": settings.google_client_id, "redirect_uri": settings.google_redirect_uri,
        "response_type": "code", "scope": SCOPE, "access_type": "offline",
        "prompt": "consent", "state": state})


async def exchange_code(code: str) -> dict:
    async with _client() as c:
        r = await c.post(TOKEN_URL, data={
            "code": code, "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": settings.google_redirect_uri, "grant_type": "authorization_code"})
    if r.status_code != 200:
        raise DriveError(f"Google refused the sign-in: {_why(r)}")
    tokens = r.json()
    if not tokens.get("refresh_token"):
        raise DriveError("Google did not return a long-lived token. Remove the app at "
                         "myaccount.google.com/permissions and click Connect again.")
    return tokens


async def save_connection(db, tokens: dict) -> None:
    await _set(db, K_TOKEN, protect_secret(tokens["refresh_token"]))
    await _del(db, K_FOLDER)                       # a different account means a different folder
    await _del(db, K_ERROR)
    await db.execute(delete(DriveFile))            # old file ids belong to the old connection
    await db.commit()
    _access.update(token=None, exp=0.0)


async def disconnect(db) -> None:
    token = reveal_secret(await _get(db, K_TOKEN))
    if token:                                      # best effort: tell Google to forget us too
        try:
            async with _client() as c:
                await c.post(REVOKE_URL, data={"token": token})
        except Exception as e:
            log.warning("drive: revoke failed (disconnected locally anyway): %s", e)
    for key in (K_TOKEN, K_FOLDER, K_ERROR, K_STATE):
        await _del(db, key)
    await db.execute(delete(DriveFile))
    await db.commit()
    _access.update(token=None, exp=0.0)


async def is_connected(db) -> bool:
    return configured() and bool(await _get(db, K_TOKEN))


async def status(db) -> dict:
    return {"configured": configured(), "connected": await is_connected(db),
            "last_error": await _get(db, K_ERROR)}


# ---- talking to Drive -----------------------------------------------------------------------

async def access_token(db) -> str:
    if _access["token"] and _access["exp"] - 60 > time.time():
        return _access["token"]
    refresh = reveal_secret(await _get(db, K_TOKEN))
    if not refresh:
        raise DriveError("Google Drive is not connected.")
    async with _client() as c:
        r = await c.post(TOKEN_URL, data={
            "client_id": settings.google_client_id, "client_secret": settings.google_client_secret,
            "refresh_token": refresh, "grant_type": "refresh_token"})
    if r.status_code != 200:
        why = _why(r)
        if "invalid_grant" in why:                 # revoked, password changed, or expired
            raise DriveError("Google access was removed or has expired. Click Connect Google "
                             "Drive again.")
        raise DriveError(f"Could not renew Google access: {why}")
    j = r.json()
    _access.update(token=j["access_token"], exp=time.time() + int(j.get("expires_in", 3600)))
    return _access["token"]


async def ensure_folder(db, token: str) -> str:
    """The "Tax Clients" folder. drive.file only sees folders this app created, so the bot makes
    it itself and remembers its id; if it was deleted or trashed, it is simply made again."""
    headers = {"Authorization": f"Bearer {token}"}
    fid = await _get(db, K_FOLDER)
    async with _client() as c:
        if fid:
            r = await c.get(f"{FILES_URL}/{fid}", params={"fields": "id,trashed"}, headers=headers)
            if r.status_code == 200 and not r.json().get("trashed"):
                return fid
        r = await c.post(FILES_URL, params={"fields": "id"}, headers=headers,
                         json={"name": FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"})
    if r.status_code != 200:
        raise DriveError(f"Could not create the Drive folder: {_why(r)}")
    fid = r.json()["id"]
    await _set(db, K_FOLDER, fid)
    await db.commit()
    return fid


async def _resumable_put(c: httpx.AsyncClient, init: httpx.Response, data: bytes) -> str:
    if init.status_code != 200 or not init.headers.get("location"):
        raise DriveError(f"Google would not start the upload: {_why(init)}")
    # A "resumable" upload, sent in one go. Full files can pass the 5 MB limit of the simple
    # upload (a client may attach several 5 MB slips).
    r = await c.put(init.headers["location"], content=data,
                    headers={"Content-Type": "application/pdf"})
    if r.status_code not in (200, 201):
        raise DriveError(f"Upload to Drive failed: {_why(r)}")
    return r.json()["id"]


async def upload_pdf(token: str, folder_id: str, filename: str, data: bytes,
                     existing_id: str | None = None) -> str:
    """Save the PDF, replacing the existing Drive file when we have one. Returns the file id."""
    base = {"Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "application/pdf", "X-Upload-Content-Length": str(len(data))}
    async with _client() as c:
        if existing_id:
            init = await c.patch(f"{UPLOAD_URL}/{existing_id}",
                                 params={"uploadType": "resumable", "fields": "id"},
                                 headers=base, json={"name": filename})
            if init.status_code != 404:            # 404: deleted from Drive - make a fresh copy
                return await _resumable_put(c, init, data)
        init = await c.post(UPLOAD_URL, params={"uploadType": "resumable", "fields": "id"},
                            headers=base, json={"name": filename, "parents": [folder_id],
                                                "mimeType": "application/pdf"})
        return await _resumable_put(c, init, data)


def safe_filename(*parts) -> str:
    """"Jane Doe - 4165550123 - REF-2025-00034.pdf", with characters Drive and Windows dislike removed."""
    name = " - ".join(str(p) for p in parts if p)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", name)
    return (" ".join(name.split())[:150] or "client") + ".pdf"


# ---- syncing a submission -------------------------------------------------------------------

async def sync_submission(db, submission_id: int) -> str:
    """Build the Full file and put it in Drive. Raises DriveError with a readable reason."""
    from . import pdf_generator                    # imported here: it pulls in the whole PDF stack

    sub = await db.get(Submission, submission_id)
    if sub is None:
        raise DriveError("That submission no longer exists.")
    client = await db.get(Client, sub.client_id)
    token = await access_token(db)
    folder = await ensure_folder(db, token)
    data = await pdf_generator.generate_full_file_pdf(db, sub.client_id)
    name = safe_filename(client.full_name if client else None,
                         digits(client.phone) if client else None, sub.reference_number)
    row = await db.scalar(select(DriveFile).where(DriveFile.submission_id == sub.id))
    file_id = await upload_pdf(token, folder, name, data, row.drive_file_id if row else None)
    if row is None:
        row = DriveFile(submission_id=sub.id)
        db.add(row)
    row.drive_file_id, row.status, row.error = file_id, "ok", None
    await _del(db, K_ERROR)
    await db.commit()
    return name


async def _record_failure(db, submission_id: int, message: str) -> None:
    row = await db.scalar(select(DriveFile).where(DriveFile.submission_id == submission_id))
    if row is None:
        row = DriveFile(submission_id=submission_id)
        db.add(row)
    row.status, row.error = "error", message[:300]
    await _set(db, K_ERROR, message[:300])
    await db.commit()


async def sync_safe(submission_id: int) -> bool | None:
    """Background entry point: never raises, one retry for a transient failure, and does
    nothing at all (None) when Drive isn't connected."""
    from .database import Session

    try:
        async with Session() as db:
            if not await is_connected(db):
                return None
            last = ""
            for attempt in (1, 2):
                try:
                    name = await sync_submission(db, submission_id)
                    log.info("drive: saved %s", name)
                    return True
                except DriveError as e:
                    last = str(e)
                except Exception as e:             # a bug or a network blip must not escape
                    last = f"{type(e).__name__}: {e}"
                await db.rollback()
                if attempt == 1:
                    await asyncio.sleep(5)
            log.error("drive: could not save submission %s: %s", submission_id, last)
            await _record_failure(db, submission_id, last)
            return False
    except Exception:
        log.exception("drive: sync_safe failed unexpectedly for submission %s", submission_id)
        return False


def spawn_sync(submission_id: int) -> None:
    """Start a background upload that outlives the current request (and the client's reply)."""
    task = asyncio.get_running_loop().create_task(sync_safe(submission_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
