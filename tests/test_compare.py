from t2s.compare import results_match


def test_order_ignored():
    assert results_match([(1, "a"), (2, "b")], [(2, "b"), (1, "a")])


def test_float_rounding():
    assert results_match([(2328.6,)], [(2328.6000000000004,)])
    assert results_match([(10,)], [(10.0,)])


def test_extra_and_reordered_columns():
    assert results_match([("Rock",)], [("Rock", 1297)])
    assert results_match([("USA", 523.06)], [(523.06, "USA", 13)])


def test_mismatches():
    assert not results_match([(1,)], [(2,)])
    assert not results_match([(1,), (2,)], [(1,)])
    assert not results_match([("a", 1)], [("a",)])
    # same column values but rows paired differently
    assert not results_match([("a", 1), ("b", 2)], [("a", 2), ("b", 1)])


def test_two_empty_results_match():
    assert results_match([], [])
    assert not results_match([], [(1,)])
    assert not results_match([(1,)], [])


def test_null_values():
    assert results_match([("a", None), ("b", 2)], [("b", 2), ("a", None)])
    assert not results_match([(None,)], [(0,)])
    assert not results_match([(None,)], [("",)])


def test_duplicate_rows_are_counted():
    # the same row twice is not the same result as the row once plus another
    assert results_match([("Rock",), ("Rock",), ("Jazz",)], [("Rock",), ("Jazz",), ("Rock",)])
    assert not results_match([("Rock",), ("Rock",), ("Jazz",)], [("Rock",), ("Jazz",), ("Jazz",)])


def test_spaces_around_text_are_ignored_but_case_is_not():
    assert results_match([("Rock",)], [("  Rock ",)])
    assert not results_match([("Rock",)], [("rock",)])


def test_floats_are_compared_to_two_decimals():
    assert results_match([(0.333,)], [(0.3349,)])    # both round to 0.33
    assert not results_match([(0.33,)], [(0.34,)])


def test_two_predicted_columns_with_the_same_values():
    # either predicted column could be the reference column; the match must still be found
    assert results_match([(1, "a"), (2, "b")], [(1, 1, "a"), (2, 2, "b")])
