"""レイアウト検査で、訳した段落どうしが重なって描かれていれば指摘する。"""

from spectra.core.qa import overlapping_blocks

LINE = 10.0


def test_a_paragraph_running_into_the_next_one_is_reported():
    # 上の段落の最後の行（下端 103）が、下の段落の 1 行目（上端 100）に 3pt（1 行の 3 割）重なる
    drawn = [("p1-b1", 0, (50.0, 40.0, 300.0, 103.0), LINE), ("p1-b2", 0, (50.0, 100.0, 300.0, 140.0), LINE)]
    assert overlapping_blocks(drawn) == 1


def test_paragraphs_that_only_touch_are_not_reported():
    drawn = [("p1-b1", 0, (50.0, 40.0, 300.0, 100.5), LINE), ("p1-b2", 0, (50.0, 100.0, 300.0, 140.0), LINE)]
    assert overlapping_blocks(drawn) == 0


def test_side_by_side_columns_are_not_reported():
    drawn = [("p1-b1", 0, (50.0, 40.0, 290.0, 140.0), LINE), ("p1-b2", 0, (300.0, 40.0, 540.0, 140.0), LINE)]
    assert overlapping_blocks(drawn) == 0


def test_frames_of_one_paragraph_are_compared_too():
    """同じ段落でも、別の枠（段をまたぐ続き）どうしの重なりは数える。"""
    drawn = [("p1-b1", 0, (50.0, 40.0, 300.0, 105.0), LINE), ("p1-b1", 1, (50.0, 100.0, 300.0, 140.0), LINE)]
    assert overlapping_blocks(drawn) == 1
