# Security and demo limits

Send suspected vulnerabilities privately to the repository owner through GitHub private vulnerability reporting where available. Include a minimal reproduction with fictional data. Never post credentials, cookies, raw payment responses or personal shopping lists.

## What the demo permits

- Public visitors plan orders and complete simulated UCP checkouts. All inventory, deliveries and event receipts are sandbox data. There is no physical fulfillment.
- Live Shopify discovery is read-only. Checkout belongs to the seller. Public Instamart and Zepto integrations are disabled.
- Operator checkout is restricted to Razorpay Test Mode. The server verifies the order, signature and captured amount. The public deployment disables the local payment lab. A successful provider webhook delivery was not tested.
- Browser ownership cookies separate sessions. A quote digest, revision, expiry and idempotency checks protect checkout. Keep the same browser session to review prior orders. No user account recovery is provided.

## Running your own copy

Use the default local settings for evaluation. Keep environment files, provider keys, private signing material, databases, session exports and raw logs out of Git. Use a secret manager for hosted credentials. Do not send private images to a model. Use synthetic lists for demos.

The application includes model-call quotas and usage estimates. These do not enforce a cloud-wide spending ceiling. Run optional cloud checks only with permission on your own project.

See [payment tests](tests/test_razorpay_payments.py), [session and protocol tests](tests/test_ucp_checkout.py) and [the release scope](docs/TESTING.md).
