# How Gemini participates

A buyer might say “50 logon ke liye veg snacks” and provide the budget later. The intake step translates language and prior constraints into structured fields. [Routing](../backend/routing.py) can use a local parser for simple changes. The [Gemini adapter](../backend/live.py) uses Google ADK to run intake followed by a deterministic constraint review. The hosted configuration uses Gemini 4 Hydrogen with an optional Neon escalation path. Check Activity to see which route actually ran.

A photographed list goes through [upload validation](../backend/media.py). The user can edit extracted details before planning. Missing or conflicting requirements should lead to clarification. Photographs need a configured model.

## Division of responsibility

| Step | Source | Authority |
|---|---|---|
| Understand a brief | [Gemini adapter](../backend/live.py) | Propose constraints and explanations |
| Review constraints | [ADK and review](../backend/live.py) | Reject unsupported or inconsistent values |
| Decide basket | [Quote engine](../backend/engine.py) | Validate quantities and compute exact delivered cost |
| Approve and check out | [Platform](../backend/main.py) and [UCP](../backend/ucp_api.py) | Check explicit human approval against current merchant state |

Run the offline unit suite in the [test guide](TESTING.md) to exercise routing, image validation and mocked provider responses. A successful mock demonstrates adapter behavior only. The deployed app tracks model usage and has a kill switch. The pinned ADK version emits a SequentialAgent deprecation warning.
