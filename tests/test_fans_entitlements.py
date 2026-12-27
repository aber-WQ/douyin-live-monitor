"""Known guardian/expired badge shapes and adversarial attribution controls."""

import copy
import unittest

from live_monitor.fans_query import card_result


TARGET = {"uid": "123450", "sec_uid": "MS4wLjABabcdefghijk"}
ANCHOR = {"anchor_id": "234560", "nickname": "合成参照主播"}


def fixture(active=True, member=False, level=18):
    name = "star_guard_advanced_badge" if active else "ranklist_fansclub_pop_super_badge"
    uri = f"webcast/{name}_{level}_xmp.png"
    club = {"anchor_id": ANCHOR["anchor_id"], "level": level, "user_fans_club_status": 1,
            "badge": {"icons": {"4": {"uri": uri, "url_list": [
                "https://p3-webcast.douyinpic.com/img/" + uri + "~tplv-obj.image"]}}}}
    identity = {"id": TARGET["uid"], "sec_uid": TARGET["sec_uid"]}
    other = copy.deepcopy(club)
    other.update(user_guard_status=0, guard_expired_time=0)
    return {"status_code": 0, "data": {
        "user_profile": {"base_info": identity, "fans_club": {"data": club},
                         "subscribe_info": {"is_member": member, "member_count": 999}},
        "user_data": {**identity, "fans_club": {"data": other}, "subscribe": {"is_member": not member}},
    }}


def club(body, branch):
    return body["data"][branch]["fans_club"]["data"]


class EntitlementTests(unittest.TestCase):
    def parse(self, body):
        return card_result(body, TARGET, ANCHOR)

    def test_lamp_decoration_cannot_supply_guard_status_or_a_different_level(self):
        body=fixture()
        lamp={'uri':'webcast/fansclub_level_v6_18.png','url_list':[
            'https://p3-webcast.douyinpic.com/img/webcast/fansclub_level_v6_18.png~tplv-obj.image?ignored=public']}
        club(body,'user_profile')['badge']['icons']['1']=lamp
        self.assertTrue(self.parse(body)['lamp_icon_url'].endswith('18.png~tplv-obj.image'))
        lamp['uri']='webcast/fansclub_level_v6_19.png'
        self.assertEqual(self.parse(body)['lamp_icon_url'],'')
        club(body,'user_profile')['badge']['icons'].pop('4')
        self.assertIsNone(self.parse(body)['star_guard_badge'])

    def test_active_control_does_not_treat_zero_numeric_status_as_closed(self):
        row = self.parse(fixture(member=False))
        self.assertIs(row["star_guard_badge"], True)
        self.assertIs(row["membership"], False)
        self.assertIsNone(row["star_guard"])
        self.assertEqual(row["star_guard_badge_source"], "matching_profile_badges")
        self.assertEqual(row["star_guard_badge_reason"], "matching_guard_badges")
        self.assertTrue(row["badge_icon_url"].startswith("https://p3-webcast.douyinpic.com/img/webcast/star_guard_"))

    def test_expired_guard_with_active_membership_has_dark_guardian_badge(self):
        row = self.parse(fixture(active=False, member=True, level=16))
        self.assertIs(row["membership"], True)
        self.assertIs(row["star_guard_badge"], False)
        self.assertEqual(row["star_guard_badge_reason"], "matching_plain_badges")

    def test_never_opened_controls_and_member_count_do_not_light_icons(self):
        row = self.parse(fixture(active=False, member=False, level=10))
        self.assertIs(row["star_guard_badge"], False)
        self.assertIs(row["membership"], False)
        self.assertEqual(row["membership_source"], "profile_subscribe_info")

    def test_dim_star_guard_is_distinct_from_never_opened_and_not_lit(self):
        b = fixture(active=True, level=15)
        for branch in ("user_profile", "user_data"):
            c = club(b, branch)
            c["user_fans_club_status"] = 2
            image = c["badge"]["icons"]["4"]
            image["uri"] = image["uri"].replace("advanced_badge", "advanced_gray_badge")
            image["url_list"] = [u.replace("advanced_badge", "advanced_gray_badge") for u in image["url_list"]]
            c["badge"]["icons"]["7"] = {"uri": "webcast/fansclub_anchor_guard_badge_short_light_down_15_xmp.png"}
        row = self.parse(b)
        self.assertIs(row["star_guard_badge"], False)
        self.assertIsNone(row["star_guard"])
        self.assertEqual(row["star_guard_badge_reason"], "matching_dim_guard_badges")
        club(b, "user_data")["user_fans_club_status"] = 1
        self.assertIsNone(self.parse(b)["star_guard_badge"])

    def test_member_missing_and_non_boolean_remain_unknown(self):
        for value in (None, 0, 1, "true", "false", {}, []):
            b = fixture()
            b["data"]["user_profile"]["subscribe_info"]["is_member"] = value
            self.assertIsNone(self.parse(b)["membership"])
        b["data"]["user_profile"].pop("subscribe_info")
        self.assertIsNone(self.parse(b)["membership"])

    def test_both_contextual_clubs_must_have_same_anchor_and_level(self):
        for field, value in (("anchor_id", "999990"), ("level", 17), ("level", "18")):
            b = fixture(member=True)
            club(b, "user_data")[field] = value
            row = self.parse(b)
            self.assertIsNone(row["membership"])
            self.assertIsNone(row["star_guard_badge"])

    def test_missing_profile_identity_does_not_borrow_other_user_view(self):
        b = fixture(member=True)
        b["data"]["user_profile"].pop("base_info")
        row = self.parse(b)
        self.assertEqual(row["state"], "found")
        self.assertIsNone(row["membership"])
        self.assertIsNone(row["star_guard_badge"])

    def test_second_badge_without_second_user_identity_cannot_light_guardian(self):
        for anonymous in (True, False):
            b = fixture(member=True)
            if anonymous:
                b["data"]["user_data"]["is_anonymous"] = True
            else:
                b["data"]["user_data"].pop("id")
                b["data"]["user_data"].pop("sec_uid")
            row = self.parse(b)
            self.assertIs(row["membership"], True)
            self.assertIsNone(row["star_guard_badge"])
            self.assertEqual(row["badge_icon_url"], "")

    def test_userdata_fallback_badge_does_not_authenticate_profile_subscription(self):
        b = fixture(member=True)
        b["data"]["user_profile"].pop("fans_club")
        row = self.parse(b)
        self.assertEqual(row["state"], "found")
        self.assertIsNone(row["membership"])
        self.assertIsNone(row["star_guard_badge"])

    def test_wrong_profile_owner_never_lights_either(self):
        b = fixture(member=True)
        club(b, "user_profile")["anchor_id"] = "999990"
        row = self.parse(b)
        self.assertIsNone(row["membership"])
        self.assertIsNone(row["star_guard_badge"])

    def test_guard_requires_two_returned_current_badges(self):
        for mutate in (lambda b: club(b, "user_data").pop("badge"),
                       lambda b: b["data"]["user_data"].pop("fans_club"),
                       lambda b: club(b, "user_profile")["badge"].update(icons={})):
            b = fixture()
            mutate(b)
            self.assertIsNone(self.parse(b)["star_guard_badge"])

    def test_disagreement_does_not_use_whichever_branch_is_positive(self):
        b = fixture()
        club(b, "user_data")["badge"] = club(fixture(False), "user_data")["badge"]
        row = self.parse(b)
        self.assertIsNone(row["star_guard_badge"])
        self.assertEqual(row["star_guard_badge_reason"], "badge_disagreement")

    def test_unrecognized_or_mismatched_level_assets_do_not_light(self):
        for uri in ("webcast/new_star_guard_badge_18.png", "webcast/star_guard_advanced_badge_17_xmp.png",
                    "other/star_guard_advanced_badge_18_xmp.png", "webcast/star_guard_advanced_badge_18_xmp.png?active=1"):
            b = fixture()
            club(b, "user_profile")["badge"]["icons"]["4"]["uri"] = uri
            self.assertIsNone(self.parse(b)["star_guard_badge"])

    def test_global_catalog_and_other_slots_cannot_light_plain_badge(self):
        b = fixture(False)
        b["data"]["user_profile"]["honor_wall_ui"] = {"star_guard": True}
        for branch in ("user_profile", "user_data"):
            club(b, branch)["badge"]["icons"]["1"] = {"uri": "webcast/star_guard_advanced_badge_18_xmp.png"}
        self.assertIs(self.parse(b)["star_guard_badge"], False)

    def test_current_display_priority_does_not_light_unused_slot_four(self):
        b = fixture()
        plain = club(fixture(False), "user_profile")["badge"]["icons"]["4"]
        for branch in ("user_profile", "user_data"):
            club(b, branch)["badge"]["icons"]["6"] = copy.deepcopy(plain)
        self.assertIs(self.parse(b)["star_guard_badge"], False)
        club(b, "user_profile")["badge"]["icons"]["6"] = {}
        self.assertIsNone(self.parse(b)["star_guard_badge"])

    def test_plain_current_badge_with_guard_decoration_is_conflicting(self):
        b = fixture(False)
        club(b, "user_profile")["badge"]["icons"]["7"] = {"uri": "guard-decoration"}
        self.assertIsNone(self.parse(b)["star_guard_badge"])

    def test_unverified_status_or_expiry_does_not_override_to_active(self):
        for field, value in (("user_guard_status", 1), ("user_guard_status", True),
                             ("guard_expired_time", 2000000000), ("guard_expired_time", "0"),
                             ("user_fans_club_status", 2), ("user_fans_club_status", True)):
            b = fixture()
            club(b, "user_data")[field] = value
            self.assertIsNone(self.parse(b)["star_guard_badge"])

    def test_conflicting_or_external_asset_urls_fail_closed(self):
        for url in ("https://p3-webcast.douyinpic.com/img/webcast/other.png~tplv-obj.image",
                    "https://evil.example/img/webcast/star_guard_advanced_badge_18_xmp.png",
                    "http://p3-webcast.douyinpic.com/img/webcast/star_guard_advanced_badge_18_xmp.png",
                    "https://p3-webcast.douyinpic.com:999999/a", None):
            b = fixture()
            club(b, "user_profile")["badge"]["icons"]["4"]["url_list"] = [url]
            row = self.parse(b)
            self.assertIsNone(row["star_guard_badge"])
            self.assertEqual(row["star_guard_badge_reason"], "badge_asset_conflict")
            self.assertEqual(row["badge_icon_url"], "")

    def test_badge_image_query_metadata_is_not_exposed(self):
        b = fixture()
        for branch in ("user_profile", "user_data"):
            image = club(b, branch)["badge"]["icons"]["4"]
            image["url_list"][0] += "?x-signature=synthetic&x-expires=123"
        self.assertNotIn("?", self.parse(b)["badge_icon_url"])

    def test_unused_icon_catalog_does_not_replace_current_display_image(self):
        b = fixture()
        compact = {"uri": "webcast/fansclub_level_v6_18.png", "url_list": [
            "https://p3-webcast.douyinpic.com/img/webcast/fansclub_level_v6_18.png~tplv-obj.image"]}
        club(b, "user_profile")["badge"]["icons"]["1"] = compact
        self.assertIn("star_guard_advanced_badge_18", self.parse(b)["badge_icon_url"])
        compact["uri"] = "webcast/fansclub_level_v6_17.png"
        self.assertIn("star_guard_advanced_badge_18", self.parse(b)["badge_icon_url"])


if __name__ == "__main__":
    unittest.main()
