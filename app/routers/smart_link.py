import re
import secrets
from urllib.parse import urlparse
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from app.db import get_connection
from app.security import get_current_user, require_affiliate

router = APIRouter(tags=["Smart Links"])

CODE_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
SHORT_CODE_PATTERN = re.compile(r"^[a-zA-Z0-9]{4,32}$")


class SmartLinkCreate(BaseModel):
    campaign_id: int = Field(gt=0)


def _generate_code(length: int = 7) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def _is_safe_redirect_url(url: str | None) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


@router.post("/api/smart-links")
def get_or_create_smart_link(payload: SmartLinkCreate, user: dict = Depends(get_current_user)):
    aff = require_affiliate(user)
    affiliate_id = aff["affiliate_id"]

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    sl.id,
                    sl.campaign_id,
                    sl.affiliate_id,
                    sl.short_code,
                    sl.click_count,
                    c.status AS campaign_status,
                    p.product_url
                FROM smart_links sl
                JOIN campaigns c ON c.id = sl.campaign_id
                JOIN products p ON p.id = c.product_id
                WHERE sl.campaign_id = %s AND sl.affiliate_id = %s
                """,
                (payload.campaign_id, affiliate_id),
            )
            existing = cur.fetchone()
            if existing:
                if existing["campaign_status"] != "active":
                    raise HTTPException(
                        status_code=400,
                        detail="Campaign sedang tidak aktif.",
                    )
                if not _is_safe_redirect_url(existing["product_url"]):
                    raise HTTPException(
                        status_code=400,
                        detail="URL produk pada campaign tidak valid.",
                    )
                return {
                    "id": existing["id"],
                    "campaign_id": existing["campaign_id"],
                    "affiliate_id": existing["affiliate_id"],
                    "short_code": existing["short_code"],
                    "click_count": existing["click_count"],
                    "product_url": existing["product_url"],
                    "redirect_path": f"/r/{existing['short_code']}",
                }

            cur.execute(
                """
                SELECT c.id, c.status, p.product_url
                FROM campaigns c
                JOIN products p ON p.id = c.product_id
                WHERE c.id = %s
                """,
                (payload.campaign_id,),
            )
            camp = cur.fetchone()
            if not camp:
                raise HTTPException(status_code=404, detail="Campaign tidak ditemukan.")
            if camp["status"] != "active":
                raise HTTPException(status_code=400, detail="Campaign tidak aktif.")
            if not _is_safe_redirect_url(camp["product_url"]):
                raise HTTPException(status_code=400, detail="URL produk pada campaign tidak valid.")

            cur.execute("SELECT id FROM affiliates WHERE id = %s", (affiliate_id,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Profil Affiliate tidak ditemukan.")

            new_id = None
            short_code = None
            for _ in range(7):
                candidate = _generate_code()
                try:
                    cur.execute(
                        """
                        INSERT INTO smart_links (campaign_id, affiliate_id, short_code, click_count)
                        VALUES (%s, %s, %s, 0)
                        """,
                        (payload.campaign_id, affiliate_id, candidate),
                    )
                    new_id = cur.lastrowid
                    short_code = candidate
                    break
                except Exception:
                    continue

            if not new_id or not short_code:
                raise HTTPException(status_code=500, detail="Gagal membuat kode unik Smart Link.")

        conn.commit()
        return {
            "id": new_id,
            "campaign_id": payload.campaign_id,
            "affiliate_id": affiliate_id,
            "short_code": short_code,
            "click_count": 0,
            "product_url": camp["product_url"],
            "redirect_path": f"/r/{short_code}",
        }
    except HTTPException:
        if conn:
            conn.rollback()
        raise
    except Exception as exc:
        if conn:
            conn.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.get("/r/{short_code}")
def redirect_smart_link(short_code: str, request: Request):
    clean_code = (short_code or "").strip()
    if not clean_code or not SHORT_CODE_PATTERN.match(clean_code):
        raise HTTPException(status_code=404, detail="Tautan tidak ditemukan.")

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT sl.id, p.product_url
                FROM smart_links sl
                JOIN campaigns c ON c.id = sl.campaign_id
                JOIN products p ON p.id = c.product_id
                WHERE sl.short_code = %s
                """,
                (clean_code,),
            )
            row = cur.fetchone()
            if not row or not _is_safe_redirect_url(row["product_url"]):
                raise HTTPException(
                    status_code=404,
                    detail="Tautan tidak ditemukan atau URL tujuan tidak valid.",
                )

            ua = (request.headers.get("user-agent") or "")[:255]
            ref = (request.headers.get("referer") or "")[:255]

            cur.execute(
                "INSERT INTO link_clicks (smart_link_id, user_agent, referer) VALUES (%s, %s, %s)",
                (row["id"], ua, ref),
            )
            cur.execute(
                "UPDATE smart_links SET click_count = click_count + 1 WHERE id = %s",
                (row["id"],),
            )
        conn.commit()
        return RedirectResponse(url=row["product_url"].strip(), status_code=302)
    except HTTPException:
        if conn:
            conn.rollback()
        raise
    except Exception as exc:
        if conn:
            conn.rollback()
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()