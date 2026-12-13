import csv
import io
from typing import Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from app.db import get_connection
from app.security import get_current_user, require_seller

router = APIRouter(prefix="/api/commissions", tags=["Commissions & Leaderboard"])

VALID_PLATFORMS = {"tiktok_shop", "tokopedia", "shopee", "lazada"}
MAX_CSV_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_CSV_ROWS = 5000


def _normalize_platform(raw: Optional[str], fallback: str = "tiktok_shop") -> str:
    val = (raw or "").strip().lower()
    if val in ("tiktok", "tiktokshop", "tiktok_shop"):
        return "tiktok_shop"
    if val in VALID_PLATFORMS:
        return val
    return fallback


def _clean_num(val: Optional[str]) -> float:
    if val is None:
        return 0.0
    s = str(val).strip().replace("Rp", "").replace("rp", "").replace(" ", "")
    if not s:
        return 0.0
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 3:
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    try:
        num = float(s)
        return max(num, 0.0)
    except ValueError:
        return 0.0


@router.post("/import-csv", status_code=201)
async def import_commission_csv(
    default_platform: str = Form("tiktok_shop"),
    period_label: str = Form("Bulan Ini"),
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]

    if file.filename and not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="File harus berekstensi .csv.")

    raw_bytes = await file.read(MAX_CSV_BYTES + 1)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="File CSV kosong.")
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise HTTPException(status_code=400, detail="Ukuran file CSV melebihi batas maksimal 5 MB.")

    text = raw_bytes.decode("utf-8-sig", errors="replace")
    sample = text[:1024]
    delimiter = ";" if sample.count(";") > sample.count(",") else ","

    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="Header kolom CSV tidak terbaca.")

    norm_headers = {h.strip().lower(): h for h in reader.fieldnames if h}

    def pick(row: dict, keys: list[str]) -> Optional[str]:
        for k in keys:
            if k in norm_headers:
                return row.get(norm_headers[k])
        return None

    clean_default_plat = _normalize_platform(default_platform, fallback="tiktok_shop")
    clean_period = (period_label or "Bulan Ini").strip()[:50] or "Bulan Ini"

    rows_to_insert = []
    for idx, row in enumerate(reader, start=1):
        if idx > MAX_CSV_ROWS:
            raise HTTPException(
                status_code=400,
                detail=f"Jumlah baris melebihi batas maksimal {MAX_CSV_ROWS} baris.",
            )

        handle = (
            pick(row, ["creator_handle", "handle", "creator", "username", "affiliate", "kreator"]) or ""
        ).strip()
        if not handle:
            continue
        if not handle.startswith("@"):
            handle = f"@{handle}"
        handle = handle[:150]

        plat_raw = pick(row, ["platform", "channel", "marketplace"])
        platform = _normalize_platform(plat_raw, fallback=clean_default_plat)

        orders = int(_clean_num(pick(row, ["order_count", "orders", "pesanan", "qty"])))
        gmv = _clean_num(pick(row, ["gmv", "omzet", "gross_sales", "penjualan"]))
        commission = _clean_num(pick(row, ["commission_amount", "commission", "komisi"]))
        periode = ((pick(row, ["period_label", "periode", "period"]) or clean_period).strip()[:50]) or clean_period

        rows_to_insert.append((seller_id, platform, handle, orders, gmv, commission, periode))

    if not rows_to_insert:
        raise HTTPException(
            status_code=400,
            detail="Tidak ada baris valid dengan kolom handle/creator pada CSV.",
        )

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM sellers WHERE id = %s", (seller_id,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Seller tidak ditemukan.")

            cur.executemany(
                """
                INSERT INTO commission_reports (
                    seller_id, platform, creator_handle, order_count, gmv, commission_amount, period_label
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                rows_to_insert,
            )
        conn.commit()
        return {
            "imported_rows": len(rows_to_insert),
            "message": f"{len(rows_to_insert)} baris laporan berhasil diimpor.",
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


@router.get("/leaderboard")
def get_leaderboard(
    seller_id: Optional[int] = Query(default=None, gt=0),
    platform: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    if user.get("role") == "seller" and user.get("seller_id"):
        target_seller_id = user["seller_id"]
        if seller_id is not None and seller_id != target_seller_id:
            raise HTTPException(
                status_code=403,
                detail="Anda tidak berhak melihat leaderboard Seller lain.",
            )
    else:
        if seller_id is None:
            raise HTTPException(
                status_code=400,
                detail="seller_id diperlukan untuk melihat leaderboard.",
            )
        target_seller_id = seller_id

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            sql = """
                SELECT
                    creator_handle,
                    GROUP_CONCAT(DISTINCT platform ORDER BY platform SEPARATOR ', ') AS platforms,
                    COALESCE(SUM(order_count), 0) AS total_orders,
                    COALESCE(SUM(gmv), 0) AS total_gmv,
                    COALESCE(SUM(commission_amount), 0) AS total_commission
                FROM commission_reports
                WHERE seller_id = %s
            """
            params = [target_seller_id]
            if platform and platform.strip().lower() != "all":
                normalized_plat = _normalize_platform(platform, fallback="")
                if normalized_plat not in VALID_PLATFORMS:
                    raise HTTPException(status_code=400, detail="Platform tidak valid.")
                sql += " AND platform = %s"
                params.append(normalized_plat)
            sql += """
                GROUP BY creator_handle
                ORDER BY total_gmv DESC, total_orders DESC
            """
            cur.execute(sql, params)
            return cur.fetchall()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()