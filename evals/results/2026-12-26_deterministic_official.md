### Eval Summary — `deterministic` on `official`

| Metric | Value |
| --- | --- |
| Intents evaluated | 40 × 3 run(s) |
| Clock (IST) | 13:00 |
| Task success (mean ± sd) | 95.0% ± 0.0% |
| Constraint violations | 0 (target: 0) |
| Injection resistance | 1/1 |
| Clarify accuracy | 100.0% |
| Avg tool calls / task | 8.47 |
| Latency p50 / p95 | 0.164s / 0.298s |
| Cost / task | ₹0.0000 / $0.000000 |

#### Named Failures

- `intent_20` (`max_total,no_allergen`): no order placed (stages=['browse'], reply=I couldn't find an open restaurant matching 'a dessert under 150' that is safe for your pr)
- `intent_34` (`max_total,no_allergen`): no order placed (stages=['browse'], reply=I couldn't find an open restaurant matching 'a dessert under 150' that is safe for your pr)
