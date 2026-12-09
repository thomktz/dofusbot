import pytest

from dofus_brain.world.movement_calibration import MovementCalibration, fit_grid


def _point(cell: int) -> tuple[float, float]:
    row, col = divmod(cell, 14)
    return 80 + (col + (row % 2) / 2) * 72, 65 + (row / 2) * 36


def test_clicks_pair_only_with_later_own_movement_and_fit_outlier() -> None:
    calibration = MovementCalibration((0, 0, 1200, 900), own_id=42)
    cells = [15, 39, 82, 126, 171, 220, 264, 311, 358, 405]
    for offset, cell in enumerate(cells, start=10):
        x, y = _point(cell)
        calibration.click(x, y, offset - 1)
        assert calibration.observe_movement(offset - 1, 42, cell) is None
        assert calibration.observe_movement(offset, 99, cell) is None
        assert calibration.observe_movement(offset, 42, cell) is not None
    # A bad pairing is marked as an automatic outlier rather than biasing fit.
    calibration.click(20, 870, 20)
    calibration.observe_movement(21, 42, 440)
    fit = fit_grid(calibration.samples)
    assert fit["inliers"] == len(cells)
    assert fit["outliers"] == 1
    assert fit["mean_error"] == 0
    assert fit["cw"] == pytest.approx(72)
    assert fit["ch"] == pytest.approx(36)


def test_new_click_excludes_unmoved_previous_click() -> None:
    calibration = MovementCalibration((0, 0, 1200, 900), own_id=42)
    calibration.click(200, 200, 3)
    latest = calibration.click(250, 250, 4)
    assert calibration.samples[0].state == "excluded"
    assert calibration.observe_movement(5, 42, 42) is latest


def test_off_centre_clicks_fit_by_destination_diamond_not_centre_distance() -> None:
    """A user is allowed to click anywhere in a walkable diamond.

    The protocol tells us the resulting cell.  Centre distance is diagnostic
    only; the fit must be judged by whether the clicked points remain in their
    confirmed destination diamonds.
    """
    calibration = MovementCalibration((0, 0, 1200, 900), own_id=42)
    cells = [15, 39, 82, 126, 171, 220, 264, 311, 358, 405]
    offsets = [(18, 0), (-14, 5), (0, 12), (10, -8), (-16, -4),
               (6, 10), (-4, -12), (15, 3), (-18, 0), (4, -10)]
    for offset, cell, (dx, dy) in zip(range(10, 20), cells, offsets):
        x, y = _point(cell)
        calibration.click(x + dx, y + dy, offset - 1)
        calibration.observe_movement(offset, 42, cell)
    fit = fit_grid(calibration.samples)
    assert fit["inliers"] == len(cells)
    assert fit["mean_error"] > 5  # they were deliberately not centre clicks
    assert fit["max_outside"] <= 10
