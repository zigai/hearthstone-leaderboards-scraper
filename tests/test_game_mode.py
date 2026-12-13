from hearthstone_leaderboards_scraper.game_mode import GameMode


def test_mercenaries_member_uses_correct_spelling():
    assert GameMode["MERCENARIES"].value == "mercenaries"
    assert GameMode.MERCENARIES.value == "mercenaries"
