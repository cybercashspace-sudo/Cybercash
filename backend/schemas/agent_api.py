from decimal import Decimal

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CreateAgentAPIKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=60, description="Label to identify this key in the Agent dashboard.", examples=["My Store"])
    mode: Literal["test", "live"] = Field(default="live", description="Test simulates checkout without Paystack or wallet credit. Live creates a Paystack checkout.", examples=["test"])


class AgentCheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Decimal = Field(gt=0, le=Decimal("10000.00"), description="Checkout amount in GHS; CYBER CASH accepts 1.00–10000.00 with up to two decimal places.", examples=["25.50"])
    customer_email: str = Field(min_length=5, max_length=254, description="Customer email used by Paystack for the checkout.", examples=["buyer@example.com"])


class AgentCheckoutResponse(BaseModel):
    status: str = Field(description="pending for Live checkout; test for a simulated Test checkout.")
    reference: str = Field(description="Save this reference to check the checkout status.")
    authorization_url: str | None = Field(default=None, description="Paystack URL for Live checkout; null for Test.")
    amount: Decimal = Field(description="Checkout amount in GHS.")
    currency: str = Field(default="GHS", description="Checkout currency.")
