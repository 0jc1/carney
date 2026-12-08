"""Backtests of strategies that copy disclosures (§3.5).

- ``interface``: what a strategy is (BT-11): its parameters and the decisions it makes, each
  stamped with when its information became public.
- ``prices``: total-return prices for the securities a run needs, and the trading calendar.
- ``engine``: the daily simulation. It fills a decision no earlier than the first open after the
  decision's information was public (BT-1), and reads prices through a view that refuses any day
  after the simulated one (NF-M3).
- ``metrics``: the report (BT-5) for the whole period, the training period and the holdout (BT-6).
- ``runner``: runs stored in ``strategy_run`` (BT-7), executed as background jobs (BT-13).
- ``strategies``: the built-in templates (BT-2).
"""
