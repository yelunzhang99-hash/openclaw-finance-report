# Classification Logic (No API)

This skill does not call external APIs and does not require any API key.

## Input used for classification
- Only transaction `purpose` text is used.
- Amount is not used for category inference (except positive amount -> `收入`).

## Strategy
1. Keyword-based matching for known merchants and contexts.
2. Similarity fallback using text distance (`SequenceMatcher`).
3. Historical memory (`purpose_memory`) persisted in `subscription_state.json`.

## Fallback
- If confidence is low, category is `未分类`.
- As more months are processed, `purpose_memory` improves future classification.
