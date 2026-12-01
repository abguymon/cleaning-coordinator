#!/usr/bin/env python3
"""Unit and integration tests for Building Cleaning Coordinator (100% synthetic fixtures)."""

import csv
import json
import os
import tempfile
import unittest
from datetime import date

import cleaning

SAMPLE_DIRECTORY_CSV = """\ufeffHousehold,Household Last Name,Name,Role,Address,Phone,Email,Roles
"Adams, Robin",Adams,Robin Adams,Adult,100 Oak St,(555) 010-1001,,
"Baker, John & Jane",Baker,John,Adult,101 Maple Dr,(555) 010-1002,,Facilities Lead
"Baker, John & Jane",Baker,Jane,Spouse,101 Maple Dr,(555) 010-1003,jane.baker@example.com,Music Coordinator
"Baker, John & Jane",Baker,Sam,Child,101 Maple Dr,,,
"Baker, Paul & Sarah",Baker,Paul,Adult,102 Maple Dr,(555) 010-1004,,
"Baker, Paul & Sarah",Baker,Sarah,Spouse,102 Maple Dr,(555) 010-1005,,Event Host
"Clark, Pat",Clark,Pat,Adult,103 Pine Rd,(555) 010-1006,,
"Clark, Pat",Clark,Hannah,Spouse,103 Pine Rd,(555) 010-1007,,
"Davis, Taylor & Ana",Davis,Taylor,Adult,104 Cedar Ln,(555) 010-1008,,Nursery Volunteer
"Davis, Taylor & Ana",Davis,Ana,Spouse,104 Cedar Ln,(555) 010-1009,,Greeter
"Evans, Chris & Brooke",Evans,Brooke,Adult,105 Birch Ct,(555) 010-1010,,
"Evans, Chris & Brooke",Evans,Leo,Child,105 Birch Ct,,,
"Green, Alex & Maya",Green,Maya Lee Carter,Adult,106 Elm Ave,(555) 010-1011,,
"Miller, Organ & Izer",Miller,Organ,Adult,107 Spruce Way,(555) 010-1012,,Building Coordinator
"Miller, Organ & Izer",Miller,Izer,Spouse,107 Spruce Way,(555) 010-1013,,Event Lead
"Nelson, Kristin",Nelson,Kristin,Adult,108 Walnut St,(555) 010-1014,,
"Nelson, Kristin",Nelson,Chloe,Child,108 Walnut St,,,Youth Secretary
"O'Brien, Katie",O'Brien,Katie,Adult,109 Willow Dr,(555) 010-1015,,
"Parker, Blake & Hailey",Parker,Blake,Adult,110 Aspen Ct,,blake.parker@example.com,Youth Adviser
"Parker, Blake & Hailey",Parker,Hailey,Spouse,110 Aspen Ct,,,Teacher
"""


class CleaningTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prev_dir = os.environ.get("CLEANING_DATA_DIR")
        os.environ["CLEANING_DATA_DIR"] = self.tmpdir.name
        with open(
            os.path.join(self.tmpdir.name, "directory.csv"), "w", encoding="utf-8"
        ) as f:
            f.write(SAMPLE_DIRECTORY_CSV)

    def tearDown(self):
        if self.prev_dir is None:
            os.environ.pop("CLEANING_DATA_DIR", None)
        else:
            os.environ["CLEANING_DATA_DIR"] = self.prev_dir
        self.tmpdir.cleanup()

    def _write_config(self, cfg):
        with open(
            os.path.join(self.tmpdir.name, "config.json"), "w", encoding="utf-8"
        ) as f:
            json.dump(cfg, f)

    def test_init_parses_bom_roles_names_and_children(self):
        summary = cleaning.init_tracker()
        self.assertEqual(summary["source_file"], "directory.csv")
        self.assertEqual(summary["total"], 11)
        self.assertEqual(len(summary["no_phone_high_priority"]), 1)
        self.assertEqual(
            summary["no_phone_high_priority"][0]["household"],
            "Parker, Blake & Hailey",
        )

        tracker = {r["Household"]: r for r in cleaning.load_tracker()}

        # No duplicated last name for "Robin Adams"
        self.assertEqual(tracker["Adams, Robin"]["Primary_Contact"], "Robin Adams")

        # Different surname preserved cleanly
        self.assertEqual(
            tracker["Green, Alex & Maya"]["Primary_Contact"],
            "Maya Lee Carter",
        )

        # Couple without '&' detected via Role=Spouse
        self.assertEqual(tracker["Clark, Pat"]["Primary_Contact"], "Pat Clark")
        self.assertEqual(tracker["Clark, Pat"]["Secondary_Contact"], "Hannah Clark")

        # Child never chosen as secondary contact even when '&' is in household name
        self.assertEqual(
            tracker["Evans, Chris & Brooke"]["Primary_Contact"], "Brooke Evans"
        )
        self.assertEqual(tracker["Evans, Chris & Brooke"]["Secondary_Contact"], "")
        self.assertEqual(tracker["Evans, Chris & Brooke"]["Household_Size"], "2")

        # Child counted in household size and youth role counts toward priority
        self.assertEqual(tracker["Baker, John & Jane"]["Household_Size"], "3")
        self.assertEqual(tracker["Nelson, Kristin"]["Priority"], "high")
        self.assertEqual(tracker["Nelson, Kristin"]["Secondary_Contact"], "")

    def test_init_preserves_exclusions_prefer_secondary_and_salutation(self):
        cleaning.init_tracker()
        cleaning.set_exclude("Miller, Organ & Izer", exclude=True, reason="Organizer")
        cleaning.set_prefer_secondary("Baker, John & Jane", prefer=True)
        cleaning.set_salutation("O'Brien, Katie", "Katie")

        summary = cleaning.init_tracker()
        self.assertEqual(len(summary["preserved_exclusions"]), 1)
        self.assertEqual(len(summary["preserved_preferences"]), 1)

        tracker = {r["Household"]: r for r in cleaning.load_tracker()}
        self.assertEqual(tracker["Miller, Organ & Izer"]["Exclude"], "yes")
        self.assertEqual(tracker["Miller, Organ & Izer"]["Exclude_Reason"], "Organizer")
        self.assertEqual(tracker["Baker, John & Jane"]["Prefer_Secondary"], "yes")
        self.assertEqual(tracker["O'Brien, Katie"]["Salutation"], "Katie")

    def test_ambiguous_household_raises(self):
        cleaning.init_tracker()
        tracker = cleaning.load_tracker()
        with self.assertRaises(cleaning.AmbiguousHouseholdError):
            cleaning.find_household(tracker, "Baker")
        hh = cleaning.find_household(tracker, "Baker, John")
        self.assertEqual(hh["Household"], "Baker, John & Jane")

    def test_new_cycle_no_overwrite_and_all_days_in_status(self):
        cleaning.init_tracker()
        res = cleaning.create_cycle("2026-12")
        self.assertEqual(
            res["saturdays"], ["2026-12-05", "2026-12-12", "2026-12-19", "2026-12-26"]
        )

        with self.assertRaises(FileExistsError):
            cleaning.create_cycle("2026-12")

        status = cleaning.get_status_data()
        self.assertTrue(status["empty"])
        self.assertEqual(
            [s["saturday"] for s in status["overview"]],
            ["2026-12-05", "2026-12-12", "2026-12-19", "2026-12-26"],
        )

    def test_generic_defaults_vs_church_config_salutations(self):
        cleaning.init_tracker()
        today = date(2026, 12, 1)

        # Default generic config: first_name + "the building"
        msg_default = cleaning.compose_message_data(
            "2026-12-05", "Davis, Taylor & Ana", today=today
        )
        self.assertEqual(msg_default["salutation"], "Taylor")
        self.assertIn(
            "clean the building this Saturday (December 5) at 8:30am",
            msg_default["message"],
        )

        # Church preset via config.json: brother_sister + "the church" + custom time
        self._write_config(
            {
                "building_name": "the church",
                "cleaning_time": "9:00am",
                "salutation_style": "brother_sister",
            }
        )
        msg_couple = cleaning.compose_message_data(
            "2026-12-05", "Davis, Taylor & Ana", today=today
        )
        self.assertEqual(msg_couple["salutation"], "Brother Davis")
        self.assertIn("would you and your family", msg_couple["message"])
        self.assertIn(
            "clean the church this Saturday (December 5) at 9:00am",
            msg_couple["message"],
        )

        msg_single = cleaning.compose_message_data(
            "2026-12-12", "O'Brien, Katie", today=today
        )
        self.assertEqual(msg_single["salutation"], "Sister O'Brien")
        self.assertIn("would you be able", msg_single["message"])
        self.assertIn("next Saturday (December 12)", msg_single["message"])

        msg_later = cleaning.compose_message_data(
            "2026-12-19", "O'Brien, Katie", today=today
        )
        self.assertIn("on Saturday, December 19", msg_later["message"])

    def test_outreach_flow_dedup_and_same_cycle_skip(self):
        cleaning.init_tracker()
        cleaning.set_exclude("Miller, Organ & Izer", exclude=True, reason="Organizer")
        cleaning.create_cycle("2026-12")

        with self.assertRaises(ValueError):
            cleaning.record_ask("2026-12-05", "Miller, Organ & Izer")

        cleaning.record_ask("2026-12-05", "Davis, Taylor & Ana")
        with self.assertRaises(ValueError):
            cleaning.record_ask("2026-12-05", "Davis, Taylor & Ana")

        row = cleaning.update_outreach_status(
            "2026-12-05", "Davis, Taylor & Ana", "confirmed", notes="Bringing crew"
        )
        self.assertEqual(row["Status"], "confirmed")
        self.assertEqual(row["Notes"], "Bringing crew")

        dec12 = cleaning.get_suggestions_data("2026-12-12")
        suggested_hhs = [s["household"] for s in dec12["suggestions"]]
        self.assertNotIn("Davis, Taylor & Ana", suggested_hhs)
        self.assertNotIn("Miller, Organ & Izer", suggested_hhs)

        r1 = cleaning.record_attendance("2026-12-05", "Davis, Taylor & Ana")
        r2 = cleaning.record_attendance("2026-12-05", "Davis, Taylor & Ana")
        self.assertFalse(r1["already_logged"])
        self.assertTrue(r2["already_logged"])

        with open(
            os.path.join(self.tmpdir.name, "cleaning_history.csv"), encoding="utf-8"
        ) as f:
            hist_rows = list(csv.DictReader(f))
        self.assertEqual(len(hist_rows), 1)

    def test_flexible_monthly_ask_assign_and_custom_salutation(self):
        self._write_config(
            {"salutation_style": "brother_sister", "building_name": "the hall"}
        )
        cleaning.init_tracker()
        cleaning.create_cycle("2026-12")
        cleaning.set_salutation("O'Brien, Katie", "Katie")

        cleaning.init_tracker()
        msg_flex = cleaning.compose_message_data("2026-12-TBD", "O'Brien, Katie")
        self.assertEqual(
            msg_flex["message"],
            "Hey Katie, is there a Saturday this month that you could come help clean the hall at 8:30am?",
        )

        msg_family = cleaning.compose_message_data("2026-12-TBD", "Davis, Taylor & Ana")
        self.assertEqual(
            msg_family["message"],
            "Hey Brother Davis, is there a Saturday this month that you and your family could come help clean the hall at 8:30am?",
        )

        row = cleaning.record_ask("2026-12-TBD", "Davis, Taylor & Ana")
        self.assertEqual(row["Saturday"], "2026-12-TBD")

        status = cleaning.get_status_data()
        self.assertEqual(status["flexible"]["asked"], 1)

        assigned = cleaning.assign_saturday(
            "2026-12-TBD", "Davis, Taylor & Ana", "2026-12-19", notes="Prefers Dec 19"
        )
        self.assertEqual(assigned["Saturday"], "2026-12-19")
        self.assertEqual(assigned["Status"], "confirmed")

        status2 = cleaning.get_status_data()
        self.assertEqual(status2["flexible"]["total"], 0)
        dec19 = next(s for s in status2["overview"] if s["saturday"] == "2026-12-19")
        self.assertEqual(dec19["confirmed"], 1)

    def test_custom_cleaning_day_config(self):
        self._write_config(
            {"cleaning_day": "Sunday", "min_households": 2, "ideal_households": 4}
        )
        cleaning.init_tracker()
        res = cleaning.create_cycle("2026-12")
        self.assertEqual(
            res["saturdays"], ["2026-12-06", "2026-12-13", "2026-12-20", "2026-12-27"]
        )


if __name__ == "__main__":
    unittest.main()
