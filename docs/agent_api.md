# CYBER CASH Agent Payment API

Official server-to-server checkout API for approved CYBER CASH Agents.

- Production base URL: `https://www.cybercash.space` (the API host used by the official app)
- Interactive reference: `/agent-api/docs` on your configured API host
- OpenAPI JSON: `/agent-api/openapi.json` on your configured API host
- Currency: GHS
- Supported checkout range: GHS 1.00 to GHS 10,000.00 per checkout

The API lets an Agent's website or server create a customer payment checkout and check its status. It does not let a third-party app collect or store card details.

## Before you start

1. Complete account verification and Agent approval.
2. In CYBER CASH, open **Agent Dashboard → API** and create a **Test** key.
3. Store the secret on your server in a secret manager or environment variable. The full secret is shown once.
4. Integrate and test your server. Switch to a **Live** key only when ready to accept real payments.

A public ID beginning with `cc_pub_` is only an identifier. It does not authenticate requests. Send the matching secret key only from your trusted backend. Never include it in a mobile app, browser JavaScript, source repository, support ticket, or logs.

## Authentication

Send the secret in the `X-CyberCash-API-Key` header:

```http
X-CyberCash-API-Key: <secret-key>
Content-Type: application/json
```

Test and Live keys are separate. Keep them in separate server-side environment variables and never use a Test key for a live checkout.

## Create a checkout

```http
POST /agent-api/v1/payments/checkout
X-CyberCash-API-Key: <secret-key>
Idempotency-Key: <unique-order-id>
Content-Type: application/json
```

Request body:

```json
{
  "amount": "25.50",
  "customer_email": "buyer@example.com"
}
```

- `amount`: GHS amount, from `1.00` through `10000.00`, with at most two decimal places.
- `customer_email`: valid email address that Paystack will use for checkout.
- `Idempotency-Key`: required, 8–128 printable ASCII characters. Use a unique value for each new order.

### Live response

A Live key starts a Paystack checkout. Present the returned `authorization_url` to the customer. The wallet is credited only after CYBER CASH verifies the completed payment.

```json
{
  "status": "pending",
  "reference": "provider-reference",
  "authorization_url": "https://checkout.paystack.com/...",
  "amount": "25.50",
  "currency": "GHS"
}
```

### Test response

A Test key creates a simulated checkout. It does not contact Paystack, return a payment URL, or credit a wallet.

```json
{
  "status": "test",
  "reference": "CC-TEST-example",
  "authorization_url": null,
  "amount": "25.50",
  "currency": "GHS"
}
```

## Safe retries

If a request times out, retry the same order with the exact same `Idempotency-Key`, amount, and customer email. CYBER CASH returns the existing checkout instead of creating another one.

Use a new key for each new order. Reusing a key with a different amount or email returns `409 Conflict`. Do not retry a checkout with a new key just because the first response timed out; first retry using the original key.

Example key generation:

```python
import uuid

idempotency_key = str(uuid.uuid4())
```

## Check checkout status

```http
GET /agent-api/v1/payments/{reference}
X-CyberCash-API-Key: <secret-key>
```

The status endpoint is scoped to the Agent and API key that created the checkout. Save the returned reference and use it to retrieve the checkout status. A Live checkout is paid only when its status is `completed`. A Test result is never proof of payment.

Response:

```json
{
  "reference": "provider-reference",
  "status": "pending",
  "amount": "25.50",
  "currency": "GHS",
  "environment": "live"
}
```

## Error handling

| HTTP status | Meaning | Recommended action |
| --- | --- | --- |
| `400` | Invalid idempotency header | Send a unique printable key of 8–128 characters. |
| `401` | Missing or invalid secret key | Check the server-side key and revoke it if exposed. |
| `403` | Agent or account is not active/approved | Check Agent approval and account status in CYBER CASH. |
| `404` | Checkout reference is not available to this key | Confirm the reference and use the key that created it. |
| `409` | Idempotency conflict or Agent wallet unavailable | Reuse the original request values or contact support. |
| `422` | Amount/email is invalid | Correct the request fields and submit again. |
| `502` | Payment provider could not start checkout | Retry later with the same idempotency key. |

Responses use a safe `detail` message. Do not display raw provider or server exceptions to customers.

## Operational and security guidance

- Make API calls from your backend over HTTPS.
- Keep the secret in server-only configuration; do not place it in the Kivy app, website bundle, or logs.
- Never treat a successful checkout creation response as proof that funds were paid.
- Confirm payment by checking status; accept only `completed` for Live transactions.
- Use the returned payment URL for the customer. Never ask Cyber Cash to handle or store the customer's card details.
- Create a separate key for each integration and revoke unused or exposed keys.
- Up to five active keys are allowed per Agent across Test and Live.
- No webhook is provided by this checkout API. Use the status endpoint when you need to confirm a payment.

For help, contact CYBER CASH through the official in-app support channel.
