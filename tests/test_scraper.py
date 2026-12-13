import json
from pathlib import Path

import pytest

from hearthstone_leaderboards_scraper.cli import scrape
from hearthstone_leaderboards_scraper.game_mode import GameMode
from hearthstone_leaderboards_scraper.region import Region
from hearthstone_leaderboards_scraper.scraper import LeaderboardsScraper


class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


class FlakyClient:
    def __init__(self, fail_times: int, payload: dict | None = None):
        self.fail_times = fail_times
        self.payload = payload if payload is not None else {"ok": True}
        self.calls = 0

    def get(self, *args: object, **kwargs: object):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise ConnectionError("transient failure")

        return FakeResponse(self.payload)


def make_page_payload(rows: list[dict], total_pages: int) -> dict:
    return {"leaderboard": {"rows": rows, "pagination": {"totalPages": total_pages}}}


def test_output_dir_expands_tilde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(cwd)
    scraper = LeaderboardsScraper(output_dir="~/hsprobe", delay=0)
    scraper.scrape_page = lambda *a, **k: make_page_payload([{"rank": 1}], total_pages=1)

    scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    expected = home / "hsprobe" / "standard.EU.1" / "00001.json"
    assert expected.exists()
    assert json.loads(expected.read_text(encoding="utf-8")) == [{"rank": 1}]
    assert not (cwd / "~").exists()


def test_output_dir_expands_env_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "env_root"
    root.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setenv("HS_OUTPUT_ROOT", str(root))
    monkeypatch.chdir(cwd)
    scraper = LeaderboardsScraper(output_dir="$HS_OUTPUT_ROOT/nested", delay=0)
    scraper.scrape_page = lambda *a, **k: make_page_payload([{"rank": 1}], total_pages=1)

    scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    expected = root / "nested" / "standard.EU.1" / "00001.json"
    assert expected.exists()
    assert not (cwd / "$HS_OUTPUT_ROOT").exists()


@pytest.mark.parametrize(
    "bad_season_id",
    ["../../../escape", "a/b", "a\\b", "..", ".", "", "   ", "1\x002", "1..2"],
)
def test_invalid_season_id_rejected(tmp_path: Path, bad_season_id: str):
    out_dir = tmp_path / "out"
    scraper = LeaderboardsScraper(output_dir=str(out_dir), delay=0)
    scraper.scrape_page = lambda *a, **k: make_page_payload([], total_pages=1)

    with pytest.raises(ValueError, match="season_id"):
        scraper.run(Region.EUROPE, GameMode.STANDARD, bad_season_id)

    assert not (tmp_path / "escape").exists()


def test_cli_scrape_rejects_path_traversal_season_id(tmp_path: Path):
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="season_id"):
        scrape(
            region=Region.EUROPE,
            game_mode=GameMode.STANDARD,
            season_id="../../../cliescape",
            output_dir=str(out_dir),
            delay=0,
        )

    assert not (tmp_path / "cliescape").exists()


def test_page_1_symlink_is_refused_without_touching_target(tmp_path: Path):
    out_dir = tmp_path / "out"
    folder = out_dir / "standard.EU.1"
    folder.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("VICTIM-ORIGINAL", encoding="utf-8")
    (folder / "00001.json").symlink_to(victim)

    scraper = LeaderboardsScraper(output_dir=str(out_dir), delay=0)
    scraper.scrape_page = lambda *a, **k: make_page_payload([{"rank": 1}], total_pages=1)

    with pytest.raises(ValueError, match="symlink"):
        scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    assert victim.read_text(encoding="utf-8") == "VICTIM-ORIGINAL"


def test_page_2_symlink_is_refused_without_touching_target(tmp_path: Path):
    out_dir = tmp_path / "out"
    folder = out_dir / "standard.EU.1"
    folder.mkdir(parents=True)
    victim = tmp_path / "victim.json"
    victim.write_text('[{"rank": 99}]', encoding="utf-8")
    (folder / "00002.json").symlink_to(victim)

    scraper = LeaderboardsScraper(output_dir=str(out_dir), delay=0)
    scraper.scrape_page = lambda gm, rg, sid, page: make_page_payload([{"rank": page}], 2)

    with pytest.raises(ValueError, match="symlink"):
        scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    assert victim.read_text(encoding="utf-8") == '[{"rank": 99}]'


def test_season_folder_symlink_is_refused(tmp_path: Path):
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (out_dir / "standard.EU.1").symlink_to(outside)

    scraper = LeaderboardsScraper(output_dir=str(out_dir), delay=0)
    scraper.scrape_page = lambda *a, **k: make_page_payload([{"rank": 1}], total_pages=1)

    with pytest.raises(ValueError, match="symlink"):
        scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    assert list(outside.iterdir()) == []


def test_max_retries_one_allows_one_retry():
    scraper = LeaderboardsScraper(delay=0, max_retries=1)
    client = FlakyClient(fail_times=1, payload={"ok": True})
    scraper.client = client

    result = scraper.scrape_page(GameMode.STANDARD, Region.EUROPE, "1", page=1)

    assert result == {"ok": True}
    assert client.calls == 2


def test_max_retries_zero_makes_single_attempt_and_reraises():
    scraper = LeaderboardsScraper(delay=0, max_retries=0)
    client = FlakyClient(fail_times=1)
    scraper.client = client

    with pytest.raises(ConnectionError, match="transient failure"):
        scraper.scrape_page(GameMode.STANDARD, Region.EUROPE, "1", page=1)

    assert client.calls == 1


def test_max_retries_exhausted_performs_initial_plus_retries():
    scraper = LeaderboardsScraper(delay=0, max_retries=2)
    client = FlakyClient(fail_times=3)
    scraper.client = client

    with pytest.raises(ConnectionError, match="transient failure"):
        scraper.scrape_page(GameMode.STANDARD, Region.EUROPE, "1", page=1)

    assert client.calls == 3


def test_negative_max_retries_rejected():
    with pytest.raises(ValueError, match="max_retries"):
        LeaderboardsScraper(delay=0, max_retries=-1)


def test_num_pages_one_scrapes_only_one_page(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page, "rating": 5000}], total_pages=5)

    scraper.scrape_page = fake_scrape
    scraper.run(Region.EUROPE, GameMode.STANDARD, "1", num_pages=1)

    assert fetched == [1]
    out = tmp_path / "standard.EU.1"
    assert sorted(p.name for p in out.iterdir()) == ["00001.json"]


def test_num_pages_zero_scrapes_no_pages(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page}], total_pages=5)

    scraper.scrape_page = fake_scrape
    scraper.run(Region.EUROPE, GameMode.STANDARD, "1", num_pages=0)

    assert fetched == []
    assert not (tmp_path / "standard.EU.1" / "00001.json").exists()


def test_num_pages_two_scrapes_two_pages(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page}], total_pages=5)

    scraper.scrape_page = fake_scrape
    scraper.run(Region.EUROPE, GameMode.STANDARD, "1", num_pages=2)

    assert fetched == [1, 2]
    out = tmp_path / "standard.EU.1"
    assert sorted(p.name for p in out.iterdir()) == ["00001.json", "00002.json"]


@pytest.mark.parametrize("mode", [GameMode.BATTLEGROUNDS, GameMode.BATTLEGROUNDS_DUO])
def test_rating_below_threshold_on_first_page_stops_scraping(tmp_path: Path, mode: GameMode):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page, "rating": 10}], total_pages=5)

    scraper.scrape_page = fake_scrape
    scraper.run(Region.EUROPE, mode, "1", bg_min_rating=1000)

    assert fetched == [1]
    out = tmp_path / f"{mode.value}.EU.1"
    assert sorted(p.name for p in out.iterdir()) == ["00001.json"]


def test_battlegrounds_row_without_rating_does_not_crash_at_zero_threshold(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)

    def fake_scrape(game_mode, region, season_id, page):
        rows = (
            [{"rank": 1, "rating": 5000}]
            if page == 1
            else [{"rank": 26}, {"rank": 27, "rating": None}]
        )
        return make_page_payload(rows, total_pages=2)

    scraper.scrape_page = fake_scrape
    scraper.run(Region.EUROPE, GameMode.BATTLEGROUNDS, "1")

    out = tmp_path / "battlegrounds.EU.1"
    assert sorted(p.name for p in out.iterdir()) == ["00001.json", "00002.json"]
    assert json.loads((out / "00002.json").read_text(encoding="utf-8")) == [
        {"rank": 26},
        {"rank": 27, "rating": None},
    ]


def test_battlegrounds_row_without_rating_does_not_crash_with_positive_threshold(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        rows = (
            [{"rank": 1, "rating": 7000}]
            if page == 1
            else [{"rank": 26}, {"rank": 27, "rating": None}, {"rank": 28, "rating": 5000}]
        )
        return make_page_payload(rows, total_pages=3)

    scraper.scrape_page = fake_scrape
    scraper.run(Region.EUROPE, GameMode.BATTLEGROUNDS, "1", bg_min_rating=6000)

    assert fetched == [1, 2]


def test_truncated_existing_page_is_refetched(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page, "rating": 5000}], total_pages=3)

    scraper.scrape_page = fake_scrape
    output_dir = tmp_path / "standard.EU.1"
    output_dir.mkdir(parents=True)
    (output_dir / "00002.json").write_text(
        '[{"rank": 2, "rating": 5000}, {"rank":', encoding="utf-8"
    )

    scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    assert 2 in fetched
    assert json.loads((output_dir / "00002.json").read_text(encoding="utf-8")) == [
        {"rank": 2, "rating": 5000}
    ]


def test_truncated_page_1_is_refetched(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page, "rating": 5000}], total_pages=2)

    scraper.scrape_page = fake_scrape
    output_dir = tmp_path / "standard.EU.1"
    output_dir.mkdir(parents=True)
    (output_dir / "00001.json").write_text("{corrupt", encoding="utf-8")

    scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    assert fetched == [1, 2]
    assert json.loads((output_dir / "00001.json").read_text(encoding="utf-8")) == [
        {"rank": 1, "rating": 5000}
    ]


def test_rerun_preserves_existing_page_1_and_other_pages(tmp_path: Path):
    pages = {1: [{"rating": 7100}], 2: [{"rating": 6900}], 3: [{"rating": 6700}]}

    class FakeScraper(LeaderboardsScraper):
        def scrape_page(self, game_mode, region, season_id, page):
            return make_page_payload(pages[page], total_pages=3)

    FakeScraper(output_dir=str(tmp_path), delay=0).run(Region.EUROPE, GameMode.BATTLEGROUNDS, "74")
    pages[1] = []
    FakeScraper(output_dir=str(tmp_path), delay=0).run(Region.EUROPE, GameMode.BATTLEGROUNDS, "74")

    out = tmp_path / "battlegrounds.EU.74"
    assert sorted(p.name for p in out.iterdir()) == ["00001.json", "00002.json", "00003.json"]
    assert json.loads((out / "00001.json").read_text(encoding="utf-8")) == [{"rating": 7100}]
    assert json.loads((out / "00002.json").read_text(encoding="utf-8")) == [{"rating": 6900}]
    assert json.loads((out / "00003.json").read_text(encoding="utf-8")) == [{"rating": 6700}]


def test_resumed_run_respects_bg_min_rating_on_saved_page(tmp_path: Path):
    pages = {
        1: [{"rating": 7000}],
        2: [{"rating": 6500}, {"rating": 5500}],
        3: [{"rating": 5000}],
        4: [{"rating": 4000}],
    }

    class FakeScraper(LeaderboardsScraper):
        def scrape_page(self, game_mode, region, season_id, page):
            return make_page_payload(pages[page], total_pages=4)

    for _ in range(2):
        FakeScraper(output_dir=str(tmp_path), delay=0).run(
            Region.EUROPE, GameMode.BATTLEGROUNDS, "74", bg_min_rating=6000
        )

    out = tmp_path / "battlegrounds.EU.74"
    assert sorted(p.name for p in out.iterdir()) == ["00001.json", "00002.json"]


def test_resumed_run_respects_bg_min_rating_on_saved_page_1(tmp_path: Path):
    out = tmp_path / "battlegrounds.EU.74"
    out.mkdir(parents=True)
    (out / "00001.json").write_text('[{"rating": 5500}]', encoding="utf-8")

    fetched: list[int] = []
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    scraper.scrape_page = lambda gm, rg, sid, page: (
        fetched.append(page) or make_page_payload([{"rating": 5500}], total_pages=3)
    )

    scraper.run(Region.EUROPE, GameMode.BATTLEGROUNDS, "74", bg_min_rating=6000)

    assert fetched == []
    assert sorted(p.name for p in out.iterdir()) == ["00001.json"]


def test_resumed_run_respects_num_pages_on_saved_pages(tmp_path: Path):
    out = tmp_path / "standard.EU.74"
    out.mkdir(parents=True)
    (out / "00001.json").write_text('[{"rank": 1}]', encoding="utf-8")
    (out / "00002.json").write_text('[{"rank": 2}]', encoding="utf-8")

    fetched: list[int] = []
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page}], total_pages=5)

    scraper.scrape_page = fake_scrape
    scraper.run(Region.EUROPE, GameMode.STANDARD, "74", num_pages=2)

    assert sorted(p.name for p in out.iterdir()) == ["00001.json", "00002.json"]
    assert 3 not in fetched


def test_non_list_json_existing_page_is_refetched(tmp_path: Path):
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    fetched: list[int] = []

    def fake_scrape(game_mode, region, season_id, page):
        fetched.append(page)
        return make_page_payload([{"rank": page}], total_pages=2)

    scraper.scrape_page = fake_scrape
    output_dir = tmp_path / "standard.EU.1"
    output_dir.mkdir(parents=True)
    (output_dir / "00002.json").write_text("{}", encoding="utf-8")

    scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    assert 2 in fetched
    assert json.loads((output_dir / "00002.json").read_text(encoding="utf-8")) == [{"rank": 2}]


def test_atomic_write_failure_cleans_temp_file_and_preserves_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    output_dir = tmp_path / "standard.EU.1"
    output_dir.mkdir(parents=True)
    target = output_dir / "00002.json"
    target.write_text('[{"rank": 2}]', encoding="utf-8")
    (output_dir / "00001.json").write_text('[{"rank": 1}]', encoding="utf-8")

    # Force page 3 write to fail mid-dump and verify existing files and no temp artifacts remain.
    scraper = LeaderboardsScraper(output_dir=str(tmp_path), delay=0)
    scraper.scrape_page = lambda gm, rg, sid, page: make_page_payload([{"rank": page}], 3)

    def failing_dump(*args: object, **kwargs: object):
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", failing_dump)

    with pytest.raises(OSError, match="disk full"):
        scraper.run(Region.EUROPE, GameMode.STANDARD, "1")

    assert json.loads(target.read_text(encoding="utf-8")) == [{"rank": 2}]
    assert sorted(p.name for p in output_dir.iterdir()) == ["00001.json", "00002.json"]
