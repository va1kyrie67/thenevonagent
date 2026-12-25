"""Offline tests for links_bot.py. Slack and the clock are simulated: nothing is sent."""
import argparse
import re
import unittest
from datetime import datetime, timedelta
from unittest import mock

import links_bot as b

REAL = datetime
BOTH, NEVON = ["crushsvg", "sigsignature"], ["thenevon"]


class Day:
    """A simulated day: published posts, a clock and a fake Slack channel."""

    def __init__(self):
        self.now, self.feed, self.channel, self.dms, self.count = None, {}, [], [], 0
        self.slack_down, self.broken = False, set()

    def at(self, hour, minute=0):
        return REAL(2026, 12, 25, hour, minute, tzinfo=b.PKT)

    def publish(self, hour, minute, brands, platforms=None):
        for brand in brands:
            for platform in platforms or (b.SIX if brand == "thenevon" else b.THREE):
                self.count += 1
                self.feed.setdefault((brand, platform), []).append(
                    (f"https://e.com/post/{brand}{platform}{self.count}", self.at(hour, minute)))

    def slack(self, method, payload=None, query=""):
        if self.slack_down:
            raise RuntimeError("Slack down")
        if method == "auth.test":
            return {"user_id": "BOT"}
        if payload["channel"] == "ADMIN":
            self.dms.append(payload["text"])
        elif method == "chat.postMessage":
            self.channel.append({"ts": f"{self.now.timestamp() + len(self.channel) / 1000:.6f}", "text": payload["text"], "user": "BOT"})
        else:
            next(m for m in self.channel if m["ts"] == payload["ts"])["text"] = payload["text"]
        return {}

    def messages(self, channel):
        if self.slack_down:
            raise RuntimeError("Slack down")
        return [dict(m) for m in reversed(self.channel)]

    def run(self, hour, minute, skip=(), alert=False):
        self.now = self.at(hour, minute)
        day = self

        class Clock(REAL):
            @classmethod
            def now(cls, tz=None):
                return day.now
        with mock.patch.multiple(b, datetime=Clock, slack=self.slack, channel_messages=self.messages, log=lambda t: None,
                                 posts=lambda br, p: None if (br, p) in self.broken else self.feed.get((br, p), [])), \
                mock.patch.dict("os.environ", {"SLACK_ADMIN_USER_ID": "ADMIN"}):
            b.run(argparse.Namespace(dry_run=False, skip=list(skip), alert=alert))

    def links(self):
        return re.findall(r"<(https[^|]+)\|", " ".join(m["text"] for m in self.channel))


class LinksBot(unittest.TestCase):
    def test_1_full_day_sends_30_links_once(self):
        d = Day()
        for hour, brands in ((9, BOTH), (10, NEVON), (14, NEVON), (17, NEVON), (19, BOTH)):
            d.publish(hour, 0, brands)
        for minute in range(9 * 60, 24 * 60, 5):  # a check every 5 minutes, all day
            d.run(minute // 60, minute % 60)
        self.assertEqual((len(d.links()), len(set(d.links())), len(d.channel)), (30, 30, 5))

    def test_2_extra_posts_are_never_sent(self):
        d = Day()
        for hour, minute in ((8, 30), (9, 40), (11, 8), (12, 0), (13, 55), (15, 30), (16, 50), (18, 45), (21, 0)):
            d.publish(hour, minute, BOTH + NEVON)
        for minute in range(0, 24 * 60, 10):
            d.run(minute // 60, minute % 60)
        self.assertEqual(d.channel, [])
        d.publish(14, 0, NEVON)  # an on-time post is still picked although extras exist
        d.run(14, 7)
        self.assertEqual(len(d.links()), 6)
        self.assertEqual(set(d.links()), {d.feed[("thenevon", p)][-1][0] for p in b.SIX})

    def test_3_failures_do_not_break_or_repeat(self):
        d = Day()
        d.publish(9, 0, BOTH)
        d.broken = {("crushsvg", "linkedin"), ("sigsignature", "facebook")}
        d.run(9, 7)
        self.assertEqual(len(d.links()), 4)
        d.slack_down = True
        with self.assertRaises(RuntimeError):
            d.run(9, 22)
        d.slack_down, d.broken = False, set()
        d.run(9, 52)  # recovered later: only the 2 missing links are added, to the same message
        d.run(9, 53)
        self.assertEqual((len(d.links()), len(set(d.links())), len(d.channel)), (6, 6, 1))
        d.run(9, 54, alert=True)
        self.assertEqual(d.dms, [])

    def test_4_late_cloud_start_and_two_copies(self):
        d = Day()
        d.publish(9, 0, BOTH)
        d.publish(10, 0, NEVON)
        d.run(12, 50, skip=["x"])  # GitHub starts almost 4 hours late
        d.run(12, 51)              # the laptop copy adds only X
        d.run(12, 52, skip=["x"])
        d.publish(14, 0, NEVON)
        d.run(14, 7)
        self.assertEqual((len(d.links()), len(set(d.links()))), (18, 18))
        d.run(20, 12, alert=True)
        self.assertEqual(len(d.dms), 1)  # 5 PM and 7 PM had no posts: a DM, nothing in #social
        self.assertEqual(len(d.links()), 18)


class MissedRounds(unittest.TestCase):
    def test_5_missed_rounds_are_sent_late_in_their_own_messages(self):
        d = Day()
        d.publish(0, 0, BOTH + NEVON)  # midnight extras, as on 25 Dec
        d.publish(9, 0, BOTH)
        d.publish(10, 0, NEVON)
        d.publish(14, 1, NEVON)
        for _ in range(3):
            d.run(15, 30, skip=["x"])
        self.assertEqual([m["text"].count("|[View") for m in d.channel], [6, 5, 5])
        self.assertEqual(len(set(d.links())), 16)


if __name__ == "__main__":
    unittest.main()
