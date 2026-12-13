from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, field_validator
from pymysql.err import IntegrityError
from app.db import get_connection
from app.security import create_session_token, get_current_user, hash_password, require_seller, verify_password

router = APIRouter(prefix="/api", tags=["Auth & Stores/Products"])

URL_PATTERN = r"^https?://.+"


class LoginPayload(BaseModel):
    email: str = Field(min_length=3, max_length=150)
    password: str = Field(min_length=1, max_length=255)


class RegisterPayload(BaseModel):
    email: str = Field(min_length=3, max_length=150)
    password: str = Field(min_length=4, max_length=255)
    role: Literal["seller", "affiliate"]
    brand_or_name: str = Field(min_length=2, max_length=150)
    phone: Optional[str] = Field(default="", max_length=30)
    shipping_address: Optional[str] = Field(default="", max_length=500)
    niche: Optional[str] = Field(default="Umum", max_length=100)


class StoreCreate(BaseModel):
    platform: Literal["tiktok_shop", "tokopedia", "shopee", "lazada"]
    store_name: str = Field(min_length=2, max_length=150)
    store_url: Optional[str] = Field(default="", max_length=255)


class StoreUpdate(BaseModel):
    platform: Optional[Literal["tiktok_shop", "tokopedia", "shopee", "lazada"]] = None
    store_name: Optional[str] = Field(default=None, min_length=2, max_length=150)
    store_url: Optional[str] = Field(default=None, max_length=255)

    @field_validator("store_name")
    @classmethod
    def validate_store_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Nama toko minimal 2 karakter.")
        return cleaned


class ProductCreate(BaseModel):
    store_id: int = Field(gt=0)
    name: str = Field(min_length=2, max_length=200)
    category: Optional[str] = Field(default="Umum", max_length=100)
    price: float = Field(ge=0, default=0.0)
    product_url: str = Field(min_length=8, max_length=255, pattern=URL_PATTERN)
    image_url: Optional[str] = Field(default=None, max_length=255)


class ProductUpdate(BaseModel):
    store_id: Optional[int] = Field(default=None, gt=0)
    name: Optional[str] = Field(default=None, min_length=2, max_length=200)
    category: Optional[str] = Field(default=None, max_length=100)
    price: Optional[float] = Field(default=None, ge=0)
    product_url: Optional[str] = Field(default=None, min_length=8, max_length=255, pattern=URL_PATTERN)
    image_url: Optional[str] = Field(default=None, max_length=255)

    @field_validator("name")
    @classmethod
    def validate_product_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Nama produk minimal 2 karakter.")
        return cleaned


def _clean_optional_url(raw: Optional[str], field_label: str) -> Optional[str]:
    val = (raw or "").strip()
    if not val:
        return None
    if not (val.startswith("http://") or val.startswith("https://")):
        raise HTTPException(status_code=422, detail=f"{field_label} harus diawali http:// atau https://.")
    return val


def _build_auth_response(
    user_id: int,
    email: str,
    role: str,
    display_name: str,
    seller_id: Optional[int],
    affiliate_id: Optional[int],
) -> dict:
    token = create_session_token({
        "user_id": user_id,
        "email": email,
        "role": role,
        "display_name": display_name,
        "seller_id": seller_id,
        "affiliate_id": affiliate_id,
    })
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user_id,
        "email": email,
        "role": role,
        "display_name": display_name,
        "seller_id": seller_id,
        "affiliate_id": affiliate_id,
    }


@router.post("/auth/login")
def login(payload: LoginPayload):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, email, password_hash, role, is_active FROM users WHERE email = %s",
                (payload.email.strip().lower(),),
            )
            user = cur.fetchone()
            if not user or not user["is_active"] or not verify_password(payload.password, user["password_hash"]):
                raise HTTPException(status_code=401, detail="Email atau password salah.")

            seller_id = None
            affiliate_id = None
            display_name = user["email"]

            if user["role"] == "seller":
                cur.execute("SELECT id, brand_name FROM sellers WHERE user_id = %s", (user["id"],))
                s = cur.fetchone()
                if s:
                    seller_id = s["id"]
                    display_name = s["brand_name"]
            elif user["role"] == "affiliate":
                cur.execute("SELECT id, full_name FROM affiliates WHERE user_id = %s", (user["id"],))
                a = cur.fetchone()
                if a:
                    affiliate_id = a["id"]
                    display_name = a["full_name"]

            return _build_auth_response(
                user["id"], user["email"], user["role"], display_name, seller_id, affiliate_id
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.post("/auth/register", status_code=201)
def register(payload: RegisterPayload):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            email = payload.email.strip().lower()
            cur.execute("SELECT id FROM users WHERE email = %s", (email,))
            if cur.fetchone():
                raise HTTPException(status_code=400, detail="Email sudah terdaftar.")

            cur.execute(
                "INSERT INTO users (email, password_hash, role, is_active) VALUES (%s, %s, %s, TRUE)",
                (email, hash_password(payload.password), payload.role),
            )
            user_id = cur.lastrowid

            seller_id = None
            affiliate_id = None
            if payload.role == "seller":
                cur.execute(
                    "INSERT INTO sellers (user_id, brand_name, phone) VALUES (%s, %s, %s)",
                    (user_id, payload.brand_or_name.strip(), (payload.phone or "").strip() or None),
                )
                seller_id = cur.lastrowid
            else:
                cur.execute(
                    """
                    INSERT INTO affiliates (user_id, full_name, phone, shipping_address, niche)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        payload.brand_or_name.strip(),
                        (payload.phone or "").strip() or "-",
                        (payload.shipping_address or "").strip() or "Belum diisi",
                        (payload.niche or "").strip() or "Umum",
                    ),
                )
                affiliate_id = cur.lastrowid

        conn.commit()
        return _build_auth_response(
            user_id, email, payload.role, payload.brand_or_name.strip(), seller_id, affiliate_id
        )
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


@router.get("/stores")
def list_stores(seller_id: Optional[int] = Query(default=None)):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            if seller_id:
                cur.execute(
                    "SELECT id, seller_id, platform, store_name, store_url FROM stores WHERE seller_id = %s ORDER BY id DESC",
                    (seller_id,),
                )
            else:
                cur.execute("SELECT id, seller_id, platform, store_name, store_url FROM stores ORDER BY id DESC")
            return cur.fetchall()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.post("/stores", status_code=201)
def create_store(payload: StoreCreate, user: dict = Depends(get_current_user)):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    clean_store_url = _clean_optional_url(payload.store_url, "URL toko")

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM sellers WHERE id = %s", (seller_id,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Seller tidak ditemukan.")

            cur.execute(
                "INSERT INTO stores (seller_id, platform, store_name, store_url) VALUES (%s, %s, %s, %s)",
                (seller_id, payload.platform, payload.store_name.strip(), clean_store_url),
            )
            store_id = cur.lastrowid
        conn.commit()
        return {"id": store_id, "seller_id": seller_id, "message": "Toko berhasil ditambahkan."}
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


@router.patch("/stores/{store_id}")
def update_store(
    store_id: int = Path(gt=0),
    payload: StoreUpdate = ...,
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Tidak ada perubahan yang dikirim.")

    if "store_name" in updates and updates["store_name"] is not None:
        updates["store_name"] = updates["store_name"].strip()
    if "store_url" in updates:
        updates["store_url"] = _clean_optional_url(updates["store_url"], "URL toko")

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM stores WHERE id = %s AND seller_id = %s FOR UPDATE",
                (store_id, seller_id),
            )
            if not cur.fetchone():
                raise HTTPException(
                    status_code=404,
                    detail="Toko tidak ditemukan atau bukan milik akun Seller Anda.",
                )

            set_clause = ", ".join(f"{col} = %s" for col in updates.keys())
            params = list(updates.values()) + [store_id, seller_id]
            cur.execute(
                f"UPDATE stores SET {set_clause} WHERE id = %s AND seller_id = %s",
                params,
            )
        conn.commit()
        return {"id": store_id, "message": "Toko berhasil diperbarui."}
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


@router.delete("/stores/{store_id}")
def delete_store(
    store_id: int = Path(gt=0),
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM stores WHERE id = %s AND seller_id = %s FOR UPDATE",
                (store_id, seller_id),
            )
            if not cur.fetchone():
                raise HTTPException(
                    status_code=404,
                    detail="Toko tidak ditemukan atau bukan milik akun Seller Anda.",
                )

            cur.execute(
                "DELETE FROM stores WHERE id = %s AND seller_id = %s",
                (store_id, seller_id),
            )
        conn.commit()
        return {"id": store_id, "message": "Toko berhasil dihapus."}
    except HTTPException:
        if conn:
            conn.rollback()
        raise
    except IntegrityError:
        if conn:
            conn.rollback()
        raise HTTPException(
            status_code=409,
            detail="Toko tidak bisa dihapus karena masih memiliki produk atau data terkait.",
        )
    except Exception as exc:
        if conn:
            conn.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.get("/products")
def list_products(seller_id: Optional[int] = Query(default=None)):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            sql = """
                SELECT
                    p.id, p.store_id, p.name, p.category, p.price, p.product_url, p.image_url,
                    s.platform, s.store_name, s.seller_id
                FROM products p
                JOIN stores s ON s.id = p.store_id
                WHERE 1=1
            """
            params = []
            if seller_id:
                sql += " AND s.seller_id = %s"
                params.append(seller_id)
            sql += " ORDER BY p.id DESC"
            cur.execute(sql, params)
            return cur.fetchall()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        if conn:
            conn.close()


@router.post("/products", status_code=201)
def create_product(payload: ProductCreate, user: dict = Depends(get_current_user)):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    clean_product_url = payload.product_url.strip()
    clean_image_url = _clean_optional_url(payload.image_url, "URL foto produk")

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM stores WHERE id = %s AND seller_id = %s", (payload.store_id, seller_id))
            if not cur.fetchone():
                raise HTTPException(status_code=403, detail="Toko tidak ditemukan atau bukan milik akun Seller Anda.")

            cur.execute(
                """
                INSERT INTO products (store_id, name, category, price, product_url, image_url)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    payload.store_id,
                    payload.name.strip(),
                    (payload.category or "").strip() or "Umum",
                    payload.price,
                    clean_product_url,
                    clean_image_url,
                ),
            )
            prod_id = cur.lastrowid
        conn.commit()
        return {"id": prod_id, "message": "Produk berhasil ditambahkan."}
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


@router.patch("/products/{product_id}")
def update_product(
    product_id: int = Path(gt=0),
    payload: ProductUpdate = ...,
    user: dict = Depends(get_current_user),
):
    seller = require_seller(user)
    seller_id = seller["seller_id"]
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Tidak ada perubahan yang dikirim.")

    if "name" in updates and updates["name"] is not None:
        updates["name"] = updates["name"].strip()
    if "category" in updates:
        updates["category"] = (updates["category"] or "").strip() or "Umum"
    if "product_url" in updates and updates["product_url"] is not None:
        updates["product_url"] = updates["product_url"].strip()
    if "image_url" in updates:
        updates["image_url"] = _clean_optional_url(updates["image_url"], "URL foto produk")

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
                FOR UPDATE
                """,
                (product_id, seller_id),
            )
            if not cur.fetchone():
                raise HTTPException(
                    status_code=404,
                    detail="Produk tidak ditemukan atau bukan milik toko Seller Anda.",
                )

            if "store_id" in updates:
                cur.execute(
                    "SELECT id FROM stores WHERE id = %s AND seller_id = %s",
                    (updates["store_id"], seller_id),
                )
                if not cur.fetchone():
                    raise HTTPException(
                        status_code=403,
                        detail="Toko tujuan tidak ditemukan atau bukan milik akun Seller Anda.",
                    )

            set_clause = ", ".join(f"{col} = %s" for col in updates.keys())
            params = list(updates.values()) + [product_id]
            cur.execute(f"UPDATE products SET {set_clause} WHERE id = %s", params)
        conn.commit()
        return {"id": product_id, "message": "Produk berhasil diperbarui."}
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


@router.delete("/products/{product_id}")
def delete_product(
    product_id: int = Path(gt=0),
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
                SELECT p.id
                FROM products p
                JOIN stores s ON s.id = p.store_id
                WHERE p.id = %s AND s.seller_id = %s
                FOR UPDATE
                """,
                (product_id, seller_id),
            )
            if not cur.fetchone():
                raise HTTPException(
                    status_code=404,
                    detail="Produk tidak ditemukan atau bukan milik toko Seller Anda.",
                )

            cur.execute("DELETE FROM products WHERE id = %s", (product_id,))
        conn.commit()
        return {"id": product_id, "message": "Produk berhasil dihapus."}
    except HTTPException:
        if conn:
            conn.rollback()
        raise
    except IntegrityError:
        if conn:
            conn.rollback()
        raise HTTPException(
            status_code=409,
            detail="Produk tidak bisa dihapus karena sudah digunakan pada campaign atau riwayat terkait.",
        )
    except Exception as exc:
        if conn:
            conn.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        if conn:
            conn.close()