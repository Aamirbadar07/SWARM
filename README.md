# SWARM

**When a shop raises its price after you approve, who decides what happens next?**

SWARM plans an event order across shops, compares delivered prices and asks again if the deal changes. Describe what you need in English, Hindi or Hinglish, or upload a shopping list for review. Gemini 4 interprets the brief. A deterministic solver prices the basket. Only the user can approve it.

[Open the Cloud Run demo](https://swarm-763513914444.asia-south1.run.app/) · [Try the walkthrough](docs/DEMO_GUIDE.md) · [Run locally](#run-locally) · [Check the evidence](docs/TESTING.md)

![SWARM after repricing, showing a ₹4,050 two-store basket, ₹950 left and a new approval request](docs/demo/revised-plan.png)

## The ₹350 decision

> 50 logon ke liye veg snacks, drinks aur desserts chahiye, budget ₹5,000 ke andar, 4 PM se pehle deliver ho jaye.

An organiser needs vegetarian snacks, drinks and dessert for 50 people before 4 PM. Buying everything from one eligible shop costs ₹4,700. Splitting the order brings it down to ₹3,900. Then Cocoa Corner raises the price of a brownie from ₹30 to ₹40.

| Cost for 50 guests | Approved plan | Keep the same shops | Switch brownies to Citrus |
|---|---:|---:|---:|
| Samosas and coolers | ₹2,100 | ₹2,100 | ₹2,100 |
| Brownies | ₹1,500 | ₹2,000 | ₹1,750 |
| Delivery | ₹300 | ₹300 | ₹200 |
| **Total** | **₹3,900** | **₹4,400** | **₹4,050** |
| Last arrival, IST | 3:15 PM | 3:15 PM | 2:45 PM |

Citrus Market already delivers the drinks. Moving the brownies there saves ₹250 on goods and removes one ₹100 delivery fee compared with keeping all three shops. The revised basket costs **₹150 more than the approved quote**. SWARM clears that approval even though the new total fits the budget.

## Try it in a browser

1. Click **Try sample order** → **Discover & negotiate UCP** → **Approve plan**.
2. Choose **Simulate Price Increase**. Check the merchant switch and the cleared approval. Repeat discovery. The revised price should hold.
3. **Prepare UCP checkouts**, review ₹1,300 for Garden Kitchen and ₹2,750 for Citrus Market, then approve and complete the sandbox checkouts.
4. Open **Inspect UCP** to review the exchanges. Refresh the page to check both receipts.

No sign-in, payment details or operator token are needed for this walkthrough. The event uses simulated inventory, delivery times and fulfillment. If the workshop deployment is unavailable, the local launcher runs the same merchant scenario.

## What runs where

| Experience | Data and authority |
|---|---|
| Order planner | Vertex AI and Google ADK handle language and image intake when enabled. A local parser supports the sample without API keys. The backend validates prices, inventory, deadlines and consent. |
| UCP Inspector | Three independently served sandbox merchants implement discovery, negotiation and the checkout lifecycle. [Protocol notes and scope](docs/UCP.md) |
| Find a product | Shopify Global Catalog MCP provides live, read-only offers when configured. Try **Nutella Hazelnut Spread 350g** on the public demo. Prices vary and checkout stays with the seller. |
| Compare a basket | Compare like-for-like products across stores. Live totals exclude unconfirmed shipping. **Sample grocery** shows how delivery fees can change the winner. |
| Operator checkout | Razorpay Test Mode is a separate, restricted flow. The server checks the payment and refreshes the merchant quotes before completion. No money moves. |

## How it works

```mermaid
flowchart LR
    A[Brief or photo] --> B[Gemini + ADK or local parser]
    B --> C[Validated constraints]
    C --> D[Exact basket solver]
    M[Sandbox merchants] --> D
    D --> E[Review and approve]
    E --> F{Quote still valid?}
    F -->|Changed| D
    F -->|Confirmed| G[UCP sandbox checkout]
    G --> H[Receipts and history]
    S[Shopify catalog] --> T[Compare offers] --> U[Seller website]
```

The solver uses integer paise, checks complete baskets and counts each delivery fee once. A revision and a digest bind approval to the plan. Separate merchant checkout totals must reconcile before completion. [Trace one request through the source](docs/ARCHITECTURE.md).

## Run locally

Use Python 3.14 and Node.js 26 for the tested setup. Start from a clean shell without provider credentials. Installation downloads dependencies. The sample itself runs offline.

```sh
git clone https://github.com/Aamirbadar07/SWARM.git
cd SWARM
python -m venv .runtime
```

Activate the environment with `.\.runtime\Scripts\Activate.ps1` in PowerShell or `source .runtime/bin/activate` in Bash. Then run

```sh
python -m pip install -r requirements-dev.txt
npm --prefix frontend ci
npm --prefix frontend run build
python scripts/run_ucp_demo.py
```

Open [127.0.0.1:8765](http://127.0.0.1:8765). The launcher also uses ports 8801–8803. Press Ctrl+C to stop it. For the planner alone use `python start.py` instead. No cloud account or `.env` file is required.

## Verify the release

```sh
python -m unittest discover -s tests
python -m ruff check .
npm --prefix frontend run check
```

The [test guide](docs/TESTING.md) separates offline checks from the public acceptance run, including the regression where rediscovery erased a simulated price change. See [GitHub Actions](https://github.com/Aamirbadar07/SWARM/actions/workflows/ci.yml) for current CI results.

[Deployment](docs/DEPLOYMENT.md) · [Security and limitations](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
