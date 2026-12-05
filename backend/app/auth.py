"""B1 User token (Echo v2, task S1.1).

Every user gets one random secret token when they sign up. Only its SHA-256 hash is stored
(users.token_hash), so a database leak does not leak working tokens. Every route that acts
for a user reads the caller from `Authorization: Bearer <token>`, never from a user_id in the
body, query or path. Tokens are never logged.

401 reasons (in "detail"): missing_token, malformed_token, invalid_token, token_user_mismatch.
"""

import hashlib
import hmac
import secrets

from fastapi import Depends, Header, HTTPException

from app.db import get_db

# 32 random bytes -> 43 URL-safe characters.
TOKEN_BYTES = 32


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> tuple[str, str]:
    """(token to hand to the user once, hash to store)."""
    token = secrets.token_urlsafe(TOKEN_BYTES)
    return token, hash_token(token)


async def issue_token(db, user_oid) -> str:
    """Give the user a fresh token (replacing any old one) and return it. Shown only once."""
    token, token_hash = new_token()
    await db.users.update_one({"_id": user_oid}, {"$set": {"token_hash": token_hash}})
    return token


def unauthorized(reason: str) -> HTTPException:
    return HTTPException(status_code=401, detail=reason, headers={"WWW-Authenticate": "Bearer"})


async def current_user(authorization: str | None = Header(None)) -> dict:
    """FastAPI dependency: the users document of the caller, or 401."""
    if not authorization:
        raise unauthorized("missing_token")
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        raise unauthorized("malformed_token")
    token_hash = hash_token(token)
    user = await get_db().users.find_one({"token_hash": token_hash})
    if user is None or not hmac.compare_digest(str(user.get("token_hash", "")), token_hash):
        raise unauthorized("invalid_token")
    return user


async def current_user_id(user: dict = Depends(current_user)) -> str:
    """FastAPI dependency: the caller's user_id (string form of users._id)."""
    return str(user["_id"])


def ensure_same_user(claimed_user_id: str | None, caller: dict) -> None:
    """Older clients still send a user_id. It is never trusted: if it names anyone other than
    the token's owner the request is refused with 401 (someone else's token)."""
    if claimed_user_id is not None and claimed_user_id != str(caller["_id"]):
        raise unauthorized("token_user_mismatch")
