"""L7 hook point (Echo v2): called by B4's confirm route after an approval is saved.

A no-op for now. Nergis's learn-on-fix (services/learn_on_fix.py, behind LEARN_ON_FIX) plugs in
here. The confirm route catches and logs anything this raises, so learning can never block or
undo a confirm.
"""


async def on_confirm(db, user_id: str, sentence_id: str, version: dict) -> None:
    return None
