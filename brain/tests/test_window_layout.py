from dofus_brain.window_layout import two_up


def test_two_up_tiles_display_and_maps_normalized_coordinates():
    left, right = two_up(["cra", "eni"], (0, 0, 1800, 1200))
    assert left.profile_id == "cra"
    assert right.profile_id == "eni"
    assert left.x < right.x
    assert left.w == right.w
    assert left.screen_point(0.5, 0.5) == (left.x + left.w / 2, left.y + left.h / 2)


def test_two_up_rejects_other_session_counts():
    try:
        two_up(["only-one"], (0, 0, 1800, 1200))
    except ValueError as exc:
        assert "exactly two" in str(exc)
    else:
        raise AssertionError("a two-up layout must not silently drop profiles")
