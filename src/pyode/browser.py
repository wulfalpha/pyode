# SPDX-License-Identifier: GPL-2.0-or-later
"""A client for the radio-browser.info community station directory.

The API is a free, volunteer-run service, so this client tries to be a decent
citizen: it identifies itself with a real User-Agent, asks for broken stations
to be filtered server-side, and reports plays back to the directory so the
community's click counts stay meaningful.

Server discovery goes through DNS rather than an API call, because finding a
server via the API would require already having one.  ``all.api.radio-browser.info``
resolves to the mirror pool; reverse-resolving those addresses yields the real
hostnames.  The pool has been a single machine recently, so `DEFAULT_SERVER` is
the fallback that actually carries the load.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import socket
import threading
from dataclasses import dataclass
from typing import Any

import httpx

from pyode import __version__
from pyode.stations import Station

log = logging.getLogger(__name__)

DISCOVERY_HOST = "all.api.radio-browser.info"
DEFAULT_SERVER = "https://de1.api.radio-browser.info"
USER_AGENT = f"pyode/{__version__}"


class RadioBrowserError(RuntimeError):
    """Raised when the directory cannot be reached or returns nonsense."""


@dataclass(frozen=True, slots=True)
class Country:
    name: str
    code: str
    station_count: int


@dataclass(frozen=True, slots=True)
class Tag:
    name: str
    station_count: int


def _resolve_mirrors() -> list[str]:
    """Blocking DNS work, kept separate so it can be pushed to a thread."""
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(DISCOVERY_HOST, 80)}
    except OSError:
        return []
    names: set[str] = set()
    for address in addresses:
        try:
            names.add(socket.gethostbyaddr(address)[0])
        except OSError:
            continue  # a mirror without a PTR record is not usable by name
    return sorted(names)


async def discover_servers(timeout: float = 3.0) -> list[str]:
    """Best-effort mirror list.  Returns an empty list rather than raising."""
    loop = asyncio.get_running_loop()
    finished: asyncio.Future[list[str]] = loop.create_future()

    def resolve() -> None:
        try:
            result = _resolve_mirrors()
        except OSError:
            result = []
        # The app may exit while the resolver is still running.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_finish, finished, result)

    # Resolver calls cannot reliably be cancelled. A daemon thread keeps a
    # wedged system resolver from holding up application or interpreter exit;
    # asyncio.to_thread's default executor waits for all workers at shutdown.
    threading.Thread(target=resolve, name="pyode-dns", daemon=True).start()
    try:
        names = await asyncio.wait_for(finished, timeout)
    except TimeoutError:
        return []
    return [f"https://{name}" for name in names]


def _finish(future: asyncio.Future[list[str]], result: list[str]) -> None:
    """Complete a DNS future unless its timeout already cancelled it."""
    if not future.done():
        future.set_result(result)


def _params(**kwargs: Any) -> dict[str, str]:
    """Drop unset values and render booleans the way the API expects."""
    out: dict[str, str] = {}
    for key, value in kwargs.items():
        if value is None or value == "":
            continue
        out[key] = "true" if value is True else "false" if value is False else str(value)
    return out


class RadioBrowser:
    """Async client for the station directory.

    Usage::

        async with RadioBrowser() as api:
            for station in await api.search(tag="jazz", limit=20):
                ...
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        user_agent: str = USER_AGENT,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/") if base_url else None
        self._mirrors: list[str] = [self._base_url] if self._base_url else []
        self._user_agent = user_agent
        self._timeout = timeout
        self._client = client
        self._owns_client = client is None
        self._resolving = asyncio.Lock()

    # -- plumbing ---------------------------------------------------------

    async def _candidate_urls(self) -> list[str]:
        """Mirror URLs to try in order, discovering once on first need."""
        if not self._mirrors:
            async with self._resolving:
                if not self._mirrors:  # another caller may have won the race
                    mirrors = list(await discover_servers())
                    random.shuffle(mirrors)
                    if DEFAULT_SERVER not in mirrors:
                        mirrors.append(DEFAULT_SERVER)
                    self._mirrors = mirrors
                    self._base_url = self._mirrors[0]
                    log.debug("using radio-browser mirror %s", self._base_url)
        return list(self._mirrors)

    async def base_url(self) -> str:
        """The mirror in use, discovered on first need and then reused."""
        return (await self._candidate_urls())[0]

    def _promote_mirror(self, mirror: str) -> None:
        if mirror in self._mirrors and self._mirrors[0] != mirror:
            self._mirrors = [mirror, *(m for m in self._mirrors if m != mirror)]
            self._base_url = mirror

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
                headers={"User-Agent": self._user_agent},
            )
        return self._client

    async def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        candidates = await self._candidate_urls()
        last_error: RadioBrowserError | None = None
        for index, mirror in enumerate(candidates):
            url = f"{mirror}{path}"
            has_next = index + 1 < len(candidates)
            try:
                response = await self._get_client().get(
                    url, params=params, headers={"User-Agent": self._user_agent}
                )
                response.raise_for_status()
                data = response.json()
            except httpx.HTTPStatusError as exc:
                last_error = RadioBrowserError(
                    f"{exc.response.status_code} from radio-browser for {path}"
                )
                if exc.response.status_code >= 500 and has_next:
                    log.debug(
                        "radio-browser mirror %s returned %d; trying fallback",
                        mirror,
                        exc.response.status_code,
                    )
                    continue
                raise last_error from exc
            except httpx.HTTPError as exc:
                last_error = RadioBrowserError(f"could not reach radio-browser: {exc}")
                if has_next:
                    log.debug(
                        "radio-browser mirror %s unreachable (%s); trying fallback", mirror, exc
                    )
                    continue
                raise last_error from exc
            except ValueError as exc:  # includes json.JSONDecodeError
                raise RadioBrowserError(f"radio-browser returned invalid JSON for {path}") from exc
            self._promote_mirror(mirror)
            return data
        assert last_error is not None
        raise last_error

    async def _stations(self, path: str, params: dict[str, str] | None = None) -> list[Station]:
        payload = await self._get(path, params)
        if not isinstance(payload, list):
            raise RadioBrowserError(f"expected a list of stations from {path}")
        return _to_stations(payload)

    # -- queries ----------------------------------------------------------

    async def search(
        self,
        *,
        name: str | None = None,
        tag: str | None = None,
        tag_exact: bool = False,
        country_code: str | None = None,
        language: str | None = None,
        limit: int = 50,
        offset: int = 0,
        order: str = "clickcount",
        reverse: bool = True,
        hide_broken: bool = True,
    ) -> list[Station]:
        """Search the directory.  With no criteria, returns the most popular.

        `tag` matches as a substring ("rock" finds "rockabilly") unless
        `tag_exact` is set, which browsing by genre wants.
        """
        return await self._stations(
            "/json/stations/search",
            _params(
                name=name,
                tag=tag,
                tagExact=True if tag and tag_exact else None,
                countrycode=country_code.upper() if country_code else None,
                language=language,
                limit=limit,
                offset=offset,
                order=order,
                reverse=reverse,
                hidebroken=hide_broken,
            ),
        )

    async def top_clicked(self, limit: int = 50) -> list[Station]:
        return await self._stations(
            f"/json/stations/topclick/{int(limit)}", _params(hidebroken=True)
        )

    async def top_voted(self, limit: int = 50) -> list[Station]:
        return await self._stations(
            f"/json/stations/topvote/{int(limit)}", _params(hidebroken=True)
        )

    async def by_uuid(self, *uuids: str) -> list[Station]:
        """Re-fetch known stations, e.g. to refresh a stale saved URL."""
        if not uuids:
            return []
        return await self._stations("/json/stations/byuuid", _params(uuids=",".join(uuids)))

    async def countries(self) -> list[Country]:
        payload = await self._get("/json/countries")
        return _to_countries(payload)

    async def tags(self, limit: int = 100) -> list[Tag]:
        payload = await self._get(
            "/json/tags", _params(limit=limit, order="stationcount", reverse=True)
        )
        return _to_tags(payload)

    # -- courtesy ---------------------------------------------------------

    async def register_click(self, stationuuid: str) -> bool:
        """Tell the directory a station was played.

        This is how the community's popularity ranking stays useful, but it is
        never worth failing playback over, so errors are swallowed.
        """
        if not stationuuid:
            return False
        try:
            payload = await self._get(f"/json/url/{stationuuid}")
        except RadioBrowserError:
            log.debug("click registration failed for %s", stationuuid, exc_info=True)
            return False
        return bool(isinstance(payload, dict) and payload.get("ok"))

    # -- lifecycle --------------------------------------------------------

    async def close(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> RadioBrowser:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()


def _to_stations(payload: list[Any]) -> list[Station]:
    """Convert API rows to stations, dropping unplayable and duplicate ones."""
    stations: list[Station] = []
    seen: set[str] = set()
    for row in payload:
        if not isinstance(row, dict):
            continue
        station = Station.from_api(row)
        if not station.url or station.key in seen:
            continue
        seen.add(station.key)
        stations.append(station)
    return stations


def _count(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _rows(payload: Any, endpoint: str) -> list[dict]:
    if not isinstance(payload, list):
        raise RadioBrowserError(f"expected a list from {endpoint}")
    return [row for row in payload if isinstance(row, dict)]


def _to_countries(payload: Any) -> list[Country]:
    return [
        Country(str(row["name"]), str(row.get("iso_3166_1") or ""), _count(row.get("stationcount")))
        for row in _rows(payload, "countries")
        if row.get("name")
    ]


def _to_tags(payload: Any) -> list[Tag]:
    return [
        Tag(str(row["name"]), _count(row.get("stationcount")))
        for row in _rows(payload, "tags")
        if row.get("name")
    ]
