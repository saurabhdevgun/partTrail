# 0009: Writing to QuickBooks from documents

Date: 2026-12-06. Status: accepted.

## Decision

Nothing reaches QuickBooks without a person's confirmation.

1. **Read** (Day 15, no AI): the file's text or rows, a first guess, plain hints.
2. **Draft** (one AI call, `app/documents/reading.py`): the AI fills in a form for an expense,
   bill, invoice or new parts from the document's text. Known supplier and customer names are
   masked both ways; it may only pick accounts and tax codes from the company's own lists.
   Our code then matches names and part numbers to real records. The AI reads text, not images:
   cheaper, works with every provider, and OCR already ran.
3. **Check** (`app/documents/drafts.py`): a draft points at our records by id. `check()` lists
   what stops it in plain words; `warnings()` what looks odd. People correct it with PUT.
4. **Post** (`app/documents/posting.py`), owners and managers only (`post_to_quickbooks`):
   checked again, then created in QuickBooks with a `requestid`. The id is kept on the document
   and reused on every retry, and sub-records (a new supplier, each new part) use ids derived
   from it, so QuickBooks returns what it already made instead of a second copy. A post cut off
   over 10 minutes ago may be finished. What QuickBooks returns is written to our tables at once
   (write-through); the change sync later finds it unchanged.

## Not yet

- Changing quantities of existing parts: record stock received as a bill with part lines.
- Attaching the original file to the QuickBooks record (Attachable).
- Multi-currency drafts: amounts are taken in the company's home currency.
