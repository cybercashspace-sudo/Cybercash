from decimal import Decimal


# Shared rate for cash withdrawals across app, agent-assisted, and USSD flows.
WITHDRAWAL_FEE_RATE = Decimal("0.10")
