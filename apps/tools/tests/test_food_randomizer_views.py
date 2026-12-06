import json

from django.test import TestCase

from apps.tools.models.legacy_models import FoodItem


class FoodRandomizerApiTests(TestCase):
    def test_pure_random_filters_json_meal_types_on_sqlite(self):
        breakfast = FoodItem.objects.create(
            name="早餐食物",
            meal_types=["breakfast"],
            cuisine="chinese",
            sodium=321,
        )
        FoodItem.objects.create(
            name="晚餐食物",
            meal_types=["dinner"],
            cuisine="chinese",
        )

        response = self.client.post(
            "/tools/api/food-randomizer/pure-random/",
            data=json.dumps({"meal_type": "breakfast", "exclude_recent": False}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        self.assertEqual(response.json()["recommendation"]["food"]["id"], breakfast.id)
        self.assertEqual(response.json()["recommendation"]["food"]["nutrition"]["sodium"], 321.0)

    def test_statistics_supports_json_fields_on_sqlite(self):
        FoodItem.objects.create(
            name="素食早餐",
            meal_types=["breakfast"],
            tags=["素食"],
            cuisine="chinese",
        )

        response = self.client.get("/tools/api/food-randomizer/statistics/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stats"]["meal_type_distribution"]["breakfast"], 1)
        self.assertEqual(response.json()["stats"]["health_metrics"]["vegetarian_foods_count"], 1)
