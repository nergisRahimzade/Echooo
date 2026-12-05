"""L7 hook point (Echo v2): called by B4's confirm route after an approval is saved.

Runs L7 learn-on-fix (services/learn_on_fix.py): the confirmed text joins the phrase bank (as a v1
thumbs-up did), and with LEARN_ON_FIX on the error counts learn from it. Returns None while the
switch is off; otherwise {patterns: [{text, ...}], fixes_learned_from, ...}, stored on the
sentence's trace for GET /traces/latest. The confirm route catches and logs
anything this raises, so learning can never block or undo a confirm.
"""



async def on_confirm(db, user_id: str, sentence_id: str, version: dict) -> dict | None:
    from app.services import learn_on_fix

    return await learn_on_fix.on_confirm(db, user_id, sentence_id, version)
