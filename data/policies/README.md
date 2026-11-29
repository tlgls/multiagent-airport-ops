# XYZ Airlines policy corpus (mock)

Fictional policies written for this project. They are NOT a real airline's rules.

Format, one clause per `##` section (the retriever's unit of retrieval):

```
## <ID> | <title>
kind: entitlement | info
applies_when: <condition>
summary: <one line shown to the passenger>
<body text>
```

`applies_when` is checked by Python, never by an LLM:
- clauses separated by `,` must ALL hold; groups separated by `|` are alternatives (OR)
- flags: `always`, `disrupted`, `cancelled`, `missed_connection`, `overnight`, `declined`
  (prefix `!` to negate, e.g. `!overnight`)
- comparisons: `cause=controllable`, `cause!=uncontrollable`, `delay_min>=180`
