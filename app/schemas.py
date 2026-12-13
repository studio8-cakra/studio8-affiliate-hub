from typing import Literal, Optional
from pydantic import BaseModel, Field


class CampaignCreate(BaseModel):
    product_id: int = Field(gt=0)
    title: str = Field(min_length=3, max_length=200)
    sample_quota: int = Field(gt=0)
    min_followers: int = Field(ge=0, default=0)
    commission_rate: float = Field(ge=0, default=0.0)
    extra_bonus_note: Optional[str] = Field(default=None, max_length=255)
    content_brief: str = Field(min_length=5)
    deadline_date: Optional[str] = None


class SampleRequestCreate(BaseModel):
    campaign_id: int = Field(gt=0)
    affiliate_id: int = Field(gt=0)
    variant_note: Optional[str] = Field(default="Standar", max_length=150)
    creator_pitch: Optional[str] = Field(default="", max_length=1000)


class RejectPayload(BaseModel):
    rejection_reason: str = Field(min_length=2, max_length=255)


class ShipPayload(BaseModel):
    courier_name: str = Field(min_length=2, max_length=50)
    tracking_number: str = Field(min_length=3, max_length=100)


class ContentSubmitPayload(BaseModel):
    platform: Literal["tiktok", "tokopedia", "shopee", "instagram", "youtube"]
    content_url: str = Field(min_length=8, max_length=255)
    notes: Optional[str] = Field(default="", max_length=1000)


class CompletePayload(BaseModel):
    seller_rating: int = Field(ge=1, le=5, default=5)