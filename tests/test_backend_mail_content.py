import unittest

from app import mail_content as content


class MailContentTests(unittest.TestCase):
    def test_residential_is_not_dental(self):
        for category in ("Residential Cleaning", "Residential Services", "Student Housing"):
            with self.subTest(category=category):
                draft = content.generate({"category": category})
                self.assertNotIn("牙科", draft["example"])
                self.assertNotIn("dental cleaning", draft["body"])

    def test_category_before_name_or_industry(self):
        place = {"category": "Residential Cleaning", "name": "Dental Office Cleaners", "industry": "牙科"}
        draft = content.generate(place)
        self.assertIn("保洁", draft["example"])
        self.assertNotIn("牙科", draft["solution"])
        self.assertNotIn("dental bookings", draft["body"])
        for category in ("Dentist", "Dental clinic", "Dentistry"):
            with self.subTest(category=category):
                self.assertIn("牙科", content.generate({"category": category})["example"])

    def test_workflow_is_not_invitation(self):
        place = {"category": "Residential Cleaning"}
        for body in ("Could AI schedule a call for customers?", "AI can book a 15-minute call for customers.",
                     "Could your AI book a meeting for a client?"):
            with self.subTest(body=body):
                self.assertEqual(content.evaluate(place, {"body": body})["scores"]["邀约"], 0)
                edited = content.optimize(place, {"body": body})
                self.assertIn(body, edited["body"])
                self.assertEqual(content.evaluate(place, edited)["scores"]["邀约"], 10)
                self.assertEqual(content.optimize(place, edited), edited)

    def test_direct_invitation_is_retained(self):
        body = "Could we schedule a 10-minute call next week?"
        self.assertEqual(content.evaluate({}, {"body": body})["scores"]["邀约"], 10)
        self.assertNotIn("15-minute", content.optimize({}, {"body": body})["body"])

    def test_feedback_can_be_replaced_independently(self):
        plain = content.evaluate({}, {})
        tips = content.feedback_suggestions("negative")
        self.assertTrue(tips)
        negative = content.evaluate({}, {"feedback": "negative"})
        self.assertEqual(negative, {**plain, "suggestions": tips + plain["suggestions"]})
        for feedback in ("none", "sent", "positive", "meeting"):
            self.assertEqual(content.feedback_suggestions(feedback), [])
