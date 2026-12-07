"""Measuring the AI parts: does the assistant answer correctly, refuse what it should, and turn
documents into the right drafts?

- world: a small, realistic truck-parts company, put into a company database to ask about.
- assistant_cases: owners' everyday questions, each with a hand-written correct query and the
  right answer worked out from the world's own data (not from SQL), plus questions that must be
  refused.
- documents: sample receipts, bills, orders and stock lists, with what each really says.
- scoring and runner: comparing what came back with what is right, totals, and pass marks.

Every CI run checks the cases themselves (the correct queries pass the SQL checks and give the
right answers; the refusals are enforced) and scores document reading without AI. A live run
(`python -m app.cli eval`) sends everything through a real AI model and scores it; see
docs/evals.md.
"""
