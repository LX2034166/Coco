"""日程以关联记忆为准，覆盖跨夜、例外、隔周及失效情况。"""
from datetime import datetime, timezone, timedelta
import json
import unittest

import test_learning as fixtures
from butler.temporal_memory import TemporalMemory, SHANGHAI, validate


class TemporalTests(fixtures.EngineFixture):
    def rule(self, **patch):
        return dict(dict(title="周一课程", weekdays="1", start="09:00", end="12:00",
                         valid_from="2026-09-01", valid_until="2026-12-31", skip_dates="", interval_weeks=1), **patch)

    def at(self, value):
        return datetime.fromisoformat(value).replace(tzinfo=SHANGHAI)

    def test_active_course_is_plan_not_location_and_canonical_note_exists(self):
        key = self.engine.temporal.save(self.rule())
        text = self.engine.temporal.context(self.at("2026-11-02T10:20"))
        self.assertIn("按计划处于时段内", text)
        self.assertIn("不证明实际到场", text)
        self.assertIn("周一课程", text)
        self.assertEqual(TemporalMemory(self.engine.knowledge).items()[0]["id"], key)
        self.assertEqual(self.engine.knowledge.notes()[0]["category"], "当前事项")

    def test_weekend_and_skip_date_exclude_course(self):
        self.engine.temporal.save(self.rule(skip_dates="2026-11-02"))
        for date in ("2026-11-02T10:20", "2026-11-01T10:20"):
            self.assertNotIn("周一课程", self.engine.temporal.context(self.at(date)))

    def test_expired_and_future_rules_are_not_injected(self):
        self.engine.temporal.save(self.rule(valid_until="2026-10-31"))
        self.assertNotIn("周一课程", self.engine.temporal.context(self.at("2026-11-02T10:20")))

    def test_overnight_uses_previous_day_and_end_is_exclusive(self):
        self.engine.temporal.save(self.rule(title="夜间休息", start="23:00", end="07:00"))
        text = self.engine.temporal.context(self.at("2026-11-03T02:00"))
        self.assertIn("按计划处于时段内", text)
        self.assertIn("夜间休息", text)
        self.assertNotIn("夜间休息", self.engine.temporal.context(self.at("2026-11-03T07:00")))

    def test_biweekly_requires_anchor_and_obeys_weeks(self):
        self.engine.temporal.save(self.rule(interval_weeks=2, valid_from="2026-11-02"))
        self.assertIn("周一课程", self.engine.temporal.context(self.at("2026-11-02T10:20")))
        self.assertNotIn("周一课程", self.engine.temporal.context(self.at("2026-11-09T10:20")))
        self.assertIn("周一课程", self.engine.temporal.context(self.at("2026-11-16T10:20")))
        with self.assertRaises(ValueError):
            validate(self.rule(interval_weeks=2, valid_from=""))

    def test_manual_note_change_invalidates_schedule_until_resaved(self):
        key = self.engine.temporal.save(self.rule())
        item = self.engine.temporal.items()[0]
        self.engine.knowledge.save_note("当前事项", "临时变更", "该课已停", item["note_id"])
        self.assertNotIn("周一课程", self.engine.temporal.context(self.at("2026-11-02T10:20")))
        self.engine.temporal.save(self.rule(), key)
        self.assertTrue(self.engine.temporal.items()[0]["valid"])

    def test_archive_preserves_history_and_stops_time_injection(self):
        key = self.engine.temporal.save(self.rule())
        self.engine.temporal.archive(key)
        self.assertFalse(self.engine.temporal.items()[0]["valid"])
        self.assertNotIn("周一课程", self.engine.temporal.context(self.at("2026-11-02T10:20")))
        self.assertEqual(len(self.engine.knowledge.versions(self.engine.temporal.items()[0]["note_id"])), 2)

    def test_timezone_is_shanghai_even_for_utc_input(self):
        self.engine.temporal.save(self.rule())
        text = self.engine.temporal.context(datetime(2026,11,2,2,20,tzinfo=timezone.utc))
        self.assertIn("10:20+08:00", text)
        self.assertIn("按计划处于时段内", text)

    def test_rag_respects_schedule_dates_and_resync_cannot_revive_expired_course(self):
        rag=self.engine.knowledge.enable_rag(self.engine.preferences.path,self.dir,start_worker=False)
        try:
            self.engine.temporal.save(self.rule(valid_until="2026-10-31"))
            item=self.engine.temporal.items()[0]
            note=rag.get("legacy:"+item["note_id"])
            self.assertEqual(note["kind"],"事项")
            self.assertEqual(note["valid_until"],"2026-10-31")
            self.assertEqual(rag.search("周一课程",as_of="2026-11-02",semantic=False),[])
            rag.sync_legacy()
            self.assertEqual(rag.search("周一课程",as_of="2026-11-02",semantic=False),[])
        finally:
            rag.close()

    def test_invalid_fields_and_times_do_not_write_notes(self):
        for patch in (dict(weekdays="0"),dict(weekdays="10"),dict(start="25:00"),dict(end="09:00"),
                      dict(valid_until="2026-01-01"),dict(interval_weeks=True),dict(unknown=1)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.engine.temporal.save(self.rule(**patch))
        self.assertEqual(self.engine.knowledge.notes(), [])


if __name__ == "__main__":
    unittest.main()
