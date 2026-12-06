from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field


class ManualBillOrderCreate(BaseModel):
    biller: str = Field(..., min_length=1, max_length=80)
    account_number: str = Field(..., min_length=1, max_length=80)
    amount: Decimal = Field(..., gt=0, max_digits=12, decimal_places=2)
    reference: Optional[str] = Field(default=None, max_length=120)
