"""SoulseekSession.download against the real aioslsk client, started without a network connection."""
import asyncio
import logging

from aioslsk.client import SoulSeekClient
from aioslsk.settings import CredentialsSettings, Settings, SharesSettings

from sc2ss.matching import Candidate
from sc2ss.slsk import SoulseekSession


async def _offline_session(tmp_path) -> SoulseekSession:
    logging.getLogger("aioslsk").setLevel(logging.CRITICAL)
    s = SoulseekSession("nobody", "x", tmp_path / "_incomplete")
    s.incomplete_dir.mkdir(parents=True)
    s.client = SoulSeekClient(Settings(credentials=CredentialsSettings(username="nobody", password="x"),
                                       shares=SharesSettings(scan_on_start=False, download=str(tmp_path))))
    await s.client.start(connect=False)
    return s


def test_kick_is_reported_and_search_without_connection_fails_cleanly(tmp_path):
    from aioslsk.events import KickedEvent
    from aioslsk.protocol.messages import Kicked

    from sc2ss.slsk import KICKED_MSG, NotConnected

    async def run():
        s = await _offline_session(tmp_path)
        s._register_events()
        statuses = []
        s.on_status = lambda state, text: statuses.append((state, text))
        assert s.connected is False                       # started without a server connection
        await s.client.events.emit(KickedEvent(raw_message=Kicked.Response()))
        kicked = s.kicked
        s.kicked = False                                  # don't let search() try a real reconnect
        waits = []
        try:
            await s.search("anything", 0.1, reconnect_wait=1, on_wait=waits.append)
            raised = None
        except NotConnected as exc:
            raised = str(exc)
        await s.stop()
        return kicked, statuses, raised, waits

    kicked, statuses, raised, waits = asyncio.run(run())
    assert kicked and statuses == [("error", KICKED_MSG)]
    assert raised == "Not connected to Soulseek"
    assert waits == ["Waiting for the Soulseek connection…"]


def test_unreachable_peer_is_dropped_quickly_and_cleaned_up(tmp_path):
    async def run():
        s = await _offline_session(tmp_path)
        part = s.incomplete_dir / "abc.flac.part"
        part.write_bytes(b"partial")
        cand = Candidate(username="ghost", path=r"@@x\Artist - Song.flac", size=1234, ext="flac")
        r = await s.download(cand, part, queue_timeout=60, stall_timeout=60, connect_timeout=1)
        left = len(s.client.transfers.transfers)
        await s.stop()
        return r, part.exists(), left

    r, part_exists, left = asyncio.run(run())
    assert (r.ok, r.reason) == (False, "peer unreachable")
    assert r.seconds < 5           # not the 60 s queue timeout
    assert not part_exists and left == 0
