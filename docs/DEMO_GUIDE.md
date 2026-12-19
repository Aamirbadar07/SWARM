# A 90-second review of SWARM

[Open SWARM](https://swarm-763513914444.asia-south1.run.app/) in a fresh browser. If the host is asleep, allow time for startup. [Local setup](../README.md#run-locally) covers the same sandbox without cloud credentials.

| Time | Action | What to check |
|---|---|---|
| 0–15 s | Click **Try sample order**. | Vegetarian refreshments for 50, ₹5,000, before 4 PM. Check all four constraints. |
| 15–30 s | **Discover & negotiate UCP**, then **Approve plan**. | Three shops deliver for ₹3,900. The cheapest eligible single shop costs ₹4,700. |
| 30–50 s | **Simulate Price Increase**. Keep the 4 PM deadline. | Cocoa Corner raises its brownie price. Citrus takes over. The quote becomes ₹4,050, the arrival moves to 2:45 PM and the first approval clears. |
| 50–75 s | **Prepare UCP checkouts**, review both totals, approve and **Complete UCP checkouts**. | Two separate sandbox receipts should add up to ₹4,050. |
| 75–90 s | **Inspect UCP**, then refresh. | Compare the merchant messages with the displayed totals. Check that history survives. |

## Challenge the result

- **Reverse the sequence.** In a fresh session, approve the ₹3,900 plan, increase the price and only then run discovery. The new quote must stay at ₹4,050. Repeating discovery must not create a new revision solely because discovery ran.
- **Tighten the budget.** Start over, set ₹4,000 and simulate the same increase. The ₹4,050 plan is ₹50 over budget and cannot be approved. Reset the scenario before the next test.
- **Change the quantity.** In Compare a basket → Sample grocery, compare one set with three. The example includes a delivery fee per shop. Splitting loses by ₹6 at one set and wins by ₹12 at three.
- **Try live search.** In Find a product on the public site, search for Nutella Hazelnut Spread 350g. Check the pack size, INR price and store attribution. Offers change. Follow the seller link without placing an order.

[Mobile layout](demo/mobile.png) · [Regression tests](../tests/test_discovery_scenario_preservation.py) · [Test scope](TESTING.md)
