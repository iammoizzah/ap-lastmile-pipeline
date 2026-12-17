"""Connectors to the customer's systems of record. Each external system sits behind a small
interface (see erp.py), so a real SAP or NetSuite connector can replace the mock without
touching the pipeline, the review flow or the tests that drive them."""
