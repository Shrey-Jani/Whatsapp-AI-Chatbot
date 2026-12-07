"""One-time: remove readable SINs from chat sessions saved before they were encrypted.

    python -m scripts.scrub_session_sins            # DRY RUN: shows what it would do, changes nothing
    python -m scripts.scrub_session_sins --apply    # does it

For each session still holding a readable SIN / spouse SIN:
  - finished intake (linked to a client record, which keeps its own encrypted copy): the SIN is removed
  - unfinished intake (nothing else holds it): the SIN is encrypted in place
Values are never printed - only session ids and what would happen to them. Safe to re-run.
"""
import asyncio
import json
import sys

from sqlalchemy import text

from app.config import settings
from app.database import Session
from app.security import SESSION_SECRET_KEYS, protect_state


def _readable(state: dict) -> list:
    return [k for k in SESSION_SECRET_KEYS
            if isinstance(state.get(k), str) and state[k] and not state[k].startswith("enc:")]


async def main(apply: bool):
    async with Session() as db:
        rows = (await db.execute(text("""
            select s.id, s.client_id, s.conversation_state_json, c.sin
            from chat_sessions s left join clients c on c.id = s.client_id
            where s.conversation_state_json ? 'sin' or s.conversation_state_json ? 'spouse_sin'
            order by s.id"""))).all()

        plan = []
        for sid, client_id, state, client_sin in rows:
            if isinstance(state, str):
                state = json.loads(state)
            keys = _readable(state)
            if not keys:
                continue
            if client_id is not None and client_sin:
                new, action = {k: v for k, v in state.items() if k not in keys}, "remove (client record holds it)"
            else:
                new, action = protect_state(state), "encrypt in place"
            plan.append((sid, keys, action, new))

        print(f"{len(rows)} session(s) mention a SIN field; {len(plan)} hold a readable one.")
        for sid, keys, action, _ in plan:
            print(f"  session {sid}: {', '.join(keys)} -> {action}")
        if not plan:
            print("Nothing to do.")
            return
        if not apply:
            print("\nDRY RUN - nothing was changed. Re-run with --apply to do it.")
            return
        if any(a == "encrypt in place" for _, _, a, _ in plan) and not settings.sin_encryption_key:
            print("\nSIN_ENCRYPTION_KEY is not set, so unfinished sessions can't be encrypted. Nothing changed.")
            return
        for sid, _, _, new in plan:
            await db.execute(text("update chat_sessions set conversation_state_json = cast(:j as jsonb) where id = :i"),
                             {"j": json.dumps(new), "i": sid})
        await db.commit()
        print(f"\nDone: {len(plan)} session(s) updated.")


if __name__ == "__main__":
    asyncio.run(main("--apply" in sys.argv))
