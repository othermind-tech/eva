# core/security/risk/__init__.py
"""
S-12 / S-18: per-call risk assessment. A deterministic scorer (shell_analysis.py, scorer.py) that reads what a call can do, a
taint record of what the run has read from outside (taint.py), pluggable analyzers for a decision model (analyzers.py), and the
gate the dispatcher calls (gate.py).

"""
