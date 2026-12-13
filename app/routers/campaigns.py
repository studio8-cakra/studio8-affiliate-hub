from datetime import date
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from app.db import get_connection
from app.security import get_current_user, require_seller

router = APIRouter(prefix="/api/campaigns", tags=["Campaigns"])

CampaignStatus = Literal["draft", "active", "paused", "closed"]


class CampaignCreate(BaseModel):
    product_id: int = Field(gt=0)
    title: str = Field(min_length=2, max_length=200)
    sample_quota: int = Field(ge=0, default=0)
    min_followers: int = Field(ge=0, default=0)
    commission_rate: float = Field(ge=0, le=100, default=0.0)
    extra_bonus_note: Optional[str] = Field(default=None, max_length=255)
    content_brief: str = Field(min_length=2)
    status: CampaignStatus = "active"
    deadline_date: Optional[date] = None

    @field_validator("title", "content_brief")
    @classmethod
    def validate_non_blank(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Field tidak boleh kosong atau kurang dari 2 karakter.")
        return cleaned


class CampaignUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=200)
    sample_quota: Optional[int] = Field(default=None, ge=0)
    min_followers: Optional[int] = Field(default=None, ge=0)
    commission_rate: Optional[float] = Field(default=None, ge=0, le=100)
    extra_bonus_note: Optional[str] = Field(default=None, max_length=255)
    content_brief: Optional[str] = Field(default=None, min_length=2)
    status: Optional[CampaignStatus] = None
    deadline_date: Optional[date] = None

    @field_validator("title", "content_brief")
    @classmethod
    def validate_optional_non_blank(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Field tidak boleh kosong atau kurang dari 2 karakter.")
        return cleaned


@router.get("")
def list_campaigns(
    platform: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    store_id: Optional[int] = Query(default=None, gt=0),
):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            sql = """
                SELECT
                    c.id,
                    c.product_id,
                    c.title,
                    c.sample_quota,
                    c.sample_used,
                    c.min_followers,
                    c.commission_rate,
                    c.extra_bonus_note,
                    c.content_brief,
                    c.status,
                    c.deadline_date,
                    c.created_at,
                    p.name AS product_name,
                    p.category AS product_category,
                    p.price AS product_price,
                    p.product_url,
                    p.image_url,
                    s.id AS store_id,
                    s.seller_id,
                    s.store_name,
                    s.platform
                FROM campaigns c
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE 1=1
            """
            params = []

            if platform and platform != "all":
                sql += " AND s.platform = %s"
                params.append(platform)

            if status and status != "all":
                sql += " AND c.status = %s"
                params.append(status)

            if store_id:
                sql += " AND s.id = %s"
                params.append(store_id)

            sql += " ORDER BY c.id DESC"
            cur.execute(sql, params)
            return cur.fetchall()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.get("/{campaign_id}")
def get_campaign(campaign_id: int):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    c.id,
                    c.product_id,
                    c.title,
                    c.sample_quota,
                    c.sample_used,
                    c.min_followers,
                    c.commission_rate,
                    c.extra_bonus_note,
                    c.content_brief,
                    c.status,
                    c.deadline_date,
                    c.created_at,
                    p.name AS product_name,
                    p.category AS product_category,
                    p.price AS product_price,
                    p.product_url,
                    p.image_url,
                    s.id AS store_id,
                    s.seller_id,
                    s.store_name,
                    s.platform
                FROM campaigns c
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE c.id = %s
                """,
                (campaign_id,),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Campaign tidak ditemukan.")
            return row
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.post("", status_code=201)
def create_campaign(payload: CampaignCreate, user: dict = Depends(get_current_user)):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.id
                FROM products p
                JOIN stores s ON s.id = p.store_id
                WHERE p.id = %s AND s.seller_id = %s
                """,
                (payload.product_id, seller_id),
            )
            if not cur.fetchone():
                raise HTTPException(
                    status_code=404,
                    detail="Produk tidak ditemukan atau bukan milik toko seller Anda.",
                )

            cur.execute(
                """
                INSERT INTO campaigns (
                    product_id,
                    title,
                    sample_quota,
                    sample_used,
                    min_followers,
                    commission_rate,
                    extra_bonus_note,
                    content_brief,
                    status,
                    deadline_date
                )
                VALUES (%s, %s, %s, 0, %s, %s, %s, %s, %s, %s)
                """,
                (
                    payload.product_id,
                    payload.title,
                    payload.sample_quota,
                    payload.min_followers,
                    payload.commission_rate,
                    (payload.extra_bonus_note or "").strip() or None,
                    payload.content_brief,
                    payload.status,
                    payload.deadline_date,
                ),
            )
            camp_id = cur.lastrowid
        conn.commit()
        return {
            "id": camp_id,
            "status": payload.status,
            "message": "Campaign berhasil dibuat.",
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


@router.patch("/{campaign_id}")
def update_campaign(
    campaign_id: int,
    payload: CampaignUpdate,
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Tidak ada perubahan yang dikirim.")

    if "extra_bonus_note" in updates and updates["extra_bonus_note"] is not None:
        updates["extra_bonus_note"] = updates["extra_bonus_note"].strip() or None

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.id, c.sample_used
                FROM campaigns c
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE c.id = %s AND s.seller_id = %s
                FOR UPDATE
                """,
                (campaign_id, seller_id),
            )
            camp = cur.fetchone()
            if not camp:
                raise HTTPException(
                    status_code=404,
                    detail="Campaign tidak ditemukan atau bukan milik toko Anda.",
                )

            if "sample_quota" in updates and updates["sample_quota"] < camp["sample_used"]:
                raise HTTPException(
                    status_code=400,
                    detail="Kuota sampel tidak boleh lebih kecil dari sample_used yang sudah terpakai.",
                )

            set_clause = ", ".join(f"{col} = %s" for col in updates.keys())
            params = list(updates.values()) + [campaign_id]
            cur.execute(f"UPDATE campaigns SET {set_clause} WHERE id = %s", params)
        conn.commit()
        return {"id": campaign_id, "message": "Campaign berhasil diperbarui."}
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