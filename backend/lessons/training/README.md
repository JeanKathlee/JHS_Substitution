# Lesson block classifier

`artifacts/block_classifier.joblib` is the trained runtime classifier. It includes
the fitted LinearSVC, encoder name, feature mode, and category labels:
`assessment`, `lesson_content`, and `other`.

The runtime loads this artifact through `lessons.services.block_classifier` and
uses `sentence-transformers/all-MiniLM-L6-v2` to encode the target block and its
context. The sentence-transformer weights are downloaded separately on first
use; they are not embedded in the small classifier artifact.

The preparation, splitting, and training scripts are included for development.
Source PDFs, Label Studio annotations, split datasets, and detailed training
exports are local-only and intentionally excluded from the shared branch.
Running the app uses the supplied artifact and does not require those datasets.
Retraining requires providing the local datasets expected by the scripts.

## Decision scores and manual review

New uploads store `predicted_category` and per-category `decision_scores`.
These are LinearSVC scores, not confidence probabilities. No margin threshold
or automatic review flag is applied. The trained model is unchanged.

The PDF block review panel exposes excluded, assessment, and all source blocks.
Corrections are allowed only before confirmation/finalization, retain
the original prediction, and record the reviewer and prior category. They do not
rerun extraction, replace all objects, delete questions, or change the model.
Restore heading context before restoring following text. Existing source-linked
objects/questions must be reviewed through their own controls before a category
change; a same-category review simply acknowledges the current prediction.
