import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, Dict, Any
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator


class TransactionSecurityContext(BaseModel):
    pin_verified: bool = False
    biometric_verified: bool = False
    device_fingerprint: Optional[str] = None
    ip_address: Optional[str] = None
    channel: Optional[str] = None
    daily_limit: Optional[float] = Field(default=None, gt=0)
    biometric_threshold: Optional[float] = Field(default=None, gt=0)
    risk_override: bool = False


class AirtimePurchaseRequest(TransactionSecurityContext):
    amount: float = Field(..., gt=0)
    network: str = Field(..., min_length=2, max_length=20)
    phone_number: str = Field(..., min_length=6, max_length=20)
    provider: Optional[str] = None
    cost_price: Optional[float] = Field(default=None, ge=0)


class DataPurchaseRequest(TransactionSecurityContext):
    amount: float = Field(..., gt=0)
    network: str = Field(..., min_length=2, max_length=20)
    phone_number: str = Field(..., min_length=6, max_length=20)
    bundle_code: str = Field(..., min_length=1, max_length=64)
    provider: Optional[str] = None
    cost_price: Optional[float] = Field(default=None, ge=0)


class EscrowCreateRequest(TransactionSecurityContext):
    amount: float = Field(..., gt=0)
    recipient_wallet_id: str = Field(..., min_length=10, max_length=15)
    fee: float = Field(default=0.0, ge=0)
    description: Optional[str] = None
    pin: SecretStr = Field(..., min_length=4, max_length=4)

    @field_validator("pin")
    @classmethod
    def escrow_pin_must_be_four_digits(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().isdigit():
            raise ValueError("Enter your 4-digit transaction PIN.")
        return value


class EscrowReleaseRequest(TransactionSecurityContext):
    # The server reads amount and recipient from the locked escrow deal.
    amount: Optional[float] = Field(default=None, gt=0)
    escrow_deal_id: Optional[int] = Field(default=None, gt=0)
    recipient_user_id: Optional[int] = Field(default=None, gt=0)
    fee: float = Field(default=0.0, ge=0)
    release_note: Optional[str] = None
    pin: SecretStr = Field(..., min_length=4, max_length=4)

    @field_validator("pin")
    @classmethod
    def escrow_pin_must_be_four_digits(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().isdigit():
            raise ValueError("Enter your 4-digit transaction PIN.")
        return value


class EscrowReleaseApprovalRequest(BaseModel):
    pin: SecretStr = Field(..., min_length=4, max_length=4)

    @field_validator("pin")
    @classmethod
    def escrow_pin_must_be_four_digits(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().isdigit():
            raise ValueError("Enter your 4-digit transaction PIN.")
        return value


class InvestmentCreateRequest(TransactionSecurityContext):
    amount: float = Field(..., ge=10)
    plan_name: Optional[str] = None
    duration_days: Optional[int] = Field(default=None, ge=7, le=365)
    expected_rate: Optional[float] = Field(default=None, ge=0)
    # Verified server-side and excluded from persisted transaction metadata.
    pin: Optional[SecretStr] = None
    otp: str = Field(..., min_length=6, max_length=6)
    request_id: Optional[str] = Field(default=None, min_length=16, max_length=64)

    @field_validator("amount")
    @classmethod
    def normalize_amount_to_cents(cls, value: float) -> float:
        return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    @field_validator("otp")
    @classmethod
    def investment_otp_must_be_six_digits(cls, value: str) -> str:
        if not value.isdigit():
            raise ValueError("Enter the 6-digit email code.")
        return value

    @model_validator(mode="before")
    @classmethod
    def normalize_non_finite_amount(cls, values):
        # Keep malformed JSON numbers (Infinity/NaN) out of monetary math. Setting
        # the value below the minimum lets normal schema validation return a clean
        # 422 response instead of trying to serialize Infinity in an error body.
        if isinstance(values, dict):
            try:
                amount = float(values.get("amount"))
                if not math.isfinite(amount):
                    values = dict(values)
                    values["amount"] = 0.0
            except (TypeError, ValueError, OverflowError):
                pass
        return values


class InvestmentOTPRequest(TransactionSecurityContext):
    amount: float = Field(..., ge=10)
    duration_days: int = Field(..., ge=7, le=365)
    pin: SecretStr
    request_id: str = Field(..., min_length=16, max_length=64)

    @field_validator("amount")
    @classmethod
    def normalize_amount_to_cents(cls, value: float) -> float:
        return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    @field_validator("request_id")
    @classmethod
    def investment_request_id_must_be_alphanumeric(cls, value: str) -> str:
        if not value.isalnum():
            raise ValueError("Invalid investment request reference.")
        return value


class InvestmentPayoutRequest(TransactionSecurityContext):
    amount: float = Field(default=0.0, ge=0)
    investment_id: Optional[int] = Field(default=None, gt=0)
    gain: float = Field(default=0.0, ge=0)
    plan_name: Optional[str] = None
    pin: Optional[SecretStr] = None


class CardSpendRequest(TransactionSecurityContext):
    amount: float = Field(..., gt=0)
    card_id: Optional[int] = None
    merchant_name: str = Field(..., min_length=1, max_length=120)
    merchant_country: Optional[str] = Field(default=None, min_length=2, max_length=2)
    fee: float = Field(default=0.0, ge=0)
    fx_margin: float = Field(default=0.0, ge=0)
    use_card_balance: bool = False
    extra_metadata: Optional[Dict[str, Any]] = None

