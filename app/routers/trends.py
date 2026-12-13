import csv
import io
from typing import Literal, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from app.db import get_connection
from app.security import get_current_user, require_seller

router = APIRouter(prefix="/api/market-trends", tags=["Market Trends"])

ALLOWED_PLATFORMS = {"tiktok_shop", "tokopedia", "shopee", "lazada"}
MAX_CSV_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_CSV_ROWS = 5000


def _normalize_platform(raw: Optional[str], fallback: str = "tiktok_shop") -> str:
    val = (raw or "").strip().lower()
    if val in ("tiktok", "tiktokshop", "tiktok_shop"):
        return "tiktok_shop"
    if val in ALLOWED_PLATFORMS:
        return val
    return fallback


def _parse_int(val: Optional[str], default: int = 0) -> int:
    if val is None or str(val).strip() == "":
        return default
    cleaned = str(val).replace(".", "").replace(",", "").strip()
    try:
        num = int(float(cleaned))
        return max(0, num)
    except ValueError:
        return default


def _parse_float(val: Optional[str], default: Optional[float] = None) -> Optional[float]:
    if val is None or str(val).strip() == "":
        return default
    cleaned = str(val).replace("%", "").replace(",", ".").strip()
    try:
        return float(cleaned)
    except ValueError:
        return default


@router.get("")
def list_market_trends(
    platform: Optional[str] = Query(default="all"),
    sort_by: Literal["sold_count", "rating"] = Query(default="sold_count"),
    limit: int = Query(default=50, ge=1, le=200),
):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            sql = """
                SELECT
                    id,
                    platform,
                    category,
                    product_name,
                    sold_count,
                    rating,
                    commission_rate,
                    trend_note,
                    snapshot_label,
                    created_at
                FROM market_trend_items
                WHERE 1=1
            """
            params = []

            if platform and platform.strip().lower() != "all":
                normalized_plat = _normalize_platform(platform, fallback="")
                if normalized_plat not in ALLOWED_PLATFORMS:
                    raise HTTPException(status_code=400, detail="Platform tidak valid.")
                sql += " AND platform = %s"
                params.append(normalized_plat)

            order_col = (
                "rating DESC, sold_count DESC, id DESC"
                if sort_by == "rating"
                else "sold_count DESC, rating DESC, id DESC"
            )
            sql += f" ORDER BY {order_col} LIMIT %s"
            params.append(limit)

            cur.execute(sql, params)
            return cur.fetchall()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.post("/import-csv", status_code=201)
async def import_market_trends_csv(
    file: UploadFile = File(...),
    default_platform: str = Form(default="tiktok_shop"),
    snapshot_label: str = Form(default="Desember 2026"),
    user: dict = Depends(get_current_user),
):
    require_seller(user)

    if file.filename and not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="File harus berformat .csv")

    raw_bytes = await file.read(MAX_CSV_BYTES + 1)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="File CSV kosong.")
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise HTTPException(
            status_code=400,
            detail="Ukuran file CSV melebihi batas maksimal 5 MB.",
        )

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1", errors="replace")

    sample = text[:1024]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","

    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="Header kolom CSV tidak ditemukan.")

    normalized_headers = {h.strip().lower(): h for h in reader.fieldnames if h}
    if "product_name" not in normalized_headers:
        raise HTTPException(
            status_code=400,
            detail="Kolom wajib 'product_name' tidak ditemukan pada CSV.",
        )

    fallback_platform = _normalize_platform(default_platform, fallback="tiktok_shop")
    clean_snapshot = ((snapshot_label or "").strip()[:100]) or None

    rows_to_insert = []
    for idx, row in enumerate(reader, start=1):
        if idx > MAX_CSV_ROWS:
            raise HTTPException(
                status_code=400,
                detail=f"Jumlah baris melebihi batas maksimal {MAX_CSV_ROWS} baris.",
            )

        def get_col(key: str) -> Optional[str]:
            orig = normalized_headers.get(key)
            return row.get(orig) if orig else None

        product_name = (get_col("product_name") or "").strip()[:200]
        if not product_name:
            continue

        row_platform = _normalize_platform(get_col("platform"), fallback=fallback_platform)
        category = ((get_col("category") or "").strip()[:100]) or "Umum"
        sold_count = _parse_int(get_col("sold_count"), default=0)

        raw_rating = _parse_float(get_col("rating"), default=0.0)
        rating = max(0.0, min(5.0, raw_rating if raw_rating is not None else 0.0))

        raw_comm = _parse_float(get_col("commission_rate"), default=None)
        commission_rate = max(0.0, min(100.0, raw_comm)) if raw_comm is not None else None

        trend_note = ((get_col("trend_note") or "").strip()[:255]) or None
        row_snapshot = ((get_col("snapshot_label") or "").strip()[:100]) or clean_snapshot

        rows_to_insert.append(
            (
                row_platform,
                category,
                product_name,
                sold_count,
                rating,
                commission_rate,
                trend_note,
                row_snapshot,
            )
        )

    if not rows_to_insert:
        raise HTTPException(
            status_code=400,
            detail="Tidak ada baris data produk valid yang bisa diimpor.",
        )

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO market_trend_items (
                    platform,
                    category,
                    product_name,
                    sold_count,
                    rating,
                    commission_rate,
                    trend_note,
                    snapshot_label
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                rows_to_insert,
            )
        conn.commit()
        return {
            "imported_count": len(rows_to_insert),
            "message": f"{len(rows_to_insert)} item referensi tren berhasil diimpor.",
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