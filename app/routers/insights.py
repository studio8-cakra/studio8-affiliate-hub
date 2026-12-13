from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from app.db import get_connection
from app.security import get_current_user

router = APIRouter(prefix="/api", tags=["Smart Insights"])


@router.get("/insights/summary")
def get_insights_summary(
    platform: Optional[str] = Query(default="all"),
    user: dict = Depends(get_current_user),
):
    role = user.get("role")
    seller_id = user.get("seller_id")
    affiliate_id = user.get("affiliate_id")
    plat = (platform or "all").strip().lower()
    has_plat = plat not in ("", "all")

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            # 1. Statistik Smart Links
            sl_sql = """
                SELECT
                    COUNT(*) AS total_links,
                    COALESCE(SUM(sl.click_count), 0) AS total_clicks
                FROM smart_links sl
                LEFT JOIN campaigns c ON c.id = sl.campaign_id
                LEFT JOIN products p ON p.id = COALESCE(sl.product_id, c.product_id)
                LEFT JOIN stores s ON s.id = p.store_id
                WHERE 1=1
            """
            sl_params = []
            if role == "seller" and seller_id:
                sl_sql += " AND s.seller_id = %s"
                sl_params.append(seller_id)
            elif role == "affiliate" and affiliate_id:
                sl_sql += " AND sl.affiliate_id = %s"
                sl_params.append(affiliate_id)
            if has_plat:
                sl_sql += " AND s.platform = %s"
                sl_params.append(plat)
            cur.execute(sl_sql, sl_params)
            smart_stats = cur.fetchone() or {"total_links": 0, "total_clicks": 0}

            # 2. Statistik Komisi & GMV
            comm_sql = """
                SELECT
                    COALESCE(SUM(order_count), 0) AS total_orders,
                    COALESCE(SUM(gmv), 0) AS total_gmv,
                    COALESCE(SUM(commission_amount), 0) AS total_commission
                FROM commissions
                WHERE 1=1
            """
            comm_params = []
            if has_plat:
                comm_sql += " AND platform = %s"
                comm_params.append(plat)
            cur.execute(comm_sql, comm_params)
            comm_stats = cur.fetchone() or {
                "total_orders": 0,
                "total_gmv": 0,
                "total_commission": 0,
            }

            # 3. Statistik Sample Requests & Bottleneck
            sr_sql = """
                SELECT
                    COUNT(*) AS total_requests,
                    SUM(CASE WHEN sr.status = 'pending' THEN 1 ELSE 0 END) AS pending_count,
                    SUM(CASE WHEN sr.status IN ('approved', 'shipped', 'received') THEN 1 ELSE 0 END) AS awaiting_content_count,
                    SUM(CASE WHEN sr.status = 'submitted' THEN 1 ELSE 0 END) AS submitted_count,
                    SUM(CASE WHEN sr.status = 'completed' THEN 1 ELSE 0 END) AS completed_count
                FROM sample_requests sr
                JOIN campaigns c ON c.id = sr.campaign_id
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE 1=1
            """
            sr_params = []
            if role == "seller" and seller_id:
                sr_sql += " AND s.seller_id = %s"
                sr_params.append(seller_id)
            elif role == "affiliate" and affiliate_id:
                sr_sql += " AND sr.affiliate_id = %s"
                sr_params.append(affiliate_id)
            if has_plat:
                sr_sql += " AND s.platform = %s"
                sr_params.append(plat)
            cur.execute(sr_sql, sr_params)
            sr_stats = cur.fetchone() or {}

            # 4. Campaign kuota menipis
            low_quota_sql = """
                SELECT c.id, c.title, c.sample_quota, c.sample_used, s.platform
                FROM campaigns c
                JOIN products p ON p.id = c.product_id
                JOIN stores s ON s.id = p.store_id
                WHERE c.status = 'active'
                  AND (c.sample_quota - c.sample_used) <= 2
            """
            lq_params = []
            if role == "seller" and seller_id:
                low_quota_sql += " AND s.seller_id = %s"
                lq_params.append(seller_id)
            if has_plat:
                low_quota_sql += " AND s.platform = %s"
                lq_params.append(plat)
            low_quota_sql += " ORDER BY (c.sample_quota - c.sample_used) ASC LIMIT 3"
            cur.execute(low_quota_sql, lq_params)
            low_quota_campaigns = cur.fetchall() or []

            # 5. Top Market Trend & Top Creator
            trend_sql = """
                SELECT product_name, platform, sold_count, rating, commission_rate
                FROM market_trends
                WHERE 1=1
            """
            trend_params = []
            if has_plat:
                trend_sql += " AND platform = %s"
                trend_params.append(plat)
            trend_sql += " ORDER BY sold_count DESC, rating DESC LIMIT 1"
            cur.execute(trend_sql, trend_params)
            top_trend = cur.fetchone()

            top_creator_sql = """
                SELECT creator_handle, COALESCE(SUM(gmv), 0) AS total_gmv
                FROM commissions
                WHERE 1=1
            """
            tc_params = []
            if has_plat:
                top_creator_sql += " AND platform = %s"
                tc_params.append(plat)
            top_creator_sql += " GROUP BY creator_handle ORDER BY total_gmv DESC LIMIT 1"
            cur.execute(top_creator_sql, tc_params)
            top_creator = cur.fetchone()

            # Susun rekomendasi / insight otomatis
            insights = []
            pending_cnt = int(sr_stats.get("pending_count") or 0)
            awaiting_cnt = int(sr_stats.get("awaiting_content_count") or 0)
            submitted_cnt = int(sr_stats.get("submitted_count") or 0)
            completed_cnt = int(sr_stats.get("completed_count") or 0)
            total_req = int(sr_stats.get("total_requests") or 0)

            if pending_cnt > 0:
                insights.append({
                    "level": "warning",
                    "text": f"Ada {pending_cnt} pengajuan sampel berstatus pending — tinjau segera agar kuota dan antrean kreator tidak tertahan.",
                })
            if awaiting_cnt > 0:
                insights.append({
                    "level": "info",
                    "text": f"Terdapat {awaiting_cnt} sampel aktif yang menunggu setor link konten — dorong kreator untuk mengunggah konten.",
                })
            if submitted_cnt > 0 and role == "seller":
                insights.append({
                    "level": "success",
                    "text": f"Ada {submitted_cnt} link konten sudah disetor dan siap diverifikasi/diselesaikan.",
                })
            for camp in low_quota_campaigns:
                sisa = max(0, int(camp["sample_quota"] or 0) - int(camp["sample_used"] or 0))
                insights.append({
                    "level": "warning",
                    "text": f"Campaign \"{camp['title']}\" ({camp['platform']}) menyisakan {sisa} kuota sampel.",
                })
            if top_trend:
                rate_str = f" · komisi {top_trend['commission_rate']}%" if top_trend.get("commission_rate") is not None else ""
                insights.append({
                    "level": "info",
                    "text": f"Tren terlaris di {top_trend['platform']}: {top_trend['product_name']} ({int(top_trend['sold_count'] or 0):,} terjual, ★ {float(top_trend['rating'] or 0):.2f}{rate_str}).",
                })
            if top_creator and float(top_creator.get("total_gmv") or 0) > 0:
                insights.append({
                    "level": "success",
                    "text": f"Kreator GMV tertinggi: {top_creator['creator_handle']} dengan total GMV Rp{float(top_creator['total_gmv']):,.0f}.",
                })
            if not insights:
                insights.append({
                    "level": "info",
                    "text": "Belum ada sinyal khusus — tambahkan campaign, import CSV komisi/tren, atau buat Smart Link untuk mulai memantau performa.",
                })

            completion_rate = round((completed_cnt / total_req) * 100, 1) if total_req > 0 else 0.0
            clicks = int(smart_stats.get("total_clicks") or 0)
            orders = int(comm_stats.get("total_orders") or 0)
            click_to_order_pct = round((orders / clicks) * 100, 1) if clicks > 0 else 0.0

            return {
                "kpis": {
                    "total_clicks": clicks,
                    "total_links": int(smart_stats.get("total_links") or 0),
                    "total_orders": orders,
                    "total_gmv": float(comm_stats.get("total_gmv") or 0),
                    "total_commission": float(comm_stats.get("total_commission") or 0),
                    "completion_rate": completion_rate,
                    "click_to_order_pct": click_to_order_pct,
                    "pending_requests": pending_cnt,
                    "awaiting_content": awaiting_cnt,
                },
                "insights": insights[:5],
            }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()