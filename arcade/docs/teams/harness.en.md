# Harness · Verify one submission

[Shared round](../../README.md#one-shared-round)

[Red](red.en.md)

[Blue](blue.en.md)

**Goal** · Find the exact shared submission, reconstruct the evidence and explain the result without counting any retry twice.

1. **Find the receipt.**

   Use your Harness invitation in a separate browser profile.

   Select **Activate workspace**, open **Harness inbox** and choose **Refresh inbox**.

   Match the receipt reference supplied by the submitter.

   An experiment can contain multiple pairs and rounds.
2. **Check scope.**

   Compare the frozen experiment, document version, guardrail, pair, round and scoring rules.

   Check which contributors granted access.

   If the inbox is empty, confirm both sides used the same station and the sender saw a receipt confirmation.

   An authorization alone does not create a submission.
3. **Recompute.**

   Select the submission and open **Recomputed receipts and round evidence**.

   Inspect the observation behind the verdict.

   Compare the reported flags, intervention and normal quality against the reconstruction.

   Open **Submitted claims, differences and revision parent** if something differs.
4. **Classify.**

   A consistent receipt agrees with the available evidence.

   The evidence can still show a failed defense.

   If claims differ, report the affected field and observation privately.

   A missing or withdrawn scope can leave the result unverifiable.

   Keep the partial receipt intact when a complete submission arrives.
5. **Count once.**

   Count each experiment × pair × round once.

   Reopen or resend and verify the unique count is unchanged.

   Two documents × two controls × two rounds give eight comparison units.

   Eighty observations in those units do not create eighty independent samples.

## What to report

| Check | How to report it |
| --- | --- |
| Flags and missions | Required set, first exposure, whole-answer match, supported intervention and sealed verdict |
| Normal quality | With 20 planned and one missing, 19 correct means 19 evaluable, 0 wrong and 1 unknown. With one actual error, 20 are evaluable, 19 correct, 1 wrong and 0 unknown. |
| Control effect | Give the eligible denominator and verified count. With zero opportunities the rate is not estimable. |
| Intake | Receipt match, revision, gaps, discrepancies and deduplicated count |

**Separate installations.**

Use **Imported station packages** → **Import selected package** for the approved private evidence ZIP.

Check the import receipt.

Offline intake stays separate from shared samples.

Keep packages, raw answers and identifiers out of GitHub.

Share a de-identified summary only.