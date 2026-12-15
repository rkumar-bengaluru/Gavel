"""Live-inventory matching (M6 D13): the score of a value against a row, and the candidates."""

from gavel.change.inventory import InventoryRow
from gavel.intercept.argval.inventory import MAX_CANDIDATES, candidates, score

ROW_SPOOLER = InventoryRow("Spooler", "Spooler Service", "Running")
ROW_PRINT = InventoryRow("Spooler", "Print Spooler", "Running")


def test_scores():
    assert score("Spooler", ROW_SPOOLER) == 1.0 and 0.9 < score("SpoolerX", ROW_SPOOLER) < 1.0
    assert score("print spooler", ROW_PRINT) == 1.0   # display-name normalised equality


def test_normalisation_drops_case_and_non_alphanumerics():
    assert score("spooler_", ROW_SPOOLER) == 1.0 and score("PRINT-SPOOLER", ROW_PRINT) == 1.0


def test_empty_value_or_name_never_matches():
    blank = InventoryRow("x", "", "Stopped")
    assert score("", ROW_SPOOLER) == 0.0 and score("!!", ROW_SPOOLER) == 0.0
    assert score("--", blank) == 0.0  # n(value) and n(display_name) are both empty: not an equality


def test_candidates_threshold_order_and_cap():
    rows = [InventoryRow(f"Svc{n}", f"Service {n}", "Running") for n in range(8)] + [ROW_PRINT]
    got = candidates("Svc", rows)
    assert len(got) == MAX_CANDIDATES
    assert [r.name for r, _ in got] == ["Svc0", "Svc1", "Svc2", "Svc3", "Svc4"]  # (-score, name)
    assert all(s >= 0.75 for _, s in got)
    assert candidates("zzzz", rows) == ()


def test_candidates_best_first():
    rows = [InventoryRow("Fax", "Fax", "Running"), InventoryRow("Spooler", "Print Spooler", "Running")]
    [(row, s)] = candidates("SpoolerX", rows)
    assert row.name == "Spooler" and 0.9 < s < 1.0
