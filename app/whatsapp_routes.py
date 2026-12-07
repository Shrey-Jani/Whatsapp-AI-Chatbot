import logging

from fastapi import APIRouter, BackgroundTasks, Request, Response
from sqlalchemy import select

from . import chat_engine, checklists, documents, drive, pdf_generator, submission
from .admin_routes import RESET_KEY, issue_reset_code
from .config import settings
from .database import Session
from .models import ChatSession, Escalation, Setting, Tenant
from .security import SESSION_SECRET_KEYS
from .whatsapp import (download_media, send_document, send_image, send_template, send_text,
                       upload_media, verify_signature)

log = logging.getLogger("taxbot")
router = APIRouter()

MEDIA_TYPES = ("image", "document", "audio", "video")
# Dashboard password recovery: the operator texts one of these and the bot replies with a
# code. Client-initiated, so it is never blocked by WhatsApp's 24-hour window - which is
# exactly when someone locked out of the dashboard would need it.
RESET_WORDS = ("reset", "reset password", "forgot password", "reset my password")
_EXT = {"image/jpeg": "jpg", "image/png": "png", "application/pdf": "pdf"}


@router.get("/webhook")
async def verify(request: Request):
    """Meta subscription handshake: echo hub.challenge if the verify token matches."""
    p = request.query_params
    if p.get("hub.mode") == "subscribe" and p.get("hub.verify_token") == settings.verify_token:
        return Response(content=p.get("hub.challenge", ""), media_type="text/plain")
    return Response(status_code=403)


@router.post("/webhook")
async def receive(request: Request, bg: BackgroundTasks):
    raw = await request.body()
    if not verify_signature(raw, request.headers.get("X-Hub-Signature-256")):
        return Response(status_code=403)
    bg.add_task(_handle, await request.json())  # 200 fast; work off the request path
    return Response(status_code=200)


async def _handle(payload: dict):
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            pnid = value.get("metadata", {}).get("phone_number_id")
            for msg in value.get("messages", []):  # absent for status receipts
                try:
                    await _process(pnid, msg)
                except Exception:
                    # One bad message must not sink the rest of the webhook batch.
                    log.exception("WhatsApp message processing failed (from %s)", _sender(msg))


def _sender(msg: dict) -> str | None:
    """Phone number if Meta sent one, else the business-scoped user ID.

    Meta omits "from" when the sender has enabled a WhatsApp username and we haven't
    exchanged messages with their number in the last 30 days. Reading msg["from"] directly
    crashed on those clients and they got no reply at all.
    """
    return msg.get("from") or msg.get("from_user_id")


def _who(sender: str) -> str:
    """How to show a sender to staff: a dialable number, or an honest 'hidden'."""
    return f"+{sender}" if str(sender).isdigit() else "hidden (client uses a WhatsApp username)"


def _phone_for_staff(wa_number: str, state: dict) -> str:
    """The best dialable number for an alert, and an honest note when there isn't one yet.

    Visible number: use it. Hidden (WhatsApp username): fall back to the number the client
    typed in the questions, or the one we asked for when they requested staff.
    """
    if str(wa_number).isdigit():
        return f"+{wa_number}"
    given = state.get("callback_phone") or state.get("phone")
    if given:
        return f"{given} (given by the client)"
    if state.get("callback_declined"):
        return "not shared - the client chose not to give a number"
    return "not available (client uses a WhatsApp username)"


async def _alert_staff(tenant, op: str, name: str, phone: str, service: str, reason: str):
    """Tell staff a client wants a call back. Returns (delivered, how_or_why_not).

    The approved template goes first because it arrives whenever; plain text is only a backup
    since WhatsApp blocks it unless the staff phone messaged the bot in the last 24h. Each
    failure is logged with Meta's own reason - before, a blocked alert left one vague warning
    and the client was still told someone would call.
    """
    try:
        await send_template(tenant, op, settings.staff_alert_template,
                            settings.staff_alert_language, [name, phone, service])
        return True, "template"
    except Exception as e:
        template_err = str(e)
        log.error("staff alert (template %s) failed: %s", settings.staff_alert_template, e)
    try:
        await send_text(tenant, op,
                        "📞 Client asked to speak with staff\n\n"
                        f"Name: {name}\nPhone: {phone}\nService: {service}\nReason: {reason}\n\n"
                        "Please call them back during business hours.")
        return True, "plain text"
    except Exception as e:
        log.error("staff alert (plain text) failed too: %s", e)
        return False, f"template: {template_err}; text: {e}"[:300]


def _alert_failed_note() -> str:
    """Said to the client when no alert could be delivered, so a promise is never silently broken."""
    return ("\n\nWe couldn't alert our team automatically just now. To make sure we reach you, "
            f"please also email {settings.etransfer_email}.")


def _operator(tenant) -> str | None:
    return (tenant.config or {}).get("operator_number")


async def _process(phone_number_id: str, msg: dict):
    wa_number = _sender(msg)
    if not wa_number:                                  # neither a phone nor a user ID: can't reply
        log.warning("inbound WhatsApp message with no sender identifier, keys=%s", sorted(msg))
        return
    async with Session() as db:
        tenant = (await db.scalars(
            select(Tenant).where(Tenant.phone_number_id == phone_number_id))).first()
        if tenant is None:
            return

        sess = (await db.scalars(select(ChatSession).where(
            ChatSession.tenant_id == tenant.id, ChatSession.wa_number == wa_number))).first()
        first_touch = sess is None
        if first_touch:
            sess = ChatSession(tenant_id=tenant.id, wa_number=wa_number, channel="whatsapp")
            db.add(sess)
            await db.flush()  # need sess.id for documents/escalations

        mtype = msg.get("type")
        if mtype == "text" and await _maybe_send_reset_code(db, tenant, wa_number, msg["text"]["body"]):
            await db.commit()
            return                                 # a reset request is not part of the intake flow
        if mtype in MEDIA_TYPES:
            reply = await _save_media(db, tenant, sess, msg, mtype)
        elif mtype == "text":
            reply = await _advance_text(db, tenant, sess, first_touch, msg["text"]["body"])
        else:
            reply = None

        # Checklist cards the engine flagged for this turn - sent as images before the reply text.
        state = dict(sess.conversation_state_json or {})
        cards = state.pop("_images", None) or []
        drive_pending = state.pop("_drive_pending", None)
        if cards or drive_pending:
            sess.conversation_state_json = state       # consumed - don't resend next turn
        await db.commit()

        for name in cards:
            try:
                mid = await upload_media(tenant, checklists.load(name), "image/png", name)
                await send_image(tenant, wa_number, mid)
            except Exception as e:
                log.warning("checklist image %s failed to send: %s", name, e)
        if reply:
            await send_text(tenant, wa_number, reply)
        if drive_pending:                              # last, so Drive can never delay the client
            drive.spawn_sync(drive_pending)


async def _maybe_send_reset_code(db, tenant, wa_number: str, text: str) -> bool:
    """Operator asked to reset the dashboard password -> text them a code. True if handled."""
    if (text or "").strip().lower() not in RESET_WORDS:
        return False
    if wa_number != _operator(tenant):             # only the staff number can start a reset
        return False
    code, stored = issue_reset_code()
    row = await db.get(Setting, RESET_KEY)
    if row is None:
        db.add(Setting(key=RESET_KEY, value=stored))
    else:
        row.value = stored
    try:
        await send_text(tenant, wa_number,
                        f"Your dashboard password reset code is {code}\n\n"
                        "Enter it on the admin login page under 'Forgotten your password?'. "
                        "It expires in 10 minutes. If you didn't ask for this, ignore this message.")
    except Exception as e:
        log.warning("reset code send failed: %s", e)
    return True


async def _save_media(db, tenant, sess, msg, mtype) -> str:
    media = msg[mtype]
    filename = media.get("filename") or f"{media['id']}.{_EXT.get(media.get('mime_type'), 'bin')}"
    data, mime = await download_media(tenant, media["id"])
    reply = documents.handle_file_upload(db, tenant, sess, data, filename, mime)

    op = _operator(tenant)                       # forward the slip to the operator's WhatsApp
    if op:
        try:
            mid = await upload_media(tenant, data, mime, filename)
            await send_document(tenant, op, mid, filename, caption=f"Slip from {_who(sess.wa_number)}")
        except Exception as e:
            print(f"[whatsapp] slip forward failed: {e}")
    return reply


async def _advance_text(db, tenant, sess, first_touch, text) -> str:
    state = dict(sess.conversation_state_json or {})
    state["_phone_hidden"] = not str(sess.wa_number).isdigit()   # username user: no number from Meta
    reply, done = (chat_engine.advance(state, None, greeting=text) if first_touch
                   else chat_engine.advance(state, text))

    if await submission.prefill_existing(db, tenant, state):    # existing customer matched by SIN
        reply, done = chat_engine.advance(state, None)
        reply = ("Welcome back! Here's your profile on file:\n"
                 + submission.profile_summary(state) + "\n\n" + reply)
    elif state.get("details_ok") == "No, update my details" and not state.get("_reasked"):
        state["_reasked"] = True
        for f in submission.PREFILL_FIELDS:
            state.pop(f, None)
        reply, done = chat_engine.advance(state, None)
        reply = "No problem - let's update your details.\n\n" + reply

    # A hidden-number client who asked for staff is first asked for a number; the alert goes out
    # once, with it, rather than as a "no number yet" alert followed by a second one.
    if (state.get("_escalate") and not state.get("_escalate_logged")
            and not state.get("_need_callback")):
        esc = Escalation(tenant_id=tenant.id, session_id=sess.id,
                         reason=state.get("_escalate_reason", "escalation"),
                         context_json={k: v for k, v in state.items() if not k.startswith("_") and k not in ("sin", "spouse_sin")})
        db.add(esc)
        state["_escalate_logged"] = True
        op = _operator(tenant)
        delivered, how = False, "no operator number is set"
        if op:
            # Staff call the client back, so the alert must carry enough to dial without
            # opening the dashboard: who, what number, and what they were doing.
            delivered, how = await _alert_staff(
                tenant, op,
                state.get("full_name") or state.get("corporation_name") or "Name not given yet",
                _phone_for_staff(sess.wa_number, state),
                state.get("service_type") or "not chosen yet",
                state.get("_escalate_reason") or "client requested staff")
        esc.context_json = {**(esc.context_json or {}),
                            "alert": f"delivered via {how}" if delivered else f"NOT delivered: {how}"}
        if not delivered:                                  # never leave a promise silently broken
            reply += _alert_failed_note()

    if done and state.get("_done") and state.get("_escalate"):   # handed off to staff (e.g. Quebec) - not a filing
        pass                                                     # escalation already logged above
    elif done and state.get("_done") and state.get("service_type") == "Others":   # enquiry, not a filing
        if not state.get("_enquiry_logged"):                     # capture for staff, no tax client
            db.add(Escalation(tenant_id=tenant.id, session_id=sess.id, reason="general enquiry",
                              context_json={"enquiry": state.get("others_enquiry")}))
            state["_enquiry_logged"] = True
    elif state.get("shared_info"):        # checklist-only service - details typed straight into chat
        if not state.get("_shared_logged"):      # one queue entry per session; state holds them all
            db.add(Escalation(tenant_id=tenant.id, session_id=sess.id,
                              reason=f"{state.get('service_type')} - details shared in chat",
                              context_json={"shared_info": state["shared_info"]}))
            state["_shared_logged"] = True
        op = _operator(tenant)                   # forward each message so staff see it as it arrives
        if op:
            try:
                await send_text(tenant, op, f"📄 {state.get('service_type')} details from "
                                            f"{_who(sess.wa_number)}:\n\n{state['shared_info'][-1]}")
            except Exception as e:
                log.warning("shared-info forward failed: %s", e)
    # Only Personal Tax is a real filing; Corporate/GST/Business Reg are checklist-only.
    elif (done and state.get("_done") and sess.client_id is None
          and state.get("service_type") == "Personal or Individual Tax"):
        sess.conversation_state_json = state
        client, sub = await submission.materialize(db, tenant, sess)
        for k in SESSION_SECRET_KEYS:        # the client record now holds them encrypted; drop the
            state.pop(k, None)               # working copy, or the save below puts them back
        state["_drive_pending"] = sub.id     # uploaded to Drive after the commit and the reply
        op = _operator(tenant)
        if op:                                   # deliver the summary PDF to the operator
            try:
                pdf = await pdf_generator.generate_tax_summary_pdf(db, client.id)
                mid = await upload_media(tenant, pdf, "application/pdf", f"summary_{client.id}.pdf")
                await send_document(tenant, op, mid, f"summary_{client.id}.pdf",
                                    caption=f"New submission: {client.full_name}")
            except Exception as e:
                print(f"[whatsapp] operator delivery failed: {e}")

    sess.conversation_state_json = state
    return reply
