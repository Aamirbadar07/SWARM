# Demo guide

Before presenting, run `START-SWARM.cmd` and open http://127.0.0.1:8765 in a private window. Use local rules mode (the default). The clock is simulated: 18 December 2026, 12:00 IST. No network is needed.

## 90-second version

1. **0–20 s:** "I need a vegetarian snack, drink and dessert for each of 50 people by 4 PM. My ceiling is ₹5,000. The catalogue is simulated, and every price calculation runs locally." Show the brief and the cart.
2. **20–35 s:** Explain the split: ₹1,200 for snacks, ₹900 for drinks, ₹1,500 for desserts and ₹300 in delivery fees, ₹3,900 in total. Scroll to the comparable offers. Citrus Market alone costs ₹4,700, so splitting saves ₹800.
3. **35–50 s:** Click **Budget ₹4,000**. The best plan stays at ₹3,900 and the buffer falls to ₹100. "A lower budget does not create a discount."
4. **50–65 s:** Open **Demo controls** and sell out Garden Kitchen snacks. The cheapest replacement costs ₹4,550, so approval is blocked. Type "Budget ₹5,000" and submit. The revised plan uses two merchants.
5. **65–90 s:** Click **Approve plan**, then **Confirm sandbox checkout**. Show the two receipts, then reload. Each merchant's stock was reduced exactly once.

## 5-minute version

| Time | Show | Say |
|---|---|---|
| 0:00–0:30 | Landing page | The problem: event organisers compare several shops by hand, and the cheapest single shop is rarely the cheapest overall once delivery fees and stock are counted. |
| 0:30–1:15 | Click **Try sample** | The brief becomes five fields: guests, categories, budget, deadline and diet. The language step is the only one that may use a model. Everything after it is deterministic. |
| 1:15–2:00 | Cart, comparable offers, Activity | The optimiser tries every non-empty store combination (7 for 3 stores) and fills each from the cheapest stock. An independent validator re-checks the plan. The Activity panel shows which component did what. |
| 2:00–2:45 | **Budget ₹4,000**, then **Edit** with 40 guests | Changing a constraint replans in milliseconds: ₹3,180 for 40 people. The approval is bound to a SHA-256 digest of the plan, so an old approval cannot buy a new cart. |
| 2:45–3:30 | Demo controls: sell out Garden Kitchen snacks | Stock changed after planning, so the stale plan is invalidated. The new best plan is ₹4,550, over budget, and approval is refused rather than silently overspending. |
| 3:30–4:15 | Budget ₹5,000, Approve, Confirm, reload | Checkout is idempotent and atomic: a double click or a retry never produces two orders, and a failure rolls everything back. |
| 4:15–5:00 | `docs/TESTING.md`, `docs/AI_AGENTS.md` | Evidence: 51 automated tests, 12 browser checks across 7 screen widths, measured performance, and an honest live AI evaluation (free model 5/7). Close with the limits: fixture data, no real payments, no authentication. |

## Reviewer challenges

- On reset stock ask for "40 people and ₹4,000". Expect ₹3,180. At 50 guests and ₹3,000, expect a ₹900 shortfall.
- At 50 guests enter "before 3 PM". Cocoa Corner misses the cutoff, and the best alternative costs ₹4,050.
- For a clean repeat choose **New procurement**, then **Try sample**. **Reset fixture inventory & clock** restores stock and time within an unfinished request. A completed order stays in History.
- If the text is ambiguous use **Edit** and review every parsed field. Never present the diet field as allergy advice.
- If the server cannot start, `docs/screenshots/` holds two screenshots. Say clearly that they are screenshots.
- For protocol questions, explain discovery metadata and checkout export validation. No external merchant accepts orders from this build.
