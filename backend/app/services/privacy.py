"""Deleting everything Echo stores about a user (task 6.4, extended for Echo v2 as B8 / E3).

Order:
  1. Personal voices: each one is deleted at ElevenLabs (DELETE /v1/voices/{voice_id}). Success sets
     the voice's status to "deleted"; a failure sets "delete_failed" (the voice still exists at
     ElevenLabs and can be retried). Either way it can never be played again (only "ready" plays).
  2. Cached spoken audio of every sentence text and version text.
  3. Every user document: v1's collections plus confusion_counts, sentence_versions, approvals, traces.
  4. The users document and the upload folder.
The counts returned are what actually happened, including voices that could not be deleted.
"""

from datetime import UTC, datetime

from app.services import storage, tts, voices

USER_COLLECTIONS = (
    "enrollment_samples",
    "personal_words",
    "utterances",
    "style_profiles",
    "confusion_counts",
    "sentence_versions",
    "approvals",
    "traces",
)


async def delete_voices(db, user_id: str, client=None) -> dict:
    """Delete the user's personal voices at ElevenLabs. Returns {"deleted": n, "delete_failed": n}."""
    counts = {"deleted": 0, "delete_failed": 0}
    async for v in db.voices.find({"owner_user_id": user_id, "status": {"$ne": "deleted"}}):
        ok = True
        if v.get("elevenlabs_voice_id"):  # a pending/failed design never reached ElevenLabs
            ok = await voices.delete_elevenlabs_voice(v["elevenlabs_voice_id"], client=client)
        status = "deleted" if ok else "delete_failed"
        await db.voices.update_one({"_id": v["_id"]}, {"$set": {"status": status, "updated_at": datetime.now(UTC)}})
        counts[status] += 1
    return counts


async def delete_everything(db, user: dict, client=None) -> dict:
    """Remove every document, every recording, the cached spoken audio and the personal voices.

    `user` is the users document. Returns counts of what was removed (and what could not be).
    """
    user_id = str(user["_id"])
    voice_counts = await delete_voices(db, user_id, client=client)

    texts: set[str] = set()
    async for u in db.utterances.find({"user_id": user_id}, {"sentence": 1, "final_text": 1}):
        texts.update(t for t in (u.get("sentence"), u.get("final_text")) if t)
    async for v in db.sentence_versions.find({"user_id": user_id}, {"text": 1}):
        if v.get("text"):
            texts.add(v["text"])
    cached = await tts.forget(texts)

    deleted = {name: (await db[name].delete_many({"user_id": user_id})).deleted_count for name in USER_COLLECTIONS}
    await db.users.delete_one({"_id": user["_id"]})
    await storage.delete_user_folder(user_id)
    return {"deleted": deleted, "cached_audio_removed": cached, "voices": voice_counts}
