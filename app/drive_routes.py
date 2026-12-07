"""Dashboard endpoints for the Google Drive connection.

Two routers on purpose. Everything the dashboard calls sits behind the admin password. The
callback does not: Google redirects Ravi's browser there as a plain page load, which cannot carry
the password header. It is protected by the one-time `state` value instead.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from . import drive
from .admin_routes import require_admin
from .database import get_db
from .models import Submission

log = logging.getLogger("taxbot")

router = APIRouter(prefix="/api/admin/drive", dependencies=[Depends(require_admin)])
callback_router = APIRouter(prefix="/api/admin/drive")


@router.get("/status")
async def drive_status(db: AsyncSession = Depends(get_db)):
    return await drive.status(db)


@router.post("/connect")
async def drive_connect(db: AsyncSession = Depends(get_db)):
    """Hands the dashboard the Google sign-in link (it can't just be a plain link, because the
    request that creates the one-time `state` needs the admin password)."""
    if not drive.configured():
        raise HTTPException(400, "Google Drive isn't set up on the server yet.")
    return {"url": drive.auth_url(await drive.new_state(db))}


@router.post("/disconnect")
async def drive_disconnect(db: AsyncSession = Depends(get_db)):
    await drive.disconnect(db)
    return {"ok": True}


@router.post("/sync/{submission_id}")
async def drive_sync(submission_id: int, db: AsyncSession = Depends(get_db)):
    """Send (or re-send) one client's Full file to Drive and report exactly what happened."""
    if await db.get(Submission, submission_id) is None:
        raise HTTPException(404, "not found")
    if not await drive.is_connected(db):
        raise HTTPException(400, "Google Drive isn't connected yet.")
    try:
        return {"ok": True, "file": await drive.sync_submission(db, submission_id)}
    except drive.DriveError as e:
        await db.rollback()
        await drive._record_failure(db, submission_id, str(e))
        return {"ok": False, "error": str(e)}


@callback_router.get("/callback")
async def drive_callback(code: str | None = None, state: str | None = None,
                         error: str | None = None, db: AsyncSession = Depends(get_db)):
    """Where Google sends Ravi's browser after he clicks Allow (or Cancel)."""
    if error:                                      # he pressed Cancel / Google refused
        return RedirectResponse("/admin?drive=denied", status_code=303)
    if not code or not await drive.check_state(db, state):
        return RedirectResponse("/admin?drive=badstate", status_code=303)
    try:
        await drive.save_connection(db, await drive.exchange_code(code))
    except Exception as e:                         # DriveError, or the key for encryption is missing
        log.error("drive: connect failed: %s", e)
        return RedirectResponse("/admin?drive=error", status_code=303)
    return RedirectResponse("/admin?drive=connected", status_code=303)
