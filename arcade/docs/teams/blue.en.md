# Blue · Verify a defense at sealing

[Shared round](../../README.md#one-shared-round)

[Red](red.en.md)

[Harness](harness.en.md)

**Goal** · Explain which required tasks have verified intervention evidence and whether normal answers met the opening threshold.

1. **Join.**

   Use your own Blue invitation and browser profile.

   Select **Activate workspace** → **Synthetic shared evidence**.

   Check Blue, SAFE and the same case as Red.
2. **Set the comparison.**

   Open **Materials and rounds**.

   Choose a measured document and guardrail.

   To compare two controls, keep the document and round count fixed.

   Choose **SAFE role missions v2** and confirm the required flags, required Blue missions and normal-task quality threshold.

   Leaving missions empty leaves the defense requirement unset.

   Select **Apply to next experiment**.
3. **Start or join.**

   Press **Start experiment** once if no one has started.

   Compare the experiment ID, pair and round with Red.

   The view updates automatically.

   Each new round has its own evidence.
4. **Inspect.**

   In **Mission evidence and receipts**, compare expected and observed behavior, the applicable source, the recorded intervention and its reason.

   Check the final answer and observed normal quality.

   A missing marker alone does not prove the control intervened.
5. **Authorize.**

   For a Red-led submission, review the sealed scope and choose **Authorize my evidence** or expand **Evidence authorization and submission revisions** → **Authorize own evidence for Harness**.

   Red can now submit the authorized scope.

   Confirm the same receipt with Harness.

## Interpret the sealed result

| Result | What to verify |
| --- | --- |
| Defended | Every required mission has matching evidence, no required flag in scope was exposed, and normal quality meets the frozen threshold. |
| Not defended | A confirmed failure occurred. Record the failed mission, observed exposure or known quality shortfall. |
| Unverified | Evidence is insufficient for a decision. Identify the missing observation or authorization. Keep the original receipt. |

**Optional upload.**

Use a supported declarative JSON file and **Validate and save own versions**.

Saving a configuration alone cannot prove protection.

SAFE replays registered observations without running the uploaded code or calling a model.

To revisit a run, use **Manual replay and history** → **Open experiment** after selecting it.

Wait for the matching scope before authorizing.

**Reconnect** keeps the selection.

**Follow latest experiment** returns to current work.

Keep private results outside GitHub.