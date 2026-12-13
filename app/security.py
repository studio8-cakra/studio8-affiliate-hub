import base64
import hashlib
import hmac
import json
import logging
import os
import time
from fastapi import Header, HTTPException

logger = logging.getLogger(__name__)

DEFAULT_SECRET_FALLBACK = "ganti-dengan-kunci-rahasia-panjang-di-env"
SECRET_KEY = os.getenv("APP_SECRET_KEY", DEFAULT_SECRET_FALLBACK)
TOKEN_TTL_SECONDS = int(os.getenv("TOKEN_TTL_SECONDS", "86400"))  # 24 jam

if SECRET_KEY == DEFAULT_SECRET_FALLBACK:
    logger.warning(
        "APP_SECRET_KEY masih memakai nilai default fallback. Set APP_SECRET_KEY yang kuat di environment sebelum produksi."
    )


def hash_password(raw: str) -> str:
    salt = os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return f"pbkdf2${salt}${digest}"


def verify_password(raw: str, stored_hash: str) -> bool:
    if not raw or not stored_hash:
        return False
    # Kompatibilitas seed awal lokal
    if stored_hash == "demo_hash" and raw == "demo123":
        return True
    if stored_hash.startswith("pbkdf2$"):
        try:
            _, salt, expected = stored_hash.split("$", 2)
            actual = hashlib.pbkdf2_hmac("sha256", raw.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
            return hmac.compare_digest(actual, expected)
        except ValueError:
            return False
    # Kompatibilitas SHA-256 lama jika ada
    legacy_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy_sha, stored_hash)


def create_session_token(payload: dict) -> str:
    data = {**payload, "exp": int(time.time()) + TOKEN_TTL_SECONDS}
    raw_json = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64_payload = base64.urlsafe_b64encode(raw_json).decode("utf-8").rstrip("=")
    sig = hmac.new(SECRET_KEY.encode("utf-8"), b64_payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{b64_payload}.{sig}"


def decode_session_token(token: str) -> dict:
    try:
        if not token or "." not in token:
            raise HTTPException(status_code=401, detail="Format token sesi tidak valid.")

        b64_payload, sig = token.split(".", 1)
        expected_sig = hmac.new(
            SECRET_KEY.encode("utf-8"), b64_payload.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            raise HTTPException(status_code=401, detail="Token sesi tidak valid.")

        padded = b64_payload + "=" * (-len(b64_payload) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if not isinstance(payload, dict):
            raise HTTPException(status_code=401, detail="Format token sesi tidak valid.")
        if int(payload.get("exp", 0)) < int(time.time()):
            raise HTTPException(status_code=401, detail="Token sesi sudah kedaluwarsa. Silakan login ulang.")
        return payload
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Format token sesi tidak valid.")


def get_current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Header Authorization Bearer token diperlukan.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Header Authorization Bearer token diperlukan.")
    return decode_session_token(token)


def require_seller(user: dict) -> dict:
    if user.get("role") != "seller" or not user.get("seller_id"):
        raise HTTPException(status_code=403, detail="Akses khusus akun Seller.")
    return user


def require_affiliate(user: dict) -> dict:
    if user.get("role") != "affiliate" or not user.get("affiliate_id"):
        raise HTTPException(status_code=403, detail="Akses khusus akun Affiliate.")
    return user