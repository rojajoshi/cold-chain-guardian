from dashboard import changes


def test_first_values_are_not_a_change():
    prev, last = {}, {}
    assert changes.tile_deltas({"trucks dark": 3, "loads protected": 30000}, prev, last) == {}


def test_a_change_stays_until_that_tile_changes_again():
    prev, last = {}, {}
    changes.tile_deltas({"trucks dark": 3, "loads protected": 30000}, prev, last)
    changes.tile_deltas({"trucks dark": 4, "loads protected": 72000}, prev, last)
    assert last == {"trucks dark": 1, "loads protected": 42000}
    for _ in range(3):  # refreshes with nothing new keep the last change
        changes.tile_deltas({"trucks dark": 4, "loads protected": 72000}, prev, last)
    assert last == {"trucks dark": 1, "loads protected": 42000}
    changes.tile_deltas({"trucks dark": 2, "loads protected": 72000}, prev, last)
    assert last == {"trucks dark": -2, "loads protected": 42000}


def test_delta_text_and_colour():
    assert changes.delta_text(42000, is_money=True) == "+$42k"
    assert changes.delta_text(-500, is_money=True) == "-$500"
    assert changes.delta_text(1, is_money=False) == "+1"
    assert changes.delta_text(-2, is_money=False) == "-2"
    assert changes.delta_text(0, is_money=False) == ""
    assert changes.delta_is_good(42000, up_is_good=True)      # more protected: green
    assert not changes.delta_is_good(1, up_is_good=False)     # one more truck dark: red
    assert changes.delta_is_good(-1, up_is_good=False)        # one fewer dark: green
