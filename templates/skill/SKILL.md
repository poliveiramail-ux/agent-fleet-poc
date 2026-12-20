---
# Skill name: same as the folder name, lowercase with hyphens.
name: skill-exemplo
# When to use this skill. The model reads this sentence to decide whether to load it,
# so say what it does and in which situations.
description: Converts amounts between euros and other currencies. Use when the request involves exchange rates or amounts in another currency.
metadata:
  # Tools from tools.py that become available when the skill is loaded.
  adk_additional_tools:
    - converter_moeda
  # Keywords and examples: they go into the Agent Card of the agents that include
  # this skill, and the A2A registry uses them to find them.
  tags:
    - exchange rate
    - currency
  examples:
    - How much is 100 dollars in euros?
---

# Currency conversion

When the user asks to convert an amount:

1. Identify the amount, the source currency and the target currency (ISO codes, e.g. USD, EUR).
2. Use the `converter_moeda` tool.
3. Answer with the converted amount, rounded to 2 decimal places, and say that
   the rates are indicative.

If the currency is not supported, say which ones are supported instead of making up a rate.

Supporting material can go in this skill's `references/` folder; the model can
read it when it needs to (e.g. `references/taxas.md`).
