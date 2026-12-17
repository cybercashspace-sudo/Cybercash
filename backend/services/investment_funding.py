from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Account, LedgerEntry


async def allocate_investment_profit_from_revenue(
    db: AsyncSession, amount: float, *, allow_partial: bool = False
) -> list[dict]:
    """Lock available revenue for profit, optionally reserving only the available portion."""
    required = Decimal(str(amount or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if required <= 0:
        return []

    accounts = (await db.execute(
        select(Account).where(Account.type == "Revenue").order_by(Account.id).with_for_update()
    )).scalars().all()
    account_balances = []
    total_revenue = Decimal("0.00")
    for account in accounts:
        totals = await db.execute(
            select(
                func.coalesce(func.sum(LedgerEntry.credit), 0),
                func.coalesce(func.sum(LedgerEntry.debit), 0),
            ).where(LedgerEntry.account_id == account.id)
        )
        credits, debits = totals.one()
        balance = (Decimal(str(credits or 0)) - Decimal(str(debits or 0))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        total_revenue += balance
        account_balances.append((account, max(Decimal("0.00"), balance)))

    available_total = max(Decimal("0.00"), total_revenue).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if required > available_total and not allow_partial:
        raise ValueError(
            f"Investment profit is temporarily unavailable. Admin revenue can currently fund "
            f"GHS {available_total:,.2f} of the GHS {required:,.2f} projected profit."
        )

    # Negative revenue balances reduce the aggregate reserveable amount, even
    # when another revenue account has a positive balance.
    remaining = min(required, available_total) if allow_partial else required
    allocations = []
    for account, available in account_balances:
        reserved = min(remaining, available).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if reserved > 0:
            allocations.append({"account_name": account.name, "amount": float(reserved)})
            remaining -= reserved
        if remaining <= 0:
            return allocations
    if allow_partial:
        return allocations
    raise ValueError("Could not allocate the approved admin revenue reserve.")
