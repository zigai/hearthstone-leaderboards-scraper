import json
import os
import tempfile
from pathlib import Path
from time import sleep
from typing import Any

import httpx
from loguru import logger

from hearthstone_leaderboards_scraper.game_mode import GameMode
from hearthstone_leaderboards_scraper.region import Region


class LeaderboardsScraper:
    BASE_URL = "https://hearthstone.blizzard.com/en-us/api/community/leaderboardsData"
    BATTLEGROUNDS_MODES = frozenset({GameMode.BATTLEGROUNDS, GameMode.BATTLEGROUNDS_DUO})

    def __init__(
        self,
        output_dir: str | None = None,
        delay: float = 1,
        user_agent: str | None = None,
        proxy: str | None = None,
        max_retries: int = 3,
    ) -> None:
        """
        Leaderboards scraper for Hearthstone.

        Args:
            output_dir (str, optional): The directory to save scraped data
            delay (float, optional): The delay between retries in seconds
            user_agent (str, optional): The User-Agent string to use for requests
            proxy (str, optional): The proxy URL to use for requests
            max_retries (int, optional): The maximum number of retries for failed requests
        """
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")

        self.delay = delay
        self.user_agent = (
            user_agent
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0"
        )
        self.client = httpx.Client(proxy=proxy)
        self.max_retries = max_retries
        self.output_dir = (
            Path(os.path.expandvars(output_dir)).expanduser()
            if output_dir is not None
            else Path.cwd() / "data"
        )

    def get_params(
        self,
        game_mode: GameMode,
        region: Region,
        season_id: str,
        page: int,
    ) -> dict[str, str]:
        return {
            "region": region.value,
            "leaderboardId": game_mode.value,
            "seasonId": season_id,
            "page": str(page),
        }

    def scrape_page(
        self,
        game_mode: GameMode,
        region: Region,
        season_id: str,
        page: int,
    ) -> dict[str, Any]:
        params = self.get_params(game_mode, region, season_id, page)
        logger.info(f"[GET] {self.BASE_URL} | params={params}")

        for attempt in range(self.max_retries + 1):
            try:
                response = self.client.get(
                    self.BASE_URL,
                    params=params,
                    headers={"User-Agent": self.user_agent},
                    timeout=30,
                )
                response.raise_for_status()
                return response.json()
            except Exception as e:
                logger.exception(e)
                if attempt < self.max_retries:
                    logger.info("Retrying ...")
                    sleep(self.delay)
                else:
                    logger.error("Max retries reached.")
                    raise

        raise RuntimeError("Max retries reached")

    def run(
        self,
        region: Region,
        game_mode: GameMode,
        season_id: str,
        num_pages: int | None = None,
        bg_min_rating: int = 0,
    ) -> None:
        """
        Scrape leaderboard data for specified game mode, region and season.

        Args:
            game_mode: Hearthstone game mode
            region: Leaderboards region
            season_id: Season ID
            num_pages: Maximum number of pages to scrape, scrapes all available pages by default
            bg_min_rating: Minimum player rating threshold for Battlegrounds modes. Once a player below this rating is found, scraping stops

        """
        if num_pages is not None and num_pages < 0:
            raise ValueError("num_pages must be non-negative")

        if bg_min_rating < 0:
            raise ValueError("bg_min_rating must be non-negative")

        if bg_min_rating > 0 and game_mode not in self.BATTLEGROUNDS_MODES:
            logger.warning("'bg_min_rating' is only applicable to Battlegrounds leaderboards")

        if num_pages == 0:
            logger.info("Reached the limit of 0 pages")
            return

        output_dir = self._prepare_season_dir(game_mode, region, season_id)
        page_1_rows, total_pages, _ = self._load_or_fetch_page(
            output_dir, game_mode, region, season_id, page_number=1
        )
        if self._should_stop(game_mode, 1, page_1_rows, num_pages, bg_min_rating):
            return

        if total_pages is None:
            data = self.scrape_page(game_mode, region, season_id, page=1)
            total_pages = data["leaderboard"]["pagination"]["totalPages"]

        logger.info(f"Total pages: {total_pages}")

        for page_number in range(2, total_pages + 1):
            rows, _, fetched = self._load_or_fetch_page(
                output_dir, game_mode, region, season_id, page_number
            )
            if self._should_stop(game_mode, page_number, rows, num_pages, bg_min_rating):
                return

            if fetched:
                sleep(self.delay)

    def _load_or_fetch_page(
        self,
        output_dir: Path,
        game_mode: GameMode,
        region: Region,
        season_id: str,
        page_number: int,
    ) -> tuple[list[object], int | None, bool]:
        filepath = output_dir / f"{page_number:05}.json"
        rows = self._load_valid_page(filepath)
        if rows is not None:
            logger.info(f"'{filepath}' already exists")
            return rows, None, False

        data = self.scrape_page(game_mode, region, season_id, page=page_number)
        rows = data["leaderboard"]["rows"]
        self._write_json_atomic(filepath, rows)
        return rows, data["leaderboard"]["pagination"]["totalPages"], True

    def _prepare_season_dir(
        self,
        game_mode: GameMode,
        region: Region,
        season_id: str,
    ) -> Path:
        self._validate_season_id(season_id)

        foldername = f"{game_mode.value}.{region.value}.{season_id}"
        output_dir = self.output_dir / foldername
        if output_dir.is_symlink():
            raise ValueError(f"Refusing to use symlinked output directory: {output_dir}")

        output_dir.mkdir(parents=True, exist_ok=True)
        base_resolved = self.output_dir.resolve()
        output_resolved = output_dir.resolve()
        if output_resolved.parent != base_resolved:
            raise ValueError(f"Season directory escaped output_dir: {output_dir}")

        return output_dir

    @staticmethod
    def _validate_season_id(season_id: str) -> None:
        if not season_id or not season_id.strip():
            raise ValueError("season_id must not be empty")

        if (
            "/" in season_id
            or "\\" in season_id
            or "\x00" in season_id
            or ".." in season_id
            or season_id == "."
        ):
            raise ValueError(f"Invalid season_id: {season_id!r}")

    @staticmethod
    def _load_valid_page(filepath: Path) -> list[object] | None:
        if filepath.is_symlink():
            raise ValueError(f"Refusing to access symlinked page file: {filepath}")

        if not filepath.exists():
            return None

        if filepath.is_dir():
            raise ValueError(f"Expected file path, found directory: {filepath}")

        try:
            content = json.loads(filepath.read_text(encoding="utf-8"))
        except OSError, UnicodeDecodeError, json.JSONDecodeError:
            return None

        if not isinstance(content, list):
            return None

        return content

    @staticmethod
    def _write_json_atomic(filepath: Path, data: object) -> None:
        if filepath.is_symlink():
            raise ValueError(f"Refusing to write to symlinked page file: {filepath}")

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=filepath.parent,
                prefix=f".{filepath.name}.",
                suffix=".tmp",
                delete=False,
                encoding="utf-8",
            ) as f:
                tmp_path = Path(f.name)
                json.dump(data, f, indent=4, default=str)
                f.flush()

            tmp_path.replace(filepath)
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink()

            raise

    @classmethod
    def _should_stop(
        cls,
        game_mode: GameMode,
        page_number: int,
        rows: list[object],
        num_pages: int | None,
        bg_min_rating: int,
    ) -> bool:
        if num_pages is not None and page_number >= num_pages:
            logger.info(f"Reached the limit of {num_pages} pages")
            return True

        if cls._has_rating_below_floor(game_mode, rows, bg_min_rating):
            logger.info(f"Found rating below {bg_min_rating}. Stopping ...")
            return True

        return False

    @classmethod
    def _has_rating_below_floor(
        cls,
        game_mode: GameMode,
        rows: list[object],
        bg_min_rating: int,
    ) -> bool:
        if bg_min_rating <= 0 or game_mode not in cls.BATTLEGROUNDS_MODES:
            return False

        for player in rows:
            if not isinstance(player, dict):
                continue

            rating = player.get("rating")
            if (
                isinstance(rating, int | float)
                and not isinstance(rating, bool)
                and rating < bg_min_rating
            ):
                return True

        return False
