"""Workflow history and operational metrics, independent of any tracing service.

- ``history``: the bounded, session-scoped record of each workflow run and its events.
- ``metrics``: process-wide counters and duration histograms (numbers only).
- ``sanitize``: allowlist checks for every free-form value the history keeps.
"""
