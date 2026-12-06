"""Document intake: uploaded receipts, bills, invoices and stock lists (Day 15, no AI).

sniff     what the file really is, from its bytes
extract   text (from the PDF's own text, or OCR) or table rows (spreadsheets, CSV)
classify  a first guess at what it is, from its name and wording, with the reasons
store     saving it sealed in the company's database, and reading it back
"""
