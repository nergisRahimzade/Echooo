"""L7 hook point (Echo v2): called by B4's confirm route after an approval is saved.

A no-op for now, and always one while the LEARN_ON_FIX switch is off (the default). Nergis's
learn-on-fix (services/learn_on_fix.py) plugs in here. Its result, {patterns, fixes_learned_from},
is stored on the sentence's trace for GET /traces/latest. The confirm route catches and logs
anything this raises, so learning can never block or undo a confirm.
"""

from app.config import get_settings


async def on_confirm(db, user_id: str, sentence_id: str, version: dict) -> dict | None:
    if not get_settings().learn_on_fix:
        return None
    return None  # L7 not wired yet
