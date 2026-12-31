"""Strict Pydantic v2 request schemas with input sanitization (ISO/IEC 27001 A.8.28)."""

import datetime as dt
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


def clean_text(val: str, field_name: str, max_len: int = 500) -> str:
    if "\x00" in val:
        raise ValueError(f"{field_name} chứa ký tự điều khiển không hợp lệ")
    cleaned = val.strip()
    if not cleaned or len(cleaned) > max_len:
        raise ValueError(f"{field_name} phải có độ dài từ 1 đến {max_len} ký tự")
    return cleaned


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    role: str = Field(default="staff", pattern="^(staff|student)$")


class AppealCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score_id: int = Field(ge=1, le=2_147_483_647)
    reason: str = Field(default="Đề nghị phúc khảo điểm bài thi kết thúc học phần", min_length=1, max_length=500)
    submitted_date: str = Field(default="2026-12-26", min_length=10, max_length=10)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        return clean_text(v, "reason", 500)

    @field_validator("submitted_date")
    @classmethod
    def validate_date(cls, v: str) -> str:
        try:
            dt.date.fromisoformat(v)
        except ValueError as exc:
            raise ValueError("submitted_date phải đúng định dạng YYYY-MM-DD") from exc
        return v


class StudentComplaintCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(default="academic", pattern="^(academic|tuition|conduct|administrative)$")
    accused_unit_id: Optional[int] = Field(default=None, ge=1, le=1000)
    is_anonymous: bool = Field(default=False)
    summary: str = Field(min_length=5, max_length=500)

    @field_validator("summary")
    @classmethod
    def validate_summary(cls, v: str) -> str:
        return clean_text(v, "summary", 500)


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regraded_score: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    comment: str = Field(default="Khoa đã chấm lại & Phòng QLCL&TT phê duyệt", min_length=1, max_length=500)

    @field_validator("comment")
    @classmethod
    def validate_comment(cls, v: str) -> str:
        return clean_text(v, "comment", 500)
