"""Offline regressions for PR #3. Run: python -m unittest discover -s tests -v."""
import asyncio
import importlib
import importlib.metadata
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import nonebot


# Load the real plugin and its helpers with temporary storage and no live services.
def setUpModule():
    global temp, plugin, time_utils, prompt_builder, models, processor, config
    temp = tempfile.TemporaryDirectory()
    root = Path(temp.name)
    nonebot.init(
        driver="~none",
        aigfm_llm_api_key="offline-test",
        aigfm_llm_base_url="http://127.0.0.1:9/v1",
        aigfm_image_mode="vlm",
        aigfm_vlm_enabled=False,
        localstore_cache_dir=root / "cache",
        localstore_config_dir=root / "config",
        localstore_data_dir=root / "data",
    )
    # Do not inherit a developer/CI proxy when constructing the offline client.
    with patch.dict(os.environ):
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(name, None)
        assert nonebot.load_plugin("nonebot_plugin_aigf_master") is not None
    plugin = importlib.import_module("nonebot_plugin_aigf_master")
    time_utils = importlib.import_module("nonebot_plugin_aigf_master.time_utils")
    prompt_builder = importlib.import_module("nonebot_plugin_aigf_master.prompt_builder")
    models = importlib.import_module("nonebot_plugin_aigf_master.models")
    processor = importlib.import_module("nonebot_plugin_aigf_master.processor")
    config = importlib.import_module("nonebot_plugin_aigf_master.config")


def tearDownModule():
    asyncio.run(plugin._llm._client.close())
    temp.cleanup()


def chat(when, content, user_id="1"):
    return models.ChatMessage(when, f"user-{user_id}", content, user_id)


class TimeAwarenessTests(unittest.TestCase):
    def test_event_timestamp_and_bad_timestamp_fallback(self):
        epoch = 1767225600
        local = time_utils.event_time(SimpleNamespace(time=epoch), "Asia/Shanghai")
        self.assertEqual(local.isoformat(), "2026-01-01T08:00:00+08:00")
        self.assertEqual(local.timestamp(), epoch)
        before = datetime.now(timezone.utc)
        fallback = time_utils.event_time(SimpleNamespace(time="bad"), "Asia/Shanghai")
        after = datetime.now(timezone.utc)
        self.assertLessEqual(before, fallback.astimezone(timezone.utc))
        self.assertLessEqual(fallback.astimezone(timezone.utc), after)

    def test_naive_and_aware_time(self):
        naive = datetime(2026, 12, 29, 12, 0)
        aware = datetime(2026, 12, 29, 4, 0, 4, tzinfo=timezone.utc)
        self.assertEqual(time_utils.seconds_between(aware, naive, "Asia/Shanghai"), 4)

    def test_dst_elapsed_time_in_both_directions(self):
        ny = ZoneInfo("America/New_York")
        examples = [
            (datetime(2026, 3, 8, 1, 59, 58, tzinfo=ny),
             datetime(2026, 3, 8, 3, 0, 2, tzinfo=ny)),
            (datetime(2026, 11, 1, 1, 59, 58, tzinfo=ny, fold=0),
             datetime(2026, 11, 1, 1, 0, 2, tzinfo=ny, fold=1)),
        ]
        for earlier, later in examples:
            with self.subTest(earlier=earlier, later=later):
                self.assertEqual(time_utils.seconds_between(later, earlier, ny.key), 4)
                self.assertEqual(time_utils.seconds_between(earlier, later, ny.key), -4)

    def test_repeated_wall_time_is_an_hour_apart(self):
        ny = ZoneInfo("America/New_York")
        earlier = datetime(2026, 11, 1, 1, 15, tzinfo=ny, fold=0)
        later = datetime(2026, 11, 1, 1, 15, tzinfo=ny, fold=1)
        self.assertEqual(time_utils.seconds_between(later, earlier, ny.key), 3600)
        result = prompt_builder._merge_consecutive(
            [chat(earlier, "first"), chat(later, "second")], 5, ny.key)
        self.assertEqual(len(result), 2)

    def test_merge_spring_forward(self):
        ny = ZoneInfo("America/New_York")
        earlier = chat(datetime(2026, 3, 8, 1, 59, 58, tzinfo=ny), "first")
        later = chat(datetime(2026, 3, 8, 3, 0, 2, tzinfo=ny), "second")
        result = prompt_builder._merge_consecutive([earlier, later], 5, ny.key)
        self.assertEqual([m.content for m in result], ["first second"])

    def test_merge_boundaries_and_late_events(self):
        t = datetime(2026, 12, 29, 4, 0, tzinfo=timezone.utc)
        for seconds, expected in [(0, 1), (5, 1), (5.001, 2), (-1, 2), (-300, 2)]:
            with self.subTest(seconds=seconds):
                result = prompt_builder._merge_consecutive(
                    [chat(t, "first"), chat(t + timedelta(seconds=seconds), "second")],
                    5, "Asia/Shanghai")
                self.assertEqual(len(result), expected)
                if expected == 2:
                    self.assertEqual([m.content for m in result], ["first", "second"])

    def test_history_sort_across_fall_back(self):
        ny = ZoneInfo("America/New_York")
        earlier = datetime(2026, 11, 1, 1, 59, 58, tzinfo=ny, fold=0)
        later = datetime(2026, 11, 1, 1, 0, 2, tzinfo=ny, fold=1)
        bus = models.PluginMessage("later", "plugin", 1, later, "text")
        rendered = prompt_builder._build_recent_str(
            [chat(earlier, "earlier")], [bus], "bot", 5,
            timezone_name=ny.key, show_time=True,
        )
        self.assertLess(rendered.index("earlier"), rendered.index("later"))

    def test_plugin_startup_offline(self):
        # No groups, peers, image probing or search are enabled in this fixture.
        asyncio.run(plugin._on_startup())

    def test_prompt_keeps_optional_message_prefix_and_current_time(self):
        t = datetime(2026, 12, 29, 4, 0, tzinfo=timezone.utc)
        args = dict(bot_name="bot", bot_role="helper", social_energy=0.7,
                    short_term=[], long_term=[], friends={},
                    recent_messages=[], new_messages=[chat(t, "hello")],
                    meme_prompt_list="", matched_culture=[], culture=[],
                    plugin_commands=[], peer_commands=[], invoked_recent=[],
                    context_bus_messages=[], preset=None, image_mode="vlm", now=t)
        for show in (False, True):
            with self.subTest(show=show):
                cfg = config.PluginConfig(aigfm_llm_api_key="offline-test",
                                          aigfm_llm_base_url="http://127.0.0.1:9/v1",
                                          aigfm_show_message_time=show)
                rendered = prompt_builder.build_prompt(config=cfg, **args)
                self.assertIn("当前时间：2026-12-29 12:00:00（星期二，时区 Asia/Shanghai）", rendered)
                self.assertEqual("[2026-12-29 12:00] user-1: 'hello'" in rendered, show)

    def test_ledger_dst_and_future_timestamp(self):
        ny = ZoneInfo("America/New_York")
        before = datetime(2026, 11, 1, 1, 59, 58, tzinfo=ny, fold=0)
        after = datetime(2026, 11, 1, 1, 0, 2, tzinfo=ny, fold=1)
        proc = processor.MessageProcessor(
            group_id="test", llm=None, memory=None, memes=None, presets=None,
            context_bus=None, invoker=None, learner=None, search=None,
            config=config.PluginConfig(aigfm_llm_api_key="offline-test",
                                        aigfm_llm_base_url="http://127.0.0.1:9/v1",
                                        aigfm_timezone=ny.key, aigfm_invoke_dedup_window=5),
        )
        proc._invoke_log = [processor._Invocation(before, "cmd", "[]", "1", "valid")]
        with patch.object(proc, "_now", return_value=after):
            self.assertTrue(proc._find_recent_same("cmd", [], "1"))
            self.assertIn("刚刚", proc._recent_invocations()[0])
        # Clock adjustments/future-dated entries should not match a finite window.
        with patch.object(proc, "_now", return_value=before - timedelta(seconds=1)):
            self.assertFalse(proc._find_recent_same("cmd", [], "1"))
            self.assertEqual(proc._recent_invocations(), [])
        proc.config.aigfm_invoke_dedup_window = 0
        with patch.object(proc, "_now", return_value=after + timedelta(days=1)):
            self.assertTrue(proc._find_recent_same("cmd", [], "1"))

    def test_batch_timeout_does_not_extend_for_late_event(self):
        class StopLoop(Exception):
            pass

        async def run():
            group_id = 991
            t = datetime(2026, 12, 29, 4, 0, tzinfo=timezone.utc)
            messages = [chat(t, "new"), chat(t - timedelta(minutes=5), "delayed")]
            fake_processor = SimpleNamespace(process=AsyncMock(return_value=[]))
            with patch.dict(plugin._group_chunks, {group_id: messages.copy()}), \
                 patch.dict(plugin._group_last_time, {group_id: asyncio.get_running_loop().time() - 35}), \
                 patch.dict(plugin._group_bot, {group_id: object()}), \
                 patch.dict(plugin._group_event, {group_id: object()}), \
                 patch.dict(plugin._group_locks, {group_id: asyncio.Lock()}), \
                 patch.object(plugin, "_get_processor", return_value=fake_processor), \
                 patch.object(plugin._memes, "get_cached", return_value=[]), \
                 patch.object(plugin.asyncio, "sleep", AsyncMock(side_effect=[None, StopLoop])):
                with self.assertRaises(StopLoop):
                    await plugin._batch_processor(group_id)
                fake_processor.process.assert_awaited_once()
        asyncio.run(run())

    def test_tzdata_dependency_is_cross_platform(self):
        requires = importlib.metadata.requires("nonebot-plugin-aigf-master") or []
        self.assertTrue(any(req.lower().startswith("tzdata") and ";" not in req
                            for req in requires), requires)

    def test_zoneinfo_without_system_timezone_database(self):
        result = subprocess.run(
            [sys.executable, "-c", "from zoneinfo import ZoneInfo; print(ZoneInfo('Asia/Shanghai'))"],
            env={**os.environ, "PYTHONTZPATH": ""}, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Asia/Shanghai")


if __name__ == "__main__":
    unittest.main()
