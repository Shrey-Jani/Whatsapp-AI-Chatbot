import hashlib
import hmac

import httpx

from .config import settings
from .models import Tenant


def verify_signature(raw_body: bytes, header: str | None) -> bool:
    """Validate Meta's X-Hub-Signature-256 (sha256=<hex>) over the raw request body."""
    if not header or not header.startswith("sha256="):
        return False
    if not settings.app_secret:
        return False
    expected = hmac.new(settings.app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def addressee(to: str) -> dict:
    """Who a message goes to: a phone number, or a business-scoped user ID.

    WhatsApp lets people hide their number behind a username. Webhooks then carry a
    from_user_id like "US.13491208655302741918" and no phone, and Meta wants the reply sent
    to "recipient" instead of "to". Phone numbers are digits only; a BSUID never is.
    """
    if str(to).isdigit():
        return {"to": to}
    return {"recipient_type": "individual", "recipient": to}


class WhatsAppError(Exception):
    """A send Meta refused, carrying Meta's own explanation, not just the HTTP status."""


def _check(r: httpx.Response) -> None:
    """Like raise_for_status, but keep Meta's reason - "re-engagement message", "template not
    found" - which is what made the missing staff alerts so slow to diagnose."""
    if r.is_success:
        return
    try:
        err = r.json().get("error", {})
        detail = f"{err.get('message', '')} (code {err.get('code')})"
    except Exception:
        detail = r.text[:200]
    raise WhatsAppError(f"HTTP {r.status_code}: {detail}")


def clean_param(value, limit: int = 60) -> str:
    """Template variables may not contain newlines, tabs or runs of spaces, and a client's
    name is typed by the client. Collapse whitespace and cap the length."""
    return " ".join(str(value or "").split())[:limit] or "-"


async def send_template(tenant: Tenant, to: str, name: str, language: str, params: list) -> None:
    """Send a pre-approved template. Unlike plain text, this is allowed outside the 24-hour
    window - the whole reason staff alerts use it."""
    url = f"https://graph.facebook.com/{settings.graph_api_version}/{tenant.phone_number_id}/messages"
    payload = {"messaging_product": "whatsapp", **addressee(to), "type": "template",
               "template": {"name": name, "language": {"code": language},
                            "components": [{"type": "body", "parameters":
                                            [{"type": "text", "text": clean_param(p)} for p in params]}]}}
    headers = {"Authorization": f"Bearer {tenant.access_token}"}
    async with httpx.AsyncClient(timeout=15) as client:
        _check(await client.post(url, json=payload, headers=headers))


async def send_text(tenant: Tenant, to: str, body: str) -> None:
    url = f"https://graph.facebook.com/{settings.graph_api_version}/{tenant.phone_number_id}/messages"
    payload = {"messaging_product": "whatsapp", **addressee(to), "type": "text", "text": {"body": body}}
    headers = {"Authorization": f"Bearer {tenant.access_token}"}
    async with httpx.AsyncClient(timeout=10) as client:
        _check(await client.post(url, json=payload, headers=headers))


async def download_media(tenant: Tenant, media_id: str) -> tuple[bytes, str]:
    """Meta media is a two-step fetch: resolve the ID to a URL, then download it (both need the token)."""
    headers = {"Authorization": f"Bearer {tenant.access_token}"}
    base = f"https://graph.facebook.com/{settings.graph_api_version}"
    async with httpx.AsyncClient(timeout=30) as client:
        meta = (await client.get(f"{base}/{media_id}", headers=headers)).json()
        r = await client.get(meta["url"], headers=headers)
        r.raise_for_status()
        return r.content, meta.get("mime_type", "application/octet-stream")


async def upload_media(tenant: Tenant, data: bytes, mime: str, filename: str) -> str:
    """Upload bytes to Meta and get a media_id we can then send as a document."""
    url = f"https://graph.facebook.com/{settings.graph_api_version}/{tenant.phone_number_id}/media"
    headers = {"Authorization": f"Bearer {tenant.access_token}"}
    files = {"file": (filename, data, mime)}
    payload = {"messaging_product": "whatsapp", "type": mime}
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(url, data=payload, files=files, headers=headers)
        r.raise_for_status()
        return r.json()["id"]


async def send_image(tenant: Tenant, to: str, media_id: str, caption: str | None = None) -> None:
    """Send an uploaded image (e.g. a checklist card) into the chat."""
    url = f"https://graph.facebook.com/{settings.graph_api_version}/{tenant.phone_number_id}/messages"
    img = {"id": media_id}
    if caption:
        img["caption"] = caption
    payload = {"messaging_product": "whatsapp", **addressee(to), "type": "image", "image": img}
    headers = {"Authorization": f"Bearer {tenant.access_token}"}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(url, json=payload, headers=headers)
        r.raise_for_status()


async def send_document(tenant: Tenant, to: str, media_id: str, filename: str,
                        caption: str | None = None) -> None:
    url = f"https://graph.facebook.com/{settings.graph_api_version}/{tenant.phone_number_id}/messages"
    doc = {"id": media_id, "filename": filename}
    if caption:
        doc["caption"] = caption
    payload = {"messaging_product": "whatsapp", **addressee(to), "type": "document", "document": doc}
    headers = {"Authorization": f"Bearer {tenant.access_token}"}
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(url, json=payload, headers=headers)
        r.raise_for_status()
