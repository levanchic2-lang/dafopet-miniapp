"""员工端枚举中文：展示用中文，写回仍是原来的代码。"""

import unittest

from app.services.staff_labels import (
    display_label,
    parse_code,
    present_card_fields,
    vaccine_type_from_name,
)


class StaffLabelTests(unittest.TestCase):
    def test_visit_type_uses_the_chart_labels_and_hides_raw_codes(self):
        self.assertEqual(display_label("visit_type", "outpatient"), "门诊")
        self.assertEqual(display_label("visit_type", "followup"), "复诊")
        self.assertEqual(display_label("visit_type", "postop"), "术后")
        self.assertEqual(display_label("visit_type", "vaccine"), "疫苗")
        self.assertEqual(display_label("visit_type", "surgery_consult"), "术前面诊")
        self.assertEqual(display_label("visit_type", "surgery"), "手术")
        self.assertEqual(display_label("visit_type", "beauty"), "美容")
        self.assertEqual(display_label("visit_type", "other"), "其他")
        self.assertEqual(display_label("visit_type", ""), "未填写")
        self.assertEqual(display_label("visit_type", "inpatient"), "未标明")
        self.assertEqual(display_label("visit_type", "术前面诊"), "术前面诊")

    def test_visit_type_parses_labels_back_to_codes(self):
        self.assertEqual(parse_code("visit_type", "门诊"), "outpatient")
        self.assertEqual(parse_code("visit_type", "outpatient"), "outpatient")
        self.assertEqual(parse_code("visit_type", "复诊"), "followup")
        self.assertEqual(parse_code("visit_type", "回访"), "followup")
        self.assertEqual(parse_code("visit_type", "术后复查"), "postop")
        self.assertEqual(parse_code("visit_type", "术前面诊"), "surgery_consult")
        self.assertEqual(parse_code("visit_type", "手术咨询"), "surgery_consult")
        self.assertEqual(parse_code("visit_type", "手术"), "surgery")
        self.assertEqual(parse_code("visit_type", "未填写"), "")
        self.assertEqual(parse_code("visit_type", "未标明"), "")
        self.assertEqual(parse_code("visit_type", "随便写的"), "")

    def test_vaccine_and_deworm_labels_match_the_prevention_form(self):
        self.assertEqual(display_label("vaccine_type", "rabies"), "狂犬疫苗")
        self.assertEqual(display_label("vaccine_type", "combo_3"), "猫三联")
        self.assertEqual(display_label("vaccine_type", "combo_6"), "犬六联")
        self.assertEqual(display_label("vaccine_type", "canine_8"), "犬八联")
        self.assertEqual(display_label("vaccine_type", "other"), "其他疫苗")
        self.assertEqual(parse_code("vaccine_type", "猫三联"), "combo_3")
        self.assertEqual(parse_code("vaccine_type", "三联"), "combo_3")
        self.assertEqual(parse_code("vaccine_type", "狂犬"), "rabies")
        self.assertEqual(vaccine_type_from_name("猫三联"), "combo_3")
        self.assertEqual(vaccine_type_from_name("没有线索"), "")
        self.assertEqual(display_label("deworm_type", "external"), "体外")
        self.assertEqual(display_label("deworm_type", "internal"), "体内")
        self.assertEqual(display_label("deworm_type", "combo"), "体内外同驱")
        self.assertEqual(display_label("deworm_type", "both"), "体内外同驱")
        self.assertEqual(parse_code("deworm_type", "体外"), "external")
        self.assertEqual(parse_code("deworm_type", "内外同驱"), "combo")
        self.assertEqual(parse_code("deworm_type", "both"), "combo")
        self.assertEqual(display_label("deworm_type", ""), "未填写")
        self.assertEqual(display_label("deworm_type", "mystery"), "未标明")

    def test_species_gender_and_appointment_do_not_echo_english(self):
        self.assertEqual(display_label("species", "dog"), "犬")
        self.assertEqual(display_label("species", "cat"), "猫")
        self.assertEqual(display_label("species", "", blank="未填写"), "未填写")
        self.assertEqual(display_label("species", "rabbit"), "未标明")
        self.assertEqual(display_label("species", "兔子"), "兔子")
        self.assertEqual(display_label("gender", "male"), "公")
        self.assertEqual(display_label("gender", "unknown"), "未知")
        self.assertEqual(display_label("gender", "x"), "未标明")
        self.assertEqual(display_label("appointment_category", "washcare"), "洗护")
        self.assertEqual(display_label("appointment_category", "outpatient"), "门诊")
        self.assertEqual(display_label("appointment_category", "tnr"), "TNR")
        self.assertEqual(display_label("appointment_category", "nope"), "未标明")

    def test_confirm_card_shows_chinese_without_rewriting_the_stored_copy(self):
        stored = {
            "visit_type": "outpatient",
            "chief_complaint": "咳嗽",
            "category": "washcare",
            "category_label": "washcare",
        }
        specs = [
            {"key": "visit_type", "label": "病历类型"},
            {"key": "chief_complaint", "label": "主诉"},
            {"key": "category_label", "label": "类型", "readonly": True},
        ]
        shown = present_card_fields("visit_chart", stored, specs)
        self.assertEqual(shown["visit_type"], "门诊")
        self.assertEqual(shown["chief_complaint"], "咳嗽")
        self.assertEqual(stored["visit_type"], "outpatient")
        appointment = present_card_fields("appointment", stored, specs)
        self.assertEqual(appointment["category"], "washcare")
        self.assertEqual(appointment["category_label"], "洗护")
        vaccine = present_card_fields(
            "vaccine",
            {"vaccine_type": "combo_3", "is_free": "false"},
            [{"key": "vaccine_type"}, {"key": "is_free"}],
        )
        self.assertEqual(vaccine["vaccine_type"], "猫三联")
        self.assertEqual(vaccine["is_free"], "否")


if __name__ == "__main__":
    unittest.main()
