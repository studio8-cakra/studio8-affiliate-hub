from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from app.db import get_connection
from app.security import get_current_user, require_affiliate, require_seller

router = APIRouter(prefix="/api/sample-requests", tags=["Sample Requests"])


class SampleRequestCreate(BaseModel):
    campaign_id: int = Field(gt=0)
    affiliate_id: Optional[int] = Field(default=None, gt=0)
    variant_note: Optional[str] = Field(default="", max_length=255)
    creator_pitch: Optional[str] = Field(default="", max_length=500)


class RejectPayload(BaseModel):
    rejection_reason: str = Field(min_length=2, max_length=255)


class ShipPayload(BaseModel):
    courier_name: str = Field(min_length=2, max_length=100)
    tracking_number: str = Field(min_length=3, max_length=100)


class SubmitContentPayload(BaseModel):
    platform: Literal["tiktok", "shopee", "instagram", "youtube"]
    content_url: str = Field(min_length=8, max_length=500, pattern=r"^https?://.+")
    notes: Optional[str] = Field(default="", max_length=500)


class CompletePayload(BaseModel):
    seller_rating: int = Field(ge=1, le=5, default=5)


@router.get("")
def list_sample_requests(
    status: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            sql = """
                SELECT
                    sr.id,
                    sr.campaign_id,
                    sr.affiliate_id,
                    sr.variant_note,
                    sr.creator_pitch,
                    sr.status,
                    sr.rejection_reason,
                    sr.courier_name,
                    sr.tracking_number,
                    sr.seller_rating,
                    sr.created_at,
                    c.title AS campaign_title,
                    s.id AS seller_id,
                    s.platform,
                    a.full_name AS affiliate_name,
                    a.niche,
                    cs.content_url,
                    cs.is_verified AS content_verified
                FROM sample_requests sr
                JOIN campaigns c ON c.id = sr.campaign_id
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                JOIN affiliates a ON a.id = sr.affiliate_id
                LEFT JOIN content_submissions cs ON cs.sample_request_id = sr.id
                WHERE 1=1
            """
            params = []

            if user.get("role") == "seller" and user.get("seller_id"):
                sql += " AND s.seller_id = %s"
                params.append(user["seller_id"])
            elif user.get("role") == "affiliate" and user.get("affiliate_id"):
                sql += " AND sr.affiliate_id = %s"
                params.append(user["affiliate_id"])
            else:
                raise HTTPException(
                    status_code=403,
                    detail="Peran pengguna tidak memiliki akses antrean sampel.",
                )

            if status and status != "all":
                sql += " AND sr.status = %s"
                params.append(status)

            sql += " ORDER BY sr.created_at DESC, sr.id DESC"
            cur.execute(sql, params)
            return cur.fetchall()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.post("", status_code=201)
def create_sample_request(
    payload: SampleRequestCreate,
    user: dict = Depends(get_current_user),
):
    aff = require_affiliate(user)
    affiliate_id = aff["affiliate_id"]
    if payload.affiliate_id is not None and payload.affiliate_id != affiliate_id:
        raise HTTPException(
            status_code=403,
            detail="Anda tidak dapat mengajukan sampel atas nama akun affiliate lain.",
        )

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, status, sample_quota, sample_used FROM campaigns WHERE id = %s",
                (payload.campaign_id,),
            )
            camp = cur.fetchone()
            if not camp or camp["status"] != "active":
                raise HTTPException(
                    status_code=400,
                    detail="Campaign tidak aktif atau tidak ditemukan.",
                )
            if camp["sample_used"] >= camp["sample_quota"]:
                raise HTTPException(
                    status_code=400,
                    detail="Kuota sampel campaign sudah habis.",
                )

            cur.execute("SELECT id FROM affiliates WHERE id = %s", (affiliate_id,))
            if not cur.fetchone():
                raise HTTPException(
                    status_code=404,
                    detail="Profil affiliate tidak ditemukan.",
                )

            cur.execute(
                """
                SELECT id FROM sample_requests
                WHERE campaign_id = %s AND affiliate_id = %s
                """,
                (payload.campaign_id, affiliate_id),
            )
            if cur.fetchone():
                raise HTTPException(
                    status_code=400,
                    detail="Anda sudah mengajukan sampel untuk campaign ini.",
                )

            cur.execute(
                """
                INSERT INTO sample_requests (campaign_id, affiliate_id, variant_note, creator_pitch, status)
                VALUES (%s, %s, %s, %s, 'pending')
                """,
                (
                    payload.campaign_id,
                    affiliate_id,
                    (payload.variant_note or "").strip() or None,
                    (payload.creator_pitch or "").strip() or None,
                ),
            )
            req_id = cur.lastrowid
        conn.commit()
        return {
            "id": req_id,
            "status": "pending",
            "message": "Pengajuan sampel berhasil dikirim.",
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


@router.patch("/{request_id}/approve")
def approve_sample_request(
    request_id: int,
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT sr.id, sr.status, sr.campaign_id, c.sample_quota, c.sample_used
                FROM sample_requests sr
                JOIN campaigns c ON c.id = sr.campaign_id
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE sr.id = %s AND s.seller_id = %s
                FOR UPDATE
                """,
                (request_id, seller_id),
            )
            req_row = cur.fetchone()
            if not req_row:
                raise HTTPException(
                    status_code=404,
                    detail="Pengajuan sampel tidak ditemukan atau bukan milik toko Anda.",
                )
            if req_row["status"] != "pending":
                raise HTTPException(
                    status_code=400,
                    detail=f"Status saat ini '{req_row['status']}', tidak bisa di-approve.",
                )
            if req_row["sample_used"] >= req_row["sample_quota"]:
                raise HTTPException(
                    status_code=400,
                    detail="Kuota sampel campaign sudah habis.",
                )

            cur.execute(
                "UPDATE sample_requests SET status = 'approved' WHERE id = %s",
                (request_id,),
            )
            cur.execute(
                "UPDATE campaigns SET sample_used = sample_used + 1 WHERE id = %s",
                (req_row["campaign_id"],),
            )
        conn.commit()
        return {
            "id": request_id,
            "status": "approved",
            "message": "Pengajuan sampel disetujui.",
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


@router.patch("/{request_id}/reject")
def reject_sample_request(
    request_id: int,
    payload: RejectPayload,
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT sr.id, sr.status
                FROM sample_requests sr
                JOIN campaigns c ON c.id = sr.campaign_id
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE sr.id = %s AND s.seller_id = %s
                FOR UPDATE
                """,
                (request_id, seller_id),
            )
            req_row = cur.fetchone()
            if not req_row:
                raise HTTPException(
                    status_code=404,
                    detail="Pengajuan sampel tidak ditemukan atau bukan milik toko Anda.",
                )
            if req_row["status"] != "pending":
                raise HTTPException(
                    status_code=400,
                    detail="Hanya pengajuan berstatus pending yang bisa ditolak.",
                )

            cur.execute(
                """
                UPDATE sample_requests
                SET status = 'rejected', rejection_reason = %s
                WHERE id = %s
                """,
                (payload.rejection_reason.strip(), request_id),
            )
        conn.commit()
        return {
            "id": request_id,
            "status": "rejected",
            "message": "Pengajuan sampel ditolak.",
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


@router.patch("/{request_id}/ship")
def ship_sample_request(
    request_id: int,
    payload: ShipPayload,
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT sr.id, sr.status
                FROM sample_requests sr
                JOIN campaigns c ON c.id = sr.campaign_id
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE sr.id = %s AND s.seller_id = %s
                FOR UPDATE
                """,
                (request_id, seller_id),
            )
            req_row = cur.fetchone()
            if not req_row:
                raise HTTPException(
                    status_code=404,
                    detail="Pengajuan sampel tidak ditemukan atau bukan milik toko Anda.",
                )
            if req_row["status"] != "approved":
                raise HTTPException(
                    status_code=400,
                    detail="Input resi hanya bisa dilakukan setelah status approved.",
                )

            cur.execute(
                """
                UPDATE sample_requests
                SET status = 'shipped', courier_name = %s, tracking_number = %s
                WHERE id = %s
                """,
                (payload.courier_name.strip(), payload.tracking_number.strip(), request_id),
            )
        conn.commit()
        return {
            "id": request_id,
            "status": "shipped",
            "tracking_number": payload.tracking_number.strip(),
            "message": "Resi pengiriman disimpan.",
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


@router.post("/{request_id}/submit")
def submit_sample_content(
    request_id: int,
    payload: SubmitContentPayload,
    user: dict = Depends(get_current_user),
):
    aff = require_affiliate(user)
    affiliate_id = aff["affiliate_id"]
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, status FROM sample_requests WHERE id = %s AND affiliate_id = %s FOR UPDATE",
                (request_id, affiliate_id),
            )
            req_row = cur.fetchone()
            if not req_row:
                raise HTTPException(
                    status_code=404,
                    detail="Pengajuan sampel tidak ditemukan pada akun Affiliate Anda.",
                )
            if req_row["status"] not in ("approved", "shipped", "received", "submitted"):
                raise HTTPException(
                    status_code=400,
                    detail="Status pengajuan belum siap untuk setor konten.",
                )

            clean_url = payload.content_url.strip()
            clean_notes = (payload.notes or "").strip() or None

            cur.execute(
                "SELECT id FROM content_submissions WHERE sample_request_id = %s",
                (request_id,),
            )
            existing_sub = cur.fetchone()
            if existing_sub:
                cur.execute(
                    """
                    UPDATE content_submissions
                    SET platform = %s, content_url = %s, notes = %s, is_verified = FALSE
                    WHERE sample_request_id = %s
                    """,
                    (payload.platform, clean_url, clean_notes, request_id),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO content_submissions (sample_request_id, platform, content_url, notes, is_verified)
                    VALUES (%s, %s, %s, %s, FALSE)
                    """,
                    (request_id, payload.platform, clean_url, clean_notes),
                )

            cur.execute(
                "UPDATE sample_requests SET status = 'submitted' WHERE id = %s",
                (request_id,),
            )
        conn.commit()
        return {
            "id": request_id,
            "status": "submitted",
            "content_url": clean_url,
            "message": "Link konten berhasil disetor.",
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


@router.patch("/{request_id}/complete")
def complete_sample_request(
    request_id: int,
    payload: CompletePayload,
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT sr.id, sr.status
                FROM sample_requests sr
                JOIN campaigns c ON c.id = sr.campaign_id
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE sr.id = %s AND s.seller_id = %s
                FOR UPDATE
                """,
                (request_id, seller_id),
            )
            req_row = cur.fetchone()
            if not req_row:
                raise HTTPException(
                    status_code=404,
                    detail="Pengajuan sampel tidak ditemukan atau bukan milik toko Anda.",
                )
            if req_row["status"] != "submitted":
                raise HTTPException(
                    status_code=400,
                    detail="Hanya konten berstatus submitted yang bisa diverifikasi.",
                )

            cur.execute(
                "UPDATE content_submissions SET is_verified = TRUE WHERE sample_request_id = %s",
                (request_id,),
            )
            cur.execute(
                """
                UPDATE sample_requests
                SET status = 'completed', seller_rating = %s
                WHERE id = %s
                """,
                (payload.seller_rating, request_id),
            )
        conn.commit()
        return {
            "id": request_id,
            "status": "completed",
            "seller_rating": payload.seller_rating,
            "message": "Sampel ditandai selesai.",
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